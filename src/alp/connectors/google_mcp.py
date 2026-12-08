"""Google Workspace MCP servers: how the Google connectors reach Google.

Gmail, Google Drive, Docs, Sheets, Slides, Calendar, Chat and Tasks read and
act through Google's remote MCP servers instead of the products' REST APIs
(reference: https://developers.google.com/workspace/guides/mcp-server-tools),
and Google Contacts gives agents the People server's tools. Each product has
its own server, spoken to over MCP Streamable HTTP with the user's Google
OAuth access token as a bearer token:

========  ================================  ================================
Product   Host                              Product API to enable as well
========  ================================  ================================
Gmail     ``gmailmcp.googleapis.com``       ``gmail.googleapis.com``
Drive     ``drivemcp.googleapis.com``       ``drive.googleapis.com``
Docs      ``docsmcp.googleapis.com``        ``docs.googleapis.com``
Sheets    ``sheetsmcp.googleapis.com``      ``sheets.googleapis.com``
Slides    ``slidesmcp.googleapis.com``      ``slides.googleapis.com``
Calendar  ``calendarmcp.googleapis.com``    ``calendar-json.googleapis.com``
Chat      ``chatmcp.googleapis.com``        ``chat.googleapis.com``
Tasks     ``tasksmcp.googleapis.com``       none
People    ``people.googleapis.com``         (the same API)
========  ================================  ================================

**Endpoint.** Every server but People offers ``/mcp/v1`` (every tool;
approvals arrive as MCP form elicitation) and ``/mcp/v1self`` (the tools and
results that need no interactive approval). ALP's MCP client offers no
elicitation and the sync runs unattended, so the connectors use
``/mcp/v1self``, as Google recommends for such clients. People has only
``/mcp/v1``, and none of its tools asks for approval.

**Setup.** Google refuses the token unless the OAuth client has "Use this
client for an AI-powered agent" selected, and refuses the call unless both the
MCP API and the product API are enabled in the client's Cloud project. Those
failures raise :class:`~alp.connectors.oauth.ReconnectRequiredError` or
:class:`~alp.connectors.oauth.SetupRequiredError` with a message that says
what to change; the Connectors page shows it unchanged.

**Errors.** A 401 renews the access token once and repeats the call. A 429
waits and repeats read-only calls up to five times. A tool result with
``isError`` raises :class:`GoogleMcpToolError`. Tool results are untrusted:
the payload must be a JSON object, and error text is cut to a short,
printable excerpt.

**Agent tools.** :func:`google_agent_tools` turns a server's ``tools/list``
into :class:`~alp.connectors.agent_tools.ConnectorTool` objects named
``<prefix>_<tool>`` (``gmail_search_threads``). The list is cached per server
and credentials file for five minutes, so an agent turn rarely waits for
Google. Tools that would message other people (send, reply, forward, share)
are never offered.
"""

from __future__ import annotations

import json
import logging
import random
import re
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any

from alp.connectors._stubs import BaseConnector, Document, SyncStatus
from alp.connectors.agent_tools import TOOL_NAME_RE, ConnectorTool, ConnectorToolError
from alp.connectors.google_auth import (
    exchange_google_code,
    google_auth_url,
    google_connected,
    refresh_google_token,
)
from alp.connectors.oauth import (
    ReconnectRequiredError,
    SetupRequiredError,
    delete_tokens,
    refresh_stored_token,
    stored_token,
)
from alp.tools._stubs import BaseTool, ToolSpec

# alp.mcp is imported where it is used: importing alp.mcp loads alp.tools,
# whose built-in tools load every connector, this module included, while
# alp.mcp.client is still half-initialized.
if TYPE_CHECKING:
    from alp.mcp.client import MCPClient

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class GoogleMcpServer:
    """One Google Workspace MCP server."""

    product: str  # "Gmail"
    url: str  # the /mcp/v1self endpoint (People: /mcp/v1)
    mcp_api: str  # MCP service to enable: "gmailmcp.googleapis.com"
    product_api: str | None  # product API to enable too, if Google requires it
    tool_prefix: str  # agent tool names are "<tool_prefix>_<tool>"
    # Upstream tools ALP never offers agents, with the reason in a comment.
    excluded_tools: frozenset[str] = frozenset()


GOOGLE_MCP_SERVERS: dict[str, GoogleMcpServer] = {
    "gmail": GoogleMcpServer(
        product="Gmail",
        url="https://gmailmcp.googleapis.com/mcp/v1self",
        mcp_api="gmailmcp.googleapis.com",
        product_api="gmail.googleapis.com",
        tool_prefix="gmail",
        # create_filter needs gmail.settings.basic, which ALP does not request,
        # and a filter can forward mail to other people.
        excluded_tools=frozenset({"create_filter"}),
    ),
    "drive": GoogleMcpServer(
        product="Google Drive",
        url="https://drivemcp.googleapis.com/mcp/v1self",
        mcp_api="drivemcp.googleapis.com",
        product_api="drive.googleapis.com",
        tool_prefix="gdrive",
        # request_access emails the file's owner on the user's behalf.
        excluded_tools=frozenset({"request_access"}),
    ),
    "docs": GoogleMcpServer(
        product="Google Docs",
        url="https://docsmcp.googleapis.com/mcp/v1self",
        mcp_api="docsmcp.googleapis.com",
        product_api="docs.googleapis.com",
        tool_prefix="gdocs",
    ),
    "sheets": GoogleMcpServer(
        product="Google Sheets",
        url="https://sheetsmcp.googleapis.com/mcp/v1self",
        mcp_api="sheetsmcp.googleapis.com",
        product_api="sheets.googleapis.com",
        tool_prefix="gsheets",
    ),
    "slides": GoogleMcpServer(
        product="Google Slides",
        url="https://slidesmcp.googleapis.com/mcp/v1self",
        mcp_api="slidesmcp.googleapis.com",
        product_api="slides.googleapis.com",
        tool_prefix="gslides",
    ),
    "calendar": GoogleMcpServer(
        product="Google Calendar",
        url="https://calendarmcp.googleapis.com/mcp/v1self",
        mcp_api="calendarmcp.googleapis.com",
        product_api="calendar-json.googleapis.com",
        tool_prefix="gcalendar",
    ),
    "chat": GoogleMcpServer(
        product="Google Chat",
        url="https://chatmcp.googleapis.com/mcp/v1self",
        mcp_api="chatmcp.googleapis.com",
        product_api="chat.googleapis.com",
        tool_prefix="gchat",
    ),
    # The Tasks MCP server does not need the Tasks REST API enabled.
    "tasks": GoogleMcpServer(
        product="Google Tasks",
        url="https://tasksmcp.googleapis.com/mcp/v1self",
        mcp_api="tasksmcp.googleapis.com",
        product_api=None,
        tool_prefix="gtasks",
    ),
    # People serves MCP from the People API itself, and only at /mcp/v1. Its
    # tools (get_user_profile, search_contacts, search_directory_people) ask
    # for no approval.
    "people": GoogleMcpServer(
        product="Google People",
        url="https://people.googleapis.com/mcp/v1",
        mcp_api="people.googleapis.com",
        product_api="people.googleapis.com",
        tool_prefix="gpeople",
    ),
}

# Bounds for one connection and one tool call. read_file_content can take a
# while on a large PDF, so a call gets more time than the handshake.
_CONNECT_TIMEOUT = 10.0
_HANDSHAKE_TIMEOUT = 30.0
_CALL_TIMEOUT = 120.0
# Room for the text of a large document (the transport default is 8 MiB).
_MAX_MESSAGE_BYTES = 32 * 1024 * 1024
# Retries of a read-only call that Google rate limited (HTTP 429).
_RATE_LIMIT_RETRIES = 5
_RATE_LIMIT_MAX_DELAY = 60.0
_ERROR_EXCERPT = 300


class GoogleMcpToolError(RuntimeError):
    """A Google MCP tool answered with ``isError`` or a malformed result.

    The message names the product and tool and quotes a short excerpt of
    Google's error text. It never contains a token.
    """

    def __init__(self, product: str, tool: str, detail: str) -> None:
        super().__init__(f"{product} MCP tool {tool} failed: {detail}")
        self.product = product
        self.tool = tool
        self.detail = detail


def _printable(text: str, limit: int = _ERROR_EXCERPT) -> str:
    """Return *text* as one printable line of at most *limit* characters."""
    cleaned = "".join(ch if ch.isprintable() else " " for ch in text)
    cleaned = " ".join(cleaned.split())
    return cleaned if len(cleaned) <= limit else cleaned[: limit - 1] + "…"


def _content_text(result: Mapping[str, Any]) -> str:
    """Join the ``text`` items of a tool result's ``content``."""
    content = result.get("content")
    if not isinstance(content, list):
        return ""
    parts = [
        item["text"]
        for item in content
        if isinstance(item, dict)
        and item.get("type") == "text"
        and isinstance(item.get("text"), str)
    ]
    return "\n".join(parts)


def tool_payload(product: str, tool: str, result: Mapping[str, Any]) -> dict[str, Any]:
    """Return the JSON object a tool call produced, or raise.

    Google's tools declare an ``outputSchema``, so the payload arrives as
    ``structuredContent``. A server that only sends a JSON text item is read
    too. A tool without output fields (``trash_message``) yields ``{}``.
    """
    if result.get("isError") is True:
        detail = _printable(_content_text(result)) or "no details given"
        raise GoogleMcpToolError(product, tool, detail)
    structured = result.get("structuredContent")
    if isinstance(structured, dict):
        return structured
    text = _content_text(result).strip()
    if not text:
        return {}
    try:
        payload = json.loads(text)
    except ValueError:
        raise GoogleMcpToolError(product, tool, "the result is not JSON") from None
    if not isinstance(payload, dict):
        raise GoogleMcpToolError(product, tool, "the result is not a JSON object")
    return payload


class GoogleMcpSession:
    """Tool calls to one Google MCP server with the user's stored token.

    The connection opens on the first call and is reused until :meth:`close`
    (or the end of a ``with`` block), so a sync pays for one handshake. The
    access token is read from *credentials_path* and renewed there when Google
    rejects it.

    *http_transport* is passed to ``httpx`` (tests use ``httpx.MockTransport``);
    *sleep* waits between rate-limit retries.
    """

    def __init__(
        self,
        server: str,
        *,
        credentials_path: str,
        display_name: str,
        http_transport: Any = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if server not in GOOGLE_MCP_SERVERS:
            raise ValueError(f"Unknown Google MCP server {server!r}")
        self._server = GOOGLE_MCP_SERVERS[server]
        self._credentials_path = credentials_path
        self._display_name = display_name
        self._http_transport = http_transport
        self._sleep = sleep
        self._client: MCPClient | None = None
        self._token = ""

    @property
    def server(self) -> GoogleMcpServer:
        return self._server

    # -- connection -------------------------------------------------------

    def _connect(self) -> MCPClient:
        if self._client is not None:
            return self._client
        token = stored_token(self._credentials_path)
        if not token:
            raise ReconnectRequiredError(
                self._display_name, f"No {self._display_name} access token is stored."
            )
        self._token = token
        from alp.mcp.client import MCPClient
        from alp.mcp.transport import StreamableHTTPTransport

        transport = StreamableHTTPTransport(
            self._server.url,
            token=token,
            connect_timeout=_CONNECT_TIMEOUT,
            request_timeout=_CALL_TIMEOUT,
            max_message_bytes=_MAX_MESSAGE_BYTES,
            http_transport=self._http_transport,
        )
        client = MCPClient(transport)
        try:
            client.initialize(timeout=_HANDSHAKE_TIMEOUT)
        except BaseException:
            client.close()
            raise
        self._client = client
        return client

    def _disconnect(self) -> None:
        client, self._client = self._client, None
        if client is not None:
            client.close()

    def close(self) -> None:
        """Close the connection. The next call opens a new one."""
        self._disconnect()

    def __enter__(self) -> GoogleMcpSession:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # -- calls ------------------------------------------------------------

    def call(
        self,
        tool: str,
        arguments: Mapping[str, Any] | None = None,
        *,
        read_only: bool = True,
    ) -> dict[str, Any]:
        """Call *tool* and return its JSON payload.

        *read_only* marks a call that is safe to repeat after Google rate
        limited it. Any call is repeated once after a 401, because Google
        rejected it before running it.
        """
        result = self.call_result(tool, arguments, read_only=read_only)
        return tool_payload(self._server.product, tool, result)

    def call_result(
        self,
        tool: str,
        arguments: Mapping[str, Any] | None = None,
        *,
        read_only: bool = True,
    ) -> dict[str, Any]:
        """Call *tool* and return the MCP result as Google sent it.

        The result keeps ``content``, ``structuredContent`` and ``isError``;
        :meth:`call` turns it into a payload. Errors are handled as in
        :meth:`call`.
        """
        args = dict(arguments or {})
        return self._request(
            tool,
            lambda client: client.call_tool(tool, args, timeout=_CALL_TIMEOUT),
            read_only=read_only,
        )

    def list_tools(self) -> list[ToolSpec]:
        """Return the server's tools (``tools/list``), validated by MCPClient."""
        return self._request(
            "tools/list",
            lambda client: client.list_tools(timeout=_HANDSHAKE_TIMEOUT),
            read_only=True,
        )

    def _request[T](
        self, label: str, send: Callable[[MCPClient], T], *, read_only: bool
    ) -> T:
        """Run *send* on the connection with the 401, 403 and 429 handling."""
        from alp.mcp.protocol import MCPAuthError, MCPError, MCPTransportError

        renewed = False
        rate_limited = 0
        while True:
            try:
                return send(self._connect())
            except MCPAuthError as exc:
                self._disconnect()
                if exc.code == "auth_rejected" and not renewed:
                    self._renew_token()
                    renewed = True
                    continue
                raise self._auth_error(exc.code) from None
            except MCPTransportError as exc:
                if exc.code != "rate_limited":
                    raise
                if not read_only or rate_limited >= _RATE_LIMIT_RETRIES:
                    raise RuntimeError(
                        f"{self._server.product} is rate limiting ALP (HTTP 429). "
                        "Wait a few minutes and try again."
                    ) from None
                delay = min(
                    _RATE_LIMIT_MAX_DELAY, 2.0 ** (rate_limited + 1) + random.random()
                )
                rate_limited += 1
                logger.info(
                    "%s rate limited %s; retrying in %.1fs",
                    self._server.product,
                    label,
                    delay,
                )
                self._sleep(delay)
                continue
            except MCPError as exc:
                raise GoogleMcpToolError(
                    self._server.product, label, _printable(exc.message)
                ) from None

    def _renew_token(self) -> None:
        """Exchange the stored refresh token after Google rejected the token."""
        self._token = refresh_stored_token(
            self._credentials_path,
            display_name=self._display_name,
            refresh_fn=refresh_google_token,
            rejected_token=self._token,
        )

    def _auth_error(self, code: str) -> RuntimeError:
        """The error for a refusal that renewing the token did not fix."""
        server = self._server
        if code == "forbidden":
            if server.product_api == server.mcp_api:
                apis = f"the {server.product} API ({server.mcp_api})"
            elif server.product_api:
                apis = (
                    f"the {server.product} API ({server.product_api}) and the "
                    f"{server.product} MCP API ({server.mcp_api})"
                )
            else:
                apis = f"the {server.product} MCP API ({server.mcp_api})"
            return SetupRequiredError(
                f"Google refused the {server.product} request (HTTP 403). In the "
                f"Google Cloud project of your OAuth client, enable {apis}. If "
                f"you unchecked {server.product} on Google's sign-in page, or "
                f"connected before ALP asked for it, disconnect "
                f"{self._display_name} and connect it again."
            )
        return ReconnectRequiredError(
            self._display_name,
            f"Google's {server.product} MCP server ({server.mcp_api}) refused the "
            "access token (HTTP 401) even after ALP renewed it. In Google Cloud "
            'Console, open your OAuth client and select "Use this client for '
            'an AI-powered agent". If Google does not let you change it on that '
            "client, create a new Web application client with it selected and "
            "connect with the new client ID and secret.",
        )


# ---------------------------------------------------------------------------
# Agent tools: a server's live tool list as ConnectorTools
# ---------------------------------------------------------------------------

SessionFactory = Callable[[str], GoogleMcpSession]

# How long a tools/list answer is used, and how long to wait before asking
# again after listing failed.
_TOOLS_TTL = 300.0
_TOOLS_RETRY_AFTER = 60.0
# Tool calls get the call timeout plus room for a handshake and a renewal.
_AGENT_TOOL_TIMEOUT = 180.0
# Tools that would message other people on the user's behalf. /mcp/v1self
# leaves out send_message, reply and forward already; this keeps any such
# tool out should Google add one there.
_MESSAGES_OTHERS_RE = re.compile(r"(?:^|_)(?:send|reply|forward|share)(?:_|$)")
# Without a readOnlyHint annotation, only these names count as read-only.
_READ_ONLY_PREFIXES = (
    "get_",
    "list_",
    "search_",
    "read_",
    "query_",
    "find_",
    "lookup_",
    "download_",
)

# Monotonic clock for the tool-list cache (tests replace it).
_clock: Callable[[], float] = time.monotonic


@dataclass(slots=True)
class _ToolList:
    specs: tuple[ToolSpec, ...]
    expires: float


_tool_lists: dict[tuple[str, str], _ToolList] = {}
_tool_list_locks: dict[tuple[str, str], threading.Lock] = {}
_tool_lists_guard = threading.Lock()


def clear_agent_tool_cache() -> None:
    """Forget every cached tool list, so the next request lists again."""
    with _tool_lists_guard:
        _tool_lists.clear()


def _listed_tools(
    server_key: str, credentials_path: str, session_factory: SessionFactory
) -> tuple[ToolSpec, ...]:
    """The server's tools, from the cache or a fresh ``tools/list``.

    A failed listing is logged and answered with the last good list (empty
    when there is none); the server is not asked again for
    ``_TOOLS_RETRY_AFTER`` seconds.
    """
    key = (server_key, credentials_path)
    with _tool_lists_guard:
        lock = _tool_list_locks.setdefault(key, threading.Lock())
    # One listing per key at a time; other keys list in parallel.
    with lock:
        now = _clock()
        with _tool_lists_guard:
            cached = _tool_lists.get(key)
        if cached is not None and now < cached.expires:
            return cached.specs
        product = GOOGLE_MCP_SERVERS[server_key].product
        try:
            with session_factory(credentials_path) as session:
                specs = tuple(session.list_tools())
        except Exception as exc:
            # Our errors and the MCP transport's never carry a token.
            logger.warning(
                "Could not list the %s MCP tools; retrying in %d s: %s",
                product,
                int(_TOOLS_RETRY_AFTER),
                _printable(f"{type(exc).__name__}: {exc}"),
            )
            stale = cached.specs if cached is not None else ()
            with _tool_lists_guard:
                _tool_lists[key] = _ToolList(stale, now + _TOOLS_RETRY_AFTER)
            return stale
        with _tool_lists_guard:
            _tool_lists[key] = _ToolList(specs, now + _TOOLS_TTL)
        return specs


def _agent_tool_name(prefix: str, upstream: str) -> str:
    """``<prefix>_<tool>`` in the connector tool alphabet, or ``""``."""
    name = re.sub(r"[^a-z0-9_]+", "_", upstream.lower()).strip("_")
    full = f"{prefix}_{name}" if name else ""
    return full if TOOL_NAME_RE.match(full) else ""


def _writes(spec: ToolSpec) -> bool:
    """Whether the tool changes data: its readOnlyHint, else its name."""
    annotations = spec.metadata.get("annotations")
    if isinstance(annotations, Mapping):
        read_only = annotations.get("readOnlyHint")
        if isinstance(read_only, bool):
            return not read_only
    return not spec.name.lower().startswith(_READ_ONLY_PREFIXES)


def agent_result(product: str, tool: str, result: Mapping[str, Any]) -> Any:
    """What a tool call hands the model: the payload, or the text Google sent.

    ``isError`` raises :class:`ConnectorToolError` with Google's message, so
    the model can correct its arguments. Content other than text (an image)
    is named, not passed on.
    """
    if result.get("isError") is True:
        detail = _printable(_content_text(result), 800) or "no details given"
        raise ConnectorToolError(f"{product} refused {tool}: {detail}")
    structured = result.get("structuredContent")
    if isinstance(structured, dict):
        return structured
    parts: list[str] = []
    content = result.get("content")
    for item in content if isinstance(content, list) else []:
        if not isinstance(item, dict):
            continue
        kind = item.get("type")
        if kind == "text" and isinstance(item.get("text"), str):
            parts.append(item["text"])
        elif isinstance(kind, str):
            parts.append(f"[{_printable(kind, 40)} content not shown]")
    text = "\n".join(parts).strip()
    if not text:
        return "Done."
    try:
        return json.loads(text)
    except ValueError:
        return text


def _call_agent_tool(
    server: GoogleMcpServer,
    upstream: str,
    arguments: dict[str, Any],
    *,
    read_only: bool,
    credentials_path: str,
    session_factory: SessionFactory,
) -> Any:
    # Arguments come from the model: they go to Google as JSON, and Google
    # checks them against the tool's inputSchema. A null means "not given".
    args = {key: value for key, value in arguments.items() if value is not None}
    try:
        json.dumps(args)
    except (TypeError, ValueError):
        raise ConnectorToolError("The arguments must be JSON values.") from None
    try:
        with session_factory(credentials_path) as session:
            result = session.call_result(upstream, args, read_only=read_only)
    except GoogleMcpToolError as exc:
        raise ConnectorToolError(str(exc)) from None
    return agent_result(server.product, upstream, result)


def _agent_tool(
    server: GoogleMcpServer,
    spec: ToolSpec,
    *,
    credentials_path: str,
    connector_id: str,
    connector_name: str,
    session_factory: SessionFactory,
) -> ConnectorTool | None:
    upstream = spec.name
    if upstream in server.excluded_tools:
        return None
    name = _agent_tool_name(server.tool_prefix, upstream)
    if not name or _MESSAGES_OTHERS_RE.search(name[len(server.tool_prefix) + 1 :]):
        return None
    writes = _writes(spec)

    def handler(**arguments: Any) -> Any:
        return _call_agent_tool(
            server,
            upstream,
            arguments,
            read_only=not writes,
            credentials_path=credentials_path,
            session_factory=session_factory,
        )

    return ConnectorTool(
        connector_id=connector_id,
        connector_name=connector_name,
        name=name,
        description=spec.description or f"The {server.product} tool {upstream}.",
        handler=handler,
        parameters=spec.parameters,
        writes=writes,
        timeout_seconds=_AGENT_TOOL_TIMEOUT,
    )


def google_agent_tools(
    server_key: str,
    *,
    credentials_path: str,
    connector_id: str,
    connector_name: str,
    session_factory: SessionFactory,
) -> list[BaseTool]:
    """The live tools of Google's *server_key* MCP server for one connector.

    The tool list comes from the server's ``tools/list`` (cached, see
    :func:`_listed_tools`); each call opens a session through
    *session_factory* with the token in *credentials_path*. Returns ``[]``
    when the server cannot be listed.
    """
    server = GOOGLE_MCP_SERVERS[server_key]
    tools: list[BaseTool] = []
    seen: set[str] = set()
    for spec in _listed_tools(server_key, credentials_path, session_factory):
        tool = _agent_tool(
            server,
            spec,
            credentials_path=credentials_path,
            connector_id=connector_id,
            connector_name=connector_name,
            session_factory=session_factory,
        )
        if tool is None or tool.spec.name in seen:
            continue
        seen.add(tool.spec.name)
        tools.append(tool)
    return tools


# ---------------------------------------------------------------------------
# Connectors that only give agents a server's tools
# ---------------------------------------------------------------------------


class GoogleToolsConnector(BaseConnector):
    """A Google source that gives agents one MCP server's tools and syncs nothing.

    Google Docs, Sheets and Slides: Google Drive already indexes the text of
    their files. The shared Google sign-in connects them; a subclass names
    the server (:attr:`mcp_server`), its default credentials file and
    :meth:`_mcp_session`, the factory tests replace.
    """

    auth_type = "oauth"
    syncs = False
    mcp_server: str
    default_credentials_path: str

    def __init__(self, credentials_path: str = "") -> None:
        self._credentials_path = credentials_path or self.default_credentials_path

    def is_connected(self) -> bool:
        """Whether an access token is stored (a client ID alone is not a sign-in)."""
        return google_connected(self._credentials_path)

    def disconnect(self) -> None:
        """Delete the stored credentials file."""
        delete_tokens(self._credentials_path)

    def auth_url(self) -> str:
        """Return the Google consent URL for every Google connector's scopes."""
        return google_auth_url(self._credentials_path)

    def handle_callback(self, code: str) -> None:
        """Exchange a CLI-redirect Google authorization code and save the tokens."""
        exchange_google_code(self.connector_id, code, self._credentials_path)

    def sync(
        self,
        *,
        since: datetime | None = None,  # noqa: ARG002
        cursor: str | None = None,  # noqa: ARG002
    ) -> Iterator[Document]:
        """Yield nothing: this source only gives agents tools."""
        yield from ()

    def sync_status(self) -> SyncStatus:
        return SyncStatus(state="idle")

    def _mcp_session(self, credentials_path: str) -> GoogleMcpSession:
        raise NotImplementedError

    def agent_tools(self) -> list[BaseTool]:
        """The server's tools while a Google token is stored."""
        if not self.is_connected():
            return []
        return google_agent_tools(
            self.mcp_server,
            credentials_path=self._credentials_path,
            connector_id=self.connector_id,
            connector_name=self.display_name,
            session_factory=self._mcp_session,
        )


__all__ = [
    "GOOGLE_MCP_SERVERS",
    "GoogleMcpServer",
    "GoogleMcpSession",
    "GoogleMcpToolError",
    "GoogleToolsConnector",
    "agent_result",
    "clear_agent_tool_cache",
    "google_agent_tools",
    "tool_payload",
]

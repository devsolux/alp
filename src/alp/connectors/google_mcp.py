"""Google Workspace MCP servers: how the Google connectors reach Google.

Gmail, Google Drive, Google Calendar and Google Tasks read and act through
Google's remote MCP servers instead of the products' REST APIs (reference:
https://developers.google.com/workspace/guides/mcp-server-tools). Each product
has its own server, spoken to over MCP Streamable HTTP with the user's Google
OAuth access token as a bearer token:

========  ===============================  ================================
Product   Host                             Product API to enable as well
========  ===============================  ================================
Gmail     ``gmailmcp.googleapis.com``      ``gmail.googleapis.com``
Drive     ``drivemcp.googleapis.com``      ``drive.googleapis.com``
Calendar  ``calendarmcp.googleapis.com``   ``calendar-json.googleapis.com``
Tasks     ``tasksmcp.googleapis.com``      none
========  ===============================  ================================

**Endpoint.** Every server offers ``/mcp/v1`` (every tool; approvals arrive as
MCP form elicitation) and ``/mcp/v1self`` (the tools and results that need no
interactive approval). ALP's MCP client offers no elicitation and the sync
runs unattended, so the connectors use ``/mcp/v1self``, as Google recommends
for such clients. Every tool they call is available there.

**Setup.** Google refuses the token unless the OAuth client has "Use this
client for an AI-powered agent" selected, and refuses the call unless both the
MCP API and the product API are enabled in the client's Cloud project. Those
failures raise :class:`~alp.connectors.oauth.ReconnectRequiredError` or
:class:`~alp.connectors.oauth.SetupRequiredError` with a message that says
what to change; the Data Sources page shows it unchanged.

**Errors.** A 401 renews the access token once and repeats the call. A 429
waits and repeats read-only calls up to five times. A tool result with
``isError`` raises :class:`GoogleMcpToolError`. Tool results are untrusted:
the payload must be a JSON object, and error text is cut to a short,
printable excerpt.
"""

from __future__ import annotations

import json
import logging
import random
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from alp.connectors.google_auth import refresh_google_token
from alp.connectors.oauth import (
    ReconnectRequiredError,
    SetupRequiredError,
    refresh_stored_token,
    stored_token,
)
from alp.mcp.client import MCPClient
from alp.mcp.protocol import MCPAuthError, MCPError, MCPTransportError
from alp.mcp.transport import StreamableHTTPTransport

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class GoogleMcpServer:
    """One Google Workspace MCP server."""

    product: str  # "Gmail"
    url: str  # the /mcp/v1self endpoint
    mcp_api: str  # MCP service to enable: "gmailmcp.googleapis.com"
    product_api: str | None  # product API to enable too, if Google requires it


GOOGLE_MCP_SERVERS: dict[str, GoogleMcpServer] = {
    "gmail": GoogleMcpServer(
        product="Gmail",
        url="https://gmailmcp.googleapis.com/mcp/v1self",
        mcp_api="gmailmcp.googleapis.com",
        product_api="gmail.googleapis.com",
    ),
    "drive": GoogleMcpServer(
        product="Google Drive",
        url="https://drivemcp.googleapis.com/mcp/v1self",
        mcp_api="drivemcp.googleapis.com",
        product_api="drive.googleapis.com",
    ),
    "calendar": GoogleMcpServer(
        product="Google Calendar",
        url="https://calendarmcp.googleapis.com/mcp/v1self",
        mcp_api="calendarmcp.googleapis.com",
        product_api="calendar-json.googleapis.com",
    ),
    # The Tasks MCP server does not need the Tasks REST API enabled.
    "tasks": GoogleMcpServer(
        product="Google Tasks",
        url="https://tasksmcp.googleapis.com/mcp/v1self",
        mcp_api="tasksmcp.googleapis.com",
        product_api=None,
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
        args = dict(arguments or {})
        renewed = False
        rate_limited = 0
        while True:
            try:
                result = self._connect().call_tool(tool, args, timeout=_CALL_TIMEOUT)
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
                        "Wait a few minutes and sync again."
                    ) from None
                delay = min(
                    _RATE_LIMIT_MAX_DELAY, 2.0 ** (rate_limited + 1) + random.random()
                )
                rate_limited += 1
                logger.info(
                    "%s rate limited %s; retrying in %.1fs",
                    self._server.product,
                    tool,
                    delay,
                )
                self._sleep(delay)
                continue
            except MCPError as exc:
                raise GoogleMcpToolError(
                    self._server.product, tool, _printable(exc.message)
                ) from None
            return tool_payload(self._server.product, tool, result)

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
            apis = (
                f"the {server.product} API ({server.product_api}) and the "
                f"{server.product} MCP API ({server.mcp_api})"
                if server.product_api
                else f"the {server.product} MCP API ({server.mcp_api})"
            )
            return SetupRequiredError(
                f"Google refused the {server.product} request (HTTP 403). In the "
                f"Google Cloud project of your OAuth client, enable {apis}. If "
                f"you unchecked {server.product} on Google's sign-in page, "
                f"disconnect {self._display_name} and connect it again."
            )
        return ReconnectRequiredError(
            self._display_name,
            f"Google's {server.product} MCP server ({server.mcp_api}) refused the "
            "access token (HTTP 401) even after ALP renewed it. In Google Cloud "
            'Console, open your OAuth client and select "Use this client for '
            'an AI-powered agent".',
        )


__all__ = [
    "GOOGLE_MCP_SERVERS",
    "GoogleMcpServer",
    "GoogleMcpSession",
    "GoogleMcpToolError",
    "tool_payload",
]

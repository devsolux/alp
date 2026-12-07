"""MCP Client — connects to MCP servers and discovers/calls tools."""

from __future__ import annotations

import itertools
import logging
import threading
from collections.abc import Callable
from typing import Any

from alp import __version__
from alp.mcp.protocol import (
    LATEST_PROTOCOL_VERSION,
    SUPPORTED_PROTOCOL_VERSIONS,
    MCPError,
    MCPRequest,
    MCPResponse,
    MCPTransportError,
)
from alp.mcp.transport import MCPTransport
from alp.tools._stubs import ToolSpec

logger = logging.getLogger(__name__)

# Bounds for one ``initialize`` or ``tools/list`` exchange. Tool calls get the
# longer TOOL_CALL_TIMEOUT: MCP tools often wrap long-running commands.
HANDSHAKE_TIMEOUT = 30.0
TOOL_CALL_TIMEOUT = 600.0
# ``tools/list`` pagination limits: a server cannot keep a discovery running
# forever or flood the agent's context with tools.
MAX_TOOL_PAGES = 100
MAX_TOOLS = 1000
MAX_TOOL_NAME_LENGTH = 128
MAX_TOOL_DESCRIPTION_LENGTH = 4000
MAX_SCHEMA_BYTES = 64 * 1024


def _clean_text(value: Any, limit: int) -> str:
    """Return printable text from untrusted tool metadata, capped at *limit*."""
    if not isinstance(value, str):
        return ""
    cleaned = "".join(ch for ch in value if ch.isprintable() or ch in "\n\t")
    return cleaned[:limit]


def _valid_input_schema(schema: Any) -> dict[str, Any] | None:
    """Return a usable JSON Schema object, or ``None`` if it is unusable."""
    if schema is None:
        return {"type": "object", "properties": {}}
    if not isinstance(schema, dict):
        return None
    if schema.get("type", "object") != "object":
        return None
    try:
        import json

        if len(json.dumps(schema)) > MAX_SCHEMA_BYTES:
            return None
    except (TypeError, ValueError):
        return None
    result = dict(schema)
    result.setdefault("type", "object")
    if not isinstance(result.get("properties", {}), dict):
        return None
    result.setdefault("properties", {})
    return result


class MCPClient:
    """Client that communicates with an MCP server via a transport.

    Parameters
    ----------
    transport:
        The transport layer to use for communication.
    """

    def __init__(self, transport: MCPTransport) -> None:
        self._transport = transport
        self._initialized = False
        self._capabilities: dict[str, Any] = {}
        self._server_info: dict[str, Any] = {}
        self._protocol_version: str | None = None
        self._skipped_tools: list[str] = []
        self._tools_changed = threading.Event()
        # Called (on a transport thread) after the server announces that its
        # tool list changed. It must return quickly; McpRuntime schedules a
        # background re-list.
        self.on_tools_changed: Callable[[], None] | None = None
        self._id_counter = itertools.count(1)
        # A client may be shared by server, scheduled, and channel agents.
        # Keep each transport request/response exchange atomic so stdio
        # readers cannot consume another thread's JSON-RPC response.
        self._request_lock = threading.RLock()
        # Closing must not wait for ``_request_lock``: transport.close() is
        # what interrupts a request that is blocked in a transport read.
        # An event lets queued requests fail before touching that transport,
        # while this separate lock keeps close itself idempotent.
        self._closed = threading.Event()
        self._transport_closed = threading.Event()
        self._close_lock = threading.Lock()
        try:
            transport.on_notification = self._on_notification
        except AttributeError:
            pass

    # -- state ------------------------------------------------------------

    @property
    def capabilities(self) -> dict[str, Any]:
        """Server capabilities from ``initialize`` (empty before it)."""
        return dict(self._capabilities)

    @property
    def server_info(self) -> dict[str, Any]:
        """``serverInfo`` from ``initialize``: name, version, title."""
        return dict(self._server_info)

    @property
    def protocol_version(self) -> str | None:
        """The protocol revision the server agreed to."""
        return self._protocol_version

    @property
    def skipped_tools(self) -> list[str]:
        """Names of tools the last ``list_tools`` dropped as unusable."""
        return list(self._skipped_tools)

    @property
    def closed(self) -> bool:
        return self._closed.is_set()

    @property
    def tools_changed(self) -> bool:
        """Whether the server announced a tool list change not re-listed yet."""
        return self._tools_changed.is_set()

    def consume_tools_changed(self) -> bool:
        """Return and clear the flag set by ``notifications/tools/list_changed``."""
        changed = self._tools_changed.is_set()
        self._tools_changed.clear()
        return changed

    def _on_notification(self, method: str, params: dict[str, Any]) -> None:
        if method != "notifications/tools/list_changed":
            return
        self._tools_changed.set()
        callback = self.on_tools_changed
        if callback is not None and not self._closed.is_set():
            try:
                callback()
            except Exception:
                logger.debug("MCP tools-changed callback failed", exc_info=True)

    # -- transport --------------------------------------------------------

    def _next_id(self) -> int:
        return next(self._id_counter)

    def _send(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        timeout: float | None = None,
    ) -> MCPResponse:
        """Send a request and check for errors."""
        with self._request_lock:
            self._raise_if_closed()
            request = MCPRequest(
                method=method,
                params=params or {},
                id=self._next_id(),
            )
            if timeout is None:
                response = self._transport.send(request)
            else:
                response = self._transport.send(request, timeout=timeout)
        if response.error is not None:
            error = response.error if isinstance(response.error, dict) else {}
            raise MCPError(
                code=error.get("code", -1),
                message=str(error.get("message", "Unknown error"))[:500],
                data=error.get("data"),
            )
        return response

    def _raise_if_closed(self) -> None:
        if self._closed.is_set():
            raise MCPTransportError("closed", "MCP client is closed")

    # -- lifecycle --------------------------------------------------------

    def initialize(self, *, timeout: float = HANDSHAKE_TIMEOUT) -> dict[str, Any]:
        """Perform the MCP initialize handshake.

        Requests the latest protocol revision, checks that the server's
        answer is a revision ALP supports, then sends the required
        ``notifications/initialized`` notification.

        Returns the server's ``initialize`` result.
        """
        params = {
            "protocolVersion": LATEST_PROTOCOL_VERSION,
            "capabilities": {},
            "clientInfo": {"name": "alp", "version": __version__},
        }
        response = self._send("initialize", params, timeout=timeout)
        result = response.result if isinstance(response.result, dict) else {}
        version = result.get("protocolVersion")
        if version not in SUPPORTED_PROTOCOL_VERSIONS:
            raise MCPTransportError(
                "unsupported_protocol",
                f"MCP server uses protocol version {str(version)[:40]!r}; ALP "
                f"supports {', '.join(SUPPORTED_PROTOCOL_VERSIONS)}",
            )
        self._protocol_version = version
        self._transport.set_protocol_version(version)
        capabilities = result.get("capabilities")
        self._capabilities = capabilities if isinstance(capabilities, dict) else {}
        server_info = result.get("serverInfo")
        self._server_info = (
            {
                key: _clean_text(server_info.get(key), 200)
                for key in ("name", "version", "title")
                if server_info.get(key)
            }
            if isinstance(server_info, dict)
            else {}
        )
        self._initialized = True
        # Send the required initialized notification per MCP spec
        self.notify("notifications/initialized")
        tools = self._capabilities.get("tools")
        if isinstance(tools, dict) and tools.get("listChanged") is True:
            # Streamable HTTP delivers change notices on a separate stream.
            start_listening = getattr(self._transport, "start_listening", None)
            if callable(start_listening):
                start_listening()
        return result

    def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        """Send a JSON-RPC notification (no response expected).

        Per JSON-RPC 2.0 spec, notifications omit the ``id`` field entirely.
        """
        request = MCPRequest(
            method=method,
            params=params or {},
            id=None,  # None → no id field in JSON (notification)
        )
        with self._request_lock:
            self._raise_if_closed()
            self._transport.send_notification(request)

    # -- tools ------------------------------------------------------------

    def list_tools(self, *, timeout: float = HANDSHAKE_TIMEOUT) -> list[ToolSpec]:
        """Discover the server's tools, following ``nextCursor`` pages.

        Tool metadata is untrusted: names, descriptions and schemas are
        validated and capped, and unusable tools are skipped (see
        :attr:`skipped_tools`).
        """
        # Cleared before the first page: a change notice that arrives while
        # the pages are read must survive, so the list is read again.
        self._tools_changed.clear()
        specs: list[ToolSpec] = []
        skipped: list[str] = []
        seen_names: set[str] = set()
        seen_cursors: set[str] = set()
        cursor: str | None = None
        for _page in range(MAX_TOOL_PAGES):
            params = {"cursor": cursor} if cursor else {}
            response = self._send("tools/list", params, timeout=timeout)
            result = response.result if isinstance(response.result, dict) else {}
            tools = result.get("tools", [])
            if not isinstance(tools, list):
                tools = []
            for tool in tools:
                spec = self._tool_spec(tool)
                if spec is None:
                    name = tool.get("name") if isinstance(tool, dict) else None
                    skipped.append(_clean_text(name, MAX_TOOL_NAME_LENGTH) or "?")
                    continue
                if spec.name in seen_names:
                    skipped.append(spec.name)
                    continue
                if len(specs) >= MAX_TOOLS:
                    skipped.append(spec.name)
                    continue
                seen_names.add(spec.name)
                specs.append(spec)
            next_cursor = result.get("nextCursor")
            if not isinstance(next_cursor, str) or not next_cursor:
                break
            if next_cursor in seen_cursors:
                logger.warning("MCP server repeated a tools/list cursor; stopping")
                break
            seen_cursors.add(next_cursor)
            cursor = next_cursor
        else:
            logger.warning(
                "MCP server returned more than %d tools/list pages; stopping",
                MAX_TOOL_PAGES,
            )
        self._skipped_tools = skipped
        return specs

    @staticmethod
    def _tool_spec(tool: Any) -> ToolSpec | None:
        if not isinstance(tool, dict):
            return None
        name = tool.get("name")
        if (
            not isinstance(name, str)
            or not name
            or len(name) > MAX_TOOL_NAME_LENGTH
            or not name.isprintable()
        ):
            return None
        schema = _valid_input_schema(tool.get("inputSchema"))
        if schema is None:
            return None
        metadata: dict[str, Any] = {}
        title = _clean_text(tool.get("title"), 200)
        if title:
            metadata["title"] = title
        annotations = tool.get("annotations")
        if isinstance(annotations, dict):
            metadata["annotations"] = {
                key: value
                for key, value in annotations.items()
                if key
                in {
                    "readOnlyHint",
                    "destructiveHint",
                    "idempotentHint",
                    "openWorldHint",
                }
                and isinstance(value, bool)
            }
        # MCP tools often wrap long-running pentest/scan commands. The default
        # ToolSpec timeout (30s) kills them mid-scan.
        return ToolSpec(
            name=name,
            description=_clean_text(
                tool.get("description"), MAX_TOOL_DESCRIPTION_LENGTH
            ),
            parameters=schema,
            timeout_seconds=TOOL_CALL_TIMEOUT,
            metadata=metadata,
        )

    def call_tool(
        self,
        name: str,
        arguments: dict[str, Any] | None = None,
        *,
        timeout: float = TOOL_CALL_TIMEOUT,
    ) -> dict[str, Any]:
        """Call a tool on the server.

        Returns the result dictionary with ``content`` and ``isError`` fields.
        A call is never retried: the server may have run it already.
        """
        response = self._send(
            "tools/call",
            {"name": name, "arguments": arguments or {}},
            timeout=timeout,
        )
        return response.result if isinstance(response.result, dict) else {}

    def close(self) -> None:
        """Close the transport connection."""
        # Do not acquire _request_lock here. A transport request can be stuck
        # waiting for a server response, and closing the underlying transport
        # is the mechanism that unblocks it.
        with self._close_lock:
            if self._transport_closed.is_set():
                return
            self._closed.set()
            self._transport.close()
            self._transport_closed.set()

    def __enter__(self) -> MCPClient:
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()


__all__ = [
    "HANDSHAKE_TIMEOUT",
    "MAX_TOOLS",
    "MCPClient",
    "TOOL_CALL_TIMEOUT",
]

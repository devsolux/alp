"""MCP client: discovers and calls tools on an external MCP server.

Speaks only :data:`~alp.mcp.protocol.PROTOCOL_VERSION`. Every request
carries that version, ALP's (empty) client capabilities and ALP's identity
in ``params._meta``; there is no handshake and no session. :meth:`MCPClient.discover`
calls ``server/discover`` and refuses a server that does not list the
revision (``unsupported_protocol``); ALP never falls back to ``initialize``.

Everything a server sends is untrusted: results are checked for their
``resultType``, tool metadata is validated and capped, and a tool whose
schema or ``x-mcp-header`` declarations are invalid is skipped (see
:attr:`MCPClient.skipped_tools`). A call is never retried.
"""

from __future__ import annotations

import itertools
import json
import logging
import re
import threading
from typing import Any

from alp.mcp import identity
from alp.mcp.protocol import (
    META_CLIENT_CAPABILITIES,
    META_CLIENT_INFO,
    META_PROTOCOL_VERSION,
    META_SERVER_INFO,
    PROTOCOL_VERSION,
    RESULT_COMPLETE,
    RESULT_INPUT_REQUIRED,
    UNSUPPORTED_PROTOCOL_VERSION,
    MCPError,
    MCPRequest,
    MCPTransportError,
    result_type,
)
from alp.mcp.schema import check_schema
from alp.mcp.transport import MCPTransport
from alp.tools._stubs import ToolSpec

logger = logging.getLogger(__name__)

# Bounds for one ``server/discover`` or ``tools/list`` exchange. Tool calls
# get the longer TOOL_CALL_TIMEOUT: MCP tools often wrap long-running commands.
DISCOVERY_TIMEOUT = 30.0
TOOL_CALL_TIMEOUT = 600.0
# ``tools/list`` pagination limits: a server cannot keep a discovery running
# forever or flood the agent's context with tools.
MAX_TOOL_PAGES = 100
MAX_TOOLS = 1000
MAX_TOOL_NAME_LENGTH = 128
MAX_TOOL_DESCRIPTION_LENGTH = 4000
MAX_SCHEMA_BYTES = 64 * 1024
# How long a tool list stays fresh: the server's ``ttlMs`` hint, kept within
# these bounds (the upper one is ALP's own refresh interval).
MIN_TOOLS_TTL_SECONDS = 5.0
MAX_TOOLS_TTL_SECONDS = 300.0

_ANNOTATION_KEYS = frozenset(
    {"readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint"}
)
# RFC 9110 field-name token characters.
_TOKEN = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")
_MAX_SAFE_INTEGER = 2**53 - 1


def _clean_text(value: Any, limit: int) -> str:
    """Return printable text from untrusted tool metadata, capped at *limit*."""
    if not isinstance(value, str):
        return ""
    cleaned = "".join(ch for ch in value if ch.isprintable() or ch in "\n\t")
    return cleaned[:limit]


def _clean_info(value: Any) -> dict[str, str]:
    """The displayable fields of an untrusted ``Implementation``."""
    if not isinstance(value, dict):
        return {}
    return {
        key: _clean_text(value.get(key), 200)
        for key in ("name", "version", "title")
        if isinstance(value.get(key), str) and value.get(key)
    }


def _schema_problem(schema: Any) -> str | None:
    problem = check_schema(schema)
    if problem:
        return problem
    try:
        if len(json.dumps(schema)) > MAX_SCHEMA_BYTES:
            return "the schema is too large"
    except (TypeError, ValueError):
        return "the schema is not JSON"
    return None


def _count_header_marks(node: Any) -> int:
    if isinstance(node, dict):
        return int("x-mcp-header" in node) + sum(
            _count_header_marks(child) for child in node.values()
        )
    if isinstance(node, list):
        return sum(_count_header_marks(child) for child in node)
    return 0


def mcp_header_paths(schema: dict[str, Any]) -> dict[str, list[str]] | None:
    """The ``x-mcp-header`` declarations of an input schema.

    Returns ``{header name: property path}``, or ``None`` when a declaration
    breaks the protocol's rules (the tool must then be dropped): the value
    must be a unique (case-insensitive) HTTP token, and the property must be
    a string, integer or boolean reached from the root through
    ``properties`` only.
    """
    found: dict[str, list[str]] = {}
    seen: set[str] = set()

    def walk(node: dict[str, Any], path: list[str]) -> bool:
        properties = node.get("properties")
        if not isinstance(properties, dict):
            return True
        for key, child in properties.items():
            if not isinstance(child, dict):
                continue
            if "x-mcp-header" in child:
                name = child["x-mcp-header"]
                kind = child.get("type")
                if (
                    not isinstance(name, str)
                    or not _TOKEN.match(name)
                    or name.lower() in seen
                    or kind not in {"string", "integer", "boolean"}
                ):
                    return False
                seen.add(name.lower())
                found[name] = [*path, key]
            if not walk(child, [*path, key]):
                return False
        return True

    if not walk(schema, []):
        return None
    if _count_header_marks(schema) != len(found):
        return None  # A declaration outside the properties chain.
    return found


def header_values(
    paths: dict[str, list[str]], arguments: dict[str, Any]
) -> dict[str, Any]:
    """The ``Mcp-Param-*`` values for *arguments* (absent and null omitted)."""
    values: dict[str, Any] = {}
    for name, path in paths.items():
        node: Any = arguments
        for key in path:
            node = node.get(key) if isinstance(node, dict) else None
        if node is None:
            continue
        if isinstance(node, int) and not isinstance(node, bool):
            if abs(node) > _MAX_SAFE_INTEGER:
                continue
        values[name] = node
    return values


class MCPClient:
    """A client for one external MCP server over *transport*."""

    def __init__(self, transport: MCPTransport) -> None:
        self._transport = transport
        self._capabilities: dict[str, Any] = {}
        self._server_info: dict[str, str] = {}
        self._protocol_version: str | None = None
        self._skipped_tools: list[str] = []
        self._tools_ttl: float = MAX_TOOLS_TTL_SECONDS
        self._header_paths: dict[str, dict[str, list[str]]] = {}
        self._id_counter = itertools.count(1)
        # A client may be shared by server, scheduled and channel agents.
        # Keep each transport exchange atomic so a stdio reader cannot
        # consume another thread's response.
        self._request_lock = threading.RLock()
        # Closing must not wait for ``_request_lock``: transport.close() is
        # what interrupts a request blocked in a transport read. The event
        # lets queued requests fail before touching the transport; the lock
        # keeps close itself idempotent.
        self._closed = threading.Event()
        self._transport_closed = threading.Event()
        self._close_lock = threading.Lock()

    # -- state ------------------------------------------------------------

    @property
    def capabilities(self) -> dict[str, Any]:
        """Server capabilities from ``server/discover`` (empty before it)."""
        return dict(self._capabilities)

    @property
    def server_info(self) -> dict[str, str]:
        """The server's identity from result ``_meta``: name, version, title."""
        return dict(self._server_info)

    @property
    def protocol_version(self) -> str | None:
        """The revision in use once :meth:`discover` succeeded."""
        return self._protocol_version

    @property
    def skipped_tools(self) -> list[str]:
        """Names of tools the last ``list_tools`` dropped as unusable."""
        return list(self._skipped_tools)

    @property
    def tools_ttl_seconds(self) -> float:
        """How long the last tool list stays fresh (from its ``ttlMs``)."""
        return self._tools_ttl

    @property
    def closed(self) -> bool:
        return self._closed.is_set()

    # -- requests -----------------------------------------------------------

    def _meta(self) -> dict[str, Any]:
        return {
            META_PROTOCOL_VERSION: PROTOCOL_VERSION,
            META_CLIENT_CAPABILITIES: {},
            META_CLIENT_INFO: identity.client_info(),
        }

    def _request(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        timeout: float | None = None,
        header_params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Send one request and return its validated result object."""
        with self._request_lock:
            self._raise_if_closed()
            request = MCPRequest(
                method=method,
                params={**(params or {}), "_meta": self._meta()},
                id=self._next_id(),
                header_params=dict(header_params or {}),
            )
            response = self._transport.send(request, timeout=timeout)
        if response.error is not None:
            error = response.error
            code = error.get("code")
            message = str(error.get("message", "Unknown error"))[:500]
            if code == UNSUPPORTED_PROTOCOL_VERSION:
                data = error.get("data")
                supported = data.get("supported") if isinstance(data, dict) else None
                raise MCPTransportError(
                    "unsupported_protocol", self._unsupported_message(supported)
                )
            raise MCPError(
                code=code if isinstance(code, int) else -1,
                message=message,
                data=error.get("data"),
            )
        result = response.result
        kind = result_type(result)
        if kind not in {RESULT_COMPLETE, RESULT_INPUT_REQUIRED}:
            raise MCPTransportError(
                "protocol", f"The MCP server sent an invalid result for {method}"
            )
        meta = result.get("_meta")
        if isinstance(meta, dict):
            info = _clean_info(meta.get(META_SERVER_INFO))
            if info:
                self._server_info = info
        return result

    @staticmethod
    def _unsupported_message(supported: Any) -> str:
        versions = (
            ", ".join(_clean_text(v, 40) for v in supported[:5] if isinstance(v, str))
            if isinstance(supported, list)
            else ""
        )
        found = f" (it supports {versions})" if versions else ""
        return (
            f"The MCP server does not support MCP {PROTOCOL_VERSION}, the only "
            f"version ALP speaks{found}. Update the server, then test it again."
        )

    def _next_id(self) -> int:
        return next(self._id_counter)

    def _raise_if_closed(self) -> None:
        if self._closed.is_set():
            raise MCPTransportError("closed", "MCP client is closed")

    # -- discovery ----------------------------------------------------------

    def discover(self, *, timeout: float = DISCOVERY_TIMEOUT) -> dict[str, Any]:
        """Call ``server/discover`` and check that the server speaks ALP's revision.

        Raises ``MCPTransportError("unsupported_protocol")`` for a server that
        does not list it, or that rejects the request as a server of an
        earlier revision would (``initialize``-era servers answer with an
        error or not at all). Returns the discovery result.
        """
        try:
            result = self._request("server/discover", timeout=timeout)
        except MCPTransportError as exc:
            if exc.code != "timeout":
                raise
            raise MCPTransportError(
                "timeout",
                "The MCP server did not answer server/discover in time. Servers "
                f"that predate MCP {PROTOCOL_VERSION} often do not answer it at all.",
            ) from exc
        except MCPError as exc:
            raise MCPTransportError(
                "unsupported_protocol",
                f"The MCP server rejected server/discover (error {exc.code}): it "
                f"does not speak MCP {PROTOCOL_VERSION}, the only version ALP "
                "speaks. Update the server, then test it again.",
            ) from exc
        if result_type(result) != RESULT_COMPLETE:
            raise MCPTransportError(
                "protocol", "The MCP server sent an invalid server/discover result"
            )
        versions = result.get("supportedVersions")
        capabilities = result.get("capabilities")
        if (
            not isinstance(versions, list)
            or not all(isinstance(v, str) for v in versions)
            or not isinstance(capabilities, dict)
        ):
            raise MCPTransportError(
                "protocol", "The MCP server sent an invalid server/discover result"
            )
        if PROTOCOL_VERSION not in versions:
            raise MCPTransportError(
                "unsupported_protocol", self._unsupported_message(versions)
            )
        self._capabilities = capabilities
        self._protocol_version = PROTOCOL_VERSION
        return result

    # -- tools --------------------------------------------------------------

    def list_tools(self, *, timeout: float = DISCOVERY_TIMEOUT) -> list[ToolSpec]:
        """Discover the server's tools, following ``nextCursor`` pages."""
        specs: list[ToolSpec] = []
        skipped: list[str] = []
        headers: dict[str, dict[str, list[str]]] = {}
        seen_names: set[str] = set()
        seen_cursors: set[str] = set()
        ttl = MAX_TOOLS_TTL_SECONDS
        cursor: str | None = None
        for _page in range(MAX_TOOL_PAGES):
            params = {"cursor": cursor} if cursor else {}
            result = self._request("tools/list", params, timeout=timeout)
            if result_type(result) != RESULT_COMPLETE:
                raise MCPTransportError(
                    "protocol", "The MCP server sent an invalid tools/list result"
                )
            ttl_ms = result.get("ttlMs")
            if isinstance(ttl_ms, int | float) and not isinstance(ttl_ms, bool):
                ttl = min(ttl, max(0.0, ttl_ms / 1000))
            tools = result.get("tools")
            if not isinstance(tools, list):
                raise MCPTransportError(
                    "protocol", "The MCP server sent an invalid tools/list result"
                )
            for tool in tools:
                parsed = self._tool_spec(tool)
                if parsed is None:
                    name = tool.get("name") if isinstance(tool, dict) else None
                    skipped.append(_clean_text(name, MAX_TOOL_NAME_LENGTH) or "?")
                    continue
                spec, paths = parsed
                if spec.name in seen_names or len(specs) >= MAX_TOOLS:
                    skipped.append(spec.name)
                    continue
                seen_names.add(spec.name)
                specs.append(spec)
                if paths:
                    headers[spec.name] = paths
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
        self._header_paths = headers
        self._tools_ttl = max(MIN_TOOLS_TTL_SECONDS, ttl)
        return specs

    @staticmethod
    def _tool_spec(tool: Any) -> tuple[ToolSpec, dict[str, list[str]]] | None:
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
        schema = tool.get("inputSchema")
        problem = _schema_problem(schema)
        if problem:
            logger.warning("Skipping MCP tool %r: %s", name[:80], problem)
            return None
        paths = mcp_header_paths(schema)
        if paths is None:
            logger.warning(
                "Skipping MCP tool %r: invalid x-mcp-header declaration", name[:80]
            )
            return None
        metadata: dict[str, Any] = {}
        output_schema = tool.get("outputSchema")
        if output_schema is not None:
            problem = _schema_problem(output_schema)
            if problem:
                logger.warning("Skipping MCP tool %r: output %s", name[:80], problem)
                return None
            metadata["outputSchema"] = output_schema
        title = _clean_text(tool.get("title"), 200)
        if title:
            metadata["title"] = title
        annotations = tool.get("annotations")
        if isinstance(annotations, dict):
            metadata["annotations"] = {
                key: value
                for key, value in annotations.items()
                if key in _ANNOTATION_KEYS and isinstance(value, bool)
            }
        # MCP tools often wrap long-running pentest/scan commands. The default
        # ToolSpec timeout (30s) kills them mid-scan.
        spec = ToolSpec(
            name=name,
            description=_clean_text(
                tool.get("description"), MAX_TOOL_DESCRIPTION_LENGTH
            ),
            parameters=schema,
            timeout_seconds=TOOL_CALL_TIMEOUT,
            metadata=metadata,
        )
        return spec, paths

    def call_tool(
        self,
        name: str,
        arguments: dict[str, Any] | None = None,
        *,
        timeout: float = TOOL_CALL_TIMEOUT,
    ) -> dict[str, Any]:
        """Call a tool and return its result object (see ``render_tool_result``).

        A call is never retried: the server may have run it already.
        """
        arguments = arguments or {}
        paths = self._header_paths.get(name) or {}
        return self._request(
            "tools/call",
            {"name": name, "arguments": arguments},
            timeout=timeout,
            header_params=header_values(paths, arguments),
        )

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
    "DISCOVERY_TIMEOUT",
    "MAX_TOOLS",
    "MCPClient",
    "TOOL_CALL_TIMEOUT",
    "header_values",
    "mcp_header_paths",
]

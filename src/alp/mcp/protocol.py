"""MCP wire contract for the one protocol revision ALP speaks.

ALP implements exactly one Model Context Protocol revision, :data:`PROTOCOL_VERSION`,
in both directions (as a server and as a client). It has no handshake:
every request carries its protocol version and the client's capabilities in
``params._meta``, servers answer ``server/discover``, and nothing depends on
an earlier request on the same connection. Older revisions (the
``initialize`` handshake, ``ping``, sessions) are rejected, never negotiated
down to.

This module holds the constants, the JSON-RPC message types and the
validation both sides share. Normative source: the MCP specification
``2026-07-28`` and its schema (``schema/2026-07-28/schema.json`` at release
commit ``5f5440bb26a62e2cf3440b92da5a667efa03b267``).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

# The single protocol revision ALP sends and accepts.
PROTOCOL_VERSION = "2026-07-28"

# ``_meta`` keys defined by the protocol.
META_PROTOCOL_VERSION = "io.modelcontextprotocol/protocolVersion"
META_CLIENT_CAPABILITIES = "io.modelcontextprotocol/clientCapabilities"
META_CLIENT_INFO = "io.modelcontextprotocol/clientInfo"
META_SERVER_INFO = "io.modelcontextprotocol/serverInfo"

# ``resultType`` values of the core protocol.
RESULT_COMPLETE = "complete"
RESULT_INPUT_REQUIRED = "input_required"

# JSON-RPC 2.0 error codes.
PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603
# Codes the MCP specification defines in its reserved sub-range.
HEADER_MISMATCH = -32020
MISSING_REQUIRED_CLIENT_CAPABILITY = -32021
UNSUPPORTED_PROTOCOL_VERSION = -32022

# Methods of the earlier, handshake-based revisions. A request for one of
# them is answered with an UnsupportedProtocolVersion error that names the
# revision ALP supports, as the specification recommends for modern-only
# servers; nothing else about them is processed.
LEGACY_HANDSHAKE_METHODS = frozenset({"initialize"})


def is_request_id(value: Any) -> bool:
    """Whether *value* is a valid MCP request id (a string or an integer)."""
    return isinstance(value, str) or (
        isinstance(value, int) and not isinstance(value, bool)
    )


@dataclass
class MCPRequest:
    """A JSON-RPC 2.0 request, or a notification when *id* is ``None``.

    *header_params* holds the values of the tool arguments a server declared
    with ``x-mcp-header`` (header name to value). The Streamable HTTP
    transport mirrors them into ``Mcp-Param-*`` headers; they are not part of
    the JSON body.
    """

    method: str
    params: dict[str, Any] = field(default_factory=dict)
    id: int | str | None = 0
    header_params: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        obj: dict[str, Any] = {"jsonrpc": "2.0"}
        if self.id is not None:
            obj["id"] = self.id
        obj["method"] = self.method
        obj["params"] = self.params
        return obj

    def to_json(self) -> str:
        """One line of JSON (no embedded newlines, as stdio requires)."""
        return json.dumps(self.to_dict(), ensure_ascii=False, separators=(",", ":"))

    @property
    def protocol_version(self) -> str | None:
        meta = self.params.get("_meta")
        if isinstance(meta, dict):
            version = meta.get(META_PROTOCOL_VERSION)
            if isinstance(version, str):
                return version
        return None


@dataclass
class MCPResponse:
    """A JSON-RPC 2.0 response: a *result* or an *error* object.

    *id* is ``None`` only for an error answering a message whose id could not
    be read.
    """

    result: Any = None
    error: dict[str, Any] | None = None
    id: int | str | None = 0

    def to_dict(self) -> dict[str, Any]:
        obj: dict[str, Any] = {"jsonrpc": "2.0"}
        if self.id is not None:
            obj["id"] = self.id
        if self.error is not None:
            obj["error"] = self.error
        else:
            obj["result"] = self.result
        return obj

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, separators=(",", ":"))

    @classmethod
    def from_dict(cls, message: dict[str, Any]) -> MCPResponse:
        error = message.get("error")
        return cls(
            result=message.get("result"),
            error=error if isinstance(error, dict) else None,
            id=message.get("id"),
        )

    @classmethod
    def error_response(
        cls,
        id: int | str | None,
        code: int,
        message: str,
        data: Any = None,
    ) -> MCPResponse:
        error: dict[str, Any] = {"code": code, "message": message}
        if data is not None:
            error["data"] = data
        return cls(error=error, id=id)


def unsupported_version_error(id: int | str | None, requested: str) -> MCPResponse:
    """An UnsupportedProtocolVersionError naming the one supported revision."""
    return MCPResponse.error_response(
        id,
        UNSUPPORTED_PROTOCOL_VERSION,
        "Unsupported protocol version",
        {"supported": [PROTOCOL_VERSION], "requested": requested[:64]},
    )


def response_kind(message: Any) -> str:
    """Classify a decoded JSON-RPC message.

    Returns ``request``, ``notification``, ``response`` or ``invalid``.
    """
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
        return "invalid"
    if "method" in message:
        if not isinstance(message["method"], str):
            return "invalid"
        if "id" not in message:
            return "notification"
        return "request" if is_request_id(message["id"]) else "invalid"
    has_result = "result" in message
    has_error = "error" in message
    if has_result == has_error:
        return "invalid"
    if has_error and not isinstance(message["error"], dict):
        return "invalid"
    if "id" in message and (message["id"] is None or is_request_id(message["id"])):
        return "response"
    return "invalid"


def check_request_meta(params: Any) -> str | None:
    """Return why *params* lacks the required request metadata, or ``None``.

    The version and the client capabilities are required on every request;
    ``clientInfo`` is optional but must be an ``Implementation`` when sent.
    The caller answers a problem with ``-32602`` (HTTP 400).
    """
    if not isinstance(params, dict):
        return "params must be an object carrying _meta"
    meta = params.get("_meta")
    if not isinstance(meta, dict):
        return "params._meta is required"
    version = meta.get(META_PROTOCOL_VERSION)
    if not isinstance(version, str) or not version:
        return f"_meta[{META_PROTOCOL_VERSION!r}] is required"
    capabilities = meta.get(META_CLIENT_CAPABILITIES)
    if not isinstance(capabilities, dict):
        return f"_meta[{META_CLIENT_CAPABILITIES!r}] is required"
    client_info = meta.get(META_CLIENT_INFO)
    if client_info is not None and not _is_implementation(client_info):
        return f"_meta[{META_CLIENT_INFO!r}] must have a string name and version"
    return None


def _is_implementation(value: Any) -> bool:
    return (
        isinstance(value, dict)
        and isinstance(value.get("name"), str)
        and isinstance(value.get("version"), str)
    )


def result_type(result: Any) -> str | None:
    """The ``resultType`` of a result object (absent counts as ``complete``).

    Returns ``None`` for a result that is not an object or whose
    ``resultType`` is not a string.
    """
    if not isinstance(result, dict):
        return None
    value = result.get("resultType", RESULT_COMPLETE)
    return value if isinstance(value, str) else None


@dataclass
class MCPError(Exception):
    """A JSON-RPC error a peer returned (or that ALP returns)."""

    code: int
    message: str
    data: Any = None

    def __str__(self) -> str:
        return f"MCPError({self.code}): {self.message}"


class MCPTransportError(RuntimeError):
    """A connection-level MCP failure with a stable, machine-readable *code*.

    The message is safe to show to the user: it never contains credentials,
    full URLs or raw upstream response bodies.

    Codes: ``connect_failed``, ``timeout``, ``http_status``, ``rate_limited``
    (HTTP 429), ``redirect``, ``auth_required``, ``oauth_required``,
    ``auth_rejected``, ``forbidden``, ``process_exited``, ``spawn_failed``,
    ``response_too_large``, ``protocol``, ``unsupported_protocol``, ``closed``.
    """

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class MCPAuthError(MCPTransportError):
    """The server refused the request for lack of (valid) credentials."""


__all__ = [
    "HEADER_MISMATCH",
    "INTERNAL_ERROR",
    "INVALID_PARAMS",
    "INVALID_REQUEST",
    "LEGACY_HANDSHAKE_METHODS",
    "META_CLIENT_CAPABILITIES",
    "META_CLIENT_INFO",
    "META_PROTOCOL_VERSION",
    "META_SERVER_INFO",
    "METHOD_NOT_FOUND",
    "MISSING_REQUIRED_CLIENT_CAPABILITY",
    "MCPAuthError",
    "MCPError",
    "MCPRequest",
    "MCPResponse",
    "MCPTransportError",
    "PARSE_ERROR",
    "PROTOCOL_VERSION",
    "RESULT_COMPLETE",
    "RESULT_INPUT_REQUIRED",
    "UNSUPPORTED_PROTOCOL_VERSION",
    "check_request_meta",
    "is_request_id",
    "response_kind",
    "result_type",
    "unsupported_version_error",
]

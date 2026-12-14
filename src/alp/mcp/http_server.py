"""The Streamable HTTP binding of ALP's MCP server.

``alp mcp serve --transport streamable-http`` serves one MCP endpoint
(default ``http://127.0.0.1:8765/mcp``) as a small ASGI application run by
uvicorn (the ``server`` extra). It is separate from ``alp serve``: the
``/v1`` REST API, the web UI and its event streams are not involved, and the
``/v1/mcp`` routes there manage *external* servers ALP connects to.

Per request, in this order:

1. ``Host`` must name the loopback address and port the server listens on
   (DNS-rebinding defence), and an ``Origin``, when present, must be one the
   operator allowed: otherwise ``403``.
2. Only ``POST`` reaches the protocol; ``GET`` and ``DELETE`` (the standalone
   event stream and session teardown of earlier revisions) get ``405``.
3. ``Content-Type: application/json`` (``415`` otherwise), an ``Accept`` that
   covers both ``application/json`` and ``text/event-stream`` (``406``), a
   body of at most :data:`MAX_BODY_BYTES` (``413``) holding one JSON-RPC
   request: batches, responses and notifications get ``400``.
4. ``initialize`` gets ``400`` with UnsupportedProtocolVersion (``-32022``)
   naming the supported revision. Missing ``_meta`` fields get ``400`` with
   ``-32602``. Missing, malformed or mismatched ``MCP-Protocol-Version``,
   ``Mcp-Method`` and ``Mcp-Name`` headers get ``400`` with ``-32020``. Any
   other protocol version gets ``400`` with ``-32022``. An unknown method
   gets ``404`` with ``-32601``.
5. The request runs on a bounded worker pool; the answer is one
   ``application/json`` response. If the client closes the connection first,
   the request's run is cancelled and nothing is sent.

``Mcp-Session-Id`` and ``Last-Event-ID`` are ignored: there are no MCP
sessions and nothing to resume, and the server never mints or echoes a
session id. No tool declares ``x-mcp-header``, so ``Mcp-Param-*`` headers
are ignored too.

Authorization: ALP has no OAuth authorization server or resource-server
integration for MCP, so this binding is loopback-only and unauthenticated.
:func:`check_bind_host` refuses any other address, and the CLI serves only
tools that need no capability over it (see
:func:`alp.mcp.server.exposure_problem`).
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import functools
import ipaddress
import json
import logging
import os
import socket
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from alp.mcp.protocol import (
    HEADER_MISMATCH,
    INTERNAL_ERROR,
    INVALID_PARAMS,
    INVALID_REQUEST,
    LEGACY_HANDSHAKE_METHODS,
    META_PROTOCOL_VERSION,
    METHOD_NOT_FOUND,
    PARSE_ERROR,
    MCPResponse,
    check_request_meta,
    is_request_id,
    response_kind,
    unsupported_version_error,
)
from alp.mcp.server import MCPServer

logger = logging.getLogger(__name__)

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
DEFAULT_PATH = "/mcp"
MAX_BODY_BYTES = 1024 * 1024
MAX_IN_FLIGHT = 16
WORKERS = 8
_NAME_METHODS = {"tools/call": "name", "prompts/get": "name", "resources/read": "uri"}
_SENTINEL_PREFIX = "=?base64?"
_SENTINEL_SUFFIX = "?="


class BindError(ValueError):
    """The requested listen address is not allowed."""


def check_bind_host(host: str) -> None:
    """Refuse a non-loopback listen address.

    Serving MCP beyond this machine needs authorization (the protocol's
    OAuth resource-server role), which ALP does not provide.
    """
    if host == "localhost":
        return
    try:
        address = ipaddress.ip_address(host.strip("[]"))
    except ValueError as exc:
        raise BindError(f"{host!r} is not an IP address or 'localhost'") from exc
    if not address.is_loopback:
        raise BindError(
            f"ALP serves MCP over HTTP on loopback addresses only, not {host}: "
            "exposing it to the network needs an authorization server, which "
            "ALP does not provide."
        )


def allowed_hosts(host: str, port: int) -> frozenset[str]:
    """The ``Host`` header values a request to *host*:*port* may carry."""
    names = {host}
    if host in {"localhost", "127.0.0.1", "::1", "[::1]"}:
        names |= {"localhost", "127.0.0.1", "[::1]"}
    names = {f"[{n}]" if ":" in n and not n.startswith("[") else n for n in names}
    return frozenset(f"{name}:{port}" for name in names)


def _visible_ascii(value: str) -> bool:
    return all(ch == "\t" or 0x20 <= ord(ch) <= 0x7E for ch in value)


def _decode_header_value(value: str) -> str | None:
    """Decode a ``=?base64?...?=`` value; ``None`` when it is malformed."""
    if not (value.startswith(_SENTINEL_PREFIX) and value.endswith(_SENTINEL_SUFFIX)):
        return value
    encoded = value[len(_SENTINEL_PREFIX) : -len(_SENTINEL_SUFFIX)]
    try:
        return base64.b64decode(encoded, validate=True).decode("utf-8")
    except (binascii.Error, ValueError, UnicodeDecodeError):
        return None


def _accepts(accept: str) -> bool:
    """Whether *accept* covers both JSON and an event stream."""
    types = {part.split(";", 1)[0].strip().lower() for part in accept.split(",")}
    json_ok = bool(types & {"application/json", "application/*", "*/*"})
    sse_ok = bool(types & {"text/event-stream", "text/*", "*/*"})
    return json_ok and sse_ok


class MCPHttpApp:
    """ASGI application serving one :class:`MCPServer` at one path."""

    def __init__(
        self,
        server: MCPServer,
        *,
        hosts: frozenset[str],
        path: str = DEFAULT_PATH,
        allowed_origins: frozenset[str] = frozenset(),
        max_body_bytes: int = MAX_BODY_BYTES,
        max_in_flight: int = MAX_IN_FLIGHT,
        workers: int = WORKERS,
    ) -> None:
        self._server = server
        self._hosts = hosts
        self._path = path
        self._origins = allowed_origins
        self._max_body = max_body_bytes
        self._max_in_flight = max_in_flight
        self._in_flight = 0
        self._pool = ThreadPoolExecutor(
            max_workers=workers, thread_name_prefix="alp-mcp-http"
        )

    def close(self) -> None:
        self._pool.shutdown(wait=False, cancel_futures=True)

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            return
        headers: dict[str, list[str]] = {}
        for raw_name, raw_value in scope.get("headers", []):
            name = raw_name.decode("latin-1").lower()
            headers.setdefault(name, []).append(raw_value.decode("latin-1").strip())

        if scope.get("path") != self._path:
            await self._plain(send, 404, "Not Found")
            return
        host = headers.get("host", [""])
        if len(host) != 1 or host[0].lower() not in self._hosts:
            await self._error(
                send, 403, None, INVALID_REQUEST, "Forbidden: unexpected Host"
            )
            return
        origin = headers.get("origin")
        if origin is not None and (len(origin) != 1 or origin[0] not in self._origins):
            await self._error(
                send, 403, None, INVALID_REQUEST, "Forbidden: Origin not allowed"
            )
            return
        if scope.get("method") != "POST":
            await self._plain(send, 405, "Method Not Allowed", [(b"allow", b"POST")])
            return
        content_type = headers.get("content-type", [""])[0].split(";", 1)[0].strip()
        if content_type.lower() != "application/json":
            await self._plain(send, 415, "Content-Type must be application/json")
            return
        if not _accepts(",".join(headers.get("accept", []))):
            await self._plain(
                send, 406, "Accept must list application/json and text/event-stream"
            )
            return

        body = await self._read_body(receive)
        if body is None:
            await self._plain(send, 413, "Request body too large")
            return
        try:
            message = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            await self._error(send, 400, None, PARSE_ERROR, "Parse error")
            return
        kind = response_kind(message)
        if kind != "request":
            request_id = message.get("id") if isinstance(message, dict) else None
            detail = {
                "notification": "this server accepts no notifications over HTTP",
                "response": "clients must not send responses",
            }.get(kind, "expected a single JSON-RPC request")
            await self._error(
                send,
                400,
                request_id if is_request_id(request_id) else None,
                INVALID_REQUEST,
                f"Invalid Request: {detail}",
            )
            return
        await self._request(message, headers, receive, send)

    async def _request(
        self,
        message: dict[str, Any],
        headers: dict[str, list[str]],
        receive: Any,
        send: Any,
    ) -> None:
        request_id = message["id"]
        method = message["method"]
        params = message.get("params", {})
        if method in LEGACY_HANDSHAKE_METHODS:
            requested = (
                params.get("protocolVersion") if isinstance(params, dict) else None
            )
            await self._send(
                send,
                400,
                unsupported_version_error(
                    request_id, requested if isinstance(requested, str) else ""
                ),
            )
            return
        problem = check_request_meta(params)
        if problem:
            await self._error(
                send, 400, request_id, INVALID_PARAMS, f"Invalid params: {problem}"
            )
            return
        mismatch = self._header_problem(message, headers)
        if mismatch:
            await self._error(
                send, 400, request_id, HEADER_MISMATCH, f"Header mismatch: {mismatch}"
            )
            return
        rejection = self._server.check_request(message)
        if rejection is not None:
            await self._send(send, rejection.http_status, rejection.response)
            return
        if not self._server.has_method(method):
            await self._error(
                send,
                404,
                request_id,
                METHOD_NOT_FOUND,
                f"Method not found: {method[:100]}",
            )
            return
        if self._in_flight >= self._max_in_flight:
            await self._error(send, 503, request_id, INTERNAL_ERROR, "Server is busy")
            return

        self._in_flight += 1
        run = self._server.new_run()
        loop = asyncio.get_running_loop()
        work = loop.run_in_executor(
            self._pool, functools.partial(self._server.dispatch, message, run=run)
        )
        watch = asyncio.ensure_future(self._disconnected(receive))
        try:
            done, _ = await asyncio.wait(
                {work, watch}, return_when=asyncio.FIRST_COMPLETED
            )
            if work not in done:
                # The client closed the connection: that cancels the request.
                run.cancel("the MCP client disconnected")
                return
            response = work.result()
        except Exception:
            logger.exception("MCP HTTP request failed")
            response = MCPResponse.error_response(
                request_id, INTERNAL_ERROR, "Internal error"
            )
        finally:
            self._in_flight -= 1
            if not watch.done():
                watch.cancel()
        await self._send(send, 200, response)

    @staticmethod
    def _header_problem(
        message: dict[str, Any], headers: dict[str, list[str]]
    ) -> str | None:
        """Check the routing headers against the body; return the first problem."""
        params = message["params"]
        expected = {
            "mcp-protocol-version": params["_meta"][META_PROTOCOL_VERSION],
            "mcp-method": message["method"],
        }
        field = _NAME_METHODS.get(message["method"])
        if field is not None:
            value = params.get(field)
            expected["mcp-name"] = value if isinstance(value, str) else None
        for name, body_value in expected.items():
            values = headers.get(name)
            if not values:
                return f"the {name} header is required"
            if len(values) != 1 or not values[0] or not _visible_ascii(values[0]):
                return f"the {name} header is malformed"
            value = values[0]
            if name == "mcp-name":
                value = _decode_header_value(value)
                if value is None:
                    return "the mcp-name header is malformed"
                if body_value is None:
                    continue  # The body's own error (-32602) is reported later.
            if value != body_value:
                return f"the {name} header does not match the request body"
        return None

    async def _read_body(self, receive: Any) -> bytes | None:
        chunks: list[bytes] = []
        size = 0
        while True:
            event = await receive()
            if event["type"] == "http.disconnect":
                return b""
            chunk = event.get("body", b"")
            size += len(chunk)
            if size > self._max_body:
                return None
            chunks.append(chunk)
            if not event.get("more_body", False):
                return b"".join(chunks)

    @staticmethod
    async def _disconnected(receive: Any) -> None:
        while True:
            event = await receive()
            if event["type"] == "http.disconnect":
                return

    @staticmethod
    async def _send(send: Any, status: int, response: MCPResponse) -> None:
        body = response.to_json().encode("utf-8")
        await send(
            {
                "type": "http.response.start",
                "status": status,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode("ascii")),
                    (b"cache-control", b"no-store"),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})

    async def _error(
        self, send: Any, status: int, request_id: Any, code: int, message: str
    ) -> None:
        await self._send(
            send, status, MCPResponse.error_response(request_id, code, message)
        )

    @staticmethod
    async def _plain(
        send: Any,
        status: int,
        text: str,
        extra: list[tuple[bytes, bytes]] | None = None,
    ) -> None:
        body = text.encode("utf-8")
        await send(
            {
                "type": "http.response.start",
                "status": status,
                "headers": [
                    (b"content-type", b"text/plain; charset=utf-8"),
                    (b"content-length", str(len(body)).encode("ascii")),
                    *(extra or []),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})


def _listen(host: str, port: int) -> socket.socket:
    """Bind and listen on *host*:*port* (port 0 picks a free port)."""
    address = "127.0.0.1" if host == "localhost" else host.strip("[]")
    family = socket.AF_INET6 if ":" in address else socket.AF_INET
    sock = socket.socket(family, socket.SOCK_STREAM)
    try:
        if os.name != "nt":
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((address, port))
        sock.listen(128)
    except OSError:
        sock.close()
        raise
    return sock


def serve_http(
    server: MCPServer,
    *,
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    path: str = DEFAULT_PATH,
    allowed_origins: frozenset[str] = frozenset(),
    on_ready: Callable[[str], None] | None = None,
) -> None:
    """Serve *server* over Streamable HTTP until interrupted.

    Port 0 picks a free port. *on_ready* is called with the endpoint URL
    once the socket listens (the CLI prints it to stderr).
    """
    import uvicorn

    check_bind_host(host)
    sock = _listen(host, port)
    port = sock.getsockname()[1]
    app = MCPHttpApp(
        server,
        hosts=allowed_hosts(host, port),
        path=path,
        allowed_origins=allowed_origins,
    )
    config = uvicorn.Config(
        app,
        lifespan="off",
        log_level="warning",
        access_log=False,
        server_header=False,
        limit_concurrency=MAX_IN_FLIGHT * 4,
        timeout_graceful_shutdown=5,
    )
    shown_host = f"[{host.strip('[]')}]" if ":" in host else host
    if on_ready is not None:
        on_ready(f"http://{shown_host}:{port}{path}")
    try:
        uvicorn.Server(config).run(sockets=[sock])
    finally:
        app.close()
        sock.close()


__all__ = [
    "BindError",
    "DEFAULT_HOST",
    "DEFAULT_PATH",
    "DEFAULT_PORT",
    "MAX_BODY_BYTES",
    "MCPHttpApp",
    "allowed_hosts",
    "check_bind_host",
    "serve_http",
]

"""Host and Origin checks for the keyless, loopback-only server.

Without an API key the server binds to loopback only (``check_bind_safety``),
so local clients are its only users. The network boundary does not keep out
the user's own browser, though. Two browser attacks reach a loopback server:

* **Cross-site requests.** Any web page can send a "simple" request to
  ``http://127.0.0.1:8000`` without a CORS preflight: a ``text/plain`` POST
  that handlers read with ``request.json()``, or a multipart upload. CORS
  only hides the response; the side effect still happens. Browsers do not
  apply CORS to WebSockets at all, so a page can open ``/v1/chat/stream`` and
  drive the agent.
* **DNS rebinding.** A page on ``http://evil.example:8000`` re-resolves its own
  name to ``127.0.0.1``. Its requests are then same-origin, so the browser lets
  it read every response.

Browsers send ``Origin`` on every cross-origin request, every non-GET/HEAD
request and every WebSocket handshake. They send the page's host name in
``Host``. A request is rejected when either names a host that is not local.
Programs that are not browsers usually send no ``Origin``, and they are
unaffected.

With an API key configured this guard is not installed: browsers never attach
the bearer token on their own, and the server may be reached by any name.
"""

from __future__ import annotations

import ipaddress
from collections.abc import Iterable
from urllib.parse import urlsplit

from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send
from starlette.websockets import WebSocketClose

__all__ = ["LocalRequestGuard", "is_local_hostname"]

# Webhook senders reach a local server through a tunnel that forwards the
# public host name. Those routes verify each channel's signature instead.
_HOST_CHECK_EXEMPT_PREFIX = "/webhooks/"
_ORIGIN_SCHEMES = frozenset({"http", "https", "tauri"})
# RFC 6455 "policy violation": the handshake is refused before accept().
_WS_POLICY_VIOLATION = 1008


def is_local_hostname(name: str) -> bool:
    """Return ``True`` for ``localhost``, ``*.localhost`` or a loopback IP.

    Browsers resolve ``localhost`` and its subdomains to loopback themselves
    (RFC 6761), so a remote site cannot claim those names through DNS.
    """
    name = name.strip().lower().rstrip(".")
    if not name:
        return False
    if name == "localhost" or name.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(name).is_loopback
    except ValueError:
        return False


def _host_header_name(value: str) -> str:
    """Return the host name of a ``Host`` header, without its port."""
    value = value.strip()
    if value.startswith("["):
        end = value.find("]")
        return value[1:end] if end > 0 else ""
    if value.count(":") == 1:
        return value.partition(":")[0]
    return value


def _normalize_origin(origin: str) -> str:
    return origin.strip().lower().rstrip("/")


class LocalRequestGuard:
    """Reject browser requests that come from or address a non-local host.

    *trusted_origins* are origins allowed besides local ones, normally the
    server's configured CORS origins.
    """

    def __init__(self, app: ASGIApp, trusted_origins: Iterable[str] = ()) -> None:
        self.app = app
        self._trusted_origins = frozenset(
            _normalize_origin(origin) for origin in trusted_origins if origin
        )

    def _origin_allowed(self, origin: str) -> bool:
        if _normalize_origin(origin) in self._trusted_origins:
            return True
        try:
            parts = urlsplit(origin.strip())
        except ValueError:
            return False
        if parts.scheme.lower() not in _ORIGIN_SCHEMES:
            # Includes the opaque "null" origin of sandboxed frames and
            # file:// pages.
            return False
        return is_local_hostname(parts.hostname or "")

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        host = headers.get("host")
        path = scope.get("path", "")
        if (
            host is not None
            and not path.startswith(_HOST_CHECK_EXEMPT_PREFIX)
            and not is_local_hostname(_host_header_name(host))
        ):
            await self._reject(scope, receive, send, 400, "Invalid Host header")
            return

        origin = headers.get("origin")
        if origin is not None and not self._origin_allowed(origin):
            await self._reject(scope, receive, send, 403, "Origin not allowed")
            return

        await self.app(scope, receive, send)

    @staticmethod
    async def _reject(
        scope: Scope, receive: Receive, send: Send, status: int, detail: str
    ) -> None:
        if scope["type"] == "websocket":
            await WebSocketClose(code=_WS_POLICY_VIOLATION)(scope, receive, send)
            return
        await JSONResponse({"detail": detail}, status_code=status)(scope, receive, send)

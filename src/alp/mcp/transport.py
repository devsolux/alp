"""MCP transport implementations.

Two client transports talk to external servers: :class:`StdioTransport`
(JSON-RPC lines over a subprocess's stdin/stdout) and
:class:`StreamableHTTPTransport` (the MCP Streamable HTTP transport).
:class:`InProcessTransport` routes to an in-process :class:`MCPServer`.

Both external transports answer requests the server sends on its own:
``ping`` gets an empty result and anything else ``Method not found``,
because ALP offers no client capabilities (sampling, roots, elicitation).
Notifications are handed to an optional ``on_notification`` callback, which
:class:`~alp.mcp.client.MCPClient` uses to notice ``tools/list_changed``. The
stdio transport handles notifications and server requests as they arrive,
also between ALP's requests; the HTTP transport can open the optional GET
event stream on which a server sends them (:meth:`start_listening`).
"""

from __future__ import annotations

import json
import logging
import os
import queue
import subprocess
import sys
import threading
import time
from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any

from alp.mcp.protocol import (
    METHOD_NOT_FOUND,
    MCPAuthError,
    MCPRequest,
    MCPResponse,
    MCPTransportError,
)

if TYPE_CHECKING:
    from alp.mcp.server import MCPServer

logger = logging.getLogger(__name__)

NotificationCallback = Callable[[str, dict[str, Any]], None]

# Environment variables a stdio server inherits from ALP. Everything else,
# notably ALP's own provider keys, stays out of third-party processes; a
# server gets further variables only through its explicit ``env`` mapping.
_INHERITED_ENV_POSIX = (
    "HOME",
    "LOGNAME",
    "PATH",
    "SHELL",
    "TERM",
    "USER",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "TMPDIR",
)
_INHERITED_ENV_WINDOWS = (
    "APPDATA",
    "COMSPEC",
    "HOMEDRIVE",
    "HOMEPATH",
    "LOCALAPPDATA",
    "PATH",
    "PATHEXT",
    "PROCESSOR_ARCHITECTURE",
    "PROGRAMDATA",
    "PROGRAMFILES",
    "SYSTEMDRIVE",
    "SYSTEMROOT",
    "TEMP",
    "TMP",
    "USERNAME",
    "USERPROFILE",
)
# Network settings package managers (npx, uvx) need to download a server.
_INHERITED_ENV_NETWORK = (
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "NO_PROXY",
    "http_proxy",
    "https_proxy",
    "no_proxy",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
    "NODE_EXTRA_CA_CERTS",
    "REQUESTS_CA_BUNDLE",
)

# A single MCP response larger than this is refused (both transports).
DEFAULT_MAX_MESSAGE_BYTES = 8 * 1024 * 1024

# Stands in for "no request waiting": nothing on a listening path is a
# response to one of ALP's requests.
_NO_REQUEST = object()


def default_stdio_environment(
    extra: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Return the environment for a stdio MCP server.

    Inherits only the variables needed to locate and run a program
    (``PATH``, ``HOME``, locale, proxies and CA bundles), then applies the
    server's explicit *extra* variables on top.
    """
    names = _INHERITED_ENV_WINDOWS if sys.platform == "win32" else _INHERITED_ENV_POSIX
    env: dict[str, str] = {}
    for name in (*names, *_INHERITED_ENV_NETWORK):
        value = os.environ.get(name)
        # Exported shell functions ("() { ...") are not configuration.
        if value is None or value.startswith("()"):
            continue
        env[name] = value
    if extra:
        env.update({str(k): str(v) for k, v in extra.items()})
    return env


def _server_request_reply(message: Mapping[str, Any]) -> MCPResponse:
    """Answer a request the server sent to the client."""
    request_id = message.get("id")
    if message.get("method") == "ping":
        return MCPResponse(result={}, id=request_id)
    return MCPResponse.error_response(
        request_id,
        METHOD_NOT_FOUND,
        f"Client does not support {message.get('method')!r}",
    )


def _classify(message: Any, request_id: Any) -> str:
    """Return ``response``, ``request``, ``notification`` or ``other``."""
    if not isinstance(message, dict):
        return "other"
    if "method" in message:
        return "request" if "id" in message else "notification"
    if (
        "id" in message
        and ("result" in message or "error" in message)
        and message["id"] == request_id
    ):
        return "response"
    return "other"


class MCPTransport(ABC):
    """Abstract transport layer for MCP communication."""

    on_notification: NotificationCallback | None = None

    @abstractmethod
    def send(self, request: MCPRequest, *, timeout: float | None = None) -> MCPResponse:
        """Send a request and return the response.

        *timeout* bounds the wait for this response in seconds; ``None``
        uses the transport's default.
        """

    def send_notification(self, request: MCPRequest) -> None:
        """Send a JSON-RPC notification (no response expected).

        The default implementation delegates to :meth:`send` and discards the
        response.  Transports may override this when the server returns no
        body for notifications (e.g. HTTP 202 Accepted).
        """
        self.send(request)

    def set_protocol_version(self, version: str) -> None:
        """Record the protocol revision negotiated during ``initialize``."""

    @abstractmethod
    def close(self) -> None:
        """Release transport resources."""

    def _notify(self, message: Mapping[str, Any]) -> None:
        callback = self.on_notification
        if callback is None:
            return
        params = message.get("params")
        try:
            callback(
                str(message.get("method", "")),
                params if isinstance(params, dict) else {},
            )
        except Exception:
            logger.debug("MCP notification callback failed", exc_info=True)


class InProcessTransport(MCPTransport):
    """Direct in-process transport for testing.

    Routes requests directly to an ``MCPServer`` instance without
    serialization overhead.
    """

    def __init__(self, server: MCPServer) -> None:
        self._server = server

    def send(self, request: MCPRequest, *, timeout: float | None = None) -> MCPResponse:
        """Dispatch request directly to the server."""
        return self._server.handle(request)

    def close(self) -> None:
        """No resources to release."""


class StdioTransport(MCPTransport):
    """JSON-RPC over stdin/stdout subprocess transport.

    Launches ``command`` (an argument vector, never a shell string) and
    communicates via JSON lines on stdin/stdout. The child gets the
    environment from :func:`default_stdio_environment` plus *env*.
    """

    _STDOUT_QUEUE_SIZE = 1024
    _STDOUT_EOF = object()

    def __init__(
        self,
        command: Sequence[str],
        *,
        env: Mapping[str, str] | None = None,
        cwd: str | None = None,
        response_timeout: float = 600.0,
        max_message_bytes: int = DEFAULT_MAX_MESSAGE_BYTES,
    ) -> None:
        if response_timeout <= 0:
            raise ValueError("response_timeout must be positive")
        if not command or not all(isinstance(part, str) for part in command):
            raise ValueError("command must be a non-empty list of strings")
        self._command = list(command)
        self._env = default_stdio_environment(env)
        self._cwd = cwd
        self._response_timeout = response_timeout
        self._max_message_bytes = max_message_bytes
        self._process: subprocess.Popen[str] | None = None
        self._stdout_queue: queue.Queue[Any] = queue.Queue(
            maxsize=self._STDOUT_QUEUE_SIZE
        )
        self._reader_stop = threading.Event()
        self._reader_thread: threading.Thread | None = None
        self._stderr_thread: threading.Thread | None = None
        # A single stdout stream cannot safely serve multiple independent
        # readers: one request could consume and discard another request's
        # response. Serialize complete write/read exchanges (and notification
        # writes) so response correlation remains lossless.
        self._request_lock = threading.Lock()
        # The reader thread answers server requests while a request may be
        # writing: keep each written line whole.
        self._write_lock = threading.Lock()
        self._start()

    @property
    def program(self) -> str:
        """The executable this transport launched (for log lines)."""
        return os.path.basename(self._command[0])

    def _start(self) -> None:
        """Start the subprocess."""
        try:
            self._process = subprocess.Popen(
                self._command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=self._env,
                cwd=self._cwd,
            )
        except FileNotFoundError as exc:
            raise MCPTransportError(
                "spawn_failed",
                f"Command not found: {self.program}. Install it or use its full path.",
            ) from exc
        except PermissionError as exc:
            raise MCPTransportError(
                "spawn_failed", f"Command is not executable: {self.program}"
            ) from exc
        except OSError as exc:
            raise MCPTransportError(
                "spawn_failed",
                f"Could not start {self.program}: {exc.strerror or exc}",
            ) from exc
        self._reader_thread = threading.Thread(
            target=self._read_stdout,
            name="alp-mcp-stdout",
            daemon=True,
        )
        self._reader_thread.start()
        # Nothing else reads stderr. Once the child writes more than the OS
        # pipe buffer to it, the child blocks on that write and never gets
        # to answer on stdout. Drain it continuously on a background thread.
        self._stderr_thread = threading.Thread(
            target=self._drain_stderr,
            args=(self._process,),
            name="alp-mcp-stderr",
            daemon=True,
        )
        self._stderr_thread.start()

    def _read_stdout(self) -> None:
        """Read the subprocess pipe without tying up the request thread.

        A dedicated reader is portable to Windows, where ``select`` cannot
        wait on an anonymous subprocess pipe. The bounded queue also applies
        backpressure if a server writes stdout while no request is reading.
        """
        proc = self._process
        stdout = proc.stdout if proc is not None else None
        if stdout is None:
            return

        try:
            while not self._reader_stop.is_set():
                line = stdout.readline()
                if not line:
                    break
                if self._dispatch_unsolicited(line):
                    continue
                while not self._reader_stop.is_set():
                    try:
                        self._stdout_queue.put(line, timeout=0.1)
                        break
                    except queue.Full:
                        continue
        except (OSError, ValueError):
            pass  # Pipe closed during shutdown.
        finally:
            while not self._reader_stop.is_set():
                try:
                    self._stdout_queue.put(self._STDOUT_EOF, timeout=0.1)
                    break
                except queue.Full:
                    continue

    def _dispatch_unsolicited(self, line: str) -> bool:
        """Handle a notification or server request as soon as it arrives.

        Returns ``True`` when *line* was one. Responses stay queued for the
        request waiting on them. Handling these on the reader thread means a
        ``tools/list_changed`` sent while ALP is idle is seen at once, and a
        server's ``ping`` is answered even between ALP's requests.
        """
        if '"method"' not in line or len(line) > self._max_message_bytes:
            return False
        try:
            message = json.loads(line)
        except ValueError:
            return False
        kind = _classify(message, _NO_REQUEST)
        if kind == "notification":
            self._notify(message)
            return True
        if kind == "request":
            try:
                self._write(_server_request_reply(message).to_json())
            except MCPTransportError:
                logger.debug("Failed to answer MCP server request", exc_info=True)
            return True
        return False

    def _exit_error(self) -> MCPTransportError:
        proc = self._process
        code = proc.poll() if proc is not None else None
        detail = f" (exit code {code})" if code is not None else ""
        return MCPTransportError(
            "process_exited", f"{self.program} stopped responding{detail}"
        )

    def _next_stdout_line(self, deadline: float, request_id: Any) -> str:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise MCPTransportError(
                "timeout", f"Timed out waiting for MCP response id {request_id!r}"
            )
        try:
            item = self._stdout_queue.get(timeout=remaining)
        except queue.Empty as exc:
            raise MCPTransportError(
                "timeout", f"Timed out waiting for MCP response id {request_id!r}"
            ) from exc
        if item is self._STDOUT_EOF:
            # Keep the EOF marker for the next request so it fails fast too.
            try:
                self._stdout_queue.put_nowait(self._STDOUT_EOF)
            except queue.Full:
                pass
            raise self._exit_error()
        return item

    def _drain_stderr(self, proc: subprocess.Popen[str]) -> None:
        """Continuously read the child's stderr so its pipe never fills."""
        if proc.stderr is None:
            return
        try:
            for line in proc.stderr:
                line = line.rstrip("\n")
                if line:
                    logger.debug("[%s stderr] %s", self.program, line[:2000])
        except (OSError, ValueError):
            pass

    def _write(self, payload: str) -> None:
        with self._write_lock:
            proc = self._process
            if proc is None or proc.stdin is None:
                raise MCPTransportError("closed", "MCP transport is closed")
            try:
                proc.stdin.write(payload + "\n")
                proc.stdin.flush()
            except (BrokenPipeError, OSError, ValueError) as exc:
                raise self._exit_error() from exc

    def send(self, request: MCPRequest, *, timeout: float | None = None) -> MCPResponse:
        """Write request as JSON line, read lines until the matching response.

        MCP servers may emit notifications, their own requests or stray
        replies on stdout before the real response. Notifications go to
        ``on_notification``, server requests get an answer, and anything
        else that is not this request's response is skipped (#751).
        """
        with self._request_lock:
            proc = self._process
            if proc is None or proc.stdin is None or proc.stdout is None:
                raise MCPTransportError("closed", "MCP transport is closed")

            self._write(request.to_json())

            wait = self._response_timeout if timeout is None else timeout
            deadline = time.monotonic() + wait
            while True:
                # Check the wall-clock deadline even when a server continuously
                # floods stdout, so queued blank/noise/notification lines cannot
                # keep extending the request forever.
                response_line = self._next_stdout_line(deadline, request.id)
                response_line = response_line.strip()
                if not response_line:
                    continue
                if len(response_line) > self._max_message_bytes:
                    raise MCPTransportError(
                        "response_too_large",
                        f"{self.program} sent a message larger than "
                        f"{self._max_message_bytes} bytes",
                    )

                try:
                    parsed = json.loads(response_line)
                except (json.JSONDecodeError, ValueError):
                    continue

                kind = _classify(parsed, request.id)
                if kind == "response":
                    return MCPResponse.from_json(response_line)
                if kind == "request":
                    self._write(_server_request_reply(parsed).to_json())
                elif kind == "notification":
                    self._notify(parsed)

    def send_notification(self, request: MCPRequest) -> None:
        """Send a JSON-RPC notification — write only, never read.

        Overrides the base implementation: stdio servers do not reply
        to notifications, so the default ``send()`` would block forever
        on ``proc.stdout.readline()``.
        """
        with self._request_lock:
            self._write(request.to_json())

    def close(self) -> None:
        """Terminate the subprocess and close its pipes."""
        proc = self._process
        readers_done = True
        if self._process is not None:
            self._reader_stop.set()
            # Wake a request waiting on the queue before stopping the process.
            try:
                self._stdout_queue.put_nowait(self._STDOUT_EOF)
            except queue.Full:
                try:
                    self._stdout_queue.get_nowait()
                    self._stdout_queue.put_nowait(self._STDOUT_EOF)
                except (queue.Empty, queue.Full):
                    pass
            # Closing stdin first lets a well-behaved server exit on its own.
            try:
                if self._process.stdin is not None:
                    self._process.stdin.close()
            except (OSError, ValueError):
                pass
            self._process.terminate()
            try:
                self._process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self._process.kill()
                self._process.wait(timeout=5)
            if self._reader_thread is not None:
                self._reader_thread.join(timeout=1)
                readers_done = not self._reader_thread.is_alive()
                self._reader_thread = None
            self._process = None
        if self._stderr_thread is not None:
            self._stderr_thread.join(timeout=5)
            readers_done = readers_done and not self._stderr_thread.is_alive()
            self._stderr_thread = None
        # A child the server started may still hold the pipes open, leaving a
        # reader blocked in readline(). Closing the stream under it would block
        # too, so a pipe with a live reader is left to the garbage collector.
        if proc is not None and readers_done:
            for stream in (proc.stdout, proc.stderr):
                if stream is None:
                    continue
                try:
                    stream.close()
                except (OSError, ValueError):
                    pass


def _www_authenticate_requires_oauth(header: str) -> bool:
    """Whether a 401 challenge asks for an OAuth authorization flow."""
    lowered = header.lower()
    return "resource_metadata" in lowered or "authorization_uri" in lowered


class StreamableHTTPTransport(MCPTransport):
    """MCP Streamable HTTP transport (JSON-RPC over HTTP POST).

    * Sends ``Accept: application/json, text/event-stream`` and reads either
      a JSON body or an SSE stream, stopping at the event that answers the
      request (the stream may stay open afterwards).
    * Tracks ``Mcp-Session-Id`` and, after ``initialize``, sends the
      negotiated ``MCP-Protocol-Version`` header. A session the server has
      forgotten (HTTP 404) raises ``session_expired``; closing the transport
      ends the session with ``DELETE``.
    * Sends ``Authorization: Bearer <token>`` when a token is set. Redirects
      are never followed, so the token is never forwarded to another host.
    * TLS certificates are verified.
    * :meth:`start_listening` opens the GET event stream on which a server
      sends notifications (``tools/list_changed``) and requests outside a
      response. Servers that do not offer it answer 405, and ALP stops.
    """

    # The listening stream is reopened after this long without any data.
    LISTEN_READ_TIMEOUT = 300.0
    # A stream that ends sooner than this counts as a failed attempt.
    LISTEN_MIN_LIFETIME = 5.0
    LISTEN_RETRY_BASE = 1.0
    LISTEN_RETRY_MAX = 60.0
    LISTEN_MAX_FAILURES = 8

    def __init__(
        self,
        url: str,
        *,
        token: str | None = None,
        connect_timeout: float = 10.0,
        request_timeout: float = 60.0,
        max_message_bytes: int = DEFAULT_MAX_MESSAGE_BYTES,
        http_transport: Any = None,
    ) -> None:
        import httpx

        self._url = url
        self._token = token
        self._session_id: str | None = None
        self._protocol_version: str | None = None
        self._connect_timeout = connect_timeout
        self._request_timeout = request_timeout
        self._max_message_bytes = max_message_bytes
        self._lock = threading.Lock()
        self._listen_stop = threading.Event()
        # Separate from ``_lock``, which a long request holds throughout.
        self._listen_lock = threading.Lock()
        self._listener: threading.Thread | None = None
        self._client = httpx.Client(
            timeout=httpx.Timeout(
                connect=connect_timeout,
                read=request_timeout,
                write=request_timeout,
                pool=connect_timeout,
            ),
            follow_redirects=False,
            transport=http_transport,
        )

    def _safe_url(self) -> str:
        """Return scheme://host:port without path or query (avoids leaking tokens)."""
        from urllib.parse import urlparse

        parsed = urlparse(self._url)
        host = parsed.hostname or ""
        port = f":{parsed.port}" if parsed.port else ""
        return f"{parsed.scheme}://{host}{port}"

    def set_protocol_version(self, version: str) -> None:
        self._protocol_version = version

    def _build_headers(self) -> dict:
        """Build common request headers.

        Sends ``Authorization: Bearer <token>`` when the transport was
        constructed with a token (#461) — required by authenticated MCP
        servers such as Home Assistant's. Falsy tokens (None / empty
        string) deliberately do NOT send the header.
        """
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        if self._session_id is not None:
            headers["Mcp-Session-Id"] = self._session_id
        if self._protocol_version is not None:
            headers["MCP-Protocol-Version"] = self._protocol_version
        return headers

    def _timeout(self, timeout: float | None) -> Any:
        import httpx

        read = self._request_timeout if timeout is None else timeout
        return httpx.Timeout(
            connect=self._connect_timeout,
            read=read,
            write=read,
            pool=self._connect_timeout,
        )

    def _check_status(self, response: Any) -> None:
        status = response.status_code
        if 200 <= status < 300:
            return
        where = self._safe_url()
        if 300 <= status < 400:
            from urllib.parse import urlparse

            target = urlparse(response.headers.get("location", ""))
            host = target.hostname or "another location"
            raise MCPTransportError(
                "redirect",
                f"MCP server at {where} redirected to {host}. ALP does not "
                "follow redirects; enter the final endpoint URL.",
            )
        if status == 401:
            challenge = response.headers.get("www-authenticate", "")
            if self._token:
                raise MCPAuthError(
                    "auth_rejected",
                    f"MCP server at {where} rejected the bearer token (HTTP 401).",
                )
            if _www_authenticate_requires_oauth(challenge):
                raise MCPAuthError(
                    "oauth_required",
                    f"MCP server at {where} requires an OAuth sign-in, which "
                    "ALP does not support. Use a bearer token (API key or "
                    "personal access token) if the server accepts one.",
                )
            raise MCPAuthError(
                "auth_required",
                f"MCP server at {where} requires authentication (HTTP 401). "
                "Add a bearer token.",
            )
        if status == 403:
            raise MCPAuthError(
                "forbidden",
                f"MCP server at {where} refused access (HTTP 403). Check the "
                "token's permissions.",
            )
        if status == 404 and self._session_id is not None:
            self._session_id = None
            raise MCPTransportError(
                "session_expired",
                f"MCP server at {where} ended the session; reconnect.",
            )
        if status == 429:
            raise MCPTransportError(
                "rate_limited",
                f"MCP server at {where} is rate limiting requests (HTTP 429).",
            )
        raise MCPTransportError(
            "http_status", f"MCP server at {where} returned HTTP {status}"
        )

    def _read_json_body(self, response: Any) -> Any:
        chunks: list[bytes] = []
        size = 0
        for chunk in response.iter_bytes():
            size += len(chunk)
            if size > self._max_message_bytes:
                raise MCPTransportError(
                    "response_too_large",
                    f"MCP server at {self._safe_url()} sent a response larger "
                    f"than {self._max_message_bytes} bytes",
                )
            chunks.append(chunk)
        body = b"".join(chunks)
        if not body.strip():
            raise MCPTransportError(
                "protocol",
                f"MCP server at {self._safe_url()} sent an empty response",
            )
        try:
            return json.loads(body)
        except (json.JSONDecodeError, UnicodeDecodeError, ValueError) as exc:
            raise MCPTransportError(
                "protocol",
                f"MCP server at {self._safe_url()} sent invalid JSON",
            ) from exc

    def _iter_sse_messages(self, response: Any):
        """Yield each SSE event's ``data`` payload, parsed as JSON."""
        data_lines: list[str] = []
        size = 0
        for line in response.iter_lines():
            size += len(line) + 1
            if size > self._max_message_bytes:
                raise MCPTransportError(
                    "response_too_large",
                    f"MCP server at {self._safe_url()} sent an event stream "
                    f"larger than {self._max_message_bytes} bytes",
                )
            if line == "":
                size = 0  # The cap applies per event, keep-alives included.
                if data_lines:
                    payload = "\n".join(data_lines)
                    data_lines = []
                    try:
                        yield json.loads(payload)
                    except (json.JSONDecodeError, ValueError):
                        continue
                continue
            if line.startswith(":"):
                continue  # SSE comment / keep-alive
            field, _, value = line.partition(":")
            if field == "data":
                data_lines.append(value[1:] if value.startswith(" ") else value)
        if data_lines:
            try:
                yield json.loads("\n".join(data_lines))
            except (json.JSONDecodeError, ValueError):
                return

    def _handle_incoming(self, message: Any, request_id: Any) -> MCPResponse | None:
        """Process one message from the server; return it if it answers us."""
        kind = _classify(message, request_id)
        if kind == "response":
            return MCPResponse(
                result=message.get("result"),
                error=message.get("error"),
                id=message.get("id", request_id),
            )
        if kind == "request":
            try:
                self._post_reply(_server_request_reply(message))
            except Exception:
                logger.debug("Failed to answer MCP server request", exc_info=True)
        elif kind == "notification":
            self._notify(message)
        return None

    def _post_reply(self, reply: MCPResponse) -> None:
        response = self._client.post(
            self._url,
            content=reply.to_json(),
            headers=self._build_headers(),
            timeout=self._timeout(self._connect_timeout),
        )
        response.close()

    def _exchange(self, request: MCPRequest, timeout: float | None) -> MCPResponse:
        import httpx

        try:
            with self._client.stream(
                "POST",
                self._url,
                content=request.to_json(),
                headers=self._build_headers(),
                timeout=self._timeout(timeout),
            ) as response:
                self._check_status(response)
                new_session_id = response.headers.get("mcp-session-id")
                if new_session_id:
                    self._session_id = new_session_id
                content_type = response.headers.get("content-type", "").lower()
                if "text/event-stream" in content_type:
                    for message in self._iter_sse_messages(response):
                        answer = self._handle_incoming(message, request.id)
                        if answer is not None:
                            return answer
                    raise MCPTransportError(
                        "protocol",
                        f"MCP server at {self._safe_url()} closed the event "
                        "stream without answering the request",
                    )
                body = self._read_json_body(response)
                messages = body if isinstance(body, list) else [body]
                for message in messages:
                    answer = self._handle_incoming(message, request.id)
                    if answer is not None:
                        return answer
                raise MCPTransportError(
                    "protocol",
                    f"MCP server at {self._safe_url()} sent no response for "
                    f"request id {request.id!r}",
                )
        except MCPTransportError:
            raise
        except httpx.ConnectError as exc:
            raise MCPTransportError(
                "connect_failed",
                f"Failed to connect to MCP server at {self._safe_url()}",
            ) from exc
        except httpx.TimeoutException as exc:
            raise MCPTransportError(
                "timeout",
                f"Timeout communicating with MCP server at {self._safe_url()}",
            ) from exc
        except httpx.HTTPError as exc:
            raise MCPTransportError(
                "connect_failed",
                f"Network error talking to MCP server at {self._safe_url()}: "
                f"{type(exc).__name__}",
            ) from exc

    def send(self, request: MCPRequest, *, timeout: float | None = None) -> MCPResponse:
        """Send request via HTTP POST following the MCP Streamable HTTP spec."""
        with self._lock:
            if self._client.is_closed:
                raise MCPTransportError("closed", "MCP transport is closed")
            return self._exchange(request, timeout)

    def send_notification(self, request: MCPRequest) -> None:
        """Send a notification — accept any 2xx, don't parse the body."""
        import httpx

        with self._lock:
            if self._client.is_closed:
                raise MCPTransportError("closed", "MCP transport is closed")
            try:
                response = self._client.post(
                    self._url,
                    content=request.to_json(),
                    headers=self._build_headers(),
                )
            except httpx.ConnectError as exc:
                raise MCPTransportError(
                    "connect_failed",
                    f"Failed to connect to MCP server at {self._safe_url()}",
                ) from exc
            except httpx.TimeoutException as exc:
                raise MCPTransportError(
                    "timeout",
                    f"Timeout communicating with MCP server at {self._safe_url()}",
                ) from exc
            except httpx.HTTPError as exc:
                raise MCPTransportError(
                    "connect_failed",
                    f"Network error talking to MCP server at {self._safe_url()}",
                ) from exc
            try:
                self._check_status(response)
                new_session_id = response.headers.get("mcp-session-id")
                if new_session_id:
                    self._session_id = new_session_id
            finally:
                response.close()

    # -- listening stream ------------------------------------------------

    def start_listening(self) -> None:
        """Open the GET event stream for server notifications (idempotent)."""
        with self._listen_lock:
            if self._listener is not None or self._client.is_closed:
                return
            self._listener = threading.Thread(
                target=self._listen_loop, name="alp-mcp-listen", daemon=True
            )
        self._listener.start()

    def _listen_loop(self) -> None:
        failures = 0
        while not self._listen_stop.is_set():
            started = time.monotonic()
            outcome = self._listen_once()
            if outcome == "stop" or self._listen_stop.is_set():
                return
            if (
                outcome == "ok"
                and time.monotonic() - started >= self.LISTEN_MIN_LIFETIME
            ):
                failures = 0
                continue
            failures += 1
            if failures >= self.LISTEN_MAX_FAILURES:
                logger.debug(
                    "MCP server at %s: event stream keeps failing; not reopening",
                    self._safe_url(),
                )
                return
            delay = min(
                self.LISTEN_RETRY_MAX, self.LISTEN_RETRY_BASE * 2 ** (failures - 1)
            )
            if self._listen_stop.wait(delay):
                return

    def _listen_once(self) -> str:
        """Read the stream until it ends: ``ok``, ``retry`` or ``stop``."""
        import httpx

        headers = self._build_headers()
        headers.pop("Content-Type", None)
        headers["Accept"] = "text/event-stream"
        timeout = httpx.Timeout(
            connect=self._connect_timeout,
            read=self.LISTEN_READ_TIMEOUT,
            write=self._connect_timeout,
            pool=self._connect_timeout,
        )
        try:
            with self._client.stream(
                "GET", self._url, headers=headers, timeout=timeout
            ) as response:
                status = response.status_code
                # 405: no stream offered. 401/403: not allowed. 404: the
                # session ended (the next request reports that).
                if 400 <= status < 500:
                    return "stop"
                if not 200 <= status < 300:
                    return "retry"
                content_type = response.headers.get("content-type", "").lower()
                if "text/event-stream" not in content_type:
                    return "stop"
                for message in self._iter_sse_messages(response):
                    if self._listen_stop.is_set():
                        return "stop"
                    self._handle_incoming(message, _NO_REQUEST)
            return "ok"
        except httpx.ReadTimeout:
            return "ok"  # Quiet for LISTEN_READ_TIMEOUT: reopen.
        except Exception:
            # Network errors, an oversized event, or the client closed under
            # the stream: this thread must never die with an exception.
            if self._listen_stop.is_set() or self._client.is_closed:
                return "stop"
            logger.debug(
                "MCP event stream at %s failed", self._safe_url(), exc_info=True
            )
            return "retry"

    def close(self) -> None:
        """End the session (best effort) and close the HTTP client."""
        self._listen_stop.set()
        if self._client.is_closed:
            return
        session_id = self._session_id
        if session_id is not None:
            try:
                self._client.delete(
                    self._url,
                    headers=self._build_headers(),
                    timeout=self._timeout(2.0),
                ).close()
            except Exception:
                logger.debug("MCP session DELETE failed", exc_info=True)
            self._session_id = None
        self._client.close()
        listener = self._listener
        if listener is not None and listener is not threading.current_thread():
            listener.join(timeout=1.0)


__all__ = [
    "DEFAULT_MAX_MESSAGE_BYTES",
    "InProcessTransport",
    "MCPTransport",
    "StdioTransport",
    "StreamableHTTPTransport",
    "default_stdio_environment",
]

"""MCP client transports.

Two transports talk to external servers: :class:`StdioTransport`
(newline-delimited JSON-RPC over a subprocess's stdin/stdout) and
:class:`StreamableHTTPTransport` (one HTTP POST per request). Both carry
only :data:`~alp.mcp.protocol.PROTOCOL_VERSION` traffic: there is no
session, no ``ping`` and no channel on which a server could send ALP a
request. :class:`InProcessTransport` hands requests to an in-process
:class:`~alp.mcp.server.MCPServer` for focused tests.

A server must not send requests, and ALP declares no capability a
notification could serve, so anything a server sends that is not the
response being waited for is dropped.
"""

from __future__ import annotations

import base64
import codecs
import io
import json
import logging
import os
import queue
import subprocess
import sys
import threading
import time
from abc import ABC, abstractmethod
from collections.abc import Iterator, Mapping, Sequence
from concurrent.futures import Future
from typing import TYPE_CHECKING, Any

from alp.mcp.protocol import (
    PROTOCOL_VERSION,
    MCPAuthError,
    MCPRequest,
    MCPResponse,
    MCPTransportError,
    response_kind,
)

if TYPE_CHECKING:
    from alp.mcp.server import MCPServer

logger = logging.getLogger(__name__)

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


def _is_response_to(message: Any, request_id: Any) -> bool:
    """Whether *message* is the JSON-RPC response to *request_id*."""
    return response_kind(message) == "response" and message.get("id") == request_id


class MCPTransport(ABC):
    """Abstract transport layer for MCP communication."""

    @abstractmethod
    def send(self, request: MCPRequest, *, timeout: float | None = None) -> MCPResponse:
        """Send a request and return its response.

        *timeout* bounds the whole exchange in seconds, from sending the
        request to its complete response; ``None`` uses the transport's
        default. A request that times out is cancelled as the binding
        prescribes and never resent.
        """

    @abstractmethod
    def close(self) -> None:
        """Release transport resources."""


class InProcessTransport(MCPTransport):
    """Hands requests to an in-process :class:`~alp.mcp.server.MCPServer`.

    For focused tests of the protocol core; it skips the wire bindings, so it
    proves nothing about framing or headers.
    """

    def __init__(self, server: MCPServer) -> None:
        self._server = server

    def send(self, request: MCPRequest, *, timeout: float | None = None) -> MCPResponse:
        response = self._server.handle(json.loads(request.to_json()))
        if response is None:
            raise MCPTransportError("protocol", "The MCP server sent no response")
        return MCPResponse.from_dict(json.loads(response.to_json()))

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
        # Lines for the server's stdin, each with a claim on it: whoever gets
        # the claim first either writes the line or drops it. ``None`` ends
        # the writer.
        self._stdin_queue: queue.SimpleQueue[tuple[str, Future[None]] | None] = (
            queue.SimpleQueue()
        )
        self._writer_thread: threading.Thread | None = None
        self._reader_stop = threading.Event()
        self._reader_thread: threading.Thread | None = None
        self._stderr_thread: threading.Thread | None = None
        # A single stdout stream cannot safely serve multiple independent
        # readers: one request could consume and discard another request's
        # response. Serialize complete write/read exchanges so response
        # correlation remains lossless.
        self._request_lock = threading.Lock()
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
        self._writer_thread = threading.Thread(
            target=self._write_stdin,
            args=(self._process,),
            name="alp-mcp-stdin",
            daemon=True,
        )
        self._writer_thread.start()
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

    def _write_stdin(self, proc: subprocess.Popen[str]) -> None:
        """Write the queued lines, then close the pipe.

        A write blocks once the pipe is full and the server does not read. On
        its own thread it holds up neither a request past its deadline nor
        ``close()``, and every line that was started is written whole.
        """
        stdin = proc.stdin
        if stdin is None:
            return
        while (item := self._stdin_queue.get()) is not None:
            line, claim = item
            if not claim.set_running_or_notify_cancel():
                continue
            try:
                stdin.write(line + "\n")
                stdin.flush()
            except (OSError, ValueError):
                # The server is gone: fail the request that waits for it.
                self._queue_stdout(self._STDOUT_EOF)
        try:
            stdin.close()
        except (OSError, ValueError):
            pass

    def _queue_stdout(self, item: Any) -> None:
        """Hand *item* to the waiting request, unless the transport closes."""
        while not self._reader_stop.is_set():
            try:
                self._stdout_queue.put(item, timeout=0.1)
                return
            except queue.Full:
                continue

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
                if not self._dispatch_unsolicited(line):
                    self._queue_stdout(line)
        except (OSError, ValueError):
            pass  # Pipe closed during shutdown.
        finally:
            self._queue_stdout(self._STDOUT_EOF)

    def _dispatch_unsolicited(self, line: str) -> bool:
        """Drop a notification or server request as soon as it arrives.

        Returns ``True`` when *line* was one. Responses stay queued for the
        request waiting on them; dropping the rest here keeps a chatty server
        from filling the queue while ALP is idle.
        """
        if '"method"' not in line or len(line) > self._max_message_bytes:
            return False
        try:
            message = json.loads(line)
        except ValueError:
            return False
        kind = response_kind(message)
        if kind == "request":
            logger.debug("%s sent a request; MCP servers must not", self.program)
        return kind in {"notification", "request"}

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

    def send(self, request: MCPRequest, *, timeout: float | None = None) -> MCPResponse:
        """Write the request as one line and read until its response.

        Lines that are not this request's response (notifications, stray
        replies, noise) are skipped. On timeout the request is cancelled with
        ``notifications/cancelled``, as the stdio binding requires, or never
        sent if the server had not read far enough for its turn to come.
        """
        with self._request_lock:
            if self._process is None:
                raise MCPTransportError("closed", "MCP transport is closed")

            wait = self._response_timeout if timeout is None else timeout
            deadline = time.monotonic() + wait
            claim: Future[None] = Future()
            self._stdin_queue.put((request.to_json(), claim))
            while True:
                # Check the wall-clock deadline even when a server continuously
                # floods stdout, so queued noise cannot extend the request.
                try:
                    response_line = self._next_stdout_line(deadline, request.id)
                except MCPTransportError as exc:
                    if exc.code == "timeout" and not claim.cancel():
                        self._cancel(request.id)
                    raise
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
                if _is_response_to(parsed, request.id):
                    return MCPResponse.from_dict(parsed)

    def _cancel(self, request_id: Any) -> None:
        """Tell the server to stop working on *request_id*."""
        notice = MCPRequest(
            method="notifications/cancelled",
            params={"requestId": request_id, "reason": "timed out"},
            id=None,
        )
        self._stdin_queue.put((notice.to_json(), Future()))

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
            # The writer does it, and may be blocked on a server that does not
            # read; ending the process frees it.
            self._stdin_queue.put(None)
            if self._writer_thread is not None:
                self._writer_thread.join(timeout=0.5)
            self._process.terminate()
            try:
                self._process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self._process.kill()
                self._process.wait(timeout=5)
            if self._writer_thread is not None:
                self._writer_thread.join(timeout=1)
                self._writer_thread = None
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


_SENTINEL_PREFIX = "=?base64?"
_SENTINEL_SUFFIX = "?="


def encode_header_value(value: Any) -> str:
    """Encode a value for an ``Mcp-Name`` / ``Mcp-Param-*`` header.

    Strings are sent as they are when they are plain visible ASCII without
    leading or trailing whitespace; anything else (and anything that looks
    like the sentinel itself) uses ``=?base64?...?=``. Booleans are
    ``true``/``false`` and integers their decimal form.
    """
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    text = str(value)
    plain = (
        text
        and text == text.strip()
        and all(0x20 <= ord(ch) <= 0x7E for ch in text)
        and not (text.startswith(_SENTINEL_PREFIX) and text.endswith(_SENTINEL_SUFFIX))
    )
    if plain:
        return text
    encoded = base64.b64encode(text.encode("utf-8")).decode("ascii")
    return f"{_SENTINEL_PREFIX}{encoded}{_SENTINEL_SUFFIX}"


class StreamableHTTPTransport(MCPTransport):
    """MCP Streamable HTTP transport: one POST per request, no session.

    * Each POST carries one request with ``Accept: application/json,
      text/event-stream`` and the routing headers the binding requires:
      ``MCP-Protocol-Version`` (the body's version), ``Mcp-Method``,
      ``Mcp-Name`` for ``tools/call`` and ``Mcp-Param-*`` for arguments a
      tool declared with ``x-mcp-header``.
    * The answer is a JSON body or a request-scoped SSE stream; ALP reads
      until the response to its request and ignores everything else on the
      stream. A modern error answered with HTTP 400 or 404 (for example an
      unsupported protocol version) is returned as the JSON-RPC error it is.
    * Closing the response stream cancels the request; it happens on
      timeout and close, and the request is never resent. The timeout covers
      the whole exchange, so a stream that stays alive without answering ends
      with it too.
    * ``Authorization: Bearer <token>`` when a token is set. Redirects are
      never followed, so the token never reaches another host. TLS
      certificates are verified. Session ids a server sends are ignored.
    """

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
        self._connect_timeout = connect_timeout
        self._request_timeout = request_timeout
        self._max_message_bytes = max_message_bytes
        self._lock = threading.Lock()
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

    def _build_headers(self, request: MCPRequest) -> dict[str, str]:
        """The headers for *request*, mirrored from its body."""
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "Mcp-Method": request.method,
        }
        version = request.protocol_version
        if version is not None:
            headers["MCP-Protocol-Version"] = version
        if request.method == "tools/call":
            name = request.params.get("name")
            if isinstance(name, str):
                headers["Mcp-Name"] = encode_header_value(name)
        for name, value in request.header_params.items():
            headers[f"Mcp-Param-{name}"] = encode_header_value(value)
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        return headers

    def _timeout(self, wait: float) -> Any:
        import httpx

        connect = min(self._connect_timeout, wait)
        return httpx.Timeout(connect=connect, read=wait, write=wait, pool=connect)

    def _timeout_error(self) -> MCPTransportError:
        return MCPTransportError(
            "timeout", f"Timeout communicating with MCP server at {self._safe_url()}"
        )

    def _size_error(self, what: str) -> MCPTransportError:
        return MCPTransportError(
            "response_too_large",
            f"MCP server at {self._safe_url()} sent {what} larger than "
            f"{self._max_message_bytes} bytes",
        )

    def _check_status(self, response: Any) -> None:
        """Raise for a status that carries no MCP answer."""
        status = response.status_code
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
        if status == 429:
            raise MCPTransportError(
                "rate_limited",
                f"MCP server at {where} is rate limiting requests (HTTP 429).",
            )
        if status in (404, 405):
            raise MCPTransportError(
                "http_status",
                f"MCP server at {where} returned HTTP {status}: the URL is not "
                f"an MCP {PROTOCOL_VERSION} Streamable HTTP endpoint.",
            )
        raise MCPTransportError(
            "http_status", f"MCP server at {where} returned HTTP {status}"
        )

    def _iter_chunks(self, response: Any, deadline: float) -> Iterator[bytes]:
        """The body as it arrives, until *deadline*."""
        for chunk in response.iter_bytes():
            if time.monotonic() >= deadline:
                raise self._timeout_error()
            yield chunk

    def _read_body(self, response: Any, deadline: float) -> bytes:
        chunks: list[bytes] = []
        size = 0
        for chunk in self._iter_chunks(response, deadline):
            size += len(chunk)
            if size > self._max_message_bytes:
                raise self._size_error("a response")
            chunks.append(chunk)
        return b"".join(chunks)

    def _parse_json(self, body: bytes) -> Any:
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

    def _iter_sse_lines(self, response: Any, deadline: float) -> Iterator[str]:
        """The stream's lines, which end in LF, CRLF or CR as SSE defines."""
        utf8 = codecs.getincrementaldecoder("utf-8")("replace")
        decoder = io.IncrementalNewlineDecoder(utf8, translate=True)
        parts: list[str] = []
        size = 0
        for chunk in self._iter_chunks(response, deadline):
            first, *lines = decoder.decode(chunk).split("\n")
            parts.append(first)
            size += len(first)
            for line in lines:
                yield "".join(parts)
                parts = [line]
                size = len(line)
            if size > self._max_message_bytes:
                raise self._size_error("an event stream")
        yield "".join(parts)

    def _iter_sse_messages(self, response: Any, deadline: float) -> Iterator[Any]:
        """Yield each SSE event's ``data`` payload, parsed as JSON."""
        data_lines: list[str] = []
        size = 0
        for line in self._iter_sse_lines(response, deadline):
            size += len(line) + 1
            if size > self._max_message_bytes:
                raise self._size_error("an event stream")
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

    def _error_answer(
        self, response: Any, request_id: Any, deadline: float
    ) -> MCPResponse | None:
        """A JSON-RPC error carried by an HTTP 400/404 answer, if there is one."""
        content_type = response.headers.get("content-type", "").lower()
        if "application/json" not in content_type:
            return None
        try:
            message = json.loads(self._read_body(response, deadline))
        except (MCPTransportError, ValueError, UnicodeDecodeError):
            return None
        if (
            response_kind(message) == "response"
            and "error" in message
            and message.get("id") in (request_id, None)
        ):
            return MCPResponse(error=message["error"], id=request_id)
        return None

    def _exchange(self, request: MCPRequest, wait: float) -> MCPResponse:
        """POST *request* and wait at most *wait* seconds for its response.

        httpx limits each read and not the whole exchange, so the POST runs on
        its own thread. Past the deadline that thread closes the stream, which
        cancels the request, at the next data or when its read times out.
        """
        answer: Future[MCPResponse] = Future()
        deadline = time.monotonic() + wait

        def run() -> None:
            try:
                answer.set_result(self._post(request, wait, deadline))
            except BaseException as exc:
                answer.set_exception(exc)

        threading.Thread(target=run, name="alp-mcp-post", daemon=True).start()
        try:
            return answer.result(timeout=wait)
        except TimeoutError:
            raise self._timeout_error() from None

    def _post(self, request: MCPRequest, wait: float, deadline: float) -> MCPResponse:
        import httpx

        try:
            with self._client.stream(
                "POST",
                self._url,
                content=request.to_json().encode("utf-8"),
                headers=self._build_headers(request),
                timeout=self._timeout(wait),
            ) as response:
                status = response.status_code
                if status in (400, 404):
                    answer = self._error_answer(response, request.id, deadline)
                    if answer is not None:
                        return answer
                if not 200 <= status < 300:
                    self._check_status(response)
                content_type = response.headers.get("content-type", "").lower()
                if "text/event-stream" in content_type:
                    for message in self._iter_sse_messages(response, deadline):
                        if _is_response_to(message, request.id):
                            return MCPResponse.from_dict(message)
                    raise MCPTransportError(
                        "protocol",
                        f"MCP server at {self._safe_url()} closed the event "
                        "stream without answering the request",
                    )
                if "application/json" not in content_type:
                    raise MCPTransportError(
                        "protocol",
                        f"MCP server at {self._safe_url()} answered with an "
                        "unexpected content type",
                    )
                message = self._parse_json(self._read_body(response, deadline))
                if _is_response_to(message, request.id):
                    return MCPResponse.from_dict(message)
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
            raise self._timeout_error() from exc
        except httpx.HTTPError as exc:
            raise MCPTransportError(
                "connect_failed",
                f"Network error talking to MCP server at {self._safe_url()}: "
                f"{type(exc).__name__}",
            ) from exc

    def send(self, request: MCPRequest, *, timeout: float | None = None) -> MCPResponse:
        """POST one request and return its response."""
        with self._lock:
            if self._client.is_closed:
                raise MCPTransportError("closed", "MCP transport is closed")
            wait = self._request_timeout if timeout is None else timeout
            return self._exchange(request, wait)

    def close(self) -> None:
        """Close the HTTP client; an open response stream is cancelled."""
        if not self._client.is_closed:
            self._client.close()


__all__ = [
    "DEFAULT_MAX_MESSAGE_BYTES",
    "InProcessTransport",
    "MCPTransport",
    "StdioTransport",
    "StreamableHTTPTransport",
    "default_stdio_environment",
    "encode_header_value",
]

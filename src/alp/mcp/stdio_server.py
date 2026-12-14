"""The stdio binding of ALP's MCP server (``alp mcp serve --transport stdio``).

Newline-delimited UTF-8 JSON-RPC on standard input and output:

* stdout carries only MCP messages. :func:`protect_stdout` moves the
  process's file descriptor 1 onto stderr before configuration and tools
  load, so a stray ``print``, a library banner or a child process cannot
  corrupt the stream; protocol messages go to a private duplicate of the
  original stdout.
* Lines are bounded (:data:`MAX_LINE_BYTES`); a longer line, invalid UTF-8
  or invalid JSON gets an id-less error and the server keeps reading.
* Requests run on a small worker pool, at most :data:`MAX_IN_FLIGHT` at a
  time; writes are serialized so responses never interleave.
* ``notifications/cancelled`` marks the request's run as cancelled: a call
  that has not started does not start, and a cancelled request gets no
  response. A tool already running cannot be interrupted (Python cannot stop
  a thread); its outcome stands and is simply not reported.
* The server never writes requests. End of input is the shutdown signal:
  the server stops reading, gives running calls :data:`SHUTDOWN_GRACE_SECONDS`
  to finish, then exits.
"""

from __future__ import annotations

import json
import logging
import os
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import IO, Any

from alp.core.run_context import RunContext
from alp.mcp.protocol import (
    INTERNAL_ERROR,
    INVALID_REQUEST,
    PARSE_ERROR,
    MCPResponse,
    is_request_id,
    response_kind,
)
from alp.mcp.server import MCPServer

logger = logging.getLogger(__name__)

MAX_LINE_BYTES = 4 * 1024 * 1024
MAX_IN_FLIGHT = 16
WORKERS = 4
SHUTDOWN_GRACE_SECONDS = 10.0


class StdioServer:
    """Serve one :class:`MCPServer` over a pair of byte streams."""

    def __init__(
        self,
        server: MCPServer,
        reader: IO[bytes],
        writer: IO[bytes],
        *,
        max_line_bytes: int = MAX_LINE_BYTES,
        workers: int = WORKERS,
        max_in_flight: int = MAX_IN_FLIGHT,
    ) -> None:
        self._server = server
        self._reader = reader
        self._writer = writer
        self._max_line_bytes = max_line_bytes
        self._max_in_flight = max_in_flight
        self._pool = ThreadPoolExecutor(
            max_workers=workers, thread_name_prefix="alp-mcp-stdio"
        )
        self._write_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._in_flight: dict[int | str, RunContext] = {}
        self._idle = threading.Condition(self._state_lock)
        self._broken = threading.Event()

    # -- output ---------------------------------------------------------

    def _write(self, response: MCPResponse) -> None:
        data = response.to_json().encode("utf-8") + b"\n"
        with self._write_lock:
            if self._broken.is_set():
                return
            try:
                self._writer.write(data)
                self._writer.flush()
            except (BrokenPipeError, OSError, ValueError):
                # The client went away: stop reading and let calls drain.
                self._broken.set()

    def _error(self, request_id: Any, code: int, message: str) -> None:
        self._write(
            MCPResponse.error_response(
                request_id if is_request_id(request_id) else None, code, message
            )
        )

    # -- input ----------------------------------------------------------

    def _read_line(self) -> bytes | None:
        """The next line, ``b""`` for an oversized one, ``None`` at EOF."""
        line = self._reader.readline(self._max_line_bytes + 1)
        if not line:
            return None
        if len(line) > self._max_line_bytes and not line.endswith(b"\n"):
            # Discard the rest of the oversized line.
            while True:
                rest = self._reader.readline(self._max_line_bytes)
                if not rest or rest.endswith(b"\n"):
                    break
            return b""
        return line

    def serve(self) -> int:
        """Read and answer messages until end of input. Returns 0."""
        try:
            while not self._broken.is_set():
                line = self._read_line()
                if line is None:
                    break
                if line == b"":
                    self._error(None, INVALID_REQUEST, "Message too large")
                    continue
                self._handle_line(line)
        except (OSError, ValueError):
            logger.debug("MCP stdio input closed", exc_info=True)
        finally:
            self._drain()
        return 0

    def _handle_line(self, line: bytes) -> None:
        try:
            text = line.decode("utf-8").strip()
        except UnicodeDecodeError:
            self._error(None, PARSE_ERROR, "Parse error: input is not UTF-8")
            return
        if not text:
            return
        try:
            message = json.loads(text)
        except ValueError:
            self._error(None, PARSE_ERROR, "Parse error")
            return
        kind = response_kind(message)
        if kind == "notification":
            self._notification(message)
            return
        if kind == "response":
            logger.debug("Ignoring a JSON-RPC response from the MCP client")
            return
        if kind == "invalid":
            request_id = message.get("id") if isinstance(message, dict) else None
            self._error(request_id, INVALID_REQUEST, "Invalid Request")
            return
        self._request(message)

    def _notification(self, message: dict[str, Any]) -> None:
        if message["method"] != "notifications/cancelled":
            return  # No other client notification exists; ignore it.
        params = message.get("params")
        request_id = params.get("requestId") if isinstance(params, dict) else None
        if not is_request_id(request_id):
            return  # Invalid cancellations are ignored.
        with self._state_lock:
            run = self._in_flight.get(request_id)
        if run is not None:
            run.cancel("cancelled by the MCP client")

    def _request(self, message: dict[str, Any]) -> None:
        request_id = message["id"]
        rejection = self._server.check_request(message)
        if rejection is not None:
            self._write(rejection.response)
            return
        run = self._server.new_run()
        with self._state_lock:
            if request_id in self._in_flight:
                busy = "Invalid Request: a request with this id is still running"
                code = INVALID_REQUEST
            elif len(self._in_flight) >= self._max_in_flight:
                busy = "Server is busy; retry later"
                code = INTERNAL_ERROR
            else:
                busy = ""
                self._in_flight[request_id] = run
        if busy:
            self._error(request_id, code, busy)
            return
        self._pool.submit(self._run, message, run)

    def _run(self, message: dict[str, Any], run: RunContext) -> None:
        request_id = message["id"]
        try:
            response = self._server.dispatch(message, run=run)
            if not run.cancelled:
                self._write(response)
        except Exception:
            logger.exception("MCP stdio request failed")
            if not run.cancelled:
                self._error(request_id, INTERNAL_ERROR, "Internal error")
        finally:
            with self._state_lock:
                self._in_flight.pop(request_id, None)
                self._idle.notify_all()

    def _drain(self) -> None:
        with self._state_lock:
            self._idle.wait_for(
                lambda: not self._in_flight, timeout=SHUTDOWN_GRACE_SECONDS
            )
            for run in self._in_flight.values():
                run.cancel("the MCP client disconnected")
        self._pool.shutdown(wait=False, cancel_futures=True)


def protect_stdout() -> IO[bytes]:
    """Reserve stdout for protocol messages; return the stream to write them to.

    Duplicates file descriptor 1, then points descriptor 1 (and
    ``sys.stdout``) at stderr, so anything else this process or its children
    print lands on stderr. Call it before loading configuration or tools.
    """
    sys.stdout.flush()
    protocol_fd = os.dup(sys.stdout.fileno())
    os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
    sys.stdout = sys.stderr
    return os.fdopen(protocol_fd, "wb")


def serve_stdio(server: MCPServer, writer: IO[bytes]) -> int:
    """Serve *server* on standard input, writing to *writer*.

    *writer* comes from :func:`protect_stdout`.
    """
    try:
        return StdioServer(server, sys.stdin.buffer, writer).serve()
    finally:
        try:
            writer.close()
        except OSError:
            pass


__all__ = [
    "MAX_IN_FLIGHT",
    "MAX_LINE_BYTES",
    "StdioServer",
    "protect_stdout",
    "serve_stdio",
]

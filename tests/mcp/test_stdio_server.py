"""The stdio binding of ALP's MCP server (``alp.mcp.stdio_server``)."""

from __future__ import annotations

import io
import json
import os
import threading
import time

from alp.core.types import ToolResult
from alp.mcp.protocol import (
    META_CLIENT_CAPABILITIES,
    META_PROTOCOL_VERSION,
    PROTOCOL_VERSION,
)
from alp.mcp.server import MCPServer
from alp.mcp.stdio_server import StdioServer
from alp.tools._stubs import BaseTool, ToolSpec
from alp.tools.calculator import CalculatorTool
from alp.tools.think import ThinkTool

META = {META_PROTOCOL_VERSION: PROTOCOL_VERSION, META_CLIENT_CAPABILITIES: {}}


def _line(method: str, params: dict | None = None, id=1) -> bytes:
    body = {
        "jsonrpc": "2.0",
        "id": id,
        "method": method,
        "params": {**(params or {}), "_meta": META},
    }
    return (json.dumps(body) + "\n").encode()


def _serve(data: bytes, server: MCPServer | None = None, **kwargs) -> list[dict]:
    out = io.BytesIO()
    server = server or MCPServer([CalculatorTool(), ThinkTool()])
    assert StdioServer(server, io.BytesIO(data), out, **kwargs).serve() == 0
    return [json.loads(line) for line in out.getvalue().splitlines()]


class _GateTool(BaseTool):
    """Blocks until released; records whether it ran."""

    tool_id = "gate"

    def __init__(self) -> None:
        self.started = threading.Event()
        self.release = threading.Event()
        self.runs = 0

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="gate",
            description="test",
            parameters={"type": "object", "properties": {}},
        )

    def execute(self, **params) -> ToolResult:
        self.runs += 1
        self.started.set()
        self.release.wait(timeout=10)
        return ToolResult(tool_name="gate", content="done", success=True)


class TestFraming:
    def test_requests_get_one_line_responses(self):
        replies = _serve(
            _line("server/discover", id=1)
            + _line("tools/list", id=2)
            + _line(
                "tools/call",
                {"name": "calculator", "arguments": {"expression": "6*7"}},
                id=3,
            )
        )
        by_id = {r["id"]: r for r in replies}
        assert by_id[1]["result"]["supportedVersions"] == [PROTOCOL_VERSION]
        assert [t["name"] for t in by_id[2]["result"]["tools"]] == [
            "calculator",
            "think",
        ]
        assert by_id[3]["result"]["content"][0]["text"] == "42.0"

    def test_blank_lines_are_ignored(self):
        assert _serve(b"\n\r\n" + _line("tools/list"))[0]["id"] == 1

    def test_parse_error_has_null_id_and_reading_continues(self):
        replies = _serve(b"{not json\n" + _line("tools/list", id=5))
        assert replies[0] == {
            "jsonrpc": "2.0",
            "error": {"code": -32700, "message": "Parse error"},
        }
        assert replies[1]["id"] == 5

    def test_invalid_utf8(self):
        (reply,) = _serve(b"\xff\xfe\n")
        assert reply["error"]["code"] == -32700

    def test_oversized_line(self):
        big = b'{"pad":"' + b"x" * 1000 + b'"}\n'
        replies = _serve(big + _line("tools/list", id=2), max_line_bytes=400)
        assert replies[0]["error"] == {"code": -32600, "message": "Message too large"}
        assert "id" not in replies[0]
        assert replies[1]["id"] == 2

    def test_batches_and_bad_ids_are_invalid(self):
        replies = _serve(
            b"[]\n" + b'{"jsonrpc":"2.0","id":true,"method":"tools/list"}\n'
        )
        assert [r["error"]["code"] for r in replies] == [-32600, -32600]

    def test_notifications_and_responses_get_no_reply(self):
        data = (
            b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n'
            b'{"jsonrpc":"2.0","id":9,"result":{}}\n'
        )
        assert _serve(data) == []

    def test_legacy_initialize_is_answered_with_the_supported_revision(self):
        data = (
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {"protocolVersion": "2025-11-25", "capabilities": {}},
                }
            )
            + "\n"
        ).encode()
        (reply,) = _serve(data)
        assert reply["error"]["code"] == -32022
        assert reply["error"]["data"]["supported"] == [PROTOCOL_VERSION]

    def test_ping_without_meta_is_invalid_params(self):
        (reply,) = _serve(b'{"jsonrpc":"2.0","id":1,"method":"ping"}\n')
        assert reply["error"]["code"] == -32602

    def test_the_server_never_sends_requests(self):
        replies = _serve(_line("server/discover") + _line("tools/list", id=2))
        assert all("method" not in r for r in replies)


class TestConcurrencyAndCancellation:
    def _pipe_server(self, tool: BaseTool, **kwargs):
        read_fd, write_fd = os.pipe()
        reader = os.fdopen(read_fd, "rb")
        writer = os.fdopen(write_fd, "wb")
        out = io.BytesIO()
        server = StdioServer(MCPServer([tool]), reader, out, **kwargs)
        thread = threading.Thread(target=server.serve, daemon=True)
        thread.start()
        return writer, out, thread

    def test_cancelled_request_gets_no_response(self):
        tool = _GateTool()
        writer, out, thread = self._pipe_server(tool)
        writer.write(_line("tools/call", {"name": "gate"}, id=7))
        writer.flush()
        assert tool.started.wait(timeout=5)
        writer.write(
            b'{"jsonrpc":"2.0","method":"notifications/cancelled",'
            b'"params":{"requestId":7,"reason":"user"}}\n'
        )
        writer.flush()
        time.sleep(0.1)
        tool.release.set()
        writer.close()
        thread.join(timeout=15)
        assert not thread.is_alive()
        assert out.getvalue() == b""

    def test_duplicate_in_flight_id_is_rejected(self):
        tool = _GateTool()
        writer, out, thread = self._pipe_server(tool)
        writer.write(_line("tools/call", {"name": "gate"}, id=1))
        writer.flush()
        assert tool.started.wait(timeout=5)
        writer.write(_line("tools/call", {"name": "gate"}, id=1))
        writer.flush()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not out.getvalue():
            time.sleep(0.02)
        first = json.loads(out.getvalue().splitlines()[0])
        assert first["error"]["code"] == -32600
        tool.release.set()
        writer.close()
        thread.join(timeout=15)
        assert tool.runs == 1

    def test_busy_server_rejects_beyond_the_limit(self):
        tool = _GateTool()
        writer, out, thread = self._pipe_server(tool, max_in_flight=1)
        writer.write(_line("tools/call", {"name": "gate"}, id=1))
        writer.flush()
        assert tool.started.wait(timeout=5)
        writer.write(_line("tools/list", id=2))
        writer.flush()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not out.getvalue():
            time.sleep(0.02)
        busy = json.loads(out.getvalue().splitlines()[0])
        assert busy["id"] == 2
        assert busy["error"]["code"] == -32603
        tool.release.set()
        writer.close()
        thread.join(timeout=15)

    def test_eof_waits_for_running_calls(self):
        tool = _GateTool()
        writer, out, thread = self._pipe_server(tool)
        writer.write(_line("tools/call", {"name": "gate"}, id=3))
        writer.flush()
        assert tool.started.wait(timeout=5)
        writer.close()  # EOF while the call runs
        time.sleep(0.1)
        assert thread.is_alive()
        tool.release.set()
        thread.join(timeout=15)
        (reply,) = [json.loads(x) for x in out.getvalue().splitlines()]
        assert reply["id"] == 3
        assert reply["result"]["content"][0]["text"] == "done"

    def test_broken_output_stops_the_server(self):
        class _Broken(io.BytesIO):
            def write(self, data):
                raise BrokenPipeError

        server = StdioServer(
            MCPServer([ThinkTool()]),
            io.BytesIO(_line("tools/list") * 3),
            _Broken(),
        )
        assert server.serve() == 0

"""MCP 2026-07-28 on the wire, in both directions and over both transports.

Four cells, each with an independent peer that shares no code with ALP's
MCP implementation (standard library only):

========================  =============================================
Inbound stdio             stdlib client -> ``alp mcp serve``
Inbound Streamable HTTP   stdlib client -> ``alp mcp serve`` (HTTP)
Outbound stdio            ALP ``MCPClient`` -> ``fake_mcp_server.py``
Outbound Streamable HTTP  ALP ``MCPClient`` -> stdlib ``http.server``
========================  =============================================

The inbound cells start the real console entry point as a subprocess, from a
working directory outside the checkout, with an isolated ALP home.
"""

from __future__ import annotations

import http.client
import json
import os
import re
import select
import signal
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from alp.mcp.client import MCPClient
from alp.mcp.transport import StdioTransport, StreamableHTTPTransport

PROTOCOL = "2026-07-28"
META = {
    "io.modelcontextprotocol/protocolVersion": PROTOCOL,
    "io.modelcontextprotocol/clientCapabilities": {},
    "io.modelcontextprotocol/clientInfo": {"name": "matrix-peer", "version": "0"},
}
FAKE_SERVER = str(Path(__file__).with_name("fake_mcp_server.py"))
ACCEPT = "application/json, text/event-stream"


def _alp_command() -> list[str]:
    script = Path(sys.executable).parent / "alp"
    if script.exists():
        return [str(script)]
    return [sys.executable, "-c", "from alp.cli import main; main()"]


@pytest.fixture
def isolated(tmp_path):
    """A working directory and environment outside the checkout."""
    workdir = tmp_path / "elsewhere"
    workdir.mkdir()
    config = tmp_path / "config.toml"
    config.write_text("", encoding="utf-8")
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("ALP_", "MCP_"))
    }
    env.update(
        ALP_HOME=str(tmp_path / "home"),
        ALP_CONFIG=str(config),
        PYTHONUNBUFFERED="1",
        LANGUAGE="en",
    )
    return workdir, env


def _request(method: str, params: dict | None = None, id: int = 1) -> dict:
    return {
        "jsonrpc": "2.0",
        "id": id,
        "method": method,
        "params": {**(params or {}), "_meta": META},
    }


# ── Inbound stdio ───────────────────────────────────────────────────


class _StdioPeer:
    def __init__(self, workdir: Path, env: dict[str, str], *args: str) -> None:
        self.proc = subprocess.Popen(
            [*_alp_command(), "mcp", "serve", *args],
            cwd=workdir,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

    def send(self, message) -> None:
        raw = message if isinstance(message, bytes) else json.dumps(message).encode()
        self.proc.stdin.write(raw + b"\n")
        self.proc.stdin.flush()

    def read(self, timeout: float = 60.0) -> dict:
        ready, _, _ = select.select([self.proc.stdout], [], [], timeout)
        assert ready, "no response from alp mcp serve"
        line = self.proc.stdout.readline()
        assert line.endswith(b"\n")
        return json.loads(line)

    def exchange(self, message, timeout: float = 60.0) -> dict:
        self.send(message)
        return self.read(timeout)


def test_inbound_stdio_with_an_independent_client(isolated):
    workdir, env = isolated
    peer = _StdioPeer(workdir, env)
    try:
        discover = peer.exchange(_request("server/discover", id=1))
        assert discover["id"] == 1
        result = discover["result"]
        assert result["resultType"] == "complete"
        assert result["supportedVersions"] == [PROTOCOL]
        assert result["capabilities"] == {"tools": {}}
        info = result["_meta"]["io.modelcontextprotocol/serverInfo"]
        assert info["name"] == "alp"
        assert info["title"] == "ALP Tool Server"

        # A host probes, then keeps the server: it must still be running.
        time.sleep(3.5)
        assert peer.proc.poll() is None

        listed = peer.exchange(_request("tools/list", id=2))["result"]
        assert [t["name"] for t in listed["tools"]] == ["calculator", "think"]
        assert listed["ttlMs"] > 0 and listed["cacheScope"] in {"public", "private"}

        called = peer.exchange(
            _request(
                "tools/call",
                {"name": "calculator", "arguments": {"expression": "6*7"}},
                id="call-3",
            )
        )
        assert called["id"] == "call-3"
        assert called["result"]["content"] == [{"type": "text", "text": "42.0"}]
        assert called["result"]["isError"] is False

        bad_args = peer.exchange(
            _request(
                "tools/call", {"name": "calculator", "arguments": {"expression": 1}}, 4
            )
        )
        assert bad_args["result"]["isError"] is True

        legacy = peer.exchange(
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-11-25",
                    "capabilities": {},
                    "clientInfo": {"name": "old", "version": "1"},
                },
            }
        )
        assert legacy["error"]["code"] == -32022
        assert legacy["error"]["data"]["supported"] == [PROTOCOL]

        no_meta = peer.exchange({"jsonrpc": "2.0", "id": 6, "method": "tools/list"})
        assert no_meta["error"]["code"] == -32602

        ping = peer.exchange(_request("ping", id=7))
        assert ping["error"]["code"] == -32601

        garbage = peer.exchange(b"not json")
        assert garbage == {
            "jsonrpc": "2.0",
            "error": {"code": -32700, "message": "Parse error"},
        }

        # A notification gets no answer; the next request is answered next.
        peer.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        assert peer.exchange(_request("tools/list", id=8))["id"] == 8
    finally:
        peer.proc.stdin.close()  # EOF is the shutdown signal
        code = peer.proc.wait(timeout=30)
        stdout_rest = peer.proc.stdout.read()
        stderr = peer.proc.stderr.read().decode(errors="replace")
    assert code == 0, stderr
    assert stdout_rest == b""  # nothing but protocol messages on stdout


# ── Inbound Streamable HTTP ─────────────────────────────────────────


def _http_post(port: int, body, headers: dict[str, str], path: str = "/mcp"):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    try:
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        conn.request("POST", path, body=data, headers=headers)
        response = conn.getresponse()
        return response.status, dict(response.getheaders()), response.read()
    finally:
        conn.close()


def _routing(method: str, name: str | None = None) -> dict[str, str]:
    headers = {
        "Content-Type": "application/json",
        "Accept": ACCEPT,
        "MCP-Protocol-Version": PROTOCOL,
        "Mcp-Method": method,
    }
    if name:
        headers["Mcp-Name"] = name
    return headers


def test_inbound_streamable_http_with_an_independent_client(isolated):
    pytest.importorskip("uvicorn")
    workdir, env = isolated
    proc = subprocess.Popen(
        [
            *_alp_command(),
            "mcp",
            "serve",
            "--transport",
            "streamable-http",
            "--port",
            "0",
        ],
        cwd=workdir,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        port = None
        deadline = time.monotonic() + 60
        seen = b""
        while time.monotonic() < deadline and port is None:
            ready, _, _ = select.select([proc.stderr], [], [], 1)
            if ready:
                line = proc.stderr.readline()
                seen += line
                match = re.search(rb"http://127\.0\.0\.1:(\d+)/mcp", line)
                if match:
                    port = int(match.group(1))
            assert proc.poll() is None, seen.decode(errors="replace")
        assert port, seen.decode(errors="replace")

        status, headers, body = _http_post(
            port, _request("server/discover"), _routing("server/discover")
        )
        assert status == 200
        assert "mcp-session-id" not in {k.lower() for k in headers}
        assert json.loads(body)["result"]["supportedVersions"] == [PROTOCOL]

        status, _, body = _http_post(
            port,
            _request(
                "tools/call", {"name": "think", "arguments": {"thought": "ok"}}, 2
            ),
            _routing("tools/call", "think"),
        )
        assert status == 200
        assert json.loads(body)["result"]["isError"] is False

        status, _, body = _http_post(
            port,
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "initialize",
                "params": {"protocolVersion": "2025-11-25", "capabilities": {}},
            },
            {"Content-Type": "application/json", "Accept": ACCEPT},
        )
        assert status == 400
        assert json.loads(body)["error"]["code"] == -32022

        status, _, body = _http_post(
            port, _request("tools/list", id=4), _routing("tools/call")
        )
        assert status == 400
        assert json.loads(body)["error"]["code"] == -32020

        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
        conn.request("GET", "/mcp", headers={"Accept": "text/event-stream"})
        assert conn.getresponse().status == 405
        conn.close()

        # The default HTTP exposure has no capability-bearing tools.
        status, _, body = _http_post(
            port, _request("tools/list", id=5), _routing("tools/list")
        )
        assert [t["name"] for t in json.loads(body)["result"]["tools"]] == [
            "calculator",
            "think",
        ]
    finally:
        proc.send_signal(signal.SIGINT)
        try:
            proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
    assert proc.stdout.read() == b""


# ── Outbound stdio ──────────────────────────────────────────────────


def test_outbound_stdio_against_an_independent_server(tmp_path):
    wire = tmp_path / "wire.jsonl"
    transport = StdioTransport(
        [sys.executable, FAKE_SERVER],
        env={
            "FAKE_MCP_NAME": "peer",
            "FAKE_MCP_TOOLS": "echo",
            "FAKE_MCP_WIRE": str(wire),
        },
    )
    with MCPClient(transport) as client:
        discovered = client.discover()
        assert discovered["supportedVersions"] == [PROTOCOL]
        assert client.server_info["name"] == "peer"
        (tool,) = client.list_tools()
        assert tool.name == "echo"
        result = client.call_tool("echo", {"text": "héllo"})
        assert result["content"][0]["text"] == "peer:echo:héllo"

    lines = wire.read_text(encoding="utf-8").splitlines()
    sent = [json.loads(line) for line in lines]
    assert [m["method"] for m in sent] == [
        "server/discover",
        "tools/list",
        "tools/call",
    ]
    for message in sent:
        assert message["jsonrpc"] == "2.0"
        assert isinstance(message["id"], int)
        meta = message["params"]["_meta"]
        assert meta["io.modelcontextprotocol/protocolVersion"] == PROTOCOL
        assert meta["io.modelcontextprotocol/clientCapabilities"] == {}
        assert meta["io.modelcontextprotocol/clientInfo"]["name"] == "alp"
    assert all("\n" not in line for line in lines)


def test_outbound_stdio_refuses_a_legacy_server(tmp_path):
    from alp.mcp.protocol import MCPTransportError

    wire = tmp_path / "wire.jsonl"
    transport = StdioTransport(
        [sys.executable, FAKE_SERVER],
        env={"FAKE_MCP_LEGACY": "1", "FAKE_MCP_WIRE": str(wire)},
    )
    with MCPClient(transport) as client:
        with pytest.raises(MCPTransportError) as exc_info:
            client.discover()
    assert exc_info.value.code == "unsupported_protocol"
    methods = [json.loads(x)["method"] for x in wire.read_text().splitlines()]
    assert methods == ["server/discover"]  # never falls back to initialize


# ── Outbound Streamable HTTP ────────────────────────────────────────


class _PeerHandler(BaseHTTPRequestHandler):
    """A minimal MCP 2026-07-28 Streamable HTTP server (stdlib only)."""

    records: list[tuple[str, dict[str, str], bytes]] = []

    def log_message(self, *args) -> None:  # quiet
        pass

    def _reply(self, status: int, payload: dict | None) -> None:
        body = json.dumps(payload).encode() if payload is not None else b""
        self.send_response(status)
        if payload is not None:
            self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        self.records.append(("GET", dict(self.headers), b""))
        self._reply(405, None)

    do_DELETE = do_GET

    def do_POST(self) -> None:
        raw = self.rfile.read(int(self.headers["Content-Length"]))
        self.records.append(("POST", dict(self.headers), raw))
        message = json.loads(raw)
        meta = message["params"]["_meta"]
        if (
            self.headers.get("MCP-Protocol-Version")
            != meta.get("io.modelcontextprotocol/protocolVersion")
            or self.headers.get("Mcp-Method") != message["method"]
        ):
            self._reply(
                400,
                {
                    "jsonrpc": "2.0",
                    "id": message["id"],
                    "error": {"code": -32020, "message": "Header mismatch"},
                },
            )
            return
        info = {
            "io.modelcontextprotocol/serverInfo": {"name": "http-peer", "version": "1"}
        }
        method = message["method"]
        if method == "server/discover":
            result = {
                "supportedVersions": [PROTOCOL],
                "capabilities": {"tools": {}},
                "ttlMs": 60000,
                "cacheScope": "public",
            }
        elif method == "tools/list":
            result = {
                "tools": [
                    {
                        "name": "lookup",
                        "inputSchema": {
                            "type": "object",
                            "properties": {
                                "region": {"type": "string", "x-mcp-header": "Region"}
                            },
                        },
                    }
                ],
                "ttlMs": 60000,
                "cacheScope": "public",
            }
        elif method == "tools/call":
            region = self.headers.get("Mcp-Param-Region", "")
            result = {"content": [{"type": "text", "text": f"region={region}"}]}
        else:
            self._reply(
                404,
                {
                    "jsonrpc": "2.0",
                    "id": message["id"],
                    "error": {"code": -32601, "message": "Method not found"},
                },
            )
            return
        self._reply(
            200,
            {
                "jsonrpc": "2.0",
                "id": message["id"],
                "result": {"resultType": "complete", **result, "_meta": info},
            },
        )


def test_outbound_streamable_http_against_an_independent_server():
    _PeerHandler.records = []
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _PeerHandler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{httpd.server_address[1]}/mcp"
    try:
        with MCPClient(StreamableHTTPTransport(url)) as client:
            client.discover()
            assert client.server_info["name"] == "http-peer"
            (tool,) = client.list_tools()
            assert tool.name == "lookup"
            result = client.call_tool("lookup", {"region": "eu-west"})
            assert result["content"][0]["text"] == "region=eu-west"
    finally:
        httpd.shutdown()
        httpd.server_close()

    records = _PeerHandler.records
    assert [r[0] for r in records] == ["POST", "POST", "POST"]
    methods = [json.loads(r[2])["method"] for r in records]
    assert methods == ["server/discover", "tools/list", "tools/call"]
    for _verb, headers, raw in records:
        lower = {k.lower(): v for k, v in headers.items()}
        assert lower["mcp-protocol-version"] == PROTOCOL
        assert lower["accept"] == ACCEPT
        assert lower["content-type"] == "application/json"
        assert "mcp-session-id" not in lower
        assert (
            json.loads(raw)["params"]["_meta"]["io.modelcontextprotocol/clientInfo"][
                "name"
            ]
            == "alp"
        )
    call_headers = {k.lower(): v for k, v in records[2][1].items()}
    assert call_headers["mcp-name"] == "lookup"
    assert call_headers["mcp-param-region"] == "eu-west"

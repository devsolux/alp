"""``alp_rust.McpServer`` speaks the same single MCP revision as the Python server."""

from __future__ import annotations

import json

import pytest

from alp.mcp import identity
from alp.mcp.protocol import (
    META_CLIENT_CAPABILITIES,
    META_PROTOCOL_VERSION,
    META_SERVER_INFO,
    METHOD_NOT_FOUND,
    PROTOCOL_VERSION,
    UNSUPPORTED_PROTOCOL_VERSION,
)

alp_rust = pytest.importorskip("alp_rust")


def _server():
    return alp_rust.McpServer(alp_rust.ToolExecutor())


def _ask(method: str, version: str = PROTOCOL_VERSION, **params) -> dict:
    params["_meta"] = {META_PROTOCOL_VERSION: version, META_CLIENT_CAPABILITIES: {}}
    message = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    reply = _server().handle_json(json.dumps(message))
    assert reply is not None
    return json.loads(reply)


def test_discover_matches_the_python_server():
    result = _ask("server/discover")["result"]
    assert result["supportedVersions"] == [PROTOCOL_VERSION]
    assert result["capabilities"] == {"tools": {}}
    assert result["resultType"] == "complete"
    info = result["_meta"][META_SERVER_INFO]
    expected = identity.server_info()
    for key in ("name", "title", "description", "websiteUrl", "icons"):
        assert info[key] == expected[key]


@pytest.mark.parametrize("version", ["2025-11-25", "2025-06-18", "2024-11-05"])
def test_older_revisions_are_rejected(version):
    error = _ask("tools/list", version=version)["error"]
    assert error["code"] == UNSUPPORTED_PROTOCOL_VERSION
    assert error["data"] == {"supported": [PROTOCOL_VERSION], "requested": version}


def test_initialize_and_ping_are_refused():
    message = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {"protocolVersion": "2025-11-25", "capabilities": {}},
    }
    error = json.loads(_server().handle_json(json.dumps(message)))["error"]
    assert error["code"] == UNSUPPORTED_PROTOCOL_VERSION
    assert _ask("ping")["error"]["code"] == METHOD_NOT_FOUND


def test_notification_gets_no_reply():
    message = {"jsonrpc": "2.0", "method": "notifications/initialized"}
    assert _server().handle_json(json.dumps(message)) is None

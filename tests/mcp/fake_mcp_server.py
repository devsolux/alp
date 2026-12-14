"""A minimal, independent stdio MCP 2026-07-28 server for tests.

It uses only the standard library and imports nothing from ``alp``, so tests
that drive ALP's client against it check ALP against a separately written
peer rather than against ALP's own server code.

Run as ``python fake_mcp_server.py``. Behaviour is set through environment
variables so tests can start several distinct servers:

``FAKE_MCP_NAME``       server name reported in ``serverInfo`` (default "fake")
``FAKE_MCP_TOOLS``      comma-separated tool names (default "echo")
``FAKE_MCP_PAGE_SIZE``  tools per ``tools/list`` page (default: all on one page)
``FAKE_MCP_PROTOCOL``   comma-separated ``supportedVersions`` to advertise
                        (default "2026-07-28"); requests for any other version
                        get ``-32022``
``FAKE_MCP_LEGACY``     when set, act as a pre-2026 server: answer only
                        ``initialize`` and reject every other method with
                        ``-32601``
``FAKE_MCP_EXIT``       ``init`` exits before answering ``server/discover``
``FAKE_MCP_TTL_MS``     ``ttlMs`` on ``server/discover`` and ``tools/list``
                        (default 300000)
``FAKE_MCP_SECRET``     when set, ``tools/call`` reports whether the env var
                        ``FAKE_MCP_SECRET_VALUE`` equals it
``FAKE_MCP_CALLS``      path of a file each ``tools/call`` appends a line to
``FAKE_MCP_WIRE``       path of a file every raw line read from stdin is
                        appended to, so tests can check the bytes ALP sent
``FAKE_MCP_DYNAMIC``    when set, calling the tool ``grow`` adds a tool
                        ``extra<n>``; clients see it on their next
                        ``tools/list`` (there is no list-changed push)

Every request must carry the 2026-07-28 ``_meta`` fields; a request without
them gets ``-32602``. Every tool answers ``<server>:<tool>:<text argument>``.
"""

from __future__ import annotations

import json
import os
import sys

PROTOCOL = "2026-07-28"
META_VERSION = "io.modelcontextprotocol/protocolVersion"
META_CAPS = "io.modelcontextprotocol/clientCapabilities"
META_SERVER_INFO = "io.modelcontextprotocol/serverInfo"


def _send(message: dict) -> None:
    sys.stdout.write(json.dumps(message) + "\n")
    sys.stdout.flush()


def _error(msg_id, code: int, message: str, data=None) -> None:
    error: dict = {"code": code, "message": message}
    if data is not None:
        error["data"] = data
    _send({"jsonrpc": "2.0", "id": msg_id, "error": error})


def main() -> None:
    name = os.environ.get("FAKE_MCP_NAME", "fake")
    tools = [t for t in os.environ.get("FAKE_MCP_TOOLS", "echo").split(",") if t]
    page_size = int(os.environ.get("FAKE_MCP_PAGE_SIZE", "0") or 0) or len(tools) or 1
    supported = [
        v for v in os.environ.get("FAKE_MCP_PROTOCOL", PROTOCOL).split(",") if v
    ]
    ttl_ms = int(os.environ.get("FAKE_MCP_TTL_MS", "300000"))
    calls_path = os.environ.get("FAKE_MCP_CALLS")
    wire_path = os.environ.get("FAKE_MCP_WIRE")
    legacy = bool(os.environ.get("FAKE_MCP_LEGACY"))
    server_meta = {META_SERVER_INFO: {"name": name, "version": "1.0.0"}}

    for raw in sys.stdin:
        if wire_path:
            with open(wire_path, "a", encoding="utf-8") as handle:
                handle.write(raw)
        line = raw.strip()
        if not line:
            continue
        message = json.loads(line)
        method = message.get("method")
        msg_id = message.get("id")
        params = message.get("params") or {}
        if msg_id is None:
            continue  # notification (for example notifications/cancelled)
        if legacy:
            if method == "initialize":
                _send(
                    {
                        "jsonrpc": "2.0",
                        "id": msg_id,
                        "result": {
                            "protocolVersion": "2025-11-25",
                            "capabilities": {"tools": {}},
                            "serverInfo": {"name": name, "version": "1.0.0"},
                        },
                    }
                )
            else:
                _error(msg_id, -32601, "Method not found")
            continue
        meta = params.get("_meta") if isinstance(params, dict) else None
        if not isinstance(meta, dict) or META_VERSION not in meta:
            _error(msg_id, -32602, "Missing protocol version in _meta")
            continue
        if not isinstance(meta.get(META_CAPS), dict):
            _error(msg_id, -32602, "Missing client capabilities in _meta")
            continue
        requested = meta[META_VERSION]
        if requested not in supported:
            _error(
                msg_id,
                -32022,
                "Unsupported protocol version",
                {"supported": supported, "requested": requested},
            )
            continue

        def reply(result: dict, *, _id=msg_id) -> None:
            body = {"resultType": "complete", **result, "_meta": server_meta}
            _send({"jsonrpc": "2.0", "id": _id, "result": body})

        if method == "server/discover":
            if os.environ.get("FAKE_MCP_EXIT") == "init":
                sys.exit(3)
            reply(
                {
                    "supportedVersions": supported,
                    "capabilities": {"tools": {}},
                    "ttlMs": ttl_ms,
                    "cacheScope": "public",
                }
            )
        elif method == "tools/list":
            start = int(params.get("cursor") or 0)
            page = tools[start : start + page_size]
            result: dict = {
                "tools": [
                    {
                        "name": tool,
                        "description": f"{tool} from {name}",
                        "inputSchema": {
                            "type": "object",
                            "properties": {"text": {"type": "string"}},
                        },
                    }
                    for tool in page
                ],
                "ttlMs": ttl_ms,
                "cacheScope": "public",
            }
            if start + page_size < len(tools):
                result["nextCursor"] = str(start + page_size)
            reply(result)
        elif method == "tools/call":
            tool = params.get("name")
            text = (params.get("arguments") or {}).get("text", "")
            if calls_path:
                with open(calls_path, "a", encoding="utf-8") as handle:
                    handle.write(f"{name}:{tool}\n")
            if tool not in tools:
                _error(msg_id, -32602, f"Unknown tool {tool}")
                continue
            if tool == "grow" and os.environ.get("FAKE_MCP_DYNAMIC"):
                tools.append(f"extra{len(tools)}")
                page_size = max(page_size, len(tools))
            secret = os.environ.get("FAKE_MCP_SECRET")
            if secret is not None:
                text = (
                    f"{text}|secret={os.environ.get('FAKE_MCP_SECRET_VALUE') == secret}"
                )
            reply(
                {
                    "content": [{"type": "text", "text": f"{name}:{tool}:{text}"}],
                    "isError": False,
                }
            )
        else:
            _error(msg_id, -32601, "Method not found")


if __name__ == "__main__":
    main()

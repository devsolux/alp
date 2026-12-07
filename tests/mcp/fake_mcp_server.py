"""A minimal stdio MCP server for tests.

Run as ``python fake_mcp_server.py``. Behaviour is set through environment
variables so tests can start several distinct servers:

``FAKE_MCP_NAME``       server name reported by ``initialize`` (default "fake")
``FAKE_MCP_TOOLS``      comma-separated tool names (default "echo")
``FAKE_MCP_PAGE_SIZE``  tools per ``tools/list`` page (default: all on one page)
``FAKE_MCP_PROTOCOL``   protocol version to answer with (default: the client's)
``FAKE_MCP_EXIT``       ``init`` exits before answering ``initialize``
``FAKE_MCP_SECRET``     when set, ``tools/call`` reports whether the env var
                        ``FAKE_MCP_SECRET_VALUE`` equals it
``FAKE_MCP_CALLS``      path of a file each ``tools/call`` appends a line to
``FAKE_MCP_DYNAMIC``    when set, calling the tool ``grow`` adds a tool
                        ``extra<n>`` and, after the call's answer, sends
                        ``notifications/tools/list_changed`` (so it arrives
                        while the client is idle)

Every tool answers ``<server>:<tool>:<text argument>``.
"""

from __future__ import annotations

import json
import os
import sys


def _send(message: dict) -> None:
    sys.stdout.write(json.dumps(message) + "\n")
    sys.stdout.flush()


def main() -> None:
    name = os.environ.get("FAKE_MCP_NAME", "fake")
    tools = [t for t in os.environ.get("FAKE_MCP_TOOLS", "echo").split(",") if t]
    page_size = int(os.environ.get("FAKE_MCP_PAGE_SIZE", "0") or 0) or len(tools) or 1
    calls_path = os.environ.get("FAKE_MCP_CALLS")

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        message = json.loads(line)
        method = message.get("method")
        msg_id = message.get("id")
        params = message.get("params") or {}
        if msg_id is None:
            continue  # notification
        if method == "initialize":
            if os.environ.get("FAKE_MCP_EXIT") == "init":
                sys.exit(3)
            version = os.environ.get("FAKE_MCP_PROTOCOL") or params.get(
                "protocolVersion", "2025-11-25"
            )
            _send(
                {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {
                        "protocolVersion": version,
                        "capabilities": {"tools": {"listChanged": True}},
                        "serverInfo": {"name": name, "version": "1.0.0"},
                    },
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
                ]
            }
            if start + page_size < len(tools):
                result["nextCursor"] = str(start + page_size)
            _send({"jsonrpc": "2.0", "id": msg_id, "result": result})
        elif method == "tools/call":
            tool = params.get("name")
            text = (params.get("arguments") or {}).get("text", "")
            if calls_path:
                with open(calls_path, "a", encoding="utf-8") as handle:
                    handle.write(f"{name}:{tool}\n")
            if tool not in tools:
                _send(
                    {
                        "jsonrpc": "2.0",
                        "id": msg_id,
                        "error": {"code": -32602, "message": f"Unknown tool {tool}"},
                    }
                )
                continue
            grew = tool == "grow" and bool(os.environ.get("FAKE_MCP_DYNAMIC"))
            if grew:
                tools.append(f"extra{len(tools)}")
                page_size = max(page_size, len(tools))
            secret = os.environ.get("FAKE_MCP_SECRET")
            if secret is not None:
                text = (
                    f"{text}|secret={os.environ.get('FAKE_MCP_SECRET_VALUE') == secret}"
                )
            _send(
                {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {
                        "content": [{"type": "text", "text": f"{name}:{tool}:{text}"}],
                        "isError": False,
                    },
                }
            )
            if grew:
                _send({"jsonrpc": "2.0", "method": "notifications/tools/list_changed"})
        elif method == "ping":
            _send({"jsonrpc": "2.0", "id": msg_id, "result": {}})
        else:
            _send(
                {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "error": {"code": -32601, "message": "Method not found"},
                }
            )


if __name__ == "__main__":
    main()

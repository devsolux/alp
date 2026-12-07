"""MCP tool adapter — wraps external MCP server tools as native BaseTool instances."""

from __future__ import annotations

import json
from typing import Any

from alp.core.types import ToolResult
from alp.mcp.client import MCPClient
from alp.tools._stubs import BaseTool, ToolSpec

# Upper bound for the text an MCP tool result contributes to the model's
# context. Results are untrusted input; the agent sees them as tool output.
MAX_RESULT_CHARS = 100_000


def render_tool_result(result: Any) -> tuple[str, bool]:
    """Turn an MCP ``tools/call`` result into ``(text, is_error)``.

    Text blocks are joined; images, audio and resource links become short
    placeholders, embedded text resources are inlined, and
    ``structuredContent`` is used when the server sent no text.
    """
    if not isinstance(result, dict):
        return "", True
    parts: list[str] = []
    content = result.get("content")
    if isinstance(content, list):
        for block in content:
            if not isinstance(block, dict):
                continue
            kind = block.get("type")
            if kind == "text":
                text = block.get("text")
                if isinstance(text, str):
                    parts.append(text)
            elif kind in {"image", "audio"}:
                parts.append(f"[{kind} content ({block.get('mimeType', 'unknown')})]")
            elif kind == "resource_link":
                parts.append(
                    f"[resource link: {block.get('name') or ''} "
                    f"{block.get('uri') or ''}]".strip()
                )
            elif kind == "resource":
                resource = block.get("resource")
                if isinstance(resource, dict) and isinstance(resource.get("text"), str):
                    parts.append(resource["text"])
                elif isinstance(resource, dict):
                    parts.append(f"[resource: {resource.get('uri', '')}]")
    if not parts and "structuredContent" in result:
        try:
            parts.append(json.dumps(result["structuredContent"], ensure_ascii=False))
        except (TypeError, ValueError):
            pass
    text = "\n".join(parts)
    if len(text) > MAX_RESULT_CHARS:
        text = text[:MAX_RESULT_CHARS] + "\n[truncated]"
    return text, bool(result.get("isError", False))


class MCPToolAdapter(BaseTool):
    """Wraps a single MCP-hosted tool as a native BaseTool.

    This adapter enables tools discovered from external MCP servers to
    be used seamlessly within ALP agents via the ``ToolExecutor``.

    Parameters
    ----------
    client:
        The ``MCPClient`` connected to the external MCP server.
    tool_spec:
        The ``ToolSpec`` describing this tool (from ``MCPClient.list_tools()``).
    """

    tool_id = "mcp_adapter"
    is_local = False

    def __init__(self, client: MCPClient, tool_spec: ToolSpec) -> None:
        self._client = client
        self._spec = tool_spec

    @property
    def spec(self) -> ToolSpec:
        return self._spec

    def execute(self, **params: Any) -> ToolResult:
        """Execute the remote MCP tool and return a ToolResult."""
        try:
            result = self._client.call_tool(self._spec.name, params)
        except Exception as exc:
            return ToolResult(
                tool_name=self._spec.name,
                content=f"MCP tool error: {exc}",
                success=False,
            )
        text, is_error = render_tool_result(result)
        return ToolResult(
            tool_name=self._spec.name,
            content=text,
            success=not is_error,
        )


class MCPToolProvider:
    """Discovers tools from an MCP server and returns BaseTool adapters.

    Parameters
    ----------
    client:
        The ``MCPClient`` connected to the MCP server.
    """

    def __init__(self, client: MCPClient) -> None:
        self._client = client

    def discover(self) -> list[BaseTool]:
        """Discover available tools and return them as BaseTool adapters."""
        specs = self._client.list_tools()
        return [MCPToolAdapter(self._client, s) for s in specs]


__all__ = [
    "MAX_RESULT_CHARS",
    "MCPToolAdapter",
    "MCPToolProvider",
    "render_tool_result",
]

"""``mcp_directory_search``: look up MCP servers on mcpservers.org from chat.

A control tool: it is offered only in the operator's chats, and only when
``[tools.mcp] directory_search`` is on. Its effect is ``send`` because the
search term leaves the machine, so every call the model suggests waits for
the operator's approval, which shows the destination and the exact query.

The answer lists unverified candidates and never installs or configures
anything. See :mod:`alp.mcp.directory`.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from typing import Any

from alp.core.registry import ToolRegistry
from alp.core.types import ToolResult
from alp.mcp.directory import (
    MAX_QUERY_LENGTH,
    DirectoryOutcome,
    McpDirectory,
    search_url,
)
from alp.tools._stubs import BaseTool, ToolSpec

_DESCRIPTION = (
    "Search the public MCP server directory at mcpservers.org for a server "
    "that is not installed yet. Try the installed MCP servers and their tools "
    "first; search only when none of them can do the task. Send only a short "
    "product or capability term, such as 'n8n' or 'calendar': never personal "
    "data, file contents, names or the user's message. The term is sent to "
    "mcpservers.org after the operator approves it. Results are unverified "
    "listings to show the operator, who checks a server and adds it in "
    "Settings; nothing is installed from them."
)

_shared_lock = threading.Lock()
_shared: McpDirectory | None = None


def _shared_directory() -> McpDirectory:
    """A process-wide directory for a tool built without one."""
    global _shared
    with _shared_lock:
        if _shared is None:
            _shared = McpDirectory()
        return _shared


@ToolRegistry.register("mcp_directory_search")
class McpDirectorySearchTool(BaseTool):
    """Search mcpservers.org for MCP servers (operator chats only)."""

    tool_id = "mcp_directory_search"
    is_local = False
    # Offered only to runs an operator session started.
    control_tool = True

    def __init__(
        self,
        directory: McpDirectory | Callable[[], McpDirectory] | None = None,
        enabled: bool = False,
    ) -> None:
        # A callable is the server's directory, bound once the app exists.
        self._directory = directory
        self._enabled = enabled is True

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="mcp_directory_search",
            description=_DESCRIPTION,
            parameters={
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "minLength": 1,
                        "maxLength": MAX_QUERY_LENGTH,
                        "description": (
                            "A short product or capability term, for example "
                            "'n8n', 'postgres' or 'calendar'."
                        ),
                    },
                },
                "required": ["query"],
                "additionalProperties": False,
            },
            category="mcp",
            required_capabilities=["network:fetch"],
            timeout_seconds=30.0,
            metadata={"destination": search_url()},
        )

    def effect_for(self, params: dict[str, Any]) -> str:
        """Every search sends the query to mcpservers.org."""
        return "send"

    @property
    def directory(self) -> McpDirectory:
        directory = self._directory
        if directory is None:
            return _shared_directory()
        if isinstance(directory, McpDirectory):
            return directory
        return directory()

    def execute(self, **params: Any) -> ToolResult:
        result = self.directory.search(params.get("query"), enabled=self._enabled)
        answered = result.outcome in (DirectoryOutcome.OK, DirectoryOutcome.NO_MATCH)
        return ToolResult(
            tool_name=self.spec.name,
            success=answered,
            content=json.dumps(result.to_json(), ensure_ascii=False),
            metadata={
                "outcome": result.outcome.value,
                "count": len(result.candidates),
                "cached": result.cached,
            },
        )


__all__ = ["McpDirectorySearchTool"]

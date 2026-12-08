"""Search and call tools that are too many to advertise one by one.

An agent can get the tools of every connected connector and every active MCP
server: often more than a model handles well, and more than some providers
accept in one request (OpenAI's limit is 128). When an agent's connector and
MCP tools exceed ``[tools] max_advertised_tools``, the resolver advertises
two tools in their place:

* ``find_tools`` returns the best matches for a query with their input
  schemas, so the model learns how to call them;
* ``call_tool`` runs one of them by name.

``call_tool`` is resolved by the ``ToolExecutor`` to the tool it names, and
that tool passes every check a directly advertised tool passes: capability
policy, effect classification and approval. An MCP tool still re-reads its
grant right before the call, and a connector tool still validates its
arguments.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Any

from alp.core.types import ToolResult
from alp.tools._stubs import BaseTool, ToolSpec

_WORD = re.compile(r"[a-z0-9]+")
_MAX_MATCHES = 20
_DEFAULT_MATCHES = 8
_MAX_CALL_TIMEOUT = 300.0


def _words(text: str) -> set[str]:
    return set(_WORD.findall(text.lower()))


def _group(tool: BaseTool) -> str:
    """The connector or MCP server a tool belongs to, for the overview."""
    metadata = tool.spec.metadata or {}
    if metadata.get("connector_id"):
        return str(metadata["connector_id"])
    if metadata.get("mcp_server_id"):
        return f"mcp:{metadata['mcp_server_id']}"
    return tool.spec.category or "other"


class FindToolsTool(BaseTool):
    """Find deferred tools by keywords; returns names and input schemas."""

    tool_id = "find_tools"

    def __init__(self, catalog: Mapping[str, BaseTool]) -> None:
        self._catalog = dict(catalog)

    @property
    def catalog(self) -> list[BaseTool]:
        """The deferred tools this one finds."""
        return list(self._catalog.values())

    @property
    def spec(self) -> ToolSpec:
        counts: dict[str, int] = {}
        for tool in self._catalog.values():
            group = _group(tool)
            counts[group] = counts.get(group, 0) + 1
        overview = ", ".join(
            f"{name} ({count})" for name, count in sorted(counts.items())
        )
        return ToolSpec(
            name=self.tool_id,
            description=(
                "Find tools to act on the user's connected services. "
                f"{len(self._catalog)} tools are available but not listed here; "
                "this returns the best "
                "matches for your keywords with their input schema. Run a match "
                f"with call_tool. Available groups: {overview}."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": (
                            "Keywords for what you want to do, e.g. 'create "
                            "reminder', 'gmail draft', 'sheets update values'."
                        ),
                    },
                    "limit": {
                        "type": "integer",
                        "description": (
                            f"Maximum matches (default {_DEFAULT_MATCHES}, at most "
                            f"{_MAX_MATCHES})."
                        ),
                    },
                },
                "required": ["query"],
            },
            category="tools",
            metadata={"readOnlyHint": True, "destructiveHint": False},
        )

    def execute(self, **params: Any) -> ToolResult:
        query = params.get("query")
        if not isinstance(query, str) or not query.strip():
            return ToolResult(
                tool_name=self.tool_id, content="'query' is required.", success=False
            )
        try:
            limit = int(params.get("limit") or _DEFAULT_MATCHES)
        except (TypeError, ValueError, OverflowError):
            limit = _DEFAULT_MATCHES
        limit = max(1, min(_MAX_MATCHES, limit))
        wanted = _words(query)
        scored: list[tuple[float, str]] = []
        for name, tool in self._catalog.items():
            spec = tool.spec
            name_words = _words(name.replace("_", " "))
            text_words = _words(f"{spec.description} {_group(tool)}")
            score = 3.0 * len(wanted & name_words) + len(wanted & text_words)
            if query.strip().lower() in name:
                score += 5.0
            if score > 0:
                scored.append((score, name))
        scored.sort(key=lambda item: (-item[0], item[1]))
        matches = []
        for _, name in scored[:limit]:
            spec = self._catalog[name].spec
            metadata = spec.metadata or {}
            matches.append(
                {
                    "name": name,
                    "description": spec.description,
                    "changes_data": bool(
                        metadata.get("writes", metadata.get("destructiveHint", False))
                    ),
                    "input_schema": spec.parameters,
                }
            )
        if not matches:
            return ToolResult(
                tool_name=self.tool_id,
                content="No tool matches those keywords. Try other words or the "
                "name of the service.",
                success=True,
            )
        return ToolResult(
            tool_name=self.tool_id,
            content=json.dumps(matches, ensure_ascii=False),
            success=True,
        )


class CallToolTool(BaseTool):
    """Run a tool that ``find_tools`` returned.

    ``call_tool`` is a router: :meth:`resolve_call` names the deferred tool
    and its arguments, and the ``ToolExecutor`` runs that tool through its
    own checks — capability policy, effect and approval of the actual target.
    A call found through ``find_tools`` therefore needs the same approval as
    the same call advertised directly.
    """

    tool_id = "call_tool"
    is_local = False

    def __init__(self, catalog: Mapping[str, BaseTool]) -> None:
        self._catalog = dict(catalog)

    @property
    def spec(self) -> ToolSpec:
        timeout = max(
            (tool.spec.timeout_seconds for tool in self._catalog.values()),
            default=30.0,
        )
        return ToolSpec(
            name=self.tool_id,
            description=(
                "Run a tool found with find_tools. Pass its exact name and the "
                "arguments its input schema asks for."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "The tool's name."},
                    "arguments": {
                        "type": "object",
                        "description": "The tool's arguments.",
                    },
                },
                "required": ["name"],
            },
            category="tools",
            timeout_seconds=min(timeout, _MAX_CALL_TIMEOUT),
            required_capabilities=["tool:invoke"],
            metadata={"router": True},
        )

    def resolve_call(
        self, params: Mapping[str, Any]
    ) -> tuple[BaseTool, dict[str, Any]] | ToolResult:
        """The deferred tool and arguments this call names, or an error result."""
        name = params.get("name")
        tool = self._catalog.get(name) if isinstance(name, str) else None
        if tool is None:
            return ToolResult(
                tool_name=self.tool_id,
                content=f"No tool named {name!r}. Use find_tools to look it up.",
                success=False,
            )
        arguments = params.get("arguments") or {}
        if isinstance(arguments, str):
            try:
                arguments = json.loads(arguments)
            except ValueError:
                arguments = None
        if not isinstance(arguments, dict):
            return ToolResult(
                tool_name=self.tool_id,
                content="'arguments' must be a JSON object.",
                success=False,
            )
        return tool, dict(arguments)

    def execute(self, **params: Any) -> ToolResult:
        """Refuse direct execution: only the guarded executor may run targets."""
        return ToolResult(
            tool_name=self.tool_id,
            content="call_tool runs only through the tool executor.",
            success=False,
        )


__all__ = ["CallToolTool", "FindToolsTool"]

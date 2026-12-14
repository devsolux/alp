"""A stand-in for :class:`alp.connectors.google_mcp.GoogleMcpSession`.

Connector tests replace a module's ``_<product>_mcp`` factory with one that
returns a :class:`FakeGoogleMcp`, so no network or MCP handshake is involved.
Payload shapes follow the tools' ``outputSchema`` from Google's ``tools/list``.
"""

from __future__ import annotations

import copy
import json
from collections.abc import Callable
from typing import Any

from alp.mcp.client import MCPClient
from alp.tools._stubs import ToolSpec

Response = dict[str, Any] | BaseException | Callable[[dict[str, Any]], Any]


def mcp_tool(
    name: str,
    *,
    read_only: bool | None = None,
    description: str = "",
    properties: dict[str, Any] | None = None,
    required: list[str] | None = None,
) -> dict[str, Any]:
    """One entry of a ``tools/list`` answer, shaped like Google's."""
    schema: dict[str, Any] = {"type": "object", "properties": properties or {}}
    if required:
        schema["required"] = required
    tool: dict[str, Any] = {
        "name": name,
        "description": description or f"The {name} tool.",
        "inputSchema": schema,
    }
    if read_only is not None:
        tool["annotations"] = {"readOnlyHint": read_only}
    return tool


class FakeGoogleMcp:
    """Scripted tool results; records every call.

    *responses* maps a tool name to its result: a dict returned on every
    call, a list of results used one per call, a callable taking the
    arguments, or an exception to raise. :meth:`call` returns the dict as the
    payload; :meth:`call_result` wraps it as an MCP result unless it already
    is one (it has ``content``, ``structuredContent`` or ``isError``).

    *tools* is the ``tools/list`` answer: raw tool dicts (see
    :func:`mcp_tool`), validated like :class:`~alp.mcp.client.MCPClient`
    does, or an exception to raise.
    """

    def __init__(
        self,
        responses: dict[str, Response | list[Response]] | None = None,
        *,
        tools: list[dict[str, Any]] | BaseException | None = None,
    ) -> None:
        self._responses: dict[str, Any] = {
            tool: list(value) if isinstance(value, list) else value
            for tool, value in (responses or {}).items()
        }
        self._tools = tools
        self.calls: list[tuple[str, dict[str, Any], bool]] = []
        self.list_calls = 0
        self.closed = False

    def _scripted(self, tool: str, args: dict[str, Any]) -> Any:
        if tool not in self._responses:
            raise AssertionError(f"unexpected tool call: {tool}")
        response = self._responses[tool]
        if isinstance(response, list):
            if not response:
                raise AssertionError(f"no scripted result left for {tool}")
            response = response.pop(0)
        if callable(response) and not isinstance(response, dict):
            response = response(args)
        if isinstance(response, BaseException):
            raise response
        return copy.deepcopy(response)

    def call(
        self,
        tool: str,
        arguments: dict[str, Any] | None = None,
        *,
        read_only: bool = True,
    ) -> dict[str, Any]:
        args = copy.deepcopy(dict(arguments or {}))
        self.calls.append((tool, args, read_only))
        return self._scripted(tool, args)

    def call_result(
        self,
        tool: str,
        arguments: dict[str, Any] | None = None,
        *,
        read_only: bool = True,
    ) -> dict[str, Any]:
        args = copy.deepcopy(dict(arguments or {}))
        self.calls.append((tool, args, read_only))
        response = self._scripted(tool, args)
        if isinstance(response, dict) and (
            {"content", "structuredContent", "isError"} & response.keys()
        ):
            return response
        return {
            "content": [{"type": "text", "text": json.dumps(response)}],
            "structuredContent": response,
            "isError": False,
        }

    def list_tools(self) -> list[ToolSpec]:
        self.list_calls += 1
        if isinstance(self._tools, BaseException):
            raise self._tools
        parsed = [MCPClient._tool_spec(tool) for tool in self._tools or []]
        return [entry[0] for entry in parsed if entry is not None]

    def args_of(self, tool: str) -> list[dict[str, Any]]:
        """The arguments of every call to *tool*, in order."""
        return [args for name, args, _ in self.calls if name == tool]

    def tools_called(self) -> list[str]:
        return [name for name, _, _ in self.calls]

    def __enter__(self) -> FakeGoogleMcp:
        return self

    def __exit__(self, *exc: object) -> None:
        self.closed = True

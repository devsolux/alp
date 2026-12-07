"""A stand-in for :class:`alp.connectors.google_mcp.GoogleMcpSession`.

Connector tests replace a module's ``_<product>_mcp`` factory with one that
returns a :class:`FakeGoogleMcp`, so no network or MCP handshake is involved.
Payload shapes follow the tools' ``outputSchema`` from Google's ``tools/list``.
"""

from __future__ import annotations

import copy
from collections.abc import Callable
from typing import Any

Response = dict[str, Any] | BaseException | Callable[[dict[str, Any]], Any]


class FakeGoogleMcp:
    """Scripted tool results; records every call.

    *responses* maps a tool name to its result: a dict returned on every
    call, a list of results used one per call, a callable taking the
    arguments, or an exception to raise.
    """

    def __init__(self, responses: dict[str, Response | list[Response]]) -> None:
        self._responses: dict[str, Any] = {
            tool: list(value) if isinstance(value, list) else value
            for tool, value in responses.items()
        }
        self.calls: list[tuple[str, dict[str, Any], bool]] = []
        self.closed = False

    def call(
        self,
        tool: str,
        arguments: dict[str, Any] | None = None,
        *,
        read_only: bool = True,
    ) -> dict[str, Any]:
        args = copy.deepcopy(dict(arguments or {}))
        self.calls.append((tool, args, read_only))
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

    def args_of(self, tool: str) -> list[dict[str, Any]]:
        """The arguments of every call to *tool*, in order."""
        return [args for name, args, _ in self.calls if name == tool]

    def tools_called(self) -> list[str]:
        return [name for name, _, _ in self.calls]

    def __enter__(self) -> FakeGoogleMcp:
        return self

    def __exit__(self, *exc: object) -> None:
        self.closed = True

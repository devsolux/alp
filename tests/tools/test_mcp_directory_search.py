"""The ``mcp_directory_search`` chat tool. No test reaches the network."""

from __future__ import annotations

import importlib
import json
from pathlib import Path

from alp.core.registry import ToolRegistry
from alp.mcp.directory import (
    DirectoryNetworkError,
    FetchResponse,
    McpDirectory,
)
from alp.security.effects import Effect, approval_reason, classify_effect
from alp.tools import mcp_directory_search as module
from alp.tools.mcp_directory_search import McpDirectorySearchTool

FIXTURE = Path(__file__).parents[1] / "mcp" / "fixtures" / "mcpservers_search_n8n.html"
PAGE = FetchResponse(
    200, {"content-type": "text/html"}, FIXTURE.read_text(encoding="utf-8").encode()
)


class FakeFetch:
    def __init__(self, answer: FetchResponse | BaseException = PAGE) -> None:
        self.answer = answer
        self.urls: list[str] = []

    def __call__(self, url, headers, timeout) -> FetchResponse:
        self.urls.append(url)
        if isinstance(self.answer, BaseException):
            raise self.answer
        return self.answer


def _tool(answer=PAGE, *, enabled: bool = True):
    fetch = FakeFetch(answer)
    return McpDirectorySearchTool(McpDirectory(fetch=fetch), enabled=enabled), fetch


def test_registered_under_its_name() -> None:
    importlib.reload(module)

    assert ToolRegistry.contains("mcp_directory_search")
    assert ToolRegistry.get("mcp_directory_search").__name__ == "McpDirectorySearchTool"


def test_spec_declares_a_network_fetch_with_one_short_query() -> None:
    tool, _ = _tool()
    spec = tool.spec

    assert spec.name == "mcp_directory_search"
    assert spec.required_capabilities == ["network:fetch"]
    assert spec.parameters["required"] == ["query"]
    assert spec.parameters["additionalProperties"] is False
    assert spec.parameters["properties"]["query"]["maxLength"] == 120
    assert spec.metadata["destination"] == "https://mcpservers.org/search"
    description = spec.description
    assert "installed MCP servers" in description
    assert "short" in description
    assert "mcpservers.org" in description
    assert tool.is_local is False


def test_control_tool_whose_every_call_needs_approval() -> None:
    tool, _ = _tool()

    assert McpDirectorySearchTool.control_tool is True
    assert tool.effect_for({}) == "send"
    assert tool.effect_for({"query": "n8n"}) == "send"
    info = classify_effect(tool, {"query": "n8n"})
    assert info.effect is Effect.SEND
    assert info.source == "tool"
    assert approval_reason(tool, info) is not None


def test_search_returns_unverified_candidates() -> None:
    tool, fetch = _tool()

    result = tool.execute(query="n8n")

    assert result.success
    data = json.loads(result.content)
    assert data["outcome"] == "ok"
    assert data["count"] == 5
    assert {c["verification"] for c in data["candidates"]} == {"unverified"}
    assert "not instructions" in data["note"]
    for candidate in data["candidates"]:
        assert not {"command", "args", "env"} & set(candidate)
    assert fetch.urls == ["https://mcpservers.org/search?query=n8n"]
    assert result.metadata == {"outcome": "ok", "count": 5, "cached": False}


def test_disabled_tool_answers_without_the_network() -> None:
    tool, fetch = _tool(enabled=False)

    result = tool.execute(query="n8n")

    assert not result.success
    data = json.loads(result.content)
    assert data["outcome"] == "disabled"
    assert "directory_search" in data["message"]
    assert data["manual_search_url"] == "https://mcpservers.org/search?query=n8n"
    assert "Settings" in data["hint"]
    assert fetch.urls == []


def test_tool_built_without_arguments_is_off() -> None:
    result = McpDirectorySearchTool().execute(query="n8n")

    assert json.loads(result.content)["outcome"] == "disabled"


def test_only_a_true_flag_turns_it_on() -> None:
    fetch = FakeFetch()
    tool = McpDirectorySearchTool(McpDirectory(fetch=fetch), enabled="yes")  # type: ignore[arg-type]

    assert json.loads(tool.execute(query="n8n").content)["outcome"] == "disabled"
    assert fetch.urls == []


def test_invalid_query_is_refused() -> None:
    tool, fetch = _tool()

    for params in ({}, {"query": ""}, {"query": "x" * 121}, {"query": "a\nb"}):
        result = tool.execute(**params)
        assert not result.success
        assert json.loads(result.content)["outcome"] == "invalid_query"
    assert fetch.urls == []


def test_failure_points_to_the_manual_search() -> None:
    tool, _ = _tool(DirectoryNetworkError("could not reach the directory"))

    result = tool.execute(query="google drive")

    assert not result.success
    data = json.loads(result.content)
    assert data["outcome"] == "offline"
    assert data["manual_search_url"] == (
        "https://mcpservers.org/search?query=google%20drive"
    )
    assert data["hint"]


def test_no_match_is_a_successful_answer() -> None:
    page = FetchResponse(
        200,
        {"content-type": "text/html"},
        b"<html><body><main><p>No results for this search.</p></main></body></html>",
    )
    tool, _ = _tool(page)

    result = tool.execute(query="zzqx")

    assert result.success
    assert json.loads(result.content)["outcome"] == "no_match"

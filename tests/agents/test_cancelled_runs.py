"""A cancelled run, or one past its deadline, calls the model no more."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from alp.agents._stubs import AgentContext, stop_if_cancelled
from alp.agents.hybrid import mini_swe_agent
from alp.agents.hybrid._base import LocalCloudAgent
from alp.agents.hybrid.toolorchestra import ToolOrchestraAgent
from alp.core.registry import AgentRegistry
from alp.core.run_context import (
    RunCancelledError,
    RunContext,
    current_run,
    use_run,
)
from alp.core.types import ToolResult
from alp.tools._stubs import BaseTool, ToolSpec
from tests.agents.fake_engine import FakeEngine

# The code that rlm writes needs the operator's approval.
pytestmark = pytest.mark.usefixtures("approving_run", "builtin_agent_types")


class _LookUp(BaseTool):
    """A tool during which the person, or the clock, ends the run."""

    tool_id = "look_up"

    def __init__(self, end_run) -> None:
        self._end_run = end_run

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="look_up",
            description="Look something up",
            parameters={"type": "object", "properties": {}},
        )

    def execute(self, **params: Any) -> ToolResult:
        self._end_run()
        return ToolResult(tool_name="look_up", content="found")


_CALL = {"tool_calls": [{"id": "c1", "name": "look_up", "arguments": "{}"}]}
_TEXT_CALL = {"content": "Thought: x\nAction: look_up\nAction Input: {}"}
_STRUCTURED = {"content": "THOUGHT: x\nTOOL: look_up\nINPUT: {}"}
_CODE = {"content": "```python\nlook_up()\n```"}

# The agents with a turn loop, and a model reply that calls the tool.
_AGENTS = {
    "orchestrator": ("orchestrator", {}, _CALL),
    "orchestrator structured": ("orchestrator", {"mode": "structured"}, _STRUCTURED),
    "monitor_operative": ("monitor_operative", {}, _CALL),
    "operative": ("operative", {}, _CALL),
    "native_react": ("native_react", {}, _TEXT_CALL),
    "native_openhands": ("native_openhands", {}, _CALL),
    "deep_research": ("deep_research", {}, _CALL),
    "rlm": ("rlm", {}, _CODE),
}


def _cancel(run: RunContext) -> None:
    run.cancel("disconnected")


def _run_out_of_time(run: RunContext) -> None:
    run.deadline = time.monotonic() - 1


@pytest.mark.parametrize("name", _AGENTS)
@pytest.mark.parametrize(
    ("end", "reason", "text"),
    [
        (_cancel, "disconnected", "was cancelled"),
        (_run_out_of_time, "deadline", "its time ran out"),
    ],
)
def test_no_model_call_after_the_end_of_the_run(name, end, reason, text) -> None:
    agent_type, options, reply = _AGENTS[name]
    run = current_run().child()
    engine = FakeEngine([reply, {"content": "an answer nobody waits for"}])
    agent = AgentRegistry.get(agent_type)(
        engine, "m", tools=[_LookUp(lambda: end(run))], max_turns=5, **options
    )

    with use_run(run):
        result = agent.run("go", context=AgentContext())

    assert engine.call_count == 1
    assert text in result.content
    assert result.metadata["cancelled"] is True
    assert result.metadata["cancel_reason"] == reason
    assert result.metadata["total_tokens"] == 15
    assert result.turns == 1
    assert "found" in [r.content for r in result.tool_results]


def test_deep_research_writes_no_report_for_a_cancelled_run() -> None:
    """The last turn is followed by one more model call, without tools."""
    run = current_run().child()
    engine = FakeEngine([_CALL, {"content": "report"}])
    agent = AgentRegistry.get("deep_research")(
        engine, "m", tools=[_LookUp(run.cancel)], max_turns=1
    )

    with use_run(run):
        result = agent.run("go")

    assert engine.call_count == 1
    assert result.metadata["cancelled"] is True


def test_a_cut_answer_is_not_continued() -> None:
    run = current_run().child()

    class _Engine(FakeEngine):
        def generate(self, messages, **kwargs):
            run.cancel()
            return {**super().generate(messages, **kwargs), "finish_reason": "length"}

    engine = _Engine([{"content": "Once upon"}])
    agent = AgentRegistry.get("orchestrator")(engine, "m")

    with use_run(run):
        result = agent.run("go")

    assert engine.call_count == 1
    assert result.content == "Once upon"


def test_rlm_sub_queries_stop_with_the_run() -> None:
    """One llm_batch() call asks the model many times within a turn."""
    run = current_run().child()

    class _Engine(FakeEngine):
        def generate(self, messages, **kwargs):
            if self.call_count == 2:
                run.cancel()
            return super().generate(messages, **kwargs)

    engine = _Engine(
        [{"content": "```python\nllm_batch(['q'] * 20)\n```"}, {"content": "part"}]
    )
    agent = AgentRegistry.get("rlm")(engine, "m", max_turns=3)

    with use_run(run):
        result = agent.run("go")

    assert engine.call_count == 3
    assert result.metadata["cancelled"] is True


def test_hybrid_loops_stop_with_the_run() -> None:
    """Hybrid agents call the SDKs in loops of their own."""
    run = current_run().child()
    turns = []

    class _Loop(LocalCloudAgent):
        agent_id = "loop"

        def _run_paradigm(self, input, context, **kwargs):
            for turn in range(5):
                stop_if_cancelled()
                turns.append(turn)
                run.cancel()
            return "answer", {}

    with use_run(run):
        result = _Loop(FakeEngine([{}]), "m").run("go")

    assert turns == [0]
    assert result.metadata["cancelled"] is True
    assert "was cancelled" in result.content


_SWE_LOOP = {
    "model": "m",
    "max_turns": 3,
    "bash_timeout": 1,
    "output_cap": 100,
    "turn_max_tokens": 10,
    "trace_prefix": "t",
}


@pytest.mark.parametrize(
    ("sdk", "client", "start"),
    [
        (
            "anthropic",
            "Anthropic",
            lambda: mini_swe_agent._loop_cloud_anthropic("p", Path(), **_SWE_LOOP),
        ),
        (
            "openai",
            "OpenAI",
            lambda: mini_swe_agent._loop_cloud_openai("p", Path(), **_SWE_LOOP),
        ),
        (
            "google.genai",
            "Client",
            lambda: mini_swe_agent._loop_cloud_gemini("p", Path(), **_SWE_LOOP),
        ),
        (
            "openai",
            "OpenAI",
            lambda: mini_swe_agent._loop_local(
                "p", Path(), endpoint="http://engine.invalid", **_SWE_LOOP
            ),
        ),
        (
            "anthropic",
            "Anthropic",
            lambda: LocalCloudAgent._call_anthropic_agent("m", user="q"),
        ),
        (
            "openai",
            "OpenAI",
            lambda: ToolOrchestraAgent(FakeEngine([{}]), "m")._run_prompted("q", None),
        ),
        (
            "openai",
            "OpenAI",
            lambda: ToolOrchestraAgent(FakeEngine([{}]), "m")._run_rl("q", None),
        ),
    ],
    ids=[
        "swe anthropic",
        "swe openai",
        "swe gemini",
        "swe local",
        "anthropic agent",
        "toolorchestra prompted",
        "toolorchestra trained",
    ],
)
def test_every_hybrid_loop_looks_at_the_run(sdk, client, start, monkeypatch) -> None:
    fake = MagicMock()
    monkeypatch.setattr(pytest.importorskip(sdk), client, fake)
    run = current_run().child()
    run.cancel()

    with use_run(run), pytest.raises(RunCancelledError):
        start()

    assert fake.return_value.mock_calls == []

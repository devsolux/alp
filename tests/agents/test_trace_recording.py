"""Tests for trace recording in AgentExecutor."""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from alp.agents._stubs import AgentResult
from alp.agents.executor import AgentExecutor
from alp.agents.manager import AgentManager
from alp.core.events import EventBus, EventType
from alp.core.types import ToolCall, ToolResult
from alp.tools._stubs import BaseTool, ToolExecutor, ToolSpec
from alp.traces.store import TraceStore


def test_executor_records_trace(tmp_path):
    """execute_tick records a trace with steps to TraceStore."""
    mgr = AgentManager(str(tmp_path / "agents.db"))
    trace_store = TraceStore(str(tmp_path / "traces.db"))
    bus = EventBus()
    executor = AgentExecutor(mgr, bus, trace_store=trace_store)

    agent = mgr.create_agent("trace-test")

    def fake_invoke(agent_dict, **kwargs):
        bus.publish(
            EventType.TOOL_CALL_START,
            {
                "agent": agent_dict["id"],
                "tool": "web_search",
                "arguments": {"query": "test"},
            },
        )
        bus.publish(
            EventType.TOOL_CALL_END,
            {
                "agent": agent_dict["id"],
                "tool": "web_search",
                "success": True,
                "result": "search results...",
                "latency": 0.5,
            },
        )
        return AgentResult(content="found it", metadata={"tokens_used": 100})

    with patch.object(executor, "_invoke_agent", side_effect=fake_invoke):
        executor.execute_tick(agent["id"])

    traces = trace_store.list_traces(agent=agent["id"])
    assert len(traces) == 1
    assert traces[0].agent == agent["id"]
    assert traces[0].outcome == "success"
    assert len(traces[0].steps) == 1
    assert traces[0].steps[0].step_type.value == "tool_call"
    assert traces[0].steps[0].input == {
        "tool": "web_search",
        "arguments": {"query": "test"},
    }
    assert traces[0].steps[0].output == {
        "result": "search results...",
        "success": True,
    }
    assert traces[0].steps[0].duration_seconds == 0.5
    assert traces[0].total_latency_seconds > 0

    mgr.close()
    trace_store.close()


def test_executor_records_error_trace(tmp_path):
    """execute_tick records an error trace on failure."""
    from alp.agents.errors import FatalError

    mgr = AgentManager(str(tmp_path / "agents.db"))
    trace_store = TraceStore(str(tmp_path / "traces.db"))
    bus = EventBus()
    executor = AgentExecutor(mgr, bus, trace_store=trace_store)

    agent = mgr.create_agent("error-trace")

    with patch.object(
        executor,
        "_invoke_agent",
        side_effect=FatalError("boom"),
    ):
        executor.execute_tick(agent["id"])

    traces = trace_store.list_traces(agent=agent["id"])
    assert len(traces) == 1
    assert traces[0].outcome == "error"

    mgr.close()
    trace_store.close()


def test_executor_no_trace_without_store(tmp_path):
    """Without trace_store, no error is raised."""
    mgr = AgentManager(str(tmp_path / "agents.db"))
    bus = EventBus()
    executor = AgentExecutor(mgr, bus)  # No trace_store

    agent = mgr.create_agent("no-trace")

    def fake_invoke(agent_dict, **kwargs):
        return AgentResult(content="done", metadata={})

    with patch.object(executor, "_invoke_agent", side_effect=fake_invoke):
        executor.execute_tick(agent["id"])

    updated = mgr.get_agent(agent["id"])
    assert updated["status"] == "idle"
    mgr.close()


class _WaitTool(BaseTool):
    """Answer with the ``name`` argument after ``seconds``."""

    tool_id = "wait"

    def __init__(self, started: threading.Barrier) -> None:
        self._started = started

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="wait",
            description="Wait.",
            parameters={
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "seconds": {"type": "number"},
                },
            },
        )

    def execute(self, **params) -> ToolResult:
        self._started.wait(timeout=10)
        time.sleep(params["seconds"])
        return ToolResult(
            tool_name="wait", content=params["name"], success=params["name"] == "slow"
        )


def test_parallel_calls_keep_their_own_result(tmp_path):
    """The events of the real ToolExecutor give each step its call's data."""
    mgr = AgentManager(str(tmp_path / "agents.db"))
    trace_store = TraceStore(str(tmp_path / "traces.db"))
    bus = EventBus()
    executor = AgentExecutor(mgr, bus, trace_store=trace_store)
    agent = mgr.create_agent("parallel")

    def fake_invoke(agent_dict, **kwargs):
        tools = ToolExecutor(
            [_WaitTool(threading.Barrier(2))], bus=bus, agent_id=agent_dict["id"]
        )
        calls = [
            ToolCall(
                id=name,
                name="wait",
                arguments=f'{{"name": "{name}", "seconds": {seconds}}}',
            )
            for name, seconds in (("slow", 2.0), ("fast", 0.0))
        ]
        with ThreadPoolExecutor(2) as pool:
            list(pool.map(tools.execute, calls))
        return AgentResult(content="done", metadata={})

    with patch.object(executor, "_invoke_agent", side_effect=fake_invoke):
        executor.execute_tick(agent["id"])

    (trace,) = trace_store.list_traces(agent=agent["id"])
    steps = {step.input["arguments"]["name"]: step for step in trace.steps}
    assert {name: step.output for name, step in steps.items()} == {
        "slow": {"result": "slow", "success": True},
        "fast": {"result": "fast", "success": False},
    }
    assert steps["slow"].duration_seconds >= 2.0
    assert 0 < steps["fast"].duration_seconds < steps["slow"].duration_seconds
    mgr.close()
    trace_store.close()

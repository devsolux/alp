"""Tests for AgentExecutor single-tick execution."""

from __future__ import annotations

import tempfile
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from alp.agents._stubs import AgentResult
from alp.agents.errors import FatalError, RetryableError
from alp.core.events import EventBus, EventType
from alp.core.types import Role, ToolResult
from tests.agents.scenario_harness import ScenarioHarness


@pytest.fixture
def manager():
    from alp.agents.manager import AgentManager

    with tempfile.TemporaryDirectory() as tmpdir:
        mgr = AgentManager(db_path=str(Path(tmpdir) / "agents.db"))
        yield mgr
        mgr.close()


@pytest.fixture
def event_bus():
    return EventBus()


@pytest.fixture
def executor(manager, event_bus):
    from alp.agents.executor import AgentExecutor

    mock_system = MagicMock()
    ex = AgentExecutor(manager=manager, event_bus=event_bus)
    ex.set_system(mock_system)
    return ex


class TestExecutorBasic:
    def test_execute_tick_publishes_start_end_events(
        self, executor, manager, event_bus
    ):
        agent = manager.create_agent(name="test", agent_type="monitor_operative")
        events = []
        event_bus.subscribe(EventType.AGENT_TICK_START, lambda e: events.append(e))
        event_bus.subscribe(EventType.AGENT_TICK_END, lambda e: events.append(e))

        rv = AgentResult(content="result text")
        with patch.object(executor, "_invoke_agent", return_value=rv):
            executor.execute_tick(agent["id"])

        assert len(events) == 2
        assert events[0].event_type == EventType.AGENT_TICK_START
        assert events[1].event_type == EventType.AGENT_TICK_END

    def test_execute_tick_updates_run_stats(self, executor, manager):
        agent = manager.create_agent(name="test", agent_type="monitor_operative")

        rv = AgentResult(content="result text")
        with patch.object(executor, "_invoke_agent", return_value=rv):
            executor.execute_tick(agent["id"])

        updated = manager.get_agent(agent["id"])
        assert updated["total_runs"] == 1
        assert updated["status"] == "idle"

    def test_execute_tick_sets_running_then_idle(self, executor, manager):
        agent = manager.create_agent(name="test", agent_type="monitor_operative")
        statuses = []

        original_start = manager.start_tick

        def track_start(aid):
            token = original_start(aid)
            statuses.append(manager.get_agent(aid)["status"])
            return token

        manager.start_tick = track_start

        rv = AgentResult(content="result")
        with patch.object(executor, "_invoke_agent", return_value=rv):
            executor.execute_tick(agent["id"])

        assert statuses == ["running"]
        assert manager.get_agent(agent["id"])["status"] == "idle"

    def test_execute_tick_handles_fatal_error(self, executor, manager, event_bus):
        agent = manager.create_agent(name="test", agent_type="monitor_operative")
        errors = []
        event_bus.subscribe(EventType.AGENT_TICK_ERROR, lambda e: errors.append(e))

        with patch.object(
            executor, "_invoke_agent", side_effect=FatalError("bad config")
        ):
            executor.execute_tick(agent["id"])

        assert manager.get_agent(agent["id"])["status"] == "error"
        assert len(errors) == 1

    def test_execute_tick_retries_retryable_error(self, executor, manager):
        agent = manager.create_agent(name="test", agent_type="monitor_operative")
        call_count = 0

        def flaky_invoke(*args, **kwargs):
            nonlocal call_count
            call_count += 1
            if call_count < 3:
                raise RetryableError("rate limit")
            return AgentResult(content="success")

        with patch.object(executor, "_invoke_agent", side_effect=flaky_invoke):
            with patch("alp.agents.executor.retry_delay", return_value=0):
                executor.execute_tick(agent["id"])

        assert call_count == 3
        assert manager.get_agent(agent["id"])["status"] == "idle"

    def test_execute_tick_gives_up_after_max_retries(self, executor, manager):
        agent = manager.create_agent(name="test", agent_type="monitor_operative")

        with patch.object(
            executor, "_invoke_agent", side_effect=RetryableError("always fails")
        ):
            with patch("alp.agents.executor.retry_delay", return_value=0):
                executor.execute_tick(agent["id"])

        assert manager.get_agent(agent["id"])["status"] == "error"

    def test_execute_tick_concurrency_guard(self, executor, manager):
        agent = manager.create_agent(name="test", agent_type="monitor_operative")
        manager.start_tick(agent["id"])  # Simulate already running

        # Second tick should handle the ValueError from start_tick
        rv = AgentResult(content="result")
        with patch.object(executor, "_invoke_agent", return_value=rv):
            executor.execute_tick(agent["id"])

        # Agent should still be running (first tick owns it)
        assert manager.get_agent(agent["id"])["status"] == "running"


def test_empty_turn_with_tool_result_is_not_retried() -> None:
    from alp.agents.executor import _should_retry_empty_result

    result = AgentResult(
        content="  ",
        tool_results=[ToolResult(tool_name="channel_send", content="sent")],
    )

    assert _should_retry_empty_result(result) is False
    assert _should_retry_empty_result(AgentResult(content="")) is True


def test_finalize_tick_reads_agent_result_metadata(tmp_path):
    """_finalize_tick() accumulates tokens from AgentResult.metadata."""
    from alp.agents.executor import AgentExecutor
    from alp.agents.manager import AgentManager

    mgr = AgentManager(str(tmp_path / "test.db"))
    bus = EventBus()
    executor = AgentExecutor(mgr, bus)

    agent = mgr.create_agent("budget-agent")
    token = mgr.start_tick(agent["id"])

    result = AgentResult(
        content="done",
        metadata={
            "tokens_used": 500,
            "prompt_tokens": 380,
            "completion_tokens": 120,
        },
    )
    executor._finalize_tick(
        agent["id"], result, error=None, duration=1.0, tick_token=token
    )

    updated = mgr.get_agent(agent["id"])
    assert updated["total_tokens"] == 500
    assert updated["input_tokens"] == 380
    assert updated["output_tokens"] == 120
    assert updated["stall_retries"] == 0
    mgr.close()


def test_tick_model_prefers_system_default_before_builtin_default() -> None:
    from alp.agents.executor import _resolve_tick_model

    system = MagicMock(model="qwen3.5:9b")

    assert _resolve_tick_model({}, system) == "qwen3.5:9b"
    assert _resolve_tick_model({"model": "agent-model"}, system) == "agent-model"


def test_managed_router_receives_every_actual_engine_model() -> None:
    from alp.agents.executor import _available_tick_models
    from alp.learning.routing.router import (
        HeuristicRouter,
        build_routing_context,
    )

    engine = MagicMock()
    engine.list_models.return_value = [
        "qwen3.5:9b",
        "tiny:1b",
        "code-coder:32b",
        "qwen3.5:9b",
        "",
    ]

    available = _available_tick_models(engine, "qwen3.5:9b")
    selected = HeuristicRouter(available_models=available).select_model(
        build_routing_context("Write a Python function with tests")
    )

    assert available == ["qwen3.5:9b", "tiny:1b", "code-coder:32b"]
    assert selected == "code-coder:32b"
    engine.list_models.assert_called_once_with()


def test_managed_router_excludes_unavailable_fallback_model() -> None:
    from alp.agents.executor import _available_tick_models

    engine = MagicMock()
    engine.list_models.return_value = ["tiny:1b", "large:32b"]

    assert _available_tick_models(engine, "missing:model") == [
        "tiny:1b",
        "large:32b",
    ]


def test_managed_router_retains_resolved_model_when_discovery_fails() -> None:
    from alp.agents.executor import _available_tick_models

    engine = MagicMock()
    engine.list_models.side_effect = RuntimeError("offline")

    assert _available_tick_models(engine, "remote:model") == ["remote:model"]


def test_new_agent_without_model_keeps_system_default_unpinned(manager) -> None:
    agent = manager.create_agent("inherits-system-model", config={})

    assert "model" not in agent["config"]


def test_an_archived_agent_runs_neither_ticks_nor_tasks(executor, manager, monkeypatch):
    """An agent archived between the caller's check and the tick lock."""
    from alp.agents.tasks import AgentTask

    agent = manager.create_agent(name="old", agent_type="orchestrator")
    monkeypatch.setattr(executor, "task_availability", lambda _agent: None)
    manager.delete_agent(agent["id"])

    with patch.object(executor, "_invoke_agent") as invoke:
        executor.execute_tick(agent["id"])
        outcome = executor.run_task(agent["id"], AgentTask(task="go"))

    invoke.assert_not_called()
    assert outcome.status == "unavailable"
    assert manager.get_agent(agent["id"])["status"] == "archived"


class _RecordingEngine:
    """Wrap ``generate`` of a harness engine and keep what each call sent."""

    def __init__(self, harness: ScenarioHarness, responses: list[dict]) -> None:
        self.calls: list[dict] = []
        harness.engine._responses = responses
        original = harness.engine.generate

        def generate(messages, **kwargs):
            self.calls.append({"messages": list(messages), **kwargs})
            return original(messages, **kwargs)

        harness.engine.generate = generate


class TestPendingMessages:
    """A message is delivered once a tick that read it succeeded."""

    @staticmethod
    def _status(harness: ScenarioHarness, agent_id: str) -> list[str]:
        return [
            m["status"]
            for m in harness.manager.list_messages(agent_id)
            if m["direction"] == "user_to_agent"
        ]

    @pytest.fixture(autouse=True)
    def _no_delay(self, monkeypatch):
        monkeypatch.setattr("alp.agents.executor.retry_delay", lambda _: 0)

    @pytest.fixture
    def agent_id(self, scenario_harness):
        agent = scenario_harness.manager.create_agent(
            "worker", agent_type="simple", config={"instruction": "Standing job"}
        )
        scenario_harness.manager.send_message(agent["id"], "CHECK THE INVOICE")
        return agent["id"]

    def test_a_retry_gets_the_message_too(self, scenario_harness, agent_id):
        engine = _RecordingEngine(
            scenario_harness, [{"raise": RetryableError("503")}, {"content": "ok"}]
        )
        scenario_harness.executor.execute_tick(agent_id)

        sent = [call["messages"][-1].content for call in engine.calls]
        assert ["CHECK THE INVOICE" in text for text in sent] == [True, True]
        assert self._status(scenario_harness, agent_id) == ["delivered"]

    def test_a_failed_tick_leaves_it_for_the_next_one(self, scenario_harness, agent_id):
        engine = _RecordingEngine(
            scenario_harness, [{"raise": FatalError("bad key")}, {"content": "ok"}]
        )
        scenario_harness.executor.execute_tick(agent_id)
        assert self._status(scenario_harness, agent_id) == ["pending"]

        scenario_harness.executor.execute_tick(agent_id)
        assert "CHECK THE INVOICE" in engine.calls[1]["messages"][-1].content
        assert self._status(scenario_harness, agent_id) == ["delivered"]

    def test_a_message_during_the_tick_waits(self, scenario_harness, agent_id):
        h = scenario_harness
        engine = _RecordingEngine(h, [{"content": "ok"}])
        original = h.engine.generate

        def generate(messages, **kwargs):
            if len(engine.calls) == 0:
                h.manager.send_message(agent_id, "ONE MORE THING")
            return original(messages, **kwargs)

        h.engine.generate = generate
        h.executor.execute_tick(agent_id)
        assert sorted(self._status(h, agent_id)) == ["delivered", "pending"]

        h.executor.execute_tick(agent_id)
        assert "ONE MORE THING" in engine.calls[1]["messages"][-1].content
        assert "CHECK THE INVOICE" not in engine.calls[1]["messages"][-1].content


class TestAgentConfigReachesTheRun:
    """What an agent's config sets applies to ticks as it does to its chat."""

    @pytest.mark.parametrize(
        "agent_type", ["simple", "orchestrator", "monitor_operative", "native_react"]
    )
    def test_generation_settings(self, scenario_harness, agent_type):
        engine = _RecordingEngine(scenario_harness, [{"content": "ok"}])
        agent = scenario_harness.manager.create_agent(
            "worker",
            agent_type=agent_type,
            config={
                "temperature": 0.0,
                "max_tokens": 321,
                "top_p": 0.5,
                "top_k": 0,
                "min_p": None,
            },
        )
        scenario_harness.executor.execute_tick(agent["id"])

        call = engine.calls[0]
        assert (call["temperature"], call["max_tokens"]) == (0.0, 321)
        assert (call["top_p"], call["top_k"]) == (0.5, 0)
        assert "min_p" not in call

    def test_max_turns_and_strategies(self, scenario_harness, monkeypatch, caplog):
        from alp.core.registry import AgentRegistry

        built = []
        monkeypatch.setattr(
            # Not the imported class: another test may have reloaded its module.
            AgentRegistry.get("monitor_operative"),
            "run",
            lambda self, *args, **kwargs: built.append(self) or AgentResult("ok"),
        )
        agent = scenario_harness.manager.create_agent(
            "worker",
            agent_type="monitor_operative",
            config={
                "max_turns": 3,
                "memory_extraction": "none",
                "observation_compression": "truncate",
                "task_decomposition": "monolithic",
                # Offered by the web UI, unknown to the agent.
                "retrieval_strategy": "sqlite",
            },
        )
        scenario_harness.executor.execute_tick(agent["id"])

        (instance,) = built
        assert instance._max_turns == 3
        assert instance._memory_extraction == "none"
        assert instance._observation_compression == "truncate"
        assert instance._task_decomposition == "monolithic"
        assert instance._retrieval_strategy == "hybrid_with_self_eval"
        assert "Ignoring retrieval_strategy = 'sqlite'" in caplog.text

    def test_bundled_templates_use_known_strategies(self):
        import tomllib

        import alp.agents
        from alp.agents.construction import generation_kwargs
        from alp.agents.monitor_operative import MonitorOperativeAgent

        choices = MonitorOperativeAgent.strategy_choices
        templates = list(
            (Path(alp.agents.__file__).parent / "templates").glob("*.toml")
        )
        assert templates
        for path in templates:
            template = tomllib.loads(path.read_text())["template"]
            wanted = {key for key in choices if template.get(key)}
            accepted = generation_kwargs(MonitorOperativeAgent, template)
            assert wanted <= set(accepted), path.name

    @pytest.mark.parametrize("agent_type", ["simple", "native_react", "deep_research"])
    def test_system_prompt_reaches_agents_without_the_parameter(
        self, scenario_harness, agent_type
    ):
        engine = _RecordingEngine(scenario_harness, [{"content": "ok"}])
        agent = scenario_harness.manager.create_agent(
            "worker", agent_type=agent_type, config={"system_prompt": "MY RULES"}
        )
        scenario_harness.executor.execute_tick(agent["id"])

        system = [m.content for m in engine.calls[0]["messages"] if m.role == "system"]
        assert len(system) == 1
        assert system[0].count("MY RULES") == 1

    def test_deep_research_keeps_its_instructions(self, scenario_harness):
        from alp.core.config import ALPConfig

        scenario_harness.system.config = ALPConfig()
        engine = _RecordingEngine(scenario_harness, [{"content": "ok"}])
        agent = scenario_harness.manager.create_agent(
            "worker", agent_type="deep_research", config={"system_prompt": "MY RULES"}
        )
        scenario_harness.executor.execute_tick(agent["id"])

        system = engine.calls[0]["messages"][0]
        assert system.role == Role.SYSTEM
        assert "MY RULES" in system.content
        assert "research" in system.content.lower()


class TestInterruptedTick:
    def test_ctrl_c_is_not_a_successful_run(self, scenario_harness):
        h = scenario_harness
        h.engine._responses = [{"raise": KeyboardInterrupt()}, {"content": "ok"}]
        agent_id = h.manager.create_agent("worker", agent_type="simple")["id"]
        h.manager.update_summary_memory(agent_id, "the last report")
        h.manager.send_message(agent_id, "hello")

        with pytest.raises(KeyboardInterrupt):
            h.executor.execute_tick(agent_id)

        agent = h.manager.get_agent(agent_id)
        assert (agent["status"], agent["total_runs"]) == ("idle", 0)
        assert agent["summary_memory"] == "the last report"
        assert [m["content"] for m in h.manager.get_pending_messages(agent_id)] == [
            "hello"
        ]
        events = {e.event_type: e.data for e in h.bus.history}
        assert EventType.AGENT_TICK_END not in events
        assert events[EventType.AGENT_TICK_ERROR]["error_type"] == "interrupted"

        h.executor.execute_tick(agent_id)
        assert h.manager.get_agent(agent_id)["total_runs"] == 1


class TestRetryAfterToolCalls:
    """A retry starts the run again, so it must not repeat what a tool did."""

    @pytest.fixture(autouse=True)
    def _no_delay(self, monkeypatch):
        monkeypatch.setattr("alp.agents.executor.retry_delay", lambda _: 0)

    @pytest.fixture
    def calls(self, monkeypatch):
        """Register a tool per effect; returns the calls they got."""
        from alp.core.registry import ToolRegistry
        from alp.tools._stubs import BaseTool, ToolSpec
        from alp.tools.calculator import CalculatorTool

        done: list[str] = []

        def tool(name: str, capability: str, *, hangs: bool = False):
            class _Tool(BaseTool):
                tool_id = name

                @property
                def spec(self):
                    return ToolSpec(
                        name=name,
                        description=name,
                        parameters={"type": "object", "properties": {}},
                        required_capabilities=[capability],
                        timeout_seconds=0.05 if hangs else 5.0,
                    )

                def execute(self, **params):
                    done.append(name)
                    if hangs:
                        time.sleep(0.3)
                    return ToolResult(tool_name=name, content="done")

            return _Tool

        # Every tool from outside ALP counts as a write, so the read is a
        # built-in one.
        def calculate(self, **params):
            done.append("calculator")
            return ToolResult(tool_name="calculator", content="4")

        monkeypatch.setattr(CalculatorTool, "execute", calculate)
        for cls in (
            CalculatorTool,
            tool("save_note", "file:write"),
            tool("slow_note", "file:write", hangs=True),
        ):
            monkeypatch.setitem(ToolRegistry._entries(), cls.tool_id, cls)
        return done

    def _tick(self, harness, *tools: str, then: Exception) -> dict:
        """One tick: a model call per tool, then the engine fails."""
        arguments = '{"expression": "2+2"}'
        harness.engine._responses = [
            *(
                {"tool_calls": [{"id": f"c{i}", "name": name, "arguments": arguments}]}
                for i, name in enumerate(tools)
            ),
            {"raise": then},
            {"content": "second attempt"},
        ]
        agent = harness.manager.create_agent(
            "worker",
            agent_type="orchestrator",
            config={"instruction": "Work", "tools": sorted(set(tools))},
        )
        harness.manager.send_message(agent["id"], "SAVE THIS")
        harness.executor.execute_tick(agent["id"])
        return harness.manager.get_agent(agent["id"])

    @pytest.mark.parametrize("error", [RetryableError("503"), ConnectionError("gone")])
    def test_a_run_that_changed_something_is_not_repeated(
        self, scenario_harness, calls, error
    ):
        agent = self._tick(scenario_harness, "calculator", "save_note", then=error)

        assert calls == ["calculator", "save_note"]
        assert agent["status"] == "error"
        assert str(error) in agent["summary_memory"]
        assert (
            "stopped after 2 tool calls and was not repeated"
            in (agent["summary_memory"])
        )
        # The next tick must not get the same request again either.
        assert scenario_harness.manager.get_pending_messages(agent["id"]) == []

    def test_a_call_that_timed_out_may_have_had_its_effect(
        self, scenario_harness, calls
    ):
        agent = self._tick(scenario_harness, "slow_note", then=RetryableError("503"))

        assert calls == ["slow_note"]
        assert "after 1 tool call and was not repeated" in agent["summary_memory"]

    def test_a_run_that_only_read_is_repeated(self, scenario_harness, calls):
        agent = self._tick(scenario_harness, "calculator", then=RetryableError("503"))

        assert calls == ["calculator"]
        assert agent["status"] == "idle"
        assert agent["summary_memory"] == "second attempt"

    def test_a_cancelled_run_is_not_repeated(self, executor, manager):
        from alp.core.run_context import RunContext, use_run

        agent = manager.create_agent(name="test", agent_type="monitor_operative")
        attempts = []

        def fail(*_, **__):
            attempts.append(1)
            run.cancel()
            raise RetryableError("503")

        run = RunContext()
        with patch.object(executor, "_invoke_agent", side_effect=fail), use_run(run):
            executor.execute_tick(agent["id"])

        assert attempts == [1]
        assert manager.get_agent(agent["id"])["status"] == "error"

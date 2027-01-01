"""Isolated QueryOrchestrator tests using a minimal fake system."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from unittest.mock import patch

import pytest

from alp.agents._stubs import AgentResult
from alp.core.config import ALPConfig
from alp.core.events import EventBus
from alp.core.types import Message, Role
from alp.system import QueryOrchestrator


class _FakeEngine:
    def __init__(self, reply: dict[str, Any]) -> None:
        self._reply = reply
        self.calls: list[dict[str, Any]] = []

    def generate(self, messages, *, model, temperature, max_tokens, **options):
        self.calls.append(
            {
                **options,
                "messages": list(messages),
                "model": model,
                "temperature": temperature,
                "max_tokens": max_tokens,
            }
        )
        return self._reply

    def list_models(self):
        return []


@dataclass
class _FakeSystem:
    """Minimum surface QueryOrchestrator reads — no subsystems wired."""

    config: ALPConfig = field(default_factory=ALPConfig)
    bus: EventBus = field(default_factory=EventBus)
    engine: Any = None
    engine_key: str = "fake"
    model: str = "fake-model"
    agent_name: str = ""
    tools: list[Any] = field(default_factory=list)
    memory_backend: Any | None = None
    capability_policy: Any | None = None
    session_store: Any | None = None
    trace_store: Any | None = None
    trace_collector: Any | None = None
    _skill_few_shot_examples: list[str] | None = None
    rate_limiter: Any | None = None


class TestAskDirectEngineMode:
    def test_direct_engine_returns_content(self):
        engine = _FakeEngine({"content": "hi there", "usage": {"tokens": 4}})
        system = _FakeSystem(engine=engine)
        orchestrator = QueryOrchestrator(system)

        result = orchestrator.ask("hello", context=False)

        assert result["content"] == "hi there"
        assert result["usage"] == {"tokens": 4}
        assert result["model"] == "fake-model"
        assert result["engine"] == "fake"

    def test_forwards_temperature_and_max_tokens(self):
        engine = _FakeEngine({"content": ""})
        system = _FakeSystem(engine=engine)
        orchestrator = QueryOrchestrator(system)

        orchestrator.ask("q", context=False, temperature=0.9, max_tokens=128)

        assert engine.calls[0]["temperature"] == 0.9
        assert engine.calls[0]["max_tokens"] == 128

    def test_uses_config_defaults_when_omitted(self):
        engine = _FakeEngine({"content": ""})
        config = ALPConfig()
        config.intelligence.temperature = 0.42
        config.intelligence.max_tokens = 77
        system = _FakeSystem(config=config, engine=engine)
        orchestrator = QueryOrchestrator(system)

        orchestrator.ask("q", context=False)

        assert engine.calls[0]["temperature"] == 0.42
        assert engine.calls[0]["max_tokens"] == 77

    def test_sends_system_prompt_and_prior_messages(self):
        engine = _FakeEngine({"content": ""})
        orchestrator = QueryOrchestrator(_FakeSystem(engine=engine))

        orchestrator.ask(
            "and now?",
            context=False,
            agent="none",
            system_prompt="Be brief.",
            prior_messages=[
                Message(role=Role.USER, content="first"),
                Message(role=Role.ASSISTANT, content="answer"),
            ],
        )

        assert [(m.role, m.content) for m in engine.calls[0]["messages"]] == [
            (Role.SYSTEM, "Be brief."),
            (Role.USER, "first"),
            (Role.ASSISTANT, "answer"),
            (Role.USER, "and now?"),
        ]

    def test_memory_context_joins_the_system_prompt(self):
        """Some chat templates refuse a second system message."""
        engine = _FakeEngine({"content": ""})
        orchestrator = QueryOrchestrator(_FakeSystem(engine=engine))

        with patch(
            "alp.tools.storage.context.inject_context",
            side_effect=lambda query, messages, *args, **kwargs: [
                Message(role=Role.SYSTEM, content="Remembered."),
                *messages,
            ],
        ):
            orchestrator.ask("q", agent="none", system_prompt="Be brief.")

        assert [(m.role, m.content) for m in engine.calls[0]["messages"]] == [
            (Role.SYSTEM, "Be brief.\n\nRemembered."),
            (Role.USER, "q"),
        ]


class TestAskAgentRouting:
    def test_agent_none_stays_on_engine(self):
        engine = _FakeEngine({"content": "engine path"})
        system = _FakeSystem(engine=engine, agent_name="none")
        orchestrator = QueryOrchestrator(system)

        result = orchestrator.ask("plain question", context=False)

        assert result["content"] == "engine path"
        assert len(engine.calls) == 1

    def test_unknown_agent_returns_error_dict(self):
        engine = _FakeEngine({"content": ""})
        system = _FakeSystem(engine=engine, agent_name="does_not_exist")
        orchestrator = QueryOrchestrator(system)

        result = orchestrator.ask("q", context=False)

        assert result.get("error") is True
        assert "does_not_exist" in result["content"]


class TestDetectAgentIntent:
    @pytest.mark.parametrize(
        "query",
        [
            "good morning",
            "morning digest please",
            "can you run the daily briefing",
            "morning briefing time",
        ],
    )
    def test_morning_digest_triggers(self, query):
        from alp.core.registry import AgentRegistry

        # Register a stub so the intent check returns the name.
        try:
            AgentRegistry.get("morning_digest")
            registered = True
        except KeyError:
            registered = False

        system = _FakeSystem()
        orchestrator = QueryOrchestrator(system)
        detected = orchestrator._detect_agent_intent(query)

        if registered:
            assert detected == "morning_digest"
        else:
            assert detected is None

    def test_plain_query_returns_none(self):
        system = _FakeSystem()
        orchestrator = QueryOrchestrator(system)
        assert orchestrator._detect_agent_intent("what's the weather") is None


class TestRunAgentPersonaWiring:
    @staticmethod
    def _run(system_prompt: str | None, configured_prompt: str = "") -> dict[str, Any]:
        seen: dict[str, Any] = {}

        class _Agent:
            mode = "function_calling"

            def __init__(
                self, engine, model, *, prompt_builder=None, system_prompt=None, **_
            ):
                seen["prompt_builder"] = prompt_builder
                seen["system_prompt"] = system_prompt

            def run(self, *_, **__):
                return AgentResult(content="hi", turns=1)

        system = _FakeSystem()
        system.config.agent.system_prompt = configured_prompt
        orch = QueryOrchestrator(system)
        with patch("alp.core.registry.AgentRegistry.get", return_value=_Agent):
            orch._run_agent(
                "hi",
                [Message(role=Role.USER, content="hi")],
                "orchestrator",
                None,
                0.7,
                1024,
                system_prompt=system_prompt,
            )
        return seen

    def test_channel_turn_gets_the_persona_prompt_builder(self):
        assert self._run(None)["prompt_builder"] is not None

    def test_explicit_system_prompt_is_not_replaced(self):
        seen = self._run("custom prompt", "configured prompt")
        assert seen["prompt_builder"] is None
        assert seen["system_prompt"] == "custom prompt"

    def test_configured_system_prompt_reaches_agent(self):
        seen = self._run(None, "Configured channel persona")
        assert seen["system_prompt"] == "Configured channel persona"
        assert seen["prompt_builder"] is None

    @pytest.mark.parametrize("configured_prompt", ["", " \t\n"])
    def test_blank_config_preserves_persona_builder(self, configured_prompt):
        seen = self._run(None, configured_prompt)
        assert seen["system_prompt"] is None
        assert seen["prompt_builder"] is not None

    def test_explicit_empty_prompt_overrides_config(self):
        seen = self._run("", "configured prompt")
        assert seen["system_prompt"] == ""
        assert seen["prompt_builder"] is None


class TestAgentsGetWhatTheyAccept:
    """One keyword that a class does not take must not cost it the others."""

    @staticmethod
    def _ask(agent: str, config: ALPConfig | None = None, **kwargs: Any):
        engine = _FakeEngine(
            {
                "content": "Final Answer: hi",
                "usage": {
                    "prompt_tokens": 7,
                    "completion_tokens": 2,
                    "total_tokens": 9,
                },
            }
        )
        system = _FakeSystem(config=config or ALPConfig(), engine=engine)
        result = QueryOrchestrator(system).ask(
            "hi", context=False, agent=agent, **kwargs
        )
        return engine.calls, result

    @pytest.mark.parametrize(
        "agent",
        [
            "simple",
            "orchestrator",
            "native_react",
            "native_openhands",
            "operative",
            "monitor_operative",
            "deep_research",
        ],
    )
    def test_prompt_and_settings_reach_every_agent(self, agent, builtin_agent_types):
        calls, result = self._ask(
            agent,
            system_prompt="MY RULES",
            temperature=0.0,
            max_tokens=33,
            operator_id="op",
        )
        assert (calls[0]["temperature"], calls[0]["max_tokens"]) == (0.0, 33)
        system = [m.content for m in calls[0]["messages"] if m.role == Role.SYSTEM]
        assert len(system) == 1
        assert "MY RULES" in system[0]
        assert result["usage"]["total_tokens"] % 9 == 0
        assert result["usage"]["total_tokens"] > 0

    @pytest.mark.parametrize("agent", ["simple", "native_react", "orchestrator"])
    def test_prompt_file_reaches_the_agent(self, agent, tmp_path, builtin_agent_types):
        (tmp_path / "prompt.md").write_text("FROM THE FILE")
        config = ALPConfig()
        config.agent.system_prompt_path = str(tmp_path / "prompt.md")
        calls, _ = self._ask(agent, config)
        assert "FROM THE FILE" in calls[0]["messages"][0].content

    @pytest.mark.parametrize("agent", ["none", "simple", "native_react"])
    def test_configured_sampling_reaches_the_engine(self, agent, builtin_agent_types):
        config = ALPConfig()
        config.intelligence.top_p = 0.22
        config.intelligence.stop_sequences = "END"
        calls, _ = self._ask(agent, config)
        assert (calls[0]["top_p"], calls[0]["stop"]) == (0.22, ["END"])
        assert not {"top_k", "repetition_penalty"} & calls[0].keys()

    def test_unsupported_keyword_keeps_tools_and_bus(self):
        seen: dict[str, Any] = {}

        class _Agent:
            accepts_tools = True

            def __init__(self, engine, model, *, bus=None, tools=None, max_turns=None):
                seen.update(bus=bus, tools=tools, max_turns=max_turns)

            def run(self, *_, **__):
                return AgentResult(content="hi", turns=1)

        system = _FakeSystem(tools=["a tool"])
        with patch("alp.core.registry.AgentRegistry.get", return_value=_Agent):
            QueryOrchestrator(system).ask(
                "hi", context=False, agent="custom", system_prompt="rules"
            )
        assert seen == {
            "bus": system.bus,
            "tools": ["a tool"],
            "max_turns": system.config.agent.max_turns,
        }

    def test_an_error_in_the_constructor_is_not_hidden(self):
        class _Broken:
            def __init__(self, engine, model, **kwargs):
                raise TypeError("a bug in the agent")

        with (
            patch("alp.core.registry.AgentRegistry.get", return_value=_Broken),
            pytest.raises(TypeError, match="a bug in the agent"),
        ):
            QueryOrchestrator(_FakeSystem()).ask("hi", context=False, agent="custom")


def test_telemetry_counts_only_the_calls_of_this_answer():
    """The bus also carries the model calls of everyone else."""
    from alp.core.events import EventType
    from alp.core.run_context import RunContext, use_run

    system = _FakeSystem(engine=_FakeEngine({"content": ""}))

    def infer(energy: float) -> None:
        system.bus.publish(EventType.INFERENCE_END, {"energy_joules": energy})

    class _Agent:
        def __init__(self, engine, model, *, bus=None):
            pass

        def run(self, *_, **__):
            infer(2.0)
            with use_run(RunContext()):  # another conversation
                infer(500.0)
            return AgentResult(content="ok")

    with patch("alp.core.registry.AgentRegistry.get", return_value=_Agent):
        result = QueryOrchestrator(system).ask("q", context=False, agent="custom")

    assert result["_telemetry"]["inference_calls"] == 1
    assert result["_telemetry"]["energy_joules"] == 2.0

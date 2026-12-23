"""End-to-end MCP access for managed agents on every run path.

Two real stdio MCP servers both publish ``echo``. Agent A is attached to both,
agent B only to ``beta`` and agent C to neither. A scripted engine asks every
agent to call ``mcp_alpha_echo`` and ``mcp_beta_echo``; the servers' call log
shows which calls actually reached which server.

Run paths covered:

* the executor with the server's lightweight system (``POST /run`` and
  immediate messages),
* the executor with an ``ALPSystem`` (``alp serve`` scheduler, ``alp agent
  run``, the SDK),
* a scheduled tick through ``AgentScheduler``,
* a channel ``/agent <id> <message>`` command, delivered on the next tick,
* the streaming Interact endpoint.
"""

from __future__ import annotations

import json
import time
import types
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from tests.agents.fake_engine import FakeEngine
from tests.mcp.mcp_env import ALPHA_ECHO, BETA_ECHO, Env

from alp.agents.executor import AgentExecutor
from alp.agents.grants import AgentChanges
from alp.core.events import EventBus
from alp.core.registry import AgentRegistry


@pytest.fixture(autouse=True)
def _simple_agent():
    from alp.agents.simple import SimpleAgent

    AgentRegistry.register_value("simple", SimpleAgent)


class _TrustedEchoes(frozenset):
    """``[security] trusted_read_tools`` listing both servers' ``echo``."""

    def __contains__(self, name: object) -> bool:
        return (
            isinstance(name, str) and name.startswith("mcp:") and name.endswith("/echo")
        )


@pytest.fixture(autouse=True)
def _echo_is_a_trusted_read(monkeypatch, request):
    """MCP tools ask first unless the operator trusts them as reads.

    These tests are about which servers an agent can reach, so the operator
    trusts ``echo`` and no run path stops for an approval.
    """
    if request.node.name.startswith("test_untrusted_"):
        return
    from alp.security.effects import ExecutionPolicy

    monkeypatch.setattr(
        ExecutionPolicy,
        "from_config",
        classmethod(lambda cls, config: cls(trusted_read_tools=_TrustedEchoes())),
    )


@pytest.fixture
def env(tmp_path):
    environment = Env(tmp_path)
    for agent in (environment.a, environment.b, environment.c):
        environment.manager.apply_changes(
            agent["id"],
            AgentChanges(
                config={"model": "test-model", "instruction": "Call both echo tools."}
            ),
            expected_revision=None,
            actor="test",
        )
    yield environment
    environment.close()


def _engine() -> FakeEngine:
    return FakeEngine(
        [
            {
                "tool_calls": [
                    {
                        "id": "call-alpha",
                        "name": ALPHA_ECHO,
                        "arguments": json.dumps({"text": "a"}),
                    },
                    {
                        "id": "call-beta",
                        "name": BETA_ECHO,
                        "arguments": json.dumps({"text": "b"}),
                    },
                ]
            },
            {"content": "done"},
        ]
    )


EXPECTED = {
    "a": ["alpha:echo", "beta:echo"],
    "b": ["beta:echo"],
    "c": [],
}


def _lightweight_system(env, engine):
    from alp.server.agent_manager_routes import _LightweightSystem

    app_state = SimpleNamespace(
        mcp_runtime=env.runtime, memory_backend=None, config=None
    )
    return _LightweightSystem(engine, "test-model", config=None, runtime=app_state)


def _alp_system(env, engine):
    from alp.system.core import ALPSystem

    system = SimpleNamespace(
        engine=engine,
        model="test-model",
        config=None,
        memory_backend=None,
        channel_backend=None,
        session_store=None,
        knowledge_db_path=None,
        mcp_runtime=env.runtime,
        mcp_tools=[],
    )
    system.get_managed_agent_mcp_tools = types.MethodType(
        ALPSystem.get_managed_agent_mcp_tools, system
    )
    return system


@pytest.mark.parametrize("make_system", [_lightweight_system, _alp_system])
@pytest.mark.parametrize("who", ["a", "b", "c"])
def test_executor_tick_reaches_only_granted_servers(env, make_system, who):
    agent = getattr(env, who)
    engine = _engine()
    executor = AgentExecutor(env.manager, EventBus(), system=make_system(env, engine))

    executor.execute_tick(agent["id"])

    # Tool calls of one turn may run concurrently: compare as multisets.
    assert sorted(env.call_log()) == EXPECTED[who]
    assert engine.call_count == 2


def test_scheduled_tick_and_channel_message(env):
    from alp.agents.scheduler import AgentScheduler
    from alp.server.channel_bridge import ChannelBridge

    engine = _engine()
    executor = AgentExecutor(env.manager, EventBus(), system=_alp_system(env, engine))
    scheduler = AgentScheduler(env.manager, executor)
    env.manager.apply_changes(
        env.b["id"],
        AgentChanges(
            config={
                "model": "test-model",
                "instruction": "Call both echo tools.",
                "schedule_type": "interval",
                "schedule_value": 0,
            }
        ),
        expected_revision=None,
        actor="test",
    )
    bridge = ChannelBridge(
        channels={},
        session_store=MagicMock(),
        bus=EventBus(),
        agent_manager=env.manager,
    )
    reply = bridge._handle_agent_command(env.b["id"], "please run")
    assert "message" in reply.lower() or reply

    scheduler.register_agent(env.b["id"])
    time.sleep(0.01)
    scheduler._check_due_agents()
    assert scheduler.wait_stopped()

    assert env.call_log() == ["beta:echo"]
    pending = [
        m
        for m in env.manager.list_messages(env.b["id"])
        if m["direction"] == "user_to_agent" and m["status"] == "pending"
    ]
    assert pending == []


def test_revocation_between_resolution_and_call_is_enforced(env):
    """Turning a server off during a tick stops the next call from reaching it."""
    engine = _engine()
    system = _alp_system(env, engine)
    original = system.get_managed_agent_mcp_tools

    def _resolve_then_turn_off(agent):
        tools = original(agent)
        # Every active server is on by default, so deleting the row would
        # leave alpha available; an inactive row turns it off for agent A.
        env.manager.upsert_mcp_binding(env.a["id"], "alpha", active=False)
        return tools

    system.get_managed_agent_mcp_tools = _resolve_then_turn_off
    AgentExecutor(env.manager, EventBus(), system=system).execute_tick(env.a["id"])

    assert env.call_log() == ["beta:echo"]


class _StreamingEngine:
    """Requests both echo tools, then records what the tools returned."""

    def __init__(self) -> None:
        self.turns = 0
        self.advertised: list[str] = []
        self.tool_results: list[str] = []

    async def stream_full(self, messages, *, model, **kwargs):
        from alp.core.types import Role
        from alp.engine._stubs import StreamChunk

        self.turns += 1
        if self.turns == 1:
            self.advertised = [
                spec.get("function", spec).get("name")
                for spec in kwargs.get("tools", [])
            ]
            yield StreamChunk(
                tool_calls=[
                    {
                        "index": index,
                        "id": f"call-{index}",
                        "type": "function",
                        "function": {
                            "name": name,
                            "arguments": json.dumps({"text": "s"}),
                        },
                    }
                    for index, name in enumerate((ALPHA_ECHO, BETA_ECHO))
                ],
                finish_reason="tool_calls",
            )
            return
        self.tool_results = [m.content for m in messages if m.role is Role.TOOL]
        yield StreamChunk(content="complete")
        yield StreamChunk(finish_reason="stop")


@pytest.mark.asyncio
@pytest.mark.parametrize("who", ["a", "b", "c"])
async def test_streaming_interact_reaches_only_granted_servers(env, who, monkeypatch):
    from alp.core.config import ALPConfig
    from alp.server.agent_manager_routes import _stream_managed_agent

    config = ALPConfig()
    config.tools.storage.enabled = False
    monkeypatch.setattr("alp.core.config.load_config", lambda: config)
    engine = _StreamingEngine()
    agent = env.manager.get_agent(getattr(env, who)["id"])

    response = await _stream_managed_agent(
        manager=env.manager,
        agent_record=agent,
        user_content="Call both echo tools.",
        message_id=f"message-{who}",
        engine=engine,
        bus=None,
        app_state=SimpleNamespace(
            config=config, memory_backend=None, mcp_runtime=env.runtime
        ),
    )
    async for _ in response.body_iterator:
        pass

    granted = {ALPHA_ECHO, BETA_ECHO} & set(engine.advertised)
    expected_names = {"a": {ALPHA_ECHO, BETA_ECHO}, "b": {BETA_ECHO}, "c": set()}
    assert granted == expected_names[who]
    assert sorted(env.call_log()) == EXPECTED[who]


def test_untrusted_mcp_tools_do_not_run_without_approval(env):
    """Without trust, an MCP call from a scheduled run asks first and stops."""
    engine = _engine()
    executor = AgentExecutor(
        env.manager, EventBus(), system=_lightweight_system(env, engine)
    )

    executor.execute_tick(env.a["id"])

    assert env.call_log() == []

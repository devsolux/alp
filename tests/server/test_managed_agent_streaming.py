"""Managed-agent streaming parity tests (#382, #386, #395).

These exercise the pure helpers extracted from ``_stream_managed_agent`` so the
streaming path's history replay, sampler forwarding, and tool dependency
injection can be verified without a live engine.
"""

from __future__ import annotations

import asyncio
import threading
import time
from types import SimpleNamespace

import pytest

pytest.importorskip("fastapi")  # agent_manager_routes imports FastAPI at module load

from alp.agents._stubs import AgentResult  # noqa: E402
from alp.agents.manager import AgentManager  # noqa: E402
from alp.agents.tool_resolver import instantiate_registered_tool  # noqa: E402
from alp.core.config import ALPConfig  # noqa: E402
from alp.core.run_context import RunContext, current_run  # noqa: E402
from alp.core.types import Role, ToolCall, ToolResult  # noqa: E402
from alp.engine._base import EngineConnectionError  # noqa: E402
from alp.engine._stubs import StreamChunk  # noqa: E402
from alp.server import agent_manager_routes as routes  # noqa: E402
from alp.server.agent_manager_routes import (  # noqa: E402
    _build_managed_system_prompt,
    _replay_history_messages,
    _sampler_kwargs,
)
from alp.tools._stubs import BaseTool, ToolExecutor, ToolSpec  # noqa: E402


class TestReplayHistoryToolCalls:
    """#382 — stored tool_calls must be replayed, not dropped."""

    def test_assistant_tool_calls_are_replayed_with_results(self):
        history = [  # DESC order (newest first), as list_messages returns
            {
                "id": "m2",
                "direction": "agent_to_user",
                "content": "",
                "tool_calls": [
                    {
                        "tool": "shell_exec",
                        "arguments": '{"command":"pwd"}',
                        "result": "/home/u",
                        "success": True,
                        "latency": 1.0,
                    },
                ],
            },
            {
                "id": "m1",
                "direction": "user_to_agent",
                "content": "run pwd",
                "tool_calls": None,
            },
        ]
        msgs = _replay_history_messages(history, exclude_id="current")
        # Chronological: user, assistant(tool_calls), tool(result)
        assert [m.role for m in msgs] == [Role.USER, Role.ASSISTANT, Role.TOOL]
        assistant = msgs[1]
        assert assistant.tool_calls is not None
        assert assistant.tool_calls[0].name == "shell_exec"
        tool_msg = msgs[2]
        assert tool_msg.content == "/home/u"
        # The tool result must reference the assistant's tool_call id.
        assert tool_msg.tool_call_id == assistant.tool_calls[0].id

    def test_plain_assistant_without_tool_calls(self):
        history = [
            {
                "id": "m1",
                "direction": "agent_to_user",
                "content": "hi",
                "tool_calls": None,
            },
        ]
        msgs = _replay_history_messages(history, exclude_id="current")
        assert len(msgs) == 1
        assert msgs[0].role == Role.ASSISTANT
        assert msgs[0].tool_calls is None

    def test_excludes_current_message(self):
        history = [
            {
                "id": "cur",
                "direction": "user_to_agent",
                "content": "now",
                "tool_calls": None,
            },
            {
                "id": "old",
                "direction": "user_to_agent",
                "content": "before",
                "tool_calls": None,
            },
        ]
        msgs = _replay_history_messages(history, exclude_id="cur")
        assert [m.content for m in msgs] == ["before"]


class TestSamplerKwargs:
    """#386 — sampler params forwarded only when set."""

    def test_reads_present_keys(self):
        cfg = {
            "temperature": 0.7,
            "repetition_penalty": 1.1,
            "top_p": 0.9,
            "top_k": 40,
            "min_p": 0.05,
            "frequency_penalty": 0.2,
            "presence_penalty": 0.1,
        }
        out = _sampler_kwargs(cfg)
        assert out == {
            "repetition_penalty": 1.1,
            "top_p": 0.9,
            "top_k": 40,
            "min_p": 0.05,
            "frequency_penalty": 0.2,
            "presence_penalty": 0.1,
        }
        # temperature/max_tokens are handled separately, not here.
        assert "temperature" not in out

    def test_omits_absent_keys(self):
        assert _sampler_kwargs({"temperature": 0.7}) == {}

    def test_none_values_skipped(self):
        assert _sampler_kwargs({"top_p": None, "repetition_penalty": 1.05}) == {
            "repetition_penalty": 1.05
        }


class _FakeTool:
    def __init__(self, **kwargs):
        self.kwargs = kwargs


class TestInstantiateManagedTool:
    """#395 — tools get their dependencies injected."""

    def test_memory_tool_gets_backend(self):
        backend = object()
        tool = instantiate_registered_tool(
            _FakeTool,
            "memory_store",
            engine=object(),
            model="m",
            memory_backend=backend,
        )
        assert tool.kwargs == {"backend": backend}

    def test_llm_tool_gets_engine_and_model(self):
        engine = object()
        tool = instantiate_registered_tool(
            _FakeTool, "llm", engine=engine, model="qwen"
        )
        assert tool.kwargs == {"engine": engine, "model": "qwen"}

    def test_channel_tool_gets_channel(self):
        bridge = object()
        tool = instantiate_registered_tool(
            _FakeTool,
            "channel_send",
            engine=object(),
            model="m",
            channel_backend=bridge,
        )
        assert tool.kwargs == {"channel": bridge}

    def test_plain_tool_gets_no_injection(self):
        tool = instantiate_registered_tool(
            _FakeTool, "calculator", engine=object(), model="m"
        )
        assert tool.kwargs == {}


class TestBuildManagedSystemPrompt:
    """#431 — the streaming managed-agent path must run the agent's
    system_prompt through SystemPromptBuilder so SOUL.md / MEMORY.md /
    USER.md persona files are injected (parity with the CLI/ask path),
    instead of using the raw config system_prompt verbatim.
    """

    def _config_with_soul(self, tmp_path):
        from alp.core.config import (
            MemoryFilesConfig,
            SystemPromptConfig,
        )

        soul = tmp_path / "SOUL.md"
        soul.write_text("You are ALP, a meticulous local-first assistant.")
        # Other persona files point at non-existent paths — only SOUL is set.
        return SimpleNamespace(
            memory_files=MemoryFilesConfig(soul_path=str(soul)),
            system_prompt=SystemPromptConfig(),
        )

    def test_injects_soul_persona(self, tmp_path):
        app_config = self._config_with_soul(tmp_path)
        result = _build_managed_system_prompt(
            system_prompt="You are a helpful assistant.",
            app_config=app_config,
        )
        # The persona file content is injected (the #431 fix)...
        assert "meticulous local-first assistant" in result
        # ...alongside the agent's own template.
        assert "You are a helpful assistant." in result

    def test_agent_template_is_preserved(self, tmp_path):
        from alp.core.config import MemoryFilesConfig, SystemPromptConfig

        # No persona files configured (all default paths).
        app_config = SimpleNamespace(
            memory_files=MemoryFilesConfig(),
            system_prompt=SystemPromptConfig(),
        )
        result = _build_managed_system_prompt(
            system_prompt="Plain agent.",
            app_config=app_config,
        )
        # The agent's own template is carried into the assembled prompt.
        assert "Plain agent." in result

    def test_matches_cli_builder_output(self, tmp_path):
        """Parity check: the helper produces exactly what a directly-
        constructed SystemPromptBuilder produces (same path the CLI uses),
        so streaming chat and `alp ask` assemble the prompt identically.
        """
        from alp.core.config import MemoryFilesConfig, SystemPromptConfig
        from alp.prompt.builder import SystemPromptBuilder

        app_config = SimpleNamespace(
            memory_files=MemoryFilesConfig(),
            system_prompt=SystemPromptConfig(),
        )
        helper_out = _build_managed_system_prompt("Agent X.", app_config)
        direct_out = SystemPromptBuilder(
            agent_template="Agent X.",
            memory_files_config=app_config.memory_files,
            system_prompt_config=app_config.system_prompt,
        ).build()
        assert helper_out == direct_out


class _Tool(BaseTool):
    """A tool that only does what the test wants to happen during the call."""

    tool_id = "probe"

    def __init__(self, during_the_call=lambda: None) -> None:
        self._during_the_call = during_the_call

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="probe",
            description="probe",
            parameters={"type": "object", "properties": {}},
        )

    def execute(self, **params) -> ToolResult:
        self._during_the_call()
        return ToolResult(tool_name="probe", content="found")


_CALL = [
    {"index": 0, "id": "c1", "function": {"name": "probe", "arguments": "{}"}},
]


class _Turn:
    """One agent with a tick that streams an answer."""

    def __init__(self, manager, monkeypatch, tool) -> None:
        self.manager = manager
        self.run = RunContext()
        toolkit = SimpleNamespace(
            instances=[tool],
            openai_specs=[],
            by_name={"probe": tool},
            close=lambda: None,
        )
        monkeypatch.setattr(routes, "resolve_agent_tools", lambda *a, **k: toolkit)

    async def start(self, agent_type: str, engine=None):
        manager = self.manager
        agent = manager.create_agent(name="streamer", agent_type=agent_type)
        self.agent_id = agent["id"]
        self.token = manager.start_tick(self.agent_id)
        message = manager.send_message(self.agent_id, "question")
        return await routes._stream_managed_agent(
            manager=manager,
            agent_record=agent,
            user_content="question",
            message_id=message["id"],
            engine=engine,
            bus=None,
            app_state=SimpleNamespace(config=ALPConfig(), model="m"),
            on_complete=lambda: manager.end_tick(self.agent_id, self.token),
            keep_alive=lambda: manager.keep_tick_alive(self.agent_id, self.token),
            run=self.run,
        )

    def answers(self) -> list[dict]:
        messages = self.manager.list_messages(self.agent_id)
        return [m for m in messages if m["direction"] == "agent_to_user"]

    def status(self) -> str:
        return self.manager.get_agent(self.agent_id)["status"]


@pytest.fixture
def manager(tmp_path):
    store = AgentManager(str(tmp_path / "agents.db"))
    yield store
    store.close()


@pytest.fixture
def turn(manager, monkeypatch):
    return lambda tool=None: _Turn(manager, monkeypatch, tool or _Tool())


async def _read(response) -> str:
    """The whole stream, followed by what Starlette does after it."""
    text = "".join([part async for part in response.body_iterator])
    await response.background()
    return text


async def _eventually(condition) -> None:
    for _ in range(500):
        if condition():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("it did not happen in time")


def _research_agent(monkeypatch, run) -> None:
    """Let ``run(execute)`` be the deep research agent's whole work."""

    class _Agent:
        def __init__(self, *, tools, **_) -> None:
            self._executor = ToolExecutor(tools=tools)

        def run(self, query):
            call = ToolCall(id="c1", name="probe", arguments="{}")
            return run(lambda: self._executor.execute(call))

    monkeypatch.setattr("alp.agents.deep_research.DeepResearchAgent", _Agent)


class TestResearchStream:
    """The research goes on without its stream, so it saves the answer itself."""

    @pytest.mark.asyncio
    async def test_a_lost_client_does_not_lose_the_answer(self, turn, monkeypatch):
        leave, left = threading.Event(), threading.Event()

        def research(execute):
            execute()
            leave.set()
            assert left.wait(5)
            return AgentResult(content="the report")

        _research_agent(monkeypatch, research)
        current = turn()
        response = await current.start("deep_research")

        async def read() -> None:
            async for _ in response.body_iterator:
                pass

        client = asyncio.create_task(read())
        await asyncio.to_thread(leave.wait, 5)
        client.cancel()
        with pytest.raises(asyncio.CancelledError):
            await client
        await response.background()
        assert current.status() == "running"
        left.set()
        await _eventually(lambda: current.status() == "idle")

        (answer,) = current.answers()
        assert answer["content"] == "the report"
        assert [call["result"] for call in answer["tool_calls"]] == ["found"]

    @pytest.mark.asyncio
    async def test_a_read_answer_is_saved_once(self, turn, monkeypatch):
        def research(execute):
            execute()
            return AgentResult(content="the report")

        _research_agent(monkeypatch, research)
        current = turn()

        text = await _read(await current.start("deep_research"))

        assert text.endswith("data: [DONE]\n\n")
        assert "event: tool_call_end" in text
        (answer,) = current.answers()
        assert answer["content"] == "the report"
        assert [call["tool"] for call in answer["tool_calls"]] == ["probe"]

    @pytest.mark.asyncio
    async def test_a_silent_run_is_cancelled(self, turn, monkeypatch):
        """Otherwise it works on after the person read that it timed out."""
        monkeypatch.setattr(routes, "_RESEARCH_SILENCE_TIMEOUT", 0.05)
        reasons = []

        def research(execute):
            assert current_run().wait_cancelled(5)
            reasons.append(current_run().cancel_reason)
            return AgentResult(content="stopped")

        _research_agent(monkeypatch, research)
        current = turn()

        text = await _read(await current.start("deep_research"))

        assert "Agent timed out." in text
        await _eventually(lambda: current.status() == "idle")
        assert reasons == ["timeout"]


class TestStreamHoldsItsTick:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("agent_type", ["simple", "deep_research"])
    async def test_a_long_turn_is_not_taken_for_dead(
        self, turn, manager, monkeypatch, agent_type
    ):
        """A model or an approval may take longer than a tick can be silent."""
        monkeypatch.setattr(manager, "_TICK_HEARTBEAT_SECONDS", 0.02)
        refused = []

        def second_turn_after_a_while() -> None:
            long_ago = time.time() - manager._STALE_TICK_SECONDS - 1
            with manager._conn:
                manager._conn.execute(
                    "UPDATE managed_agents SET updated_at = ?", (long_ago,)
                )
            deadline = time.monotonic() + 10
            while manager.get_agent(current.agent_id)["updated_at"] == long_ago:
                if time.monotonic() > deadline:
                    break
                time.sleep(0.01)
            try:
                manager.start_tick(current.agent_id)
            except ValueError as exc:
                refused.append(str(exc))

        class _Engine:
            async def stream_full(self, messages, **kwargs):
                await asyncio.to_thread(second_turn_after_a_while)
                yield StreamChunk(content="answer", finish_reason="stop")

        def research(execute):
            second_turn_after_a_while()
            return AgentResult(content="answer")

        _research_agent(monkeypatch, research)
        current = turn()

        await _read(await current.start(agent_type, _Engine()))

        assert len(refused) == 1 and "already executing" in refused[0]
        await _eventually(lambda: current.status() == "idle")

    @pytest.mark.asyncio
    async def test_a_stream_that_fails_releases_its_tick(self, turn, monkeypatch):
        """The background task does not run after an error in the stream."""

        class _Engine:
            async def stream_full(self, messages, **kwargs):
                yield StreamChunk(content="Let me look.", tool_calls=_CALL)
                yield StreamChunk(finish_reason="tool_calls")

        def broken(arguments):
            raise RuntimeError("no preview")

        monkeypatch.setattr(routes, "_preview_tool_args", broken)
        current = turn()
        response = await current.start("simple", _Engine())

        with pytest.raises(RuntimeError, match="no preview"):
            async for _ in response.body_iterator:
                pass

        assert current.status() == "idle"
        assert [a["content"] for a in current.answers()] == ["Let me look."]


class TestStreamStops:
    @pytest.mark.asyncio
    async def test_a_cancelled_run_asks_the_model_no_more(self, turn):
        calls = []

        class _Engine:
            async def stream_full(self, messages, **kwargs):
                calls.append(len(messages))
                yield StreamChunk(content="Let me look.", tool_calls=_CALL)
                yield StreamChunk(finish_reason="tool_calls")

        current = turn(_Tool(lambda: current.run.cancel()))

        text = await _read(await current.start("simple", _Engine()))

        assert len(calls) == 1
        assert "was cancelled before it finished" in text
        (answer,) = current.answers()
        assert answer["content"] == (
            "Let me look.\n\nThe run was cancelled before it finished."
        )

    @pytest.mark.asyncio
    async def test_a_cut_off_answer_is_not_saved_as_a_whole_one(self, turn):
        class _Engine:
            async def stream_full(self, messages, **kwargs):
                yield StreamChunk(content="The first half")
                raise EngineConnectionError("the model crashed")

        current = turn()
        text = await _read(await current.start("simple", _Engine()))

        assert "Error: the model crashed" in text
        (answer,) = current.answers()
        assert answer["content"] == "The first half\n\nError: the model crashed"

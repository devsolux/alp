"""What the operative agents keep between ticks, with the real stores."""

from __future__ import annotations

import json

import pytest

from alp.agents.monitor_operative import MonitorOperativeAgent
from alp.agents.operative import OperativeAgent
from alp.core.types import ToolResult
from alp.sessions.session import SessionStore
from alp.tools._stubs import BaseTool, ToolSpec
from alp.tools.storage.bm25 import BM25Memory
from alp.tools.storage.sqlite import SQLiteMemory
from alp.tools.storage_tools import MemoryStoreTool
from tests.agents.fake_engine import FakeEngine

AGENTS = {"operator": OperativeAgent, "monitor_operative": MonitorOperativeAgent}


@pytest.fixture
def memory(tmp_path):
    backend = SQLiteMemory(tmp_path / "memory.db")
    yield backend
    backend.close()


@pytest.fixture
def sessions(tmp_path):
    store = SessionStore(tmp_path / "sessions.db")
    yield store
    store.close()


@pytest.fixture(params=sorted(AGENTS))
def namespace(request):
    return request.param


class _Page(BaseTool):
    """A tool with a long result."""

    tool_id = "page"

    def __init__(self, content: str, success: bool = True) -> None:
        self._result = ToolResult(tool_name="page", content=content, success=success)

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(name="page", description="Read the page.", parameters={})

    def execute(self, **params) -> ToolResult:
        return self._result


def _call(name: str, **arguments) -> dict:
    return {
        "content": "",
        "tool_calls": [{"id": "c1", "name": name, "arguments": json.dumps(arguments)}],
    }


def _tick(namespace, responses, *, operator_id="op", **kwargs):
    """Run one tick; return its engine and result."""
    engine = FakeEngine(
        [r if isinstance(r, dict) else {"content": r} for r in responses]
    )
    agent = AGENTS[namespace](engine, "m", operator_id=operator_id, **kwargs)
    return engine, agent.run("Tick.")


def _sources(memory, query):
    return sorted(r.source for r in memory.retrieve(query, top_k=100))


class TestState:
    def test_next_tick_starts_from_the_last_one(self, namespace, memory, sessions):
        stores = {"memory_backend": memory, "session_store": sessions}
        _tick(namespace, ["Saw 3 alerts."], **stores)
        engine, _ = _tick(namespace, ["Nothing new."], **stores)

        system, *conversation = engine.last_messages
        assert "Saw 3 alerts." in system.content
        assert [(m.role.value, m.content) for m in conversation] == [
            ("user", "Tick."),
            ("assistant", "Saw 3 alerts."),
            ("user", "Tick."),
        ]

    def test_only_the_last_state_of_each_operator_is_kept(self, namespace, memory):
        for answer in ("first", "second"):
            for operator_id in ("a", "b"):
                _tick(
                    namespace,
                    [f"{answer} of {operator_id}"],
                    operator_id=operator_id,
                    memory_backend=memory,
                )
        assert memory.count() == 2
        engine, _ = _tick(namespace, ["x"], operator_id="a", memory_backend=memory)
        prompt = engine.last_messages[0].content
        assert "second of a" in prompt
        assert "first of a" not in prompt
        assert "of b" not in prompt

    def test_similar_documents_do_not_hide_the_state(self, namespace, memory):
        _tick(namespace, ["THE STATE"], memory_backend=memory)
        for number in range(60):
            memory.store(f"{namespace} op state {number}", source=f"{namespace}:op:x")
        engine, _ = _tick(namespace, ["x"], memory_backend=memory)
        assert "THE STATE" in engine.last_messages[0].content

    def test_backend_that_cannot_replace_uses_the_newest(self, namespace):
        memory = BM25Memory()
        for answer in ("first", "second", "third"):
            engine, _ = _tick(namespace, [answer], memory_backend=memory)
        assert "second" in engine.last_messages[0].content
        assert "first" not in engine.last_messages[0].content

    @pytest.mark.parametrize("argument", ["source", "key"])
    def test_state_the_agent_stored_is_kept(self, namespace, memory, argument):
        """The bundled operators store their state with the memory_store tool."""
        arguments = {"content": "MY STATE", argument: f"{namespace}:op:state"}
        _tick(
            namespace,
            [_call("memory_store", **arguments), "Done for today."],
            tools=[MemoryStoreTool(backend=memory)],
            memory_backend=memory,
        )
        engine, _ = _tick(namespace, ["x"], memory_backend=memory)
        prompt = engine.last_messages[0].content
        assert "MY STATE" in prompt
        assert "Done for today." not in prompt

    def test_blank_answer_keeps_the_state(self, namespace, memory, sessions):
        stores = {"memory_backend": memory, "session_store": sessions}
        _tick(namespace, ["waiting for a reply"], **stores)
        _tick(namespace, [" \n\t"], **stores)
        engine, _ = _tick(namespace, ["x"], **stores)
        system, *conversation = engine.last_messages
        assert "waiting for a reply" in system.content
        assert all(m.content.strip() for m in conversation)

    def test_failures_are_reported_and_do_not_end_the_tick(
        self, namespace, tmp_path, caplog
    ):
        class _Broken:
            def __getattr__(self, name):
                raise RuntimeError("disk is full")

        _, result = _tick(
            namespace,
            ["The answer."],
            memory_backend=_Broken(),
            session_store=_Broken(),
        )
        assert result.content == "The answer."
        warnings = [r.message for r in caplog.records if r.levelname == "WARNING"]
        for action in ("recall the state", "save the state"):
            assert any(action in w and "disk is full" in w for w in warnings), action
        for action in ("load the session", "save the session"):
            assert any(action in w and "disk is full" in w for w in warnings), action


class TestFindings:
    """``memory_extraction`` of the monitor agent."""

    PAGE = "The database ran out of disk space, so the API returned errors. " * 3
    RELATIONS = json.dumps(
        [
            {"cause": "full disk", "effect": "API errors", "confidence": 0.9},
            {"cause": "no effect given"},
        ]
    )

    def _run(self, memory, strategy, responses, *, page=PAGE, success=True):
        return _tick(
            "monitor_operative",
            [_call("page"), *responses],
            tools=[_Page(page, success)],
            memory_backend=memory,
            memory_extraction=strategy,
            observation_compression="none",
        )

    @pytest.mark.parametrize(
        "extraction",
        [RELATIONS, f"<think>[hm]</think>\n{RELATIONS}", f"```json\n{RELATIONS}\n```"],
    )
    def test_causality_is_found_by_a_search(self, memory, extraction):
        for _ in range(2):  # The same finding again replaces itself.
            self._run(memory, "causality_graph", [extraction, "Done."])

        (finding,) = [
            r for r in memory.retrieve("disk errors") if ":causality:" in r.source
        ]
        assert finding.content == "full disk causes API errors"
        assert finding.metadata == {
            "kind": "causality",
            "tool": "page",
            "confidence": 0.9,
        }

    @pytest.mark.parametrize("strategy", ["scratchpad", "structured_json"])
    def test_other_strategies_store_the_result(self, memory, strategy):
        self._run(memory, strategy, ["Done."])
        kind = {"scratchpad": "scratchpad", "structured_json": "structured"}[strategy]
        assert any(f":{kind}:page:" in s for s in _sources(memory, "database"))

    def test_failed_tools_cost_no_extraction(self, memory):
        engine, result = self._run(memory, "causality_graph", ["Done."], success=False)
        assert result.content == "Done."
        assert engine.call_count == 2

    def test_unusable_extraction_is_reported(self, memory, caplog):
        _, result = self._run(memory, "causality_graph", ["no JSON", "Done."])
        assert result.content == "Done."
        assert "Causality extraction failed" in caplog.text

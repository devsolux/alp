"""Tests for web Deep Research planner engine selection."""

from __future__ import annotations

import asyncio
import sqlite3
import threading
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest

from alp.agents.research_loop import DEFAULT_PLANNER_MODEL
from alp.core.config import ALPConfig
from alp.core.events import EventBus
from alp.core.types import Message, Role
from alp.server import research_router
from alp.telemetry.instrumented_engine import InstrumentedEngine


class _DummyEngine:
    def __init__(self, servable: bool = True) -> None:
        self.servable = servable

    def can_serve(self, model: str) -> bool:
        return self.servable


def test_resolve_planner_config_uses_chat_defaults() -> None:
    cfg = ALPConfig()
    cfg.engine.default = "lmstudio"
    cfg.intelligence.default_model = "local-model"

    assert research_router._resolve_planner_config(cfg) == (
        "lmstudio",
        "local-model",
    )


def test_resolve_planner_config_prefers_active_chat_runtime() -> None:
    cfg = ALPConfig()
    cfg.engine.default = "ollama"
    cfg.intelligence.default_model = ""

    assert research_router._resolve_planner_config(
        cfg,
        active_engine_key="lmstudio",
        active_model="server-model",
        request_model="selected-model",
    ) == (
        "lmstudio",
        "selected-model",
    )


def test_resolve_planner_config_uses_server_model_before_fallback_default() -> None:
    cfg = ALPConfig()
    cfg.engine.default = "ollama"
    cfg.intelligence.default_model = ""
    cfg.server.model = "serve-model"

    assert research_router._resolve_planner_config(cfg) == (
        "ollama",
        "serve-model",
    )


def test_resolve_planner_config_allows_deep_research_override() -> None:
    cfg = ALPConfig()
    cfg.engine.default = "lmstudio"
    cfg.intelligence.default_model = "chat-model"
    cfg.deep_research.engine = "vllm"
    cfg.deep_research.model = "planner-model"

    assert research_router._resolve_planner_config(cfg) == (
        "vllm",
        "planner-model",
    )


def test_resolve_planner_config_allows_partial_model_override() -> None:
    cfg = ALPConfig()
    cfg.engine.default = "lmstudio"
    cfg.intelligence.default_model = "chat-model"
    cfg.deep_research.model = "planner-model"

    assert research_router._resolve_planner_config(cfg) == (
        "lmstudio",
        "planner-model",
    )


def test_resolve_planner_config_allows_partial_engine_override() -> None:
    cfg = ALPConfig()
    cfg.engine.default = "lmstudio"
    cfg.intelligence.default_model = "chat-model"
    cfg.deep_research.engine = "vllm"

    assert research_router._resolve_planner_config(cfg) == (
        "vllm",
        "chat-model",
    )


def test_resolve_planner_config_keeps_fallback_when_unconfigured() -> None:
    cfg = ALPConfig()
    cfg.engine.default = ""
    cfg.intelligence.default_model = ""

    assert research_router._resolve_planner_config(cfg) == (
        "ollama",
        DEFAULT_PLANNER_MODEL,
    )


def test_build_planner_engine_uses_configured_engine(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = ALPConfig()
    cfg.engine.default = "lmstudio"
    cfg.intelligence.default_model = "local-model"
    engine = _DummyEngine()
    calls: list[tuple[str | None, str | None]] = []

    def fake_get_engine(
        config: ALPConfig,
        engine_key: str | None = None,
        model: str | None = None,
    ) -> tuple[str, _DummyEngine]:
        calls.append((engine_key, model))
        return "lmstudio", engine

    monkeypatch.setattr(research_router, "get_engine", fake_get_engine)

    engine_key, resolved_engine, model = research_router._build_planner_engine(cfg)

    assert calls == [("lmstudio", "local-model")]
    assert engine_key == "lmstudio"
    assert resolved_engine is engine
    assert model == "local-model"


def test_build_planner_engine_uses_active_engine_without_config_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = ALPConfig()
    cfg.engine.default = "ollama"
    cfg.intelligence.default_model = ""
    active_engine = _DummyEngine()

    def fail_get_engine(*args: object, **kwargs: object) -> None:
        raise AssertionError("should use the live app engine")

    monkeypatch.setattr(research_router, "get_engine", fail_get_engine)

    engine_key, resolved_engine, model = research_router._build_planner_engine(
        cfg,
        active_engine=active_engine,
        active_engine_key="lmstudio",
        active_model="server-model",
        request_model="selected-model",
    )

    assert engine_key == "lmstudio"
    assert resolved_engine is active_engine
    assert model == "selected-model"


def test_build_planner_engine_rejects_active_engine_that_cannot_serve_model() -> None:
    cfg = ALPConfig()

    with pytest.raises(RuntimeError, match="selected-model"):
        research_router._build_planner_engine(
            cfg,
            active_engine=_DummyEngine(servable=False),
            active_engine_key="cloud",
            request_model="selected-model",
        )


def test_build_planner_engine_honors_explicit_deep_research_engine(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = ALPConfig()
    cfg.deep_research.engine = "vllm"
    cfg.deep_research.model = "planner-model"
    active_engine = _DummyEngine()
    planner_engine = _DummyEngine()

    def fake_get_engine(
        config: ALPConfig,
        engine_key: str | None = None,
        model: str | None = None,
    ) -> tuple[str, _DummyEngine]:
        assert engine_key == "vllm"
        assert model == "planner-model"
        return "vllm", planner_engine

    monkeypatch.setattr(research_router, "get_engine", fake_get_engine)

    engine_key, resolved_engine, model = research_router._build_planner_engine(
        cfg,
        active_engine=active_engine,
        active_engine_key="lmstudio",
        active_model="chat-model",
        request_model="selected-model",
    )

    assert engine_key == "vllm"
    assert resolved_engine is planner_engine
    assert model == "planner-model"


def test_research_route_passes_live_engine_and_selected_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, object] = {}
    active_engine = _DummyEngine()

    def fake_stream(query: str, **kwargs: object):
        captured["query"] = query
        captured.update(kwargs)

        async def gen():
            yield 'data: {"type":"done","usage":{}}\n\n'

        return gen()

    request = SimpleNamespace(
        app=SimpleNamespace(
            state=SimpleNamespace(
                engine=active_engine,
                engine_name="lmstudio",
                model="server-model",
            )
        )
    )

    monkeypatch.setattr(research_router, "_stream_research", fake_stream)

    response = asyncio.run(
        research_router.research(
            research_router.ResearchRequest(
                query="find notes",
                model="selected-model",
            ),
            request,  # type: ignore[arg-type]
        )
    )

    assert response.media_type == "text/event-stream"
    assert captured == {
        "query": "find notes",
        "active_engine": active_engine,
        "active_engine_key": "lmstudio",
        "active_model": "server-model",
        "request_model": "selected-model",
        "bus": None,
    }


def test_build_planner_engine_rejects_fallback_engine(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = ALPConfig()
    cfg.engine.default = "lmstudio"
    cfg.intelligence.default_model = "local-model"

    def fake_get_engine(
        config: ALPConfig,
        engine_key: str | None = None,
        model: str | None = None,
    ) -> tuple[str, _DummyEngine]:
        return "ollama", _DummyEngine()

    monkeypatch.setattr(research_router, "get_engine", fake_get_engine)

    with pytest.raises(RuntimeError, match="lmstudio"):
        research_router._build_planner_engine(cfg)


def test_build_planner_engine_rejects_unavailable_engine(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = ALPConfig()
    cfg.engine.default = "lmstudio"
    cfg.intelligence.default_model = "local-model"

    monkeypatch.setattr(research_router, "get_engine", lambda *args, **kwargs: None)

    with pytest.raises(RuntimeError, match="local-model"):
        research_router._build_planner_engine(cfg)


class _FakeResearchAgent:
    """Answers at once and reports its token usage."""

    def __init__(self, *, engine, on_event, **_kwargs) -> None:
        self.engine = engine
        self.on_event = on_event

    def run(self, query: str) -> SimpleNamespace:
        self.engine.generate([Message(role=Role.USER, content=query)], model="m")
        self.on_event({"type": "final_answer", "text": "A"})
        return SimpleNamespace(
            usage={"prompt_tokens": 5, "completion_tokens": 7, "total_tokens": 12}
        )


class _PlannerEngine(_DummyEngine):
    engine_id = "ollama"

    def __init__(self) -> None:
        super().__init__()
        self.prompts: list[str] = []

    def generate(self, messages, *, model, **kwargs):
        self.prompts.extend(m.content for m in messages)
        return {"content": "A", "usage": {}}


class _FakeKnowledgeStore:
    """Counts the stores that are open."""

    opened = 0
    closed = 0

    def __init__(self) -> None:
        type(self).opened += 1

    def close(self) -> None:
        type(self).closed += 1


@pytest.fixture
def knowledge_stores(monkeypatch) -> type[_FakeKnowledgeStore]:
    monkeypatch.setattr(_FakeKnowledgeStore, "opened", 0)
    monkeypatch.setattr(_FakeKnowledgeStore, "closed", 0)
    monkeypatch.setattr(research_router, "KnowledgeStore", _FakeKnowledgeStore)
    return _FakeKnowledgeStore


@pytest.fixture
def run_research(tmp_path, monkeypatch, knowledge_stores):
    """Run one research request; return the recorded (agent, tokens) rows."""
    cfg = ALPConfig()
    cfg.telemetry.db_path = str(tmp_path / "custom" / "telemetry.db")
    (tmp_path / "custom").mkdir()
    default_dir = tmp_path / "default"
    default_dir.mkdir()
    monkeypatch.setenv("ALP_HOME", str(default_dir))
    monkeypatch.setattr("alp.core.config.DEFAULT_CONFIG_DIR", default_dir)
    monkeypatch.setattr(research_router, "load_config", lambda: cfg)
    monkeypatch.setattr(research_router, "ResearchAgent", _FakeResearchAgent)
    monkeypatch.setattr(research_router, "HybridSearch", lambda *args: None)
    monkeypatch.setattr(research_router, "available_embedder", lambda config: None)

    def run(engine, query: str = "q") -> list[tuple[str, int]]:
        async def drain() -> str:
            stream = research_router._stream_research(query, active_engine=engine)
            return "".join([frame async for frame in stream])

        assert '"type": "error"' not in asyncio.run(drain())
        assert not (default_dir / "telemetry.db").exists()
        path = Path(cfg.telemetry.db_path)
        if not path.exists():
            return []
        with closing(sqlite3.connect(path)) as conn:
            return conn.execute("SELECT agent, total_tokens FROM telemetry").fetchall()

    run.config = cfg
    return run


@pytest.fixture
def opened_stores(monkeypatch) -> list[Path]:
    """Every telemetry database the research route tries to write to."""
    opened: list[Path] = []

    def open_store(path):
        opened.append(Path(path))
        raise OSError("this test only watches")

    monkeypatch.setattr(research_router, "TelemetryStore", open_store)
    return opened


def test_research_records_nothing_while_telemetry_is_off(
    run_research, opened_stores
) -> None:
    run_research.config.telemetry.enabled = False

    run_research(_PlannerEngine())

    assert opened_stores == []


def test_research_records_to_the_configured_database(run_research) -> None:
    run_research.config.telemetry.enabled = True

    assert run_research(_PlannerEngine()) == [("research", 12)]


def test_research_does_not_count_an_instrumented_engine_twice(
    run_research, opened_stores
) -> None:
    """The server's engine records every planner call itself."""
    run_research.config.telemetry.enabled = True

    run_research(InstrumentedEngine(_PlannerEngine(), EventBus()))

    assert opened_stores == []


def test_a_dedicated_planner_engine_gets_the_redacted_query(
    run_research, monkeypatch
) -> None:
    cfg = run_research.config
    cfg.deep_research.engine = "vllm"
    planner = _PlannerEngine()
    monkeypatch.setattr(
        research_router, "get_engine", lambda *args, **kwargs: ("vllm", planner)
    )
    secret = "AKIA" + "IOSFODNN7" + "EXAMPLE"

    run_research(_PlannerEngine(), f"look up {secret}")

    assert "look up" in planner.prompts[0]
    assert secret not in planner.prompts[0]


def _research_frames(engine) -> str:
    async def drain() -> str:
        stream = research_router._stream_research("q", active_engine=engine)
        return "".join([frame async for frame in stream])

    return asyncio.run(asyncio.wait_for(drain(), timeout=30))


def test_research_is_set_up_off_the_event_loop(run_research, monkeypatch) -> None:
    """Choosing the planner engine and the embedder asks model servers."""
    threads: dict[str, int] = {}
    cfg = run_research.config
    cfg.deep_research.engine = "vllm"

    def get_engine(*args, **kwargs):
        threads["engine"] = threading.get_ident()
        return "vllm", _PlannerEngine()

    def available_embedder(config):
        threads["embedder"] = threading.get_ident()

    monkeypatch.setattr(research_router, "get_engine", get_engine)
    monkeypatch.setattr(research_router, "available_embedder", available_embedder)

    run_research(_PlannerEngine())

    assert set(threads) == {"engine", "embedder"}
    assert threading.get_ident() not in threads.values()


def test_research_closes_its_knowledge_store(run_research, knowledge_stores) -> None:
    run_research(_PlannerEngine())

    assert (knowledge_stores.opened, knowledge_stores.closed) == (1, 1)


@pytest.mark.parametrize("broken", ["setup", "sampler", "agent"])
def test_failed_research_ends_the_stream_and_closes_the_store(
    run_research, knowledge_stores, monkeypatch, broken: str
) -> None:
    def fail(*args, **kwargs):
        raise RuntimeError(f"broken {broken}")

    target = {
        "setup": (research_router, "HybridSearch"),
        "sampler": (research_router._LiveGPUSampler, "start"),
        "agent": (_FakeResearchAgent, "run"),
    }[broken]
    monkeypatch.setattr(*target, fail)

    frames = _research_frames(_PlannerEngine())

    assert f"broken {broken}" in frames
    assert '"type": "done"' in frames
    assert (knowledge_stores.opened, knowledge_stores.closed) == (1, 1)

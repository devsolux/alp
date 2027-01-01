"""Tests for InstrumentedEngine, GuardrailsEngine, and MultiEngine stream_full
delegation."""

from __future__ import annotations

import threading
from collections.abc import AsyncIterator
from typing import Any

import pytest

from alp.core.events import EventBus
from alp.core.types import Message, Role
from alp.engine._stubs import InferenceEngine, StreamChunk
from alp.engine.multi import MultiEngine
from alp.security.guardrails import GuardrailsEngine
from alp.telemetry.instrumented_engine import InstrumentedEngine


def test_multi_engine_preserves_known_owner_when_discovery_fails(monkeypatch):
    engine = _FakeStreamFullEngine([])
    monkeypatch.setattr(engine, "list_models", lambda: ["private/model"])
    multi = MultiEngine([("local", engine)])

    def unavailable():
        raise RuntimeError("metadata unavailable")

    monkeypatch.setattr(engine, "list_models", unavailable)
    multi._refresh_map()
    assert multi.engine_key_for("private/model") == "local"
    assert multi._engine_for("private/model") is engine


@pytest.mark.parametrize("method", ["stream", "stream_full"])
@pytest.mark.parametrize("model", ["new-model", "missing"])
@pytest.mark.asyncio
async def test_multi_engine_looks_for_a_new_model_off_the_event_loop(
    monkeypatch, method, model
):
    """Regression: it asked every engine for its models on the event loop, and a
    server that is slow to answer stopped all other requests."""
    engine = _FakeStreamFullEngine([StreamChunk(content="ok")])
    multi = MultiEngine([("local", engine)])
    threads = []

    def list_models():
        threads.append(threading.current_thread())
        return ["new-model"]

    monkeypatch.setattr(engine, "list_models", list_models)
    stream = getattr(multi, method)([Message(role=Role.USER, content="x")], model=model)

    if model == "missing":
        with pytest.raises(ValueError, match="'missing' not found in any engine"):
            await anext(stream)
    else:
        assert [getattr(c, "content", c) async for c in stream] == ["ok"]
    assert len(threads) == 1
    assert threads[0] is not threading.current_thread()


def test_multi_engine_honors_healthy_model_removal(monkeypatch):
    engine = _FakeStreamFullEngine([])
    monkeypatch.setattr(engine, "list_models", lambda: ["private/model"])
    multi = MultiEngine([("local", engine)])
    monkeypatch.setattr(engine, "list_models", lambda: [])
    multi._refresh_map()
    assert multi.engine_key_for("private/model") is None


def test_multi_engine_replaces_and_drops_one_entry(monkeypatch):
    def engine_with(model: str) -> _FakeStreamFullEngine:
        engine = _FakeStreamFullEngine([])
        monkeypatch.setattr(engine, "list_models", lambda: [model])
        return engine

    local, old, new = (engine_with(m) for m in ("local-m", "old-m", "new-m"))
    multi = MultiEngine([("local", local), ("cloud", old)])

    assert multi.replace_engine("cloud", new) == [old]
    assert multi.engine_key_for("new-m") == "cloud"
    assert multi.engine_key_for("old-m") is None

    assert multi.replace_engine("cloud", None) == [new]
    assert multi.list_models() == ["local-m"]


# ---------------------------------------------------------------------------
# Fake engine that yields predetermined StreamChunks via stream_full
# ---------------------------------------------------------------------------


class _FakeStreamFullEngine(InferenceEngine):
    engine_id = "fake-sf"

    def __init__(self, chunks: list[StreamChunk]) -> None:
        self._chunks = chunks

    def generate(self, messages, *, model, **kwargs) -> dict[str, Any]:
        return {"content": "ok", "usage": {}}

    async def stream(self, messages, *, model, **kwargs) -> AsyncIterator[str]:
        yield "ok"

    async def stream_full(
        self, messages, *, model, **kwargs
    ) -> AsyncIterator[StreamChunk]:
        for c in self._chunks:
            yield c

    def list_models(self) -> list[str]:
        return ["fake-model"]

    def health(self) -> bool:
        return True


# ---------------------------------------------------------------------------
# InstrumentedEngine.stream_full delegation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_instrumented_delegates_stream_full():
    """InstrumentedEngine.stream_full delegates to inner engine."""
    expected = [
        StreamChunk(content="Hello"),
        StreamChunk(content=" world"),
        StreamChunk(finish_reason="stop"),
    ]
    inner = _FakeStreamFullEngine(expected)
    bus = EventBus(record_history=True)
    engine = InstrumentedEngine(inner, bus)

    result = []
    async for chunk in engine.stream_full(
        [Message(role=Role.USER, content="test")],
        model="fake-model",
    ):
        result.append(chunk)

    assert len(result) == 3
    assert result[0].content == "Hello"
    assert result[1].content == " world"
    assert result[2].finish_reason == "stop"


# ---------------------------------------------------------------------------
# GuardrailsEngine.stream_full delegation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_guardrails_delegates_stream_full():
    """GuardrailsEngine.stream_full delegates to wrapped engine."""
    expected = [
        StreamChunk(content="safe output"),
        StreamChunk(finish_reason="stop"),
    ]
    inner = _FakeStreamFullEngine(expected)
    engine = GuardrailsEngine(inner, scanners=[])

    result = []
    async for chunk in engine.stream_full(
        [Message(role=Role.USER, content="test")],
        model="fake-model",
    ):
        result.append(chunk)

    assert len(result) == 2
    assert result[0].content == "safe output"
    assert result[1].finish_reason == "stop"


# ---------------------------------------------------------------------------
# MultiEngine.stream_full routing
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_multi_routes_stream_full_by_model():
    """MultiEngine routes stream_full to the correct engine by model name."""
    chunks_a = [StreamChunk(content="from A"), StreamChunk(finish_reason="stop")]
    chunks_b = [StreamChunk(content="from B"), StreamChunk(finish_reason="stop")]

    engine_a = _FakeStreamFullEngine(chunks_a)
    engine_a.list_models = lambda: ["model-a"]

    engine_b = _FakeStreamFullEngine(chunks_b)
    engine_b.list_models = lambda: ["model-b"]

    multi = MultiEngine([("a", engine_a), ("b", engine_b)])
    assert multi.engine_key_for("model-a") == "a"
    assert multi.engine_key_for("model-b") == "b"
    assert multi.engine_key_for("missing") is None

    # Route to engine A
    result_a = []
    async for chunk in multi.stream_full(
        [Message(role=Role.USER, content="test")],
        model="model-a",
    ):
        result_a.append(chunk)

    assert result_a[0].content == "from A"

    # Route to engine B
    result_b = []
    async for chunk in multi.stream_full(
        [Message(role=Role.USER, content="test")],
        model="model-b",
    ):
        result_b.append(chunk)

    assert result_b[0].content == "from B"

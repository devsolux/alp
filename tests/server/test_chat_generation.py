"""What a chat request passes to the engine, and the engine's answer to a client."""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import MagicMock, patch

import httpx
import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from alp.agents.orchestrator import OrchestratorAgent  # noqa: E402
from alp.agents.simple import SimpleAgent  # noqa: E402
from alp.core.config import ALPConfig  # noqa: E402
from alp.core.events import EventBus  # noqa: E402
from alp.engine._stubs import (  # noqa: E402
    InferenceEngine,
    ModelListUnavailable,
    StreamChunk,
)
from alp.engine.multi import MultiEngine  # noqa: E402
from alp.server.app import create_app  # noqa: E402
from alp.telemetry.instrumented_engine import InstrumentedEngine  # noqa: E402
from alp.tools.calculator import CalculatorTool  # noqa: E402

TOOLS = [{"type": "function", "function": {"name": "f", "parameters": {}}}]


class _Engine(InferenceEngine):
    engine_id = "lmstudio"
    is_cloud = False

    def __init__(self, finish_reason: str = "stop", models=("m",)) -> None:
        self.finish_reason = finish_reason
        self.models: list[str] = list(models)
        self.calls: list[dict[str, Any]] = []
        self.reachable = True

    def _record(self, kwargs: dict[str, Any]) -> None:
        self.calls.append(kwargs)
        if not self.reachable:
            raise ConnectionError("lmstudio engine not reachable")

    def generate(self, messages, *, model, **kwargs):
        self._record(kwargs)
        return {"content": "Hi", "usage": {}, "finish_reason": self.finish_reason}

    async def stream(self, messages, *, model, **kwargs):
        raise AssertionError("stream() does not report a finish reason")
        yield ""

    async def stream_full(self, messages, *, model, **kwargs):
        self._record(kwargs)
        yield StreamChunk(content="Hi")
        yield StreamChunk(finish_reason=self.finish_reason)

    def list_models(self):
        return list(self.models) if self.reachable else ModelListUnavailable()

    def health(self):
        return self.reachable


class _CloudEngineWithALocalName(_Engine):
    engine_id = "cloud"
    is_cloud = True

    def __init__(self) -> None:
        super().__init__(models=["qwen3.5:9b"])


def _config() -> ALPConfig:
    config = ALPConfig()
    config.traces.enabled = False
    config.security.enabled = False
    config.agent.context_from_memory = False
    return config


def _post(app, *, model: str = "m", **body: Any):
    return TestClient(app).post(
        "/v1/chat/completions",
        json={"model": model, "messages": [{"role": "user", "content": "hi"}], **body},
    )


def _finish_reason(response) -> str:
    """The finish reason of a whole or a streamed answer."""
    assert response.status_code == 200
    if response.headers["content-type"].startswith("application/json"):
        return response.json()["choices"][0]["finish_reason"]
    chunks = [
        json.loads(line.removeprefix("data: "))
        for line in response.text.splitlines()
        if line.startswith("data: {")
    ]
    (reason,) = [
        chunk["choices"][0]["finish_reason"]
        for chunk in chunks
        if chunk.get("choices") and chunk["choices"][0]["finish_reason"]
    ]
    return reason


# ── Finish reason ────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("engine_says", "client_gets"),
    [
        ("stop", "stop"),
        ("length", "length"),
        ("content_filter", "content_filter"),
        ("tool_calls", "tool_calls"),
        ("error", "stop"),  # no OpenAI value means "failed"
    ],
)
@pytest.mark.parametrize(
    "body", [{}, {"stream": True}, {"stream": True, "tools": TOOLS}]
)
def test_the_engines_finish_reason_reaches_the_client(body, engine_says, client_gets):
    app = create_app(_Engine(engine_says), "m", config=_config())

    assert _finish_reason(_post(app, **body)) == client_gets


@pytest.mark.parametrize("stream", [False, True])
def test_a_truncated_agent_answer_says_so(stream):
    engine = _Engine("length")
    # A server agent streams only when it has tools.
    agent = OrchestratorAgent(engine, "m", tools=[CalculatorTool()])
    app = create_app(engine, "m", agent=agent, config=_config())

    assert _finish_reason(_post(app, stream=stream)) == "length"
    # The agent asked for the rest twice before it gave up.
    assert len(engine.calls) == 3


@pytest.mark.parametrize(
    ("engine_says", "client_gets"),
    [
        ("content_filter", "content_filter"),
        ("tool_calls", "stop"),  # the client gets no calls to answer
    ],
)
def test_the_simple_agent_passes_the_finish_reason_on(engine_says, client_gets):
    engine = _Engine(engine_says)
    app = create_app(engine, "m", agent=SimpleAgent(engine, "m"), config=_config())

    assert _finish_reason(_post(app)) == client_gets


# ── Sampling ─────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "body", [{}, {"stream": True}, {"stream": True, "tools": TOOLS}]
)
@pytest.mark.parametrize("instrumented", [False, True])
def test_configured_sampling_reaches_the_engine(body, instrumented):
    config = _config()
    config.intelligence.top_p = 0.5
    config.intelligence.top_k = 7
    config.intelligence.stop_sequences = "END"
    engine = _Engine()
    bus = EventBus()
    served = InstrumentedEngine(engine, bus) if instrumented else engine
    app = create_app(served, "m", bus=bus, config=config)

    assert _post(app, top_p=0.9, stop="STOP", **body).status_code == 200

    (sent,) = engine.calls
    sent.pop("tools", None)
    assert sent == {
        "temperature": 0.7,
        "max_tokens": sent["max_tokens"],
        "top_p": 0.9,  # the request wins over the config
        "top_k": 7,
        "stop": ["STOP"],
    }


@pytest.mark.parametrize(
    ("function", "model", "engine"),
    [
        ("stream_cloud", "gpt-5-mini", _Engine()),
        # Listed by the cloud engine only, so the server asks Ollama itself.
        ("stream_local", "qwen3.5:9b", _CloudEngineWithALocalName()),
    ],
)
def test_configured_sampling_reaches_a_stream_that_passes_the_engine_by(
    function, model, engine
):
    config = _config()
    config.intelligence.top_k = 7
    sent: list[dict[str, Any]] = []

    async def answer(model, messages, temperature, max_tokens, **sampling):
        sent.append(sampling)
        yield StreamChunk(content="Hi")

    served = MultiEngine([("lmstudio", _Engine()), ("cloud", engine)])
    app = create_app(served, "m", config=config)

    with patch(f"alp.server.cloud_router.{function}", answer):
        response = _post(app, model=model, stream=True, top_p=0.9, stop="END")

    assert "Hi" in response.text
    assert sent == [{"top_p": 0.9, "top_k": 7, "stop": ["END"]}]


def test_unset_sampling_options_are_not_sent():
    engine = _Engine()

    _post(create_app(engine, "m", config=_config()))

    assert set(engine.calls[0]) == {"temperature", "max_tokens"}


# ── A local engine that is down ──────────────────────────────────


@pytest.mark.parametrize("composition", ["single", "instrumented", "multi"])
def test_a_local_model_stays_local_while_its_engine_restarts(composition):
    """Regression: ``publisher/model`` looks like an OpenRouter ID, and the
    prompt went there while the engine could not list its models."""
    model = "qwen/qwen3-4b-2507"
    engine = _Engine(models=[model])
    served: InferenceEngine = engine
    if composition == "instrumented":
        served = InstrumentedEngine(engine, EventBus())
    elif composition == "multi":
        served = MultiEngine([("lmstudio", engine)])
    app = create_app(served, model, config=_config())
    engine.reachable = False

    with patch("alp.server.cloud_router.stream_cloud") as cloud:
        response = _post(app, model=model, stream=True)

    cloud.assert_not_called()
    assert "not reachable" in response.text
    assert len(engine.calls) == 1


def test_a_model_the_running_engine_does_not_have_still_goes_to_the_cloud():
    async def answer(model, messages, temperature, max_tokens):
        yield StreamChunk(content="from the cloud")

    engine = _Engine(models=["m"])
    app = create_app(engine, "m", config=_config())

    with patch("alp.server.cloud_router.stream_cloud", answer):
        response = _post(app, model="qwen/qwen3-4b-2507", stream=True)

    assert "from the cloud" in response.text
    assert engine.calls == []


# ── A stream that breaks off ─────────────────────────────────────


def test_a_cut_off_cloud_answer_is_neither_traced_nor_remembered(monkeypatch):
    """Regression: a provider's error after HTTP 200 was dropped, so half an
    answer was saved as a completed one."""
    events = [
        {"type": "content_block_delta", "delta": {"text": "Take half of "}},
        {
            "type": "error",
            "error": {"type": "overloaded_error", "message": "Overloaded"},
        },
    ]
    body = "".join(f"data: {json.dumps(event)}\n\n" for event in events)
    transport = httpx.MockTransport(lambda request: httpx.Response(200, text=body))
    real_client = httpx.AsyncClient
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setattr(
        "alp.server.cloud_router.httpx.AsyncClient",
        lambda **kwargs: real_client(transport=transport, **kwargs),
    )
    memory = MagicMock()
    app = create_app(_Engine(), "m", config=_config(), memory_service=memory)
    app.state.trace_store = MagicMock()

    response = _post(app, model="claude-sonnet-5-5", stream=True)

    assert "Take half of " in response.text
    assert "Error during generation: Anthropic could not answer: Overloaded" in (
        response.text
    )
    assert app.state.trace_store.mock_calls == []
    memory.submit.assert_not_called()

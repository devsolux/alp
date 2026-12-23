"""The secret and PII guard covers every engine the server talks to."""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import MagicMock

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from alp.core.config import ALPConfig  # noqa: E402
from alp.core.events import EventBus, EventType  # noqa: E402
from alp.engine._stubs import InferenceEngine, StreamChunk  # noqa: E402
from alp.engine.multi import MultiEngine  # noqa: E402
from alp.security import setup_security  # noqa: E402
from alp.security.guardrails import GuardrailsEngine  # noqa: E402
from alp.server.app import create_app  # noqa: E402
from alp.telemetry.instrumented_engine import InstrumentedEngine  # noqa: E402

# Built at run time so secret scanners do not flag this file.
SECRET = "AKIA" + "IOSFODNN7" + "EXAMPLE"
PROMPT = f"my key is {SECRET}"


class _Engine(InferenceEngine):
    """Records the prompts it receives."""

    def __init__(self, engine_id: str, models: list[str], *, is_cloud=False) -> None:
        self.engine_id = engine_id
        self.is_cloud = is_cloud
        self.models = models
        self.prompts: list[str] = []
        self.closed = False

    def _see(self, messages) -> None:
        self.prompts.append("\n".join(m.content or "" for m in messages))

    def generate(self, messages, *, model, **kwargs) -> dict[str, Any]:
        self._see(messages)
        return {"content": "ok", "usage": {"prompt_tokens": 1, "completion_tokens": 1}}

    async def stream(self, messages, *, model, **kwargs):
        self._see(messages)
        yield "ok"

    def list_models(self) -> list[str]:
        return list(self.models)

    def health(self) -> bool:
        return not self.closed

    def close(self) -> None:
        self.closed = True


def _config(tmp_path, mode: str = "redact") -> ALPConfig:
    config = ALPConfig()
    config.traces.enabled = False
    config.agent.context_from_memory = False
    config.security.mode = mode
    config.security.audit_log_path = str(tmp_path / "audit.db")
    config.telemetry.db_path = str(tmp_path / "telemetry.db")
    return config


def _served(config: ALPConfig, engine: InferenceEngine, bus: EventBus):
    """Compose *engine* the way ``alp serve`` does and build its app."""
    sec = setup_security(config, engine, bus)
    outer = InstrumentedEngine(sec.engine, bus)
    app = create_app(
        outer,
        "local-a",
        bus=bus,
        config=config,
        engine_name=engine.engine_id,
        capability_policy=sec.capability_policy,
        rate_limiter=sec.rate_limiter,
        audit_logger=sec.audit_logger,
    )
    return app, outer


def _chat(client: TestClient, model: str, *, content: str = PROMPT, **body: Any):
    return client.post(
        "/v1/chat/completions",
        json={
            "model": model,
            "messages": [{"role": "user", "content": content}],
            **body,
        },
    )


def _record_direct_streams(monkeypatch) -> dict[str, list[str]]:
    """Replace the streams that go straight to a provider; return their prompts."""
    seen: dict[str, list[str]] = {"cloud": [], "local": []}

    def fake(kind: str):
        async def stream(model, messages, temperature, max_tokens):
            seen[kind].append("\n".join(m.content or "" for m in messages))
            yield StreamChunk(content="ok")

        return stream

    monkeypatch.setattr("alp.server.cloud_router.stream_cloud", fake("cloud"))
    monkeypatch.setattr("alp.server.cloud_router.stream_local", fake("local"))
    return seen


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("model", ["local-a", "local-b"])
def test_every_engine_gets_the_redacted_prompt(tmp_path, model, stream):
    primary = _Engine("ollama", ["local-a"])
    secondary = _Engine("vllm", ["local-b"])
    app, _ = _served(
        _config(tmp_path),
        MultiEngine([("ollama", primary), ("vllm", secondary)]),
        EventBus(),
    )

    response = _chat(TestClient(app), model, stream=stream)

    assert response.status_code == 200
    (prompt,) = primary.prompts + secondary.prompts
    assert "my key is" in prompt
    assert SECRET not in prompt


def test_create_app_does_not_guard_or_audit_twice(tmp_path):
    bus = EventBus(record_history=True)
    engine = _Engine("ollama", ["local-a"])
    app, outer = _served(_config(tmp_path), engine, bus)

    assert app.state.engine is outer
    assert isinstance(outer._inner, GuardrailsEngine)
    assert outer._inner._engine is engine

    _chat(TestClient(app), "local-a")
    alerts = [e for e in bus.history if e.event_type == EventType.SECURITY_ALERT]
    assert len(alerts) == 1
    assert app.state.audit_logger.count() == 1


def test_create_app_guards_an_engine_that_comes_without_a_guard(tmp_path):
    """All primitives injected, and still no guard around the engine."""
    engine = _Engine("ollama", ["local-a"])
    app = create_app(
        engine,
        "local-a",
        bus=EventBus(),
        config=_config(tmp_path),
        capability_policy=MagicMock(),
        rate_limiter=MagicMock(),
        audit_logger=MagicMock(),
    )

    _chat(TestClient(app), "local-a")

    assert SECRET not in engine.prompts[0]


def test_direct_cloud_stream_gets_the_redacted_prompt(tmp_path, monkeypatch):
    seen = _record_direct_streams(monkeypatch)
    app, _ = _served(_config(tmp_path), _Engine("ollama", ["local-a"]), EventBus())

    response = _chat(TestClient(app), "gpt-5-mini", stream=True)

    assert "ok" in response.text
    (prompt,) = seen["cloud"]
    assert "my key is" in prompt
    assert SECRET not in prompt


def test_direct_local_stream_gets_the_redacted_prompt(tmp_path, monkeypatch):
    """A local model that only the cloud engine lists goes straight to Ollama."""
    seen = _record_direct_streams(monkeypatch)
    cloud = _Engine("cloud", ["qwen3.5:9b"], is_cloud=True)
    app, _ = _served(
        _config(tmp_path),
        MultiEngine([("ollama", _Engine("ollama", [])), ("cloud", cloud)]),
        EventBus(),
    )

    response = _chat(TestClient(app), "qwen3.5:9b", stream=True)

    assert '"engine": "ollama"' in response.text
    (prompt,) = seen["local"]
    assert SECRET not in prompt
    assert cloud.prompts == []


def test_hosted_nim_model_streams_through_its_own_engine(tmp_path, monkeypatch):
    """A cloud engine other than ``cloud`` is not mistaken for a wrong route."""
    seen = _record_direct_streams(monkeypatch)
    nim = _Engine("nim", ["meta/llama-3.1-70b-instruct"], is_cloud=True)
    app, _ = _served(
        _config(tmp_path),
        MultiEngine([("ollama", _Engine("ollama", ["local-a"])), ("nim", nim)]),
        EventBus(),
    )

    _chat(TestClient(app), "meta/llama-3.1-70b-instruct", stream=True)

    assert len(nim.prompts) == 1
    assert SECRET not in nim.prompts[0]
    assert seen == {"cloud": [], "local": []}


_TOOLS = [{"type": "function", "function": {"name": "f", "parameters": {}}}]


@pytest.mark.parametrize(
    ("model", "body"),
    [
        ("local-a", {}),
        ("local-a", {"stream": True}),
        ("local-a", {"stream": True, "tools": _TOOLS}),
        ("gpt-5-mini", {"stream": True}),
    ],
)
def test_a_blocked_prompt_is_a_clear_400(tmp_path, monkeypatch, model, body):
    seen = _record_direct_streams(monkeypatch)
    bus = EventBus(record_history=True)
    engine = _Engine("ollama", ["local-a"])
    app, _ = _served(_config(tmp_path, "block"), engine, bus)

    response = _chat(TestClient(app), model, **body)

    assert response.status_code == 400
    assert "blocked input" in response.json()["detail"]
    assert SECRET not in response.text
    assert engine.prompts == []
    assert seen["cloud"] == []
    blocks = [e for e in bus.history if e.event_type == EventType.SECURITY_BLOCK]
    assert len(blocks) == 1


@pytest.mark.parametrize("stream", [False, True])
def test_a_blocked_prompt_never_reaches_the_server_agent(tmp_path, stream):
    from alp.agents.orchestrator import OrchestratorAgent

    config = _config(tmp_path, "block")
    engine = _Engine("ollama", ["local-a"])
    agent = OrchestratorAgent(engine, "local-a", tools=[])
    agent._tools = [MagicMock()] if stream else []
    app = create_app(engine, "local-a", agent=agent, bus=EventBus(), config=config)

    response = _chat(TestClient(app), "local-a", stream=stream)

    assert response.status_code == 400
    assert "blocked input" in response.json()["detail"]
    assert engine.prompts == []


def test_block_mode_lets_a_clean_prompt_through(tmp_path):
    engine = _Engine("ollama", ["local-a"])
    app, _ = _served(_config(tmp_path, "block"), engine, EventBus())

    response = _chat(TestClient(app), "local-a", content="hello", stream=True)

    assert response.status_code == 200
    assert "[DONE]" in response.text


def test_every_engine_is_recorded_once_under_its_own_name(tmp_path):
    bus = EventBus(record_history=True)
    app, _ = _served(
        _config(tmp_path),
        MultiEngine(
            [
                ("ollama", _Engine("ollama", ["local-a"])),
                ("vllm", _Engine("vllm", ["local-b"])),
            ]
        ),
        bus,
    )
    client = TestClient(app)

    _chat(client, "local-a", content="hi")
    _chat(client, "local-b", content="hi")

    records = [
        e.data["record"]
        for e in bus.history
        if e.event_type == EventType.TELEMETRY_RECORD
    ]
    assert [(r.engine, r.model_id) for r in records] == [
        ("ollama", "local-a"),
        ("vllm", "local-b"),
    ]


# ── Cloud reload ─────────────────────────────────────────────────


@pytest.fixture
def reload_cloud(monkeypatch):
    """``POST /v1/cloud/reload`` as the operator, with a fake ``CloudEngine``."""
    monkeypatch.setattr("alp.server.operator.require_operator", lambda request: None)
    monkeypatch.setenv("OPENAI_API_KEY", "old")
    built: list[_Engine] = []

    def new_cloud() -> _Engine:
        import os

        cloud = _Engine("cloud", ["gpt-5-mini"], is_cloud=True)
        cloud.closed = not os.environ.get("OPENAI_API_KEY")
        built.append(cloud)
        return cloud

    monkeypatch.setattr("alp.engine.cloud.CloudEngine", new_cloud)

    def reload(client: TestClient, key: str) -> dict[str, str]:
        response = client.post(
            "/v1/cloud/reload", json={"keys": {"OPENAI_API_KEY": key}}
        )
        assert response.status_code == 200
        return response.json()

    reload.built = built
    return reload


@pytest.mark.parametrize("multi", [False, True])
def test_reloaded_cloud_engine_is_guarded_and_recorded(tmp_path, reload_cloud, multi):
    bus = EventBus(record_history=True)
    local: InferenceEngine = _Engine("ollama", ["local-a"])
    if multi:
        local = MultiEngine([("ollama", local), ("vllm", _Engine("vllm", ["b"]))])
    app, outer = _served(_config(tmp_path), local, bus)
    client = TestClient(app)

    assert reload_cloud(client, "new")["status"] == "ok"
    # Agents, the scheduler and memory hold this object: it must stay the same.
    assert app.state.engine is outer
    assert app.state.engine_name == "multi"

    assert _chat(client, "gpt-5-mini").status_code == 200
    (cloud,) = reload_cloud.built
    assert SECRET not in cloud.prompts[0]
    records = [
        e.data["record"].engine
        for e in bus.history
        if e.event_type == EventType.TELEMETRY_RECORD
    ]
    assert records == ["cloud"]


def test_removing_the_last_key_detaches_and_closes_the_cloud_engine(
    tmp_path, reload_cloud
):
    local = _Engine("ollama", ["local-a"])
    app, outer = _served(_config(tmp_path), local, EventBus())
    client = TestClient(app)
    reload_cloud(client, "new")
    in_use = reload_cloud.built[-1]

    assert reload_cloud(client, "")["status"] == "no_cloud"

    assert in_use.closed
    assert "gpt-5-mini" not in outer.list_models()
    with pytest.raises(ValueError, match="not found in any engine"):
        outer.generate([], model="gpt-5-mini")
    assert in_use.prompts == []


def test_a_server_on_the_cloud_engine_alone_stops_without_its_key(
    tmp_path, reload_cloud
):
    started_with = _Engine("cloud", ["gpt-5-mini"], is_cloud=True)
    app, outer = _served(_config(tmp_path), started_with, EventBus())
    client = TestClient(app)
    assert client.get("/health").status_code == 200

    assert reload_cloud(client, "")["status"] == "no_cloud"
    assert started_with.closed
    assert client.get("/health").status_code == 503

    assert reload_cloud(client, "new")["status"] == "ok"
    assert client.get("/health").status_code == 200
    assert _chat(client, "gpt-5-mini").status_code == 200
    assert started_with.prompts == []
    assert SECRET not in reload_cloud.built[-1].prompts[0]


# ── Other entry points ───────────────────────────────────────────


def test_websocket_chat_gets_the_redacted_prompt(tmp_path):
    engine = _Engine("ollama", ["local-a"])
    app, _ = _served(_config(tmp_path), engine, EventBus())

    with TestClient(app).websocket_connect(
        "/v1/chat/stream", headers={"host": "localhost"}
    ) as ws:
        ws.send_text(json.dumps({"message": PROMPT}))
        assert ws.receive_json() == {"type": "chunk", "content": "ok"}
        assert ws.receive_json() == {"type": "done", "content": "ok"}

    assert SECRET not in engine.prompts[0]

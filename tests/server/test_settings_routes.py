"""Tests for /v1/settings: editable settings, embeddings and speech."""

from __future__ import annotations

import asyncio
import tomllib
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest

fastapi = pytest.importorskip("fastapi")

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from alp.connectors.reindex import EmbeddingReindexer  # noqa: E402
from alp.connectors.store import KnowledgeStore  # noqa: E402
from alp.core.config import ALPConfig  # noqa: E402
from alp.server import settings_routes  # noqa: E402
from alp.tools.storage import embeddings  # noqa: E402

_CONFIG = """# my settings
[speech]
tts_backend = "kokoro" # local voice
voice_id = "bm_george"
"""


@pytest.fixture
def config_path(tmp_path: Path) -> Path:
    path = tmp_path / "config.toml"
    path.write_text(_CONFIG, encoding="utf-8")
    return path


@pytest.fixture
def config(config_path: Path) -> ALPConfig:
    config = ALPConfig()
    config._config_path = config_path  # type: ignore[attr-defined]
    config.engine.ollama.host = "http://ollama.test:11434"
    return config


@pytest.fixture
def app(config: ALPConfig, tmp_path: Path) -> FastAPI:
    app = FastAPI()
    app.state.config = config
    app.state.knowledge_db_path = str(tmp_path / "knowledge.db")
    app.include_router(settings_routes.router)
    return app


@pytest.fixture
def client(app: FastAPI) -> TestClient:
    return TestClient(app)


@pytest.fixture(autouse=True)
def _clear_voice_cache() -> None:
    settings_routes._VOICE_CACHE.clear()


# ---------------------------------------------------------------------------
# GET / PATCH /v1/settings
# ---------------------------------------------------------------------------


def test_get_lists_every_editable_key(client: TestClient) -> None:
    values = client.get("/v1/settings").json()["values"]

    assert set(values) == set(settings_routes.EDITABLE_SETTINGS)
    assert values["tools.storage.embedding_model"] == "nomic-embed-text"
    assert values["speech.voice_id"] == "bm_george"


def test_patch_writes_config_and_applies_it(
    client: TestClient, config: ALPConfig, config_path: Path
) -> None:
    response = client.patch(
        "/v1/settings",
        json={
            "values": {
                "tools.storage.embedding_model": "bge-m3",
                "speech.voice_id": "bf_emma",
                "speech.voice_speed": 1.25,
                "tools.storage.context_top_k": 8,
                "agent.context_from_memory": False,
            }
        },
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["changed"] == [
        "agent.context_from_memory",
        "speech.voice_id",
        "speech.voice_speed",
        "tools.storage.context_top_k",
        "tools.storage.embedding_model",
    ]
    assert body["restart_required"] == []
    assert config.tools.storage.embedding_model == "bge-m3"
    assert config.speech.voice_speed == 1.25
    assert config.agent.context_from_memory is False

    text = config_path.read_text(encoding="utf-8")
    assert "# my settings" in text and "# local voice" in text
    saved = tomllib.loads(text)
    assert saved["speech"]["voice_id"] == "bf_emma"
    assert saved["tools"]["storage"]["embedding_model"] == "bge-m3"
    assert saved["agent"]["context_from_memory"] is False


def test_patch_without_changes_writes_nothing(
    client: TestClient, config_path: Path
) -> None:
    before = config_path.stat().st_mtime_ns
    response = client.patch(
        "/v1/settings", json={"values": {"speech.voice_id": "bm_george"}}
    )

    assert response.status_code == 200
    assert response.json()["changed"] == []
    assert config_path.stat().st_mtime_ns == before


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("tools.storage.embedding_model", ""),
        ("tools.storage.embedding_model", "bad name; rm -rf"),
        ("tools.storage.context_top_k", 0),
        ("tools.storage.context_top_k", True),
        ("tools.storage.context_min_score", 1.5),
        ("tools.storage.context_min_score", "0.5"),
        ("agent.context_from_memory", "yes"),
        ("speech.backend", "whisper.cpp"),
        ("speech.model", "huge"),
        ("speech.language", "English"),
        ("speech.tts_backend", "say"),
        ("speech.voice_id", "../../etc/passwd"),
        ("speech.voice_id", "nova"),  # an OpenAI voice while Kokoro is selected
        ("speech.voice_speed", 3),
        ("server.port", 9000),
    ],
)
def test_patch_rejects_bad_values_and_changes_nothing(
    client: TestClient, config_path: Path, key: str, value: Any
) -> None:
    before = config_path.read_text(encoding="utf-8")

    response = client.patch(
        "/v1/settings",
        json={"values": {"speech.voice_speed": 1.5, key: value}},
    )

    assert response.status_code == 422
    assert key in response.json()["detail"]["errors"]
    assert config_path.read_text(encoding="utf-8") == before


@pytest.mark.parametrize("body", [{}, {"values": {}}, {"values": []}, []])
def test_patch_needs_values(client: TestClient, body: Any) -> None:
    assert client.patch("/v1/settings", json=body).status_code == 422


def test_switching_voice_engine_picks_its_default_voice(
    client: TestClient, config: ALPConfig
) -> None:
    response = client.patch(
        "/v1/settings", json={"values": {"speech.tts_backend": "openai_tts"}}
    )

    assert response.status_code == 200
    assert config.speech.tts_backend == "openai_tts"
    assert config.speech.voice_id == "onyx"


def test_switching_voice_engine_resets_the_resolved_backend(
    app: FastAPI, client: TestClient
) -> None:
    closed: list[bool] = []
    app.state.tts_backend = SimpleNamespace(
        backend_id="kokoro", close=lambda: closed.append(True)
    )
    app.state.tts_resolved = True

    client.patch("/v1/settings", json={"values": {"speech.tts_backend": "openai_tts"}})

    assert app.state.tts_backend is None
    assert app.state.tts_resolved is False
    assert closed == [True]


def test_changing_the_whisper_model_reloads_speech_to_text(
    app: FastAPI, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    loaded: list[str] = []

    def fake_backend(config: ALPConfig) -> Any:
        loaded.append(config.speech.model)
        return SimpleNamespace(backend_id="faster-whisper")

    monkeypatch.setattr("alp.speech._discovery.get_speech_backend", fake_backend)

    response = client.patch("/v1/settings", json={"values": {"speech.model": "small"}})
    assert response.status_code == 200

    # TestClient runs the app on its own loop; let the reload task finish.
    for _ in range(50):
        status = client.get("/v1/settings/speech").json()
        if not status["stt"]["loading"]:
            break
        asyncio.run(asyncio.sleep(0.01))
    assert loaded == ["small"]
    assert status["stt"]["active"] == "faster-whisper"
    assert status["stt"]["error"] == ""


def test_dense_memory_needs_a_restart_for_a_new_embedding_model(
    client: TestClient, config: ALPConfig
) -> None:
    config.tools.storage.default_backend = "hybrid"

    body = client.patch(
        "/v1/settings", json={"values": {"tools.storage.embedding_model": "bge-m3"}}
    ).json()

    assert body["restart_required"] == ["tools.storage.embedding_model"]


# ---------------------------------------------------------------------------
# Speech
# ---------------------------------------------------------------------------


def test_speech_lists_engines_models_and_choices(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("DEEPGRAM_API_KEY", raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setattr(
        "alp.speech.catalog.importlib.util.find_spec", lambda name: object()
    )

    body = client.get("/v1/settings/speech").json()

    stt = {engine["id"]: engine for engine in body["stt"]["engines"]}
    assert list(stt) == ["faster-whisper", "openai", "deepgram"]
    assert stt["openai"]["missing"] == ""
    assert stt["deepgram"]["missing"] == "key"
    assert stt["deepgram"]["key_name"] == "DEEPGRAM_API_KEY"
    assert "sk-test" not in str(body)
    assert {model["name"] for model in body["stt"]["models"]} >= {"base", "large-v3"}
    assert body["tts"]["engine"] == "kokoro"
    assert body["tts"]["voice_id"] == "bm_george"


def test_kokoro_voices_are_built_in(client: TestClient) -> None:
    body = client.get("/v1/settings/speech/voices", params={"engine": "kokoro"}).json()

    assert body["selected"] == "bm_george"
    george = next(voice for voice in body["voices"] if voice["id"] == "bm_george")
    assert george == {
        "id": "bm_george",
        "name": "George",
        "language": "en-GB",
        "gender": "male",
    }


def test_unknown_voice_engine_is_404(client: TestClient) -> None:
    response = client.get("/v1/settings/speech/voices", params={"engine": "say"})
    assert response.status_code == 404


def test_cloud_voices_need_a_key(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("ELEVENLABS_API_KEY", raising=False)

    def unexpected(engine: str) -> list[Any]:
        raise AssertionError("no network call without a key")

    monkeypatch.setattr(settings_routes, "_cloud_voices", unexpected)
    body = client.get(
        "/v1/settings/speech/voices", params={"engine": "elevenlabs"}
    ).json()

    assert body == {
        "engine": "elevenlabs",
        "missing": "key",
        "selected": "",
        "voices": [],
    }


def test_cloud_voices_are_cached_per_key(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from alp.speech.tts import VoiceInfo

    calls: list[str] = []

    def fetch(engine: str) -> list[VoiceInfo]:
        calls.append(engine)
        return [VoiceInfo("v1", "Ava", "en", "female")]

    monkeypatch.setattr(settings_routes, "_cloud_voices", fetch)
    monkeypatch.setenv("CARTESIA_API_KEY", "key-one")

    for _ in range(2):
        body = client.get(
            "/v1/settings/speech/voices", params={"engine": "cartesia"}
        ).json()
        assert body["voices"] == [
            {"id": "v1", "name": "Ava", "language": "en", "gender": "female"}
        ]
    assert calls == ["cartesia"]

    monkeypatch.setenv("CARTESIA_API_KEY", "key-two")
    client.get("/v1/settings/speech/voices", params={"engine": "cartesia"})
    assert calls == ["cartesia", "cartesia"]


def test_rejected_cloud_key_is_reported_without_details(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    import httpx

    def fetch(engine: str) -> list[Any]:
        request = httpx.Request("GET", "https://api.cartesia.ai/voices")
        raise httpx.HTTPStatusError(
            "401 for key secret-key",
            request=request,
            response=httpx.Response(401, request=request),
        )

    monkeypatch.setattr(settings_routes, "_cloud_voices", fetch)
    monkeypatch.setenv("CARTESIA_API_KEY", "secret-key")

    response = client.get("/v1/settings/speech/voices", params={"engine": "cartesia"})

    assert response.status_code == 502
    assert response.json()["detail"] == "Cartesia rejected the API key"
    assert "secret-key" not in response.text


def test_reload_resets_text_to_speech(
    app: FastAPI, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("alp.speech._discovery.get_speech_backend", lambda config: None)
    app.state.tts_backend = SimpleNamespace(backend_id="kokoro")
    app.state.tts_resolved = True

    body = client.post("/v1/settings/speech/reload").json()

    assert app.state.tts_resolved is False
    assert body["tts"]["active"] is None


# ---------------------------------------------------------------------------
# Embeddings
# ---------------------------------------------------------------------------


class _Ollama:
    """Answers /api/tags and /api/show like an Ollama server."""

    def __init__(self, models: dict[str, list[str] | None]) -> None:
        self.models = models

    def handler(self, request: Any) -> Any:
        import httpx

        if request.url.path == "/api/tags":
            return httpx.Response(
                200, json={"models": [{"name": n, "size": 1000} for n in self.models]}
            )
        if request.url.path == "/api/show":
            import json

            name = json.loads(request.content)["model"]
            caps = self.models[name]
            return httpx.Response(
                200, json={} if caps is None else {"capabilities": caps}
            )
        return httpx.Response(404)


@pytest.fixture
def ollama(monkeypatch: pytest.MonkeyPatch) -> _Ollama:
    import httpx

    server = _Ollama({})
    real = httpx.AsyncClient

    def client_with_transport(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        kwargs["transport"] = httpx.MockTransport(server.handler)
        return real(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", client_with_transport)
    return server


def test_embeddings_lists_installed_and_recommended_models(
    client: TestClient, ollama: _Ollama
) -> None:
    ollama.models = {
        "nomic-embed-text:latest": ["embedding"],
        "llama3.2:3b": ["completion", "tools"],
        "my-embedder:latest": ["embedding"],
        "old-minilm:latest": None,  # an older Ollama without capabilities
    }

    body = client.get("/v1/settings/embeddings").json()

    assert body["ollama_running"] is True
    assert body["installed"] is True
    assert body["model"] == "nomic-embed-text"
    assert body["host"] == "http://ollama.test:11434"
    names = [model["name"] for model in body["models"]]
    assert names[:5] == [
        "nomic-embed-text",
        "mxbai-embed-large",
        "bge-m3",
        "embeddinggemma",
        "qwen3-embedding:0.6b",
    ]
    assert names[5:] == ["my-embedder", "old-minilm"]
    assert "llama3.2:3b" not in names
    nomic = body["models"][0]
    assert nomic["installed"] and nomic["recommended"] and nomic["dimensions"] == 768
    assert body["coverage"] == {"total": 0, "current": 0, "stale": 0, "missing": 0}
    assert body["reindex"]["state"] == "idle"


def test_embeddings_when_ollama_is_down(client: TestClient, monkeypatch) -> None:
    import httpx

    real = httpx.AsyncClient

    def refuse(request: Any) -> Any:
        raise httpx.ConnectError("refused", request=request)

    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda *a, **k: real(*a, **{**k, "transport": httpx.MockTransport(refuse)}),
    )

    body = client.get("/v1/settings/embeddings").json()

    assert body["ollama_running"] is False
    assert body["installed"] is False
    assert [m["installed"] for m in body["models"]] == [False] * 5


def test_custom_configured_model_is_listed(
    client: TestClient, config: ALPConfig, ollama: _Ollama
) -> None:
    config.tools.storage.embedding_model = "acme/embedder:v2"

    body = client.get("/v1/settings/embeddings").json()

    custom = body["models"][-1]
    assert custom["name"] == "acme/embedder:v2"
    assert custom["installed"] is False and custom["recommended"] is False


class _Embedder(embeddings.Embedder):
    model = "nomic-embed-text"
    host = "http://ollama.test:11434"

    @property
    def model_version(self) -> str:
        return "ollama:nomic-embed-text"

    def embed(self, texts: list[str]) -> np.ndarray:
        return np.ones((len(texts), 2), dtype=np.float32)

    def dim(self) -> int:
        return 2


def test_reindex_embeds_the_knowledge_store(
    app: FastAPI, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    with KnowledgeStore(app.state.knowledge_db_path) as store:
        store.store(content="first note", doc_id="a")
        store.store(content="second note", doc_id="b")
    monkeypatch.setattr(
        embeddings, "installed_ollama_models", lambda host: {"nomic-embed-text"}
    )
    monkeypatch.setattr(embeddings, "embedder_from_config", lambda config: _Embedder())

    response = client.post("/v1/settings/embeddings/reindex")

    assert response.status_code == 202
    reindexer: EmbeddingReindexer = app.state.embedding_reindexer
    reindexer.join(5)
    assert reindexer.progress()["state"] == "complete"
    with KnowledgeStore(app.state.knowledge_db_path) as store:
        assert store.embedding_coverage("ollama:nomic-embed-text")["current"] == 2


def test_reindex_needs_ollama_and_the_model(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(embeddings, "installed_ollama_models", lambda host: set())
    response = client.post("/v1/settings/embeddings/reindex")
    assert response.status_code == 503

    monkeypatch.setattr(embeddings, "installed_ollama_models", lambda host: {"llama3"})
    response = client.post("/v1/settings/embeddings/reindex")
    assert response.status_code == 409
    assert "Download nomic-embed-text" in response.json()["detail"]


def test_reindex_runs_once_at_a_time(app: FastAPI, client: TestClient) -> None:
    app.state.embedding_reindexer = SimpleNamespace(
        running=True, progress=lambda: {"state": "running"}
    )
    assert client.post("/v1/settings/embeddings/reindex").status_code == 409

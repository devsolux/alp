"""Tests for the app-wide embedding model in alp.tools.storage.embeddings."""

from __future__ import annotations

import httpx
import numpy as np
import pytest

from alp.core.config import ALPConfig
from alp.tools.storage import embeddings
from alp.tools.storage.embeddings import (
    DEFAULT_EMBEDDING_MODEL,
    DEFAULT_OLLAMA_HOST,
    RECOMMENDED_EMBEDDING_MODELS,
    OllamaEmbedder,
    available_embedder,
    embedder_from_config,
    installed_ollama_models,
    ollama_host,
)


def _config(*, model: str = "", host: str = "") -> ALPConfig:
    config = ALPConfig()
    config.tools.storage.embedding_model = model
    config.engine.ollama.host = host
    return config


class _Response:
    def __init__(self, payload: object, status: int = 200) -> None:
        self._payload = payload
        self.status_code = status

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            request = httpx.Request("GET", "http://ollama")
            raise httpx.HTTPStatusError(
                "error", request=request, response=httpx.Response(self.status_code)
            )

    def json(self) -> object:
        return self._payload


def test_default_model_is_the_config_default() -> None:
    assert ALPConfig().tools.storage.embedding_model == DEFAULT_EMBEDDING_MODEL


def test_host_precedence(monkeypatch: pytest.MonkeyPatch) -> None:
    """Explicit host > OLLAMA_HOST > built-in default, like OllamaEngine."""
    monkeypatch.delenv("OLLAMA_HOST", raising=False)
    assert OllamaEmbedder().host == DEFAULT_OLLAMA_HOST

    monkeypatch.setenv("OLLAMA_HOST", "http://127.0.0.1:11434/")
    assert OllamaEmbedder().host == "http://127.0.0.1:11434"

    assert OllamaEmbedder(host="http://gpu-box:11434/").host == "http://gpu-box:11434"


def test_ollama_host_prefers_the_engine_setting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OLLAMA_HOST", "http://env-host:11434")
    assert ollama_host(_config(host="http://gpu-box:11434/")) == "http://gpu-box:11434"
    assert ollama_host(_config()) == "http://env-host:11434"

    monkeypatch.delenv("OLLAMA_HOST")
    assert ollama_host(_config()) == DEFAULT_OLLAMA_HOST


def test_embedder_from_config_uses_the_configured_model_and_host() -> None:
    embedder = embedder_from_config(
        _config(model="bge-m3", host="http://gpu-box:11434")
    )

    assert embedder.model == "bge-m3"
    assert embedder.host == "http://gpu-box:11434"
    assert embedder.model_version == "ollama:bge-m3"


def test_blank_model_falls_back_to_the_default() -> None:
    assert embedder_from_config(_config(model="  ")).model == DEFAULT_EMBEDDING_MODEL


def test_available_embedder_needs_the_model_downloaded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        embeddings, "installed_ollama_models", lambda host: {"bge-m3", "llama3:8b"}
    )

    found = available_embedder(_config(model="bge-m3"))
    assert found is not None and found.model == "bge-m3"
    assert available_embedder(_config(model="nomic-embed-text")) is None


def test_installed_models_include_names_without_latest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[str] = []

    def fake_get(url: str, timeout: float) -> _Response:
        seen.append(url)
        return _Response(
            {
                "models": [
                    {"name": "nomic-embed-text:latest"},
                    {"name": "qwen3-embedding:0.6b"},
                    {"name": ""},
                    "not-a-dict",
                ]
            }
        )

    monkeypatch.setattr(httpx, "get", fake_get)

    names = installed_ollama_models("http://ollama:11434/")

    assert seen == ["http://ollama:11434/api/tags"]
    assert names == {
        "nomic-embed-text:latest",
        "nomic-embed-text",
        "qwen3-embedding:0.6b",
    }


@pytest.mark.parametrize(
    "outcome",
    [
        httpx.ConnectError("refused"),
        _Response({}, status=500),
        _Response(["not", "an", "object"]),
    ],
)
def test_installed_models_is_empty_when_ollama_does_not_answer(
    monkeypatch: pytest.MonkeyPatch, outcome: object
) -> None:
    def fake_get(url: str, timeout: float) -> _Response:
        if isinstance(outcome, Exception):
            raise outcome
        assert isinstance(outcome, _Response)
        return outcome

    monkeypatch.setattr(httpx, "get", fake_get)
    assert installed_ollama_models("http://ollama:11434") == set()


def test_embed_normalizes_rows_and_batches_requests(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    embedder = OllamaEmbedder("bge-m3", "http://ollama:11434", batch_size=2)
    batches: list[list[str]] = []

    def fake_batch(texts: list[str]) -> list[list[float]]:
        batches.append(texts)
        return [[3.0, 4.0] for _ in texts]

    monkeypatch.setattr(embedder, "_embed_batch", fake_batch)

    vectors = embedder.embed(["a", "b", "c"])

    assert sorted(len(b) for b in batches) == [1, 2]
    assert vectors.shape == (3, 2)
    assert vectors.dtype == np.float32
    np.testing.assert_allclose(vectors[0], [0.6, 0.8], rtol=1e-6)
    assert embedder.dim() == 2


def test_recommended_models_are_unique_and_described() -> None:
    names = [model.name for model in RECOMMENDED_EMBEDDING_MODELS]
    assert DEFAULT_EMBEDDING_MODEL in names
    assert len(names) == len(set(names))
    assert all(model.dimensions > 0 for model in RECOMMENDED_EMBEDDING_MODELS)

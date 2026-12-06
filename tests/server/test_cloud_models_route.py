"""Tests for GET /v1/cloud/models."""

from __future__ import annotations

import json
from unittest.mock import MagicMock

import httpx
import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from alp.engine.cloud import _OPENAI_MODELS  # noqa: E402
from alp.engine.cloud_models import PROVIDERS, CloudModelCatalog  # noqa: E402
from alp.server.app import create_app  # noqa: E402


def _app():
    from alp.core.config import ALPConfig

    config = ALPConfig()
    config.traces.enabled = False
    config.security.enabled = False
    engine = MagicMock()
    engine.engine_id = "mock"
    engine.health.return_value = True
    engine.list_models.return_value = ["test-model"]
    return create_app(engine, "test-model", config=config)


@pytest.fixture
def no_cloud_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    for spec in PROVIDERS:
        for name in spec.key_env:
            monkeypatch.delenv(name, raising=False)


def test_without_keys_every_provider_shows_its_builtin_list(no_cloud_keys) -> None:
    app = _app()
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(500)

    app.state.cloud_model_catalog = CloudModelCatalog(
        transport=httpx.MockTransport(handler)
    )
    response = TestClient(app).get("/v1/cloud/models")
    assert response.status_code == 200
    providers = response.json()["providers"]
    assert [p["id"] for p in providers] == [spec.id for spec in PROVIDERS]
    assert all(p["source"] == "builtin" and not p["key_configured"] for p in providers)
    assert providers[1]["models"] == list(_OPENAI_MODELS)
    assert calls == []


def test_a_configured_key_gets_the_live_list(
    no_cloud_keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-route-test")
    app = _app()

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "api.openai.com"
        body = {"data": [{"id": "gpt-7-preview"}, {"id": "gpt-6.2-sol"}]}
        return httpx.Response(200, content=json.dumps(body).encode())

    app.state.cloud_model_catalog = CloudModelCatalog(
        transport=httpx.MockTransport(handler)
    )
    response = TestClient(app).get("/v1/cloud/models", params={"refresh": "true"})
    openai = next(p for p in response.json()["providers"] if p["id"] == "openai")
    assert openai == {
        "id": "openai",
        "name": "OpenAI",
        "key_configured": True,
        "source": "live",
        "models": ["gpt-6.2-sol", "gpt-7-preview"],
    }
    assert "sk-route-test" not in response.text

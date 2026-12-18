"""Regression tests for cloud provider detection and model ID normalization."""

from __future__ import annotations

import os
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from alp.core.types import Message
from alp.server import cloud_router


@pytest.mark.parametrize(
    "model",
    ["gpt-oss", "gpt-oss:20b", "gpt-oss:120b", "gpt-oss-20b", "gpt-oss-120b"],
)
def test_gpt_oss_is_local(model):
    assert cloud_router.get_provider(model) is None
    assert not cloud_router.is_cloud_model(model)


@pytest.mark.parametrize(
    "model,provider",
    [
        ("gpt-6.2-sol", "openai"),
        ("claude-sonnet-5-5", "anthropic"),
        ("gemini-3.8-flash", "google"),
        ("MiniMax-M4", "minimax"),
        ("minimax-m3.1-flash", "minimax"),
        ("deepseek-flash", "deepseek"),
        ("DeepSeek-V4-Pro", "deepseek"),
        ("openai/gpt-oss-20b", "openrouter"),
        ("openrouter/openai/gpt-oss-120b", "openrouter"),
        ("atlascloud/openai/gpt-oss-120b", "atlascloud"),
    ],
)
def test_cloud_models_keep_their_provider(model, provider):
    assert cloud_router.get_provider(model) == provider
    assert cloud_router.is_cloud_model(model)


@pytest.mark.parametrize(
    "model", ["deepseek-r1:8b", "deepseek-coder-v2:16b", "minimax-m2:latest"]
)
def test_ollama_tags_with_cloud_vendor_names_stay_local(model):
    assert cloud_router.get_provider(model) is None
    assert not cloud_router.is_cloud_model(model)


@pytest.mark.asyncio
async def test_stream_cloud_sends_deepseek_to_its_api(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
    captured: dict[str, str] = {}

    async def fake_stream_openai(model, messages, temperature, max_tokens, **kwargs):
        captured["model"] = model
        captured["base_url"] = kwargs["base_url"]
        captured["api_key_name"] = kwargs["api_key_name"]
        yield "ok"

    monkeypatch.setattr(cloud_router, "_stream_openai", fake_stream_openai)

    tokens = [
        token
        async for token in cloud_router.stream_cloud(
            "deepseek-v4-pro", [Message(role="user", content="hi")]
        )
    ]

    assert tokens == ["ok"]
    assert captured == {
        "model": "deepseek-v4-pro",
        "base_url": "https://api.deepseek.com/v1",
        "api_key_name": "DEEPSEEK_API_KEY",
    }


@pytest.mark.asyncio
async def test_stream_cloud_without_deepseek_key_says_which_key(monkeypatch):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)

    with pytest.raises(ValueError, match="DEEPSEEK_API_KEY"):
        async for _ in cloud_router.stream_cloud(
            "deepseek-flash", [Message(role="user", content="hi")]
        ):
            pass


def test_listed_cloud_models_route_like_the_cloud_engine():
    """Every built-in cloud ID goes to the provider the cloud engine uses."""
    from alp.engine import cloud
    from alp.engine.cloud_models import provider_for_model

    listed = [
        *cloud._OPENAI_MODELS,
        *cloud._ANTHROPIC_MODELS,
        *cloud._GOOGLE_MODELS,
        *cloud._MINIMAX_MODELS,
        *cloud._DEEPSEEK_MODELS,
        *cloud._OPENROUTER_POPULAR,
        *cloud._ATLASCLOUD_POPULAR,
    ]
    for model in listed:
        assert cloud_router.get_provider(model) == provider_for_model(model), model


def test_get_provider_detects_bare_openrouter_id():
    assert cloud_router.get_provider("anthropic/claude-haiku-5.5") == "openrouter"


def test_get_provider_detects_litellm_prefixed_openrouter_id():
    model = "openrouter/anthropic/claude-haiku-5.5"
    assert cloud_router.get_provider(model) == "openrouter"


@pytest.mark.parametrize(
    "requested_model,expected_forwarded_model",
    [
        ("anthropic/claude-haiku-5.5", "anthropic/claude-haiku-5.5"),
        ("openrouter/anthropic/claude-haiku-5.5", "anthropic/claude-haiku-5.5"),
        ("openrouter/auto", "openrouter/auto"),
    ],
)
@pytest.mark.asyncio
async def test_stream_cloud_normalizes_openrouter_model_before_forwarding(
    monkeypatch, requested_model, expected_forwarded_model
):
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    captured: dict[str, str] = {}

    async def fake_stream_openai(model, messages, temperature, max_tokens, **kwargs):
        captured["model"] = model
        yield "ok"

    monkeypatch.setattr(cloud_router, "_stream_openai", fake_stream_openai)

    tokens = [
        token
        async for token in cloud_router.stream_cloud(
            requested_model, [Message(role="user", content="hi")]
        )
    ]

    assert tokens == ["ok"]
    assert captured["model"] == expected_forwarded_model


def test_load_keys_reads_only_the_process_environment(tmp_path, monkeypatch):
    """A ``cloud-keys.env`` file in the config dir is never read."""
    monkeypatch.setenv("ALP_HOME", str(tmp_path))
    (tmp_path / "cloud-keys.env").write_text(
        'OPENAI_API_KEY="from-file"\n', encoding="utf-8"
    )
    for key in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "from-env")

    keys = cloud_router._load_keys()

    assert keys == {"ANTHROPIC_API_KEY": "from-env"}


def _as_operator(monkeypatch) -> None:
    """These tests call the handler directly; the gate has its own tests."""
    monkeypatch.setattr("alp.server.operator.require_operator", lambda request: None)


@pytest.mark.asyncio
async def test_reload_applies_submitted_keys(monkeypatch):
    from alp.server import routes

    _as_operator(monkeypatch)
    monkeypatch.setenv("OPENAI_API_KEY", "old")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "remove-me")
    cloud = MagicMock()
    cloud.health.return_value = False
    monkeypatch.setattr("alp.engine.cloud.CloudEngine", lambda: cloud)
    body = {
        "keys": {
            "OPENAI_API_KEY": "new",
            "ANTHROPIC_API_KEY": "",
            "NOT_A_KEY": "ignored",
        }
    }
    request = SimpleNamespace(json=AsyncMock(return_value=body))

    result = await routes.reload_cloud_engine(request)

    assert result["status"] == "no_cloud"
    assert os.environ["OPENAI_API_KEY"] == "new"
    assert "ANTHROPIC_API_KEY" not in os.environ
    assert "NOT_A_KEY" not in os.environ


@pytest.mark.asyncio
async def test_reload_without_keys_leaves_the_environment_unchanged(
    tmp_path, monkeypatch
):
    from alp.server import routes

    _as_operator(monkeypatch)
    monkeypatch.setenv("ALP_HOME", str(tmp_path))
    (tmp_path / "cloud-keys.env").write_text(
        'OPENAI_API_KEY="from-file"\n', encoding="utf-8"
    )
    monkeypatch.setenv("OPENAI_API_KEY", "from-env")
    cloud = MagicMock()
    cloud.health.return_value = False
    monkeypatch.setattr("alp.engine.cloud.CloudEngine", lambda: cloud)
    request = SimpleNamespace(json=AsyncMock(return_value={}))

    result = await routes.reload_cloud_engine(request)

    assert result["status"] == "no_cloud"
    assert os.environ["OPENAI_API_KEY"] == "from-env"


def _reload_app(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from alp.server.operator import OperatorAuthority
    from alp.server.operator_routes import router as operator_router
    from alp.server.routes import router

    cloud = MagicMock()
    cloud.health.return_value = False
    monkeypatch.setattr("alp.engine.cloud.CloudEngine", lambda: cloud)
    app = FastAPI()
    app.state.operator_authority = OperatorAuthority(bootstrap="b" * 40, local=True)
    app.include_router(operator_router)
    app.include_router(router)
    return TestClient(app)


def test_reload_refuses_a_client_without_an_operator_session(monkeypatch):
    """The API key alone must not swap the operator's cloud accounts."""
    monkeypatch.setenv("OPENAI_API_KEY", "operator-key")
    client = _reload_app(monkeypatch)

    response = client.post(
        "/v1/cloud/reload", json={"keys": {"OPENAI_API_KEY": "attacker-key"}}
    )

    assert response.status_code == 401
    assert os.environ["OPENAI_API_KEY"] == "operator-key"


def test_reload_accepts_the_operator(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "old")
    client = _reload_app(monkeypatch)
    session = client.post("/v1/operator/session", json={"token": "b" * 40}).json()

    response = client.post(
        "/v1/cloud/reload",
        json={"keys": {"OPENAI_API_KEY": "new"}},
        headers={session["header"]: session["session"]},
    )

    assert response.status_code == 200
    assert response.json()["status"] == "no_cloud"
    assert os.environ["OPENAI_API_KEY"] == "new"


@pytest.mark.asyncio
async def test_google_stream_keeps_api_key_out_of_url_and_errors(monkeypatch):
    """A Gemini failure must not echo the API key into the chat error text.

    httpx puts the request URL in ``HTTPStatusError`` messages, and the
    streaming route forwards ``str(exc)`` to the client, so a key in the
    query string leaked on every 4xx (unknown model, quota, bad request).
    """
    import httpx

    secret = "AIza-test-secret-key"
    monkeypatch.setenv("GEMINI_API_KEY", secret)
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(404, text="model not found")

    real_client = httpx.AsyncClient

    def client_with_mock_transport(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real_client(*args, **kwargs)

    monkeypatch.setattr(cloud_router.httpx, "AsyncClient", client_with_mock_transport)

    with pytest.raises(httpx.HTTPStatusError) as excinfo:
        async for _ in cloud_router.stream_cloud(
            "gemini-does-not-exist", [Message(role="user", content="hi")]
        ):
            pass

    assert secret not in str(excinfo.value)
    assert len(seen) == 1
    assert secret not in str(seen[0].url)
    assert seen[0].headers["x-goog-api-key"] == secret

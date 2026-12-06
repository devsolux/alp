"""Tests for live cloud model lists with built-in fallbacks."""

from __future__ import annotations

import json

import httpx
import pytest

from alp.engine.cloud import (
    _ANTHROPIC_MODELS,
    _ATLASCLOUD_POPULAR,
    _GOOGLE_MODELS,
    _OPENAI_MODELS,
    _OPENROUTER_POPULAR,
)
from alp.engine.cloud_models import (
    MAX_MODELS,
    MAX_RESPONSE_BYTES,
    PROVIDERS,
    CloudModelCatalog,
    chat_models,
    is_cloud_model,
    looks_non_chat,
    order_models,
    parse_model_ids,
    provider_for_model,
    provider_spec,
)

SECRET = "sk-test-secret-value"


def _spec(provider_id: str):
    spec = provider_spec(provider_id)
    assert spec is not None
    return spec


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _transport(handler):
    calls: list[httpx.Request] = []

    def record(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return handler(request)

    return httpx.MockTransport(record), calls


def _json(payload: object, status: int = 200) -> httpx.Response:
    return httpx.Response(status, content=json.dumps(payload).encode())


class TestParsing:
    def test_openai_shape(self) -> None:
        body = {"data": [{"id": "gpt-6.2-sol"}, {"id": "bad id"}, {"id": 3}, "x"]}
        assert parse_model_ids(body, "openai") == ["gpt-6.2-sol"]

    def test_openrouter_drops_models_without_text_output(self) -> None:
        body = {
            "data": [
                {"id": "a/text", "architecture": {"output_modalities": ["text"]}},
                {"id": "b/image", "architecture": {"output_modalities": ["image"]}},
                {"id": "c/unknown"},
            ]
        }
        assert parse_model_ids(body, "openai") == ["a/text", "c/unknown"]

    def test_gemini_shape(self) -> None:
        body = {
            "models": [
                {
                    "name": "models/gemini-4-carbon",
                    "supportedGenerationMethods": ["generateContent"],
                },
                {
                    "name": "models/gemini-embedding-002",
                    "supportedGenerationMethods": ["embedContent"],
                },
                {"name": "models/gemini-3.8-flash"},
            ]
        }
        assert parse_model_ids(body, "gemini") == [
            "gemini-4-carbon",
            "gemini-3.8-flash",
        ]

    @pytest.mark.parametrize("body", [None, [], {"data": {}}, {"other": []}, "text"])
    def test_anything_else_is_not_a_list(self, body: object) -> None:
        assert parse_model_ids(body, "openai") is None
        assert parse_model_ids(body, "gemini") is None


class TestChatModels:
    @pytest.mark.parametrize(
        "model",
        [
            "text-embedding-3-large",
            "gpt-6-luna-tts",
            "whisper-1",
            "gpt-image-2",
            "dall-e-3",
            "omni-moderation-latest",
            "gpt-6-luna-realtime",
            "gpt-6-luna-transcribe",
            "imagen-5",
            "veo-4",
            "aqa",
        ],
    )
    def test_non_chat_models_are_recognised(self, model: str) -> None:
        assert looks_non_chat(model)

    @pytest.mark.parametrize(
        "model", ["gpt-6.2-sol", "claude-opus-5-5", "gemini-4-carbon", "MiniMax-M4"]
    )
    def test_chat_models_pass(self, model: str) -> None:
        assert not looks_non_chat(model)

    def test_keeps_only_ids_the_engine_routes_to_the_provider(self) -> None:
        ids = ["gpt-6.2-sol", "davinci-002", "o4-mini", "gpt-6.2-sol", "whisper-1"]
        assert chat_models(_spec("openai"), ids) == ["gpt-6.2-sol", "o4-mini"]
        # Gemma is served by the Gemini API but the engine would not route it.
        assert chat_models(_spec("google"), ["gemini-4-neon", "gemma-4-27b-it"]) == [
            "gemini-4-neon"
        ]

    def test_aggregators_get_their_prefix_once(self) -> None:
        assert chat_models(
            _spec("openrouter"), ["openrouter/auto", "anthropic/claude-sonnet-5.5"]
        ) == ["openrouter/auto", "openrouter/anthropic/claude-sonnet-5.5"]
        assert chat_models(_spec("atlascloud"), ["deepseek-ai/deepseek-v4-pro"]) == [
            "atlascloud/deepseek-ai/deepseek-v4-pro"
        ]

    def test_is_capped(self) -> None:
        ids = [f"vendor/model-{i}" for i in range(MAX_MODELS + 10)]
        assert len(chat_models(_spec("openrouter"), ids)) == MAX_MODELS

    def test_order_puts_builtin_picks_first_and_drops_retired_ones(self) -> None:
        live = ["claude-x", "claude-sonnet-5-5", "claude-opus-5-5"]
        builtin = ["claude-opus-5-5", "claude-retired", "claude-sonnet-5-5"]
        assert order_models(live, builtin) == [
            "claude-opus-5-5",
            "claude-sonnet-5-5",
            "claude-x",
        ]


class TestProviders:
    def test_every_provider_has_https_and_routes_its_builtin_list(self) -> None:
        assert [spec.id for spec in PROVIDERS] == [
            "anthropic",
            "openai",
            "google",
            "openrouter",
            "deepseek",
            "minimax",
            "atlascloud",
        ]
        for spec in PROVIDERS:
            assert httpx.URL(spec.models_url).scheme == "https", spec.id
            assert spec.builtin_models, spec.id
            for model in spec.builtin_models:
                assert provider_for_model(model) == spec.id, model

    def test_builtin_lists_are_the_engine_lists(self) -> None:
        assert _spec("anthropic").builtin_models == tuple(_ANTHROPIC_MODELS)
        assert _spec("openai").builtin_models == tuple(_OPENAI_MODELS)
        assert _spec("google").builtin_models == tuple(_GOOGLE_MODELS)
        assert _spec("openrouter").builtin_models == tuple(_OPENROUTER_POPULAR)
        assert _spec("atlascloud").builtin_models == tuple(_ATLASCLOUD_POPULAR)

    def test_codex_and_local_models_belong_to_no_provider(self) -> None:
        assert provider_for_model("codex/gpt-6.2-sol") is None
        assert provider_for_model("qwen3.5:4b") is None

    @pytest.mark.parametrize(
        "model", ["deepseek-r1:8b", "deepseek-v3.1:671b-cloud", "minimax-m3:cloud"]
    )
    def test_ollama_tags_stay_local(self, model: str) -> None:
        # Regression: "deepseek-r1:8b" must not be claimed by the DeepSeek API client.
        assert provider_for_model(model) is None
        assert is_cloud_model(model) is False

    @pytest.mark.parametrize(
        ("model", "cloud"),
        [
            ("gpt-6.2-sol", True),
            ("claude-sonnet-5-5", True),
            ("deepseek-v4-pro", True),
            ("MiniMax-M4", True),
            ("openrouter/auto", True),
            ("atlascloud/qwen/qwen3.6-plus", True),
            ("codex/gpt-6-luna", True),
            ("qwen3.5:9b", False),
            ("llama3.3:70b", False),
        ],
    )
    def test_is_cloud_model(self, model: str, cloud: bool) -> None:
        assert is_cloud_model(model) is cloud


@pytest.mark.asyncio
class TestCatalog:
    async def test_without_a_key_the_builtin_list_is_used_and_nothing_is_sent(
        self,
    ) -> None:
        transport, calls = _transport(lambda request: _json({"data": []}))
        catalog = CloudModelCatalog(transport=transport)
        result = await catalog.provider_models(_spec("anthropic"), None)
        assert result.source == "builtin"
        assert result.key_configured is False
        assert result.models == list(_ANTHROPIC_MODELS)
        assert calls == []

    async def test_a_live_list_is_used_with_the_providers_headers(self) -> None:
        transport, calls = _transport(
            lambda request: _json(
                {"data": [{"id": "claude-new-6"}, {"id": "claude-sonnet-5-5"}]}
            )
        )
        catalog = CloudModelCatalog(transport=transport)
        result = await catalog.provider_models(_spec("anthropic"), SECRET)
        assert result.source == "live"
        assert result.models == ["claude-sonnet-5-5", "claude-new-6"]
        (request,) = calls
        assert request.url == httpx.URL(_spec("anthropic").models_url)
        assert request.headers["x-api-key"] == SECRET
        assert request.headers["anthropic-version"] == "2023-06-01"
        assert "authorization" not in request.headers

    async def test_bearer_providers_and_public_lists(self) -> None:
        transport, calls = _transport(lambda request: _json({"data": [{"id": "a/b"}]}))
        catalog = CloudModelCatalog(transport=transport)
        await catalog.provider_models(_spec("openai"), SECRET)
        await catalog.provider_models(_spec("openrouter"), SECRET)
        openai_request, openrouter_request = calls
        assert openai_request.headers["authorization"] == f"Bearer {SECRET}"
        # OpenRouter's list is public: the key stays home.
        assert "authorization" not in openrouter_request.headers
        assert SECRET not in str(openrouter_request.headers)

    @pytest.mark.parametrize(
        "response",
        [
            _json({"error": "bad key"}, status=401),
            _json({"error": "busy"}, status=503),
            httpx.Response(200, content=b"<html>"),
            _json({"data": []}),
            _json({"data": [{"id": "text-embedding-3-large"}]}),
            httpx.Response(302, headers={"location": "https://elsewhere.example"}),
        ],
    )
    async def test_falls_back_to_the_builtin_list(self, response) -> None:
        transport, _ = _transport(lambda request: response)
        catalog = CloudModelCatalog(transport=transport)
        result = await catalog.provider_models(_spec("openai"), SECRET)
        assert result.source == "builtin"
        assert result.key_configured is True
        assert result.models == list(_OPENAI_MODELS)

    async def test_an_unreachable_provider_falls_back(self) -> None:
        def fail(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("no route", request=request)

        catalog = CloudModelCatalog(transport=httpx.MockTransport(fail))
        result = await catalog.provider_models(_spec("deepseek"), SECRET)
        assert result.source == "builtin"

    async def test_an_oversized_list_falls_back(self) -> None:
        big = b'{"data":[' + b" " * (MAX_RESPONSE_BYTES + 1) + b"]}"
        transport, _ = _transport(lambda request: httpx.Response(200, content=big))
        catalog = CloudModelCatalog(transport=transport)
        result = await catalog.provider_models(_spec("openai"), SECRET)
        assert result.source == "builtin"

    async def test_lists_are_cached_per_key_and_refreshed(self) -> None:
        clock = _Clock()
        transport, calls = _transport(
            lambda request: _json({"data": [{"id": "gpt-x"}]})
        )
        catalog = CloudModelCatalog(transport=transport, clock=clock)
        spec = _spec("openai")
        await catalog.provider_models(spec, SECRET)
        await catalog.provider_models(spec, SECRET)
        assert len(calls) == 1
        # Another key is another account, with its own list.
        await catalog.provider_models(spec, "sk-other")
        assert len(calls) == 2
        # A refresh soon after the last read reuses it.
        clock.now += 5
        await catalog.provider_models(spec, SECRET, refresh=True)
        assert len(calls) == 2
        clock.now += 60
        await catalog.provider_models(spec, SECRET, refresh=True)
        assert len(calls) == 3
        clock.now += 601
        await catalog.provider_models(spec, SECRET)
        assert len(calls) == 4

    async def test_a_failed_refresh_keeps_the_last_live_list(self) -> None:
        clock = _Clock()
        answers = [_json({"data": [{"id": "gpt-x"}]}), _json({}, status=500)]
        transport, _ = _transport(lambda request: answers.pop(0))
        catalog = CloudModelCatalog(transport=transport, clock=clock)
        spec = _spec("openai")
        first = await catalog.provider_models(spec, SECRET)
        clock.now += 601
        second = await catalog.provider_models(spec, SECRET)
        assert first.models == second.models == ["gpt-x"]
        assert second.source == "live"

    async def test_all_providers_reads_keys_from_the_environment(self) -> None:
        transport, calls = _transport(
            lambda request: _json(
                {"models": [{"name": "models/gemini-5-pro"}]}
                if "googleapis" in str(request.url)
                else {"data": []}
            )
        )
        catalog = CloudModelCatalog(transport=transport)
        result = await catalog.all_providers({"GOOGLE_API_KEY": SECRET})
        by_id = {provider.id: provider for provider in result}
        assert by_id["google"].source == "live"
        assert by_id["google"].models == ["gemini-5-pro"]
        assert by_id["anthropic"].key_configured is False
        assert [request.url.host for request in calls] == [
            "generativelanguage.googleapis.com"
        ]
        assert by_id["google"].as_dict() == {
            "id": "google",
            "name": "Google Gemini",
            "key_configured": True,
            "source": "live",
            "models": ["gemini-5-pro"],
        }

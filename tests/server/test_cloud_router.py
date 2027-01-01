"""Regression tests for cloud provider detection and model ID normalization."""

from __future__ import annotations

import json
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from alp.core.types import Message, Role
from alp.engine._base import EngineConnectionError
from alp.engine._stubs import StreamChunk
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
        yield StreamChunk(content="ok")

    monkeypatch.setattr(cloud_router, "_stream_openai", fake_stream_openai)

    texts = [
        chunk.content
        async for chunk in cloud_router.stream_cloud(
            "deepseek-v4-pro", [Message(role="user", content="hi")]
        )
    ]

    assert texts == ["ok"]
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


@pytest.mark.asyncio
async def test_stream_cloud_sends_codex_to_the_responses_api(monkeypatch):
    """The "/" in "codex/..." used to make OpenRouter the provider."""
    import httpx

    monkeypatch.setenv("OPENAI_CODEX_API_KEY", "test-key")
    monkeypatch.setenv("OPENROUTER_API_KEY", "other-key")
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        events = (
            '{"type": "response.output_text.delta", "delta": "ok"}',
            '{"type": "response.completed", "response": {"status": "completed"}}',
        )
        return httpx.Response(200, text="".join(f"data: {e}\n\n" for e in events))

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr("alp.engine.cloud.httpx.AsyncClient", lambda: client)

    texts = [
        chunk.content
        async for chunk in cloud_router.stream_cloud(
            "codex/gpt-6-luna", [Message(role="user", content="hi")]
        )
    ]

    assert [text for text in texts if text] == ["ok"]
    assert str(seen[0].url) == "https://api.openai.com/v1/responses"
    assert seen[0].headers["authorization"] == "Bearer test-key"


@pytest.mark.asyncio
async def test_stream_cloud_without_codex_key_says_which_key(monkeypatch):
    monkeypatch.delenv("OPENAI_CODEX_API_KEY", raising=False)

    with pytest.raises(ValueError, match="OPENAI_CODEX_API_KEY"):
        async for _ in cloud_router.stream_cloud(
            "codex/gpt-6-luna", [Message(role="user", content="hi")]
        ):
            pass


def test_anthropic_gets_every_system_message():
    system, chat = cloud_router._to_anthropic_msgs(
        [
            Message(role="system", content="Operator instructions"),
            Message(role="system", content="Retrieved memory"),
            Message(role="user", content="hi"),
        ]
    )
    assert system == "Operator instructions\n\nRetrieved memory"
    assert chat == [{"role": "user", "content": "hi"}]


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
        yield StreamChunk(content="ok")

    monkeypatch.setattr(cloud_router, "_stream_openai", fake_stream_openai)

    texts = [
        chunk.content
        async for chunk in cloud_router.stream_cloud(
            requested_model, [Message(role="user", content="hi")]
        )
    ]

    assert texts == ["ok"]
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


def _app_state() -> SimpleNamespace:
    return SimpleNamespace(state=SimpleNamespace(engine=None))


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
    request = SimpleNamespace(json=AsyncMock(return_value=body), app=_app_state())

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
    request = SimpleNamespace(json=AsyncMock(return_value={}), app=_app_state())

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


def _answer_with(monkeypatch, *bodies: str, status: int = 200) -> list[dict]:
    """Make every provider answer with the stream in the last of *bodies*.

    The ones before it are answers with *status* to the first requests.
    Returns the list that every request body is added to.
    """
    import httpx

    sent: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        if len(sent) < len(bodies):
            return httpx.Response(status, text=bodies[len(sent) - 1])
        return httpx.Response(200, text=bodies[-1])

    real_client = httpx.AsyncClient
    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(
        cloud_router.httpx,
        "AsyncClient",
        lambda **kwargs: real_client(transport=transport, **kwargs),
    )
    return sent


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("model", "key", "events", "expected"),
    [
        (
            "gpt-5-mini",
            "OPENAI_API_KEY",
            [
                '{"choices": [{"delta": {"content": "Hi"}, "finish_reason": null}]}',
                '{"choices": [{"delta": {}, "finish_reason": "length"}]}',
                '{"choices": [], "usage": {}}',
                "[DONE]",
            ],
            "length",
        ),
        (
            "claude-sonnet-5-5",
            "ANTHROPIC_API_KEY",
            [
                '{"type": "content_block_delta", "delta": {"text": "Hi"}}',
                '{"type": "message_delta", "delta": {"stop_reason": "max_tokens"}}',
                '{"type": "message_stop"}',
            ],
            "length",
        ),
        (
            "gemini-3.8-flash",
            "GEMINI_API_KEY",
            [
                '{"candidates": [{"content": {"parts": [{"text": "Hi"}]}}]}',
                '{"candidates": [{"finishReason": "SAFETY"}]}',
            ],
            "content_filter",
        ),
    ],
)
async def test_stream_cloud_ends_with_the_providers_finish_reason(
    monkeypatch, model, key, events, expected
):
    monkeypatch.setenv(key, "test-key")
    _answer_with(monkeypatch, "".join(f"data: {event}\n\n" for event in events))

    chunks = [
        chunk
        async for chunk in cloud_router.stream_cloud(
            model, [Message(role=Role.USER, content="hi")]
        )
    ]

    assert "".join(chunk.content or "" for chunk in chunks) == "Hi"
    assert chunks[-1].finish_reason == expected


_HI = [Message(role=Role.USER, content="hi")]


async def _read(stream) -> tuple[str, Exception | None]:
    """The text of *stream*, and the error it ended with."""
    text = ""
    try:
        async for chunk in stream:
            text += chunk.content or ""
    except Exception as exc:  # noqa: BLE001 — the tests check its type
        return text, exc
    return text, None


_OPENAI_TEXT = '{"choices": [{"delta": {"content": "Half"}, "finish_reason": null}]}'
_ANTHROPIC_TEXT = '{"type": "content_block_delta", "delta": {"text": "Half"}}'
_GOOGLE_TEXT = '{"candidates": [{"content": {"parts": [{"text": "Half"}]}}]}'
_CODEX_TEXT = '{"type": "response.output_text.delta", "delta": "Half"}'


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("model", "key", "text", "error", "message"),
    [
        (
            "gpt-5-mini",
            "OPENAI_API_KEY",
            _OPENAI_TEXT,
            '{"error": {"type": "server_error", "message": "Server had an error"}}',
            "OpenAI could not answer: Server had an error",
        ),
        (
            "openrouter/qwen/qwen4-max",
            "OPENROUTER_API_KEY",
            _OPENAI_TEXT,
            '{"error": {"code": 502, "message": "Provider disconnected"}, '
            '"choices": [{"delta": {"content": ""}, "finish_reason": "error"}]}',
            "OpenRouter could not answer: Provider disconnected",
        ),
        (
            "claude-sonnet-5-5",
            "ANTHROPIC_API_KEY",
            _ANTHROPIC_TEXT,
            '{"type": "error", "error": {"type": "overloaded_error", '
            '"message": "Overloaded"}}',
            "Anthropic could not answer: Overloaded",
        ),
        (
            "gemini-3.8-flash",
            "GEMINI_API_KEY",
            _GOOGLE_TEXT,
            '{"error": {"code": 503, "message": "The model is overloaded.", '
            '"status": "UNAVAILABLE"}}',
            "Google Gemini could not answer: The model is overloaded.",
        ),
    ],
)
async def test_stream_cloud_reports_an_error_in_the_middle_of_an_answer(
    monkeypatch, model, key, text, error, message
):
    """Regression: the cut-off text ended like a whole answer."""
    monkeypatch.setenv(key, "test-key")
    _answer_with(monkeypatch, f"data: {text}\n\ndata: {error}\n\ndata: [DONE]\n\n")

    answer, failure = await _read(cloud_router.stream_cloud(model, _HI))

    assert answer == "Half"
    assert isinstance(failure, EngineConnectionError)
    assert str(failure) == message


@pytest.mark.asyncio
async def test_a_stream_error_shows_neither_the_key_nor_a_whole_request(monkeypatch):
    """The chat shows the message, and a provider may repeat what it was sent."""
    monkeypatch.setenv("OPENAI_API_KEY", "sk-secret-value")
    message = "Bad key sk-secret-value for " + "the question " * 200
    _answer_with(
        monkeypatch, f"data: {json.dumps({'error': {'message': message}})}\n\n"
    )

    _, failure = await _read(cloud_router.stream_cloud("gpt-5-mini", _HI))

    assert str(failure).startswith("OpenAI could not answer: Bad key *** for the")
    assert "sk-secret-value" not in str(failure)
    assert len(str(failure)) < 400


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("model", "key", "text", "provider"),
    [
        ("gpt-5-mini", "OPENAI_API_KEY", _OPENAI_TEXT, "OpenAI"),
        ("claude-sonnet-5-5", "ANTHROPIC_API_KEY", _ANTHROPIC_TEXT, "Anthropic"),
        ("gemini-3.8-flash", "GEMINI_API_KEY", _GOOGLE_TEXT, "Google Gemini"),
        ("codex/gpt-6-luna", "OPENAI_CODEX_API_KEY", _CODEX_TEXT, "Codex"),
    ],
)
async def test_stream_cloud_reports_an_answer_that_stops_before_its_end(
    monkeypatch, model, key, text, provider
):
    """A server or proxy that gives up can close the stream without an error."""
    monkeypatch.setenv(key, "test-key")
    _answer_with(monkeypatch, f"data: {text}\n\n")

    answer, failure = await _read(cloud_router.stream_cloud(model, _HI))

    assert answer == "Half"
    assert isinstance(failure, EngineConnectionError)
    assert str(failure) == f"The answer from {provider} stopped before its end."


@pytest.mark.asyncio
async def test_a_prompt_that_gemini_blocks_ends_with_content_filter(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    _answer_with(monkeypatch, 'data: {"promptFeedback": {"blockReason": "SAFETY"}}\n\n')

    chunks = [
        chunk async for chunk in cloud_router.stream_cloud("gemini-3.8-flash", _HI)
    ]

    assert chunks == [StreamChunk(finish_reason="content_filter")]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("last_line", "message"),
    [
        (
            '{"error": "an error was encountered while running the model"}\n',
            "Ollama could not answer: an error was encountered while running the model",
        ),
        ("", "The answer from Ollama stopped before its end."),
    ],
)
async def test_stream_local_reports_an_answer_that_was_cut_off(
    monkeypatch, last_line, message
):
    _answer_with(
        monkeypatch, '{"message": {"content": "Half"}, "done": false}\n' + last_line
    )

    answer, failure = await _read(cloud_router.stream_local("qwen3.5:9b", _HI))

    assert answer == "Half"
    assert isinstance(failure, EngineConnectionError)
    assert str(failure) == message


@pytest.mark.asyncio
async def test_stream_local_ends_with_ollamas_finish_reason(monkeypatch):
    _answer_with(
        monkeypatch,
        '{"message": {"content": "Hi"}, "done": false}\n'
        '{"message": {"content": ""}, "done": true, "done_reason": "length"}\n',
    )

    chunks = [
        chunk
        async for chunk in cloud_router.stream_local(
            "qwen3.5:9b", [Message(role=Role.USER, content="hi")]
        )
    ]

    assert chunks == [StreamChunk(content="Hi"), StreamChunk(finish_reason="length")]


# Every option of ``alp.engine._sampling.SAMPLING_OPTIONS``.
_ALL_SAMPLING = {
    "top_p": 0.9,
    "top_k": 7,
    "min_p": 0.1,
    "repetition_penalty": 1.1,
    "frequency_penalty": 0.2,
    "presence_penalty": 0.3,
    "stop": ["END"],
}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("model", "key", "expected"),
    [
        (
            "gpt-5-mini",
            "OPENAI_API_KEY",
            {
                "temperature": 0.0,
                "max_completion_tokens": 50,
                "top_p": 0.9,
                "frequency_penalty": 0.2,
                "presence_penalty": 0.3,
                "stop": ["END"],
            },
        ),
        # The o-series accepts no sampling options, not even a temperature.
        ("o3-mini", "OPENAI_API_KEY", {"max_completion_tokens": 50}),
        (
            "openrouter/qwen/qwen4-max",
            "OPENROUTER_API_KEY",
            {"temperature": 0.0, "max_tokens": 50, **_ALL_SAMPLING},
        ),
        (
            "atlascloud/qwen/qwen3.6-plus",
            "ATLASCLOUD_API_KEY",
            {
                "temperature": 0.0,
                "max_tokens": 50,
                "top_p": 0.9,
                "top_k": 7,
                "repetition_penalty": 1.1,
            },
        ),
        # MiniMax takes no temperature of zero.
        ("MiniMax-M3", "MINIMAX_API_KEY", {"temperature": 0.01, "max_tokens": 50}),
        (
            "deepseek-v4-pro",
            "DEEPSEEK_API_KEY",
            {"temperature": 0.0, "max_tokens": 50, "top_p": 0.9, "stop": ["END"]},
        ),
        # Claude 4.7 and later refuse a temperature, top_p and top_k.
        (
            "claude-sonnet-5-5",
            "ANTHROPIC_API_KEY",
            {"max_tokens": 50, "stop_sequences": ["END"]},
        ),
        (
            "gemini-3.8-flash",
            "GEMINI_API_KEY",
            {
                "generationConfig": {
                    "temperature": 0.0,
                    "maxOutputTokens": 50,
                    "topP": 0.9,
                    "topK": 7,
                    "frequencyPenalty": 0.2,
                    "presencePenalty": 0.3,
                    "stopSequences": ["END"],
                }
            },
        ),
    ],
)
async def test_stream_cloud_sends_the_sampling_options_the_provider_supports(
    monkeypatch, model, key, expected
):
    """Regression: a streamed answer ignored every option but the temperature."""
    monkeypatch.setenv(key, "test-key")
    # Every provider's way to end an answer, in one event.
    end = {
        "type": "message_stop",
        "choices": [{"finish_reason": "stop"}],
        "candidates": [{"finishReason": "STOP"}],
    }
    sent = _answer_with(monkeypatch, f"data: {json.dumps(end)}\n\n")

    async for _ in cloud_router.stream_cloud(
        model, [Message(role=Role.USER, content="hi")], 0.0, 50, **_ALL_SAMPLING
    ):
        pass

    (request,) = sent
    for part_of_every_request in ("model", "messages", "contents", "stream"):
        request.pop(part_of_every_request, None)
    assert request == expected


@pytest.mark.asyncio
async def test_stream_cloud_tries_again_without_an_option_the_model_rejects(
    monkeypatch,
):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    sent = _answer_with(
        monkeypatch,
        '{"error": {"code": "unsupported_value", "message": "Unsupported value: '
        "'temperature' does not support 0.2 with this model.\"}}",
        'data: {"choices": [{"delta": {"content": "Hi"}}]}\n\ndata: [DONE]\n\n',
        status=400,
    )

    chunks = [
        chunk
        async for chunk in cloud_router.stream_cloud(
            "gpt-5-mini", [Message(role=Role.USER, content="hi")], 0.2, 50, top_p=0.9
        )
    ]

    assert chunks == [StreamChunk(content="Hi")]
    assert [("temperature" in request, request["top_p"]) for request in sent] == [
        (True, 0.9),
        (False, 0.9),
    ]


@pytest.mark.asyncio
async def test_stream_local_sends_the_sampling_options(monkeypatch):
    monkeypatch.delenv("ALP_NUM_CTX", raising=False)
    sent = _answer_with(monkeypatch, '{"message": {"content": "Hi"}, "done": true}\n')

    async for _ in cloud_router.stream_local(
        "qwen3.5:9b", [Message(role=Role.USER, content="hi")], 0.2, 50, **_ALL_SAMPLING
    ):
        pass

    options = sent[0]["options"]
    # The same context window as the engine, or Ollama loads the model again.
    assert options.pop("num_ctx") > 0
    sampling = dict(_ALL_SAMPLING)
    sampling["repeat_penalty"] = sampling.pop("repetition_penalty")
    assert options == {"temperature": 0.2, "num_predict": 50, **sampling}

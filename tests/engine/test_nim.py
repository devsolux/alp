"""Tests for the NVIDIA NIM inference engine."""

from __future__ import annotations

import json
from unittest.mock import MagicMock

import httpx
import pytest
import respx

from alp.core.types import Message, Role
from alp.engine._base import EngineConnectionError
from alp.engine.nim import NIMEngine

_HOST = "https://nim.test"
_CHAT_URL = f"{_HOST}/v1/chat/completions"


def _message() -> list[Message]:
    return [Message(role=Role.USER, content="Hello")]


def test_generate_preserves_tools_on_unsupported_request(respx_mock) -> None:
    """A 400 must not be retried after silently removing requested tools."""
    route = respx_mock.post(_CHAT_URL).mock(
        return_value=httpx.Response(400, json={"detail": "tools unsupported"})
    )
    engine = NIMEngine(host=_HOST)

    with pytest.raises(httpx.HTTPStatusError):
        engine.generate(
            _message(),
            model="nim-model",
            tools=[{"type": "function", "function": {"name": "lookup"}}],
        )

    assert route.call_count == 1
    payload = json.loads(route.calls[0].request.content)
    assert payload["tools"][0]["function"]["name"] == "lookup"
    assert payload["tool_choice"] == "auto"
    engine.close()


@pytest.mark.asyncio
async def test_stream_uses_async_http_and_sends_auth(respx_mock, monkeypatch) -> None:
    monkeypatch.setenv("NIM_API_KEY", "secret-token")
    body = "\n".join(
        [
            'data: {"choices":[{"delta":{"content":"Hello"}}]}',
            'data: {"choices":[{"delta":{"content":" world"}}]}',
            "data: [DONE]",
        ]
    )
    route = respx_mock.post(_CHAT_URL).mock(return_value=httpx.Response(200, text=body))
    engine = NIMEngine(host=_HOST)
    engine._client.stream = MagicMock(  # type: ignore[method-assign]
        side_effect=AssertionError("sync client used from async stream")
    )

    chunks = [chunk async for chunk in engine.stream(_message(), model="nim-model")]

    assert chunks == ["Hello", " world"]
    assert route.calls[0].request.headers["Authorization"] == "Bearer secret-token"
    engine._client.close()


@pytest.mark.asyncio
async def test_stream_full_parses_tool_and_usage_chunks(respx_mock) -> None:
    body = "\n".join(
        [
            "data: "
            + json.dumps(
                {
                    "choices": [
                        {
                            "delta": {
                                "tool_calls": [
                                    {
                                        "index": 0,
                                        "function": {
                                            "name": "lookup",
                                            "arguments": "{}",
                                        },
                                    }
                                ]
                            },
                            "finish_reason": None,
                        }
                    ]
                }
            ),
            "data: "
            + json.dumps(
                {
                    "choices": [{"delta": {}, "finish_reason": "tool_calls"}],
                    "usage": {"total_tokens": 9},
                }
            ),
            "data: [DONE]",
        ]
    )
    respx_mock.post(_CHAT_URL).mock(return_value=httpx.Response(200, text=body))
    engine = NIMEngine(host=_HOST)

    chunks = [
        chunk async for chunk in engine.stream_full(_message(), model="nim-model")
    ]

    assert chunks[0].tool_calls is not None
    assert chunks[0].tool_calls[0]["function"]["name"] == "lookup"
    assert chunks[1].finish_reason == "tool_calls"
    assert chunks[1].usage == {"total_tokens": 9}
    engine.close()


def test_null_usage_counts_as_missing(respx_mock) -> None:
    answer = {"choices": [{"message": {"content": "ok"}}], "usage": None}
    respx_mock.post(_CHAT_URL).mock(return_value=httpx.Response(200, json=answer))
    engine = NIMEngine(host=_HOST)

    result = engine.generate(_message(), model="nim-model")

    assert result["content"] == "ok"
    assert result["usage"]["completion_tokens"] == 0
    engine.close()


@pytest.mark.asyncio
async def test_a_web_page_is_a_clear_error(respx_mock) -> None:
    respx_mock.post(_CHAT_URL).mock(
        return_value=httpx.Response(200, text="<html>proxy</html>")
    )
    engine = NIMEngine(host=_HOST)

    with pytest.raises(EngineConnectionError, match="did not answer with JSON"):
        engine.generate(_message(), model="nim-model")
    for stream in (engine.stream, engine.stream_full):
        with pytest.raises(EngineConnectionError, match="event stream"):
            async for _ in stream(_message(), model="nim-model"):
                pass
    engine.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("knows_stream_options", [True, False])
async def test_stream_usage_is_requested(respx_mock, knows_stream_options) -> None:
    """The usage comes in a chunk without choices, if the server has the option."""

    def answer(request: httpx.Request) -> httpx.Response:
        asked = "stream_options" in json.loads(request.content)
        if asked and not knows_stream_options:
            return httpx.Response(400, json={"detail": "stream_options: unknown"})
        lines = ['data: {"choices":[{"delta":{"content":"hi"}}]}']
        if asked:
            lines.append('data: {"choices":[],"usage":{"total_tokens":9}}')
        return httpx.Response(200, text="\n".join([*lines, "data: [DONE]"]))

    route = respx_mock.post(_CHAT_URL).mock(side_effect=answer)
    engine = NIMEngine(host=_HOST)
    tools = [{"type": "function", "function": {"name": "lookup"}}]

    chunks = [
        chunk
        async for chunk in engine.stream_full(
            _message(), model="nim-model", tools=tools
        )
    ]

    assert chunks[0].content == "hi"
    usage = [chunk.usage for chunk in chunks if chunk.usage]
    assert usage == ([{"total_tokens": 9}] if knows_stream_options else [])
    last = json.loads(route.calls[-1].request.content)
    assert last["tools"] == tools
    engine.close()


def test_generate_maps_connection_errors(respx_mock) -> None:
    respx_mock.post(_CHAT_URL).mock(side_effect=httpx.ConnectError("offline"))
    engine = NIMEngine(host=_HOST)

    with pytest.raises(EngineConnectionError, match="not reachable"):
        engine.generate(_message(), model="nim-model")

    engine.close()


@pytest.mark.parametrize("status", [502, 503, 504])
def test_generate_maps_gateway_errors(respx_mock, status) -> None:
    respx_mock.post(_CHAT_URL).mock(return_value=httpx.Response(status))
    engine = NIMEngine(host=_HOST)

    with pytest.raises(EngineConnectionError, match=str(status)):
        engine.generate(_message(), model="nim-model")

    engine.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [502, 503, 504])
@pytest.mark.parametrize("method", ["stream", "stream_full"])
async def test_stream_maps_gateway_errors(respx_mock, status, method) -> None:
    respx_mock.post(_CHAT_URL).mock(return_value=httpx.Response(status))
    engine = NIMEngine(host=_HOST)

    with pytest.raises(EngineConnectionError, match=str(status)):
        async for _ in getattr(engine, method)(_message(), model="nim-model"):
            pass

    engine._client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [400, 429])
@pytest.mark.parametrize("method", ["generate", "stream", "stream_full"])
async def test_non_gateway_status_is_preserved(respx_mock, status, method) -> None:
    route = respx_mock.post(_CHAT_URL).mock(return_value=httpx.Response(status))
    engine = NIMEngine(host=_HOST)

    try:
        with pytest.raises(httpx.HTTPStatusError) as error:
            if method == "generate":
                engine.generate(_message(), model="nim-model")
            else:
                async for _ in getattr(engine, method)(_message(), model="nim-model"):
                    pass
        assert error.value.response.status_code == status
        assert route.call_count == 1
    finally:
        engine.close()


def test_health_falls_back_to_models(respx_mock) -> None:
    respx_mock.get(f"{_HOST}/v1/health/ready").mock(return_value=httpx.Response(404))
    models = respx_mock.get(f"{_HOST}/v1/models").mock(
        return_value=httpx.Response(200, json={"data": []})
    )
    engine = NIMEngine(host=_HOST)

    assert engine.health() is True
    assert models.called
    engine.close()


class TestHostedNimWithoutAKey:
    """Regression: NVIDIA lists its models without a key, so the hosted NIM
    looked healthy on every machine and got the prompts when the local engine
    was down."""

    @pytest.fixture
    def hosted(self, monkeypatch):
        monkeypatch.delenv("NIM_HOST", raising=False)
        monkeypatch.delenv("NIM_API_KEY", raising=False)
        with respx.mock(assert_all_called=False) as nvidia:
            nvidia.get(path="/v1/models").respond(json={"data": [{"id": "m"}]})
            nvidia.route().respond(401)
            yield NIMEngine()
            assert not nvidia.calls, "a request went to NVIDIA"

    def test_it_is_not_available(self, hosted) -> None:
        assert hosted.health() is False
        assert hosted.list_models() == []

    @pytest.mark.asyncio
    async def test_it_sends_no_prompt(self, hosted) -> None:
        with pytest.raises(EngineConnectionError, match="NIM_API_KEY"):
            hosted.generate(_message(), model="m")
        for method in (hosted.stream, hosted.stream_full):
            with pytest.raises(EngineConnectionError, match="NIM_API_KEY"):
                async for _ in method(_message(), model="m"):
                    pass

    def test_a_key_makes_it_available(self, monkeypatch, respx_mock) -> None:
        monkeypatch.delenv("NIM_HOST", raising=False)
        monkeypatch.setenv("NIM_API_KEY", "secret-token")
        host = "https://integrate.api.nvidia.com/v1"
        respx_mock.get(f"{host}/health/ready").mock(return_value=httpx.Response(404))
        models = respx_mock.get(f"{host}/models").mock(
            return_value=httpx.Response(200, json={"data": [{"id": "m"}]})
        )
        assert NIMEngine().health() is True
        assert models.calls[0].request.headers["Authorization"] == "Bearer secret-token"


class TestCloudReporting:
    """Whether NIM declares itself a cloud engine.

    Engine fallback prefers a replacement on the same local/cloud boundary.
    NIMEngine inherited ``is_cloud = False`` from the base class while
    defaulting to NVIDIA's hosted API, so the check read False and a remote
    endpoint counted as local: with the preferred engine unavailable, `nim`
    beat `ollama` on alphabetical order and the server answered from a
    hosted model while a healthy local Ollama sat unused.
    """

    def test_the_default_host_is_reported_as_cloud(self, monkeypatch) -> None:
        monkeypatch.delenv("NIM_HOST", raising=False)

        assert NIMEngine().is_cloud is True

    def test_the_class_default_is_cloud_before_instantiation(self) -> None:
        # Fallback may consult the class rather than an instance.
        assert NIMEngine.is_cloud is True

    @pytest.mark.parametrize(
        "host",
        [
            "http://localhost:8000",
            "http://127.0.0.1:8000",
            "http://[::1]:8000",
            "http://nim.local",
        ],
    )
    def test_a_self_hosted_nim_is_not_cloud(self, host: str) -> None:
        assert NIMEngine(host=host).is_cloud is False

    def test_a_remote_host_is_cloud(self) -> None:
        assert NIMEngine(host="https://integrate.api.nvidia.com").is_cloud is True

    def test_the_env_host_is_honoured(self, monkeypatch) -> None:
        monkeypatch.setenv("NIM_HOST", "http://localhost:9000")

        assert NIMEngine().is_cloud is False


@pytest.mark.parametrize("method", ["stream", "stream_full"])
@pytest.mark.parametrize(
    ("end", "message"),
    [
        (
            'data: {"error": {"message": "Bad key secret-token"}}',
            f"NIM engine at {_HOST} could not answer: Bad key ***",
        ),
        ("", f"The answer from NIM engine at {_HOST} stopped before its end."),
    ],
    ids=["error", "cut off"],
)
@pytest.mark.asyncio
async def test_a_stream_that_fails_after_it_began_raises(
    respx_mock, monkeypatch, method, end, message
) -> None:
    """Regression: the text so far looked like a whole answer."""
    monkeypatch.setenv("NIM_API_KEY", "secret-token")
    body = f'data: {{"choices":[{{"delta":{{"content":"Half"}}}}]}}\n\n{end}\n\n'
    respx_mock.post(_CHAT_URL).mock(return_value=httpx.Response(200, text=body))

    with pytest.raises(EngineConnectionError) as failure:
        async for _ in getattr(NIMEngine(host=_HOST), method)(_message(), model="m"):
            pass

    assert str(failure.value) == message


@pytest.mark.asyncio
async def test_a_nim_that_dies_in_mid_stream_is_an_engine_error(respx_mock) -> None:
    class _Dies(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'data: {"choices":[{"delta":{"content":"Half"}}]}\n\n'
            raise httpx.RemoteProtocolError("peer closed connection")

    respx_mock.post(_CHAT_URL).mock(return_value=httpx.Response(200, stream=_Dies()))

    with pytest.raises(EngineConnectionError, match="NIM engine not reachable"):
        async for _ in NIMEngine(host=_HOST).stream(_message(), model="m"):
            pass


@pytest.mark.asyncio
async def test_a_finish_reason_ends_a_stream_without_done(respx_mock) -> None:
    body = 'data: {"choices":[{"delta":{"content":"All"},"finish_reason":"stop"}]}'
    respx_mock.post(_CHAT_URL).mock(return_value=httpx.Response(200, text=body))

    engine = NIMEngine(host=_HOST)
    assert [t async for t in engine.stream(_message(), model="m")] == ["All"]

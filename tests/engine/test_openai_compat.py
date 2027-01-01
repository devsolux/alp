"""Tests for the OpenAI-compatible engine base (covers vLLM + llama.cpp)."""

from __future__ import annotations

import json

import httpx
import pytest

try:
    import respx

    _HAS_RESPX = True
except ImportError:  # respx is an optional test-only dep; MockTransport tests
    respx = None  # type: ignore[assignment]  # still run without it.
    _HAS_RESPX = False

from alp.core.registry import EngineRegistry
from alp.core.types import Message, Role
from alp.engine._base import EngineConnectionError
from alp.engine._openai_compat import EngineContextLengthError
from alp.engine.openai_compat_engines import MLXEngine, VLLMEngine

# respx-backed tests exercise the SYNC client paths (generate/list_models/health)
# and skip cleanly when respx is absent; the async stream/timeout/disconnect tests
# below use httpx.MockTransport directly and never need respx.
requires_respx = pytest.mark.skipif(
    not _HAS_RESPX, reason="respx not installed (optional test-only dependency)"
)


def _sse_transport(sse_lines: list[str]) -> httpx.MockTransport:
    body = "\n".join(sse_lines) + "\n"

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=body)

    return httpx.MockTransport(handler)


@pytest.fixture()
def engine() -> VLLMEngine:
    EngineRegistry.register_value("vllm", VLLMEngine)
    return VLLMEngine(host="http://testhost:8000")


class TestEngineModelIdResolution:
    def test_generate_resolves_mlx_model_id(self) -> None:
        seen: dict = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen.update(json.loads(request.content))
            return httpx.Response(
                200,
                json={"choices": [{"message": {"content": "ok"}}]},
            )

        engine = MLXEngine(host="http://testhost:8080")
        engine._client.close()
        engine._client = httpx.Client(
            base_url="http://testhost:8080", transport=httpx.MockTransport(handler)
        )
        try:
            engine.generate([Message(role=Role.USER, content="hi")], model="qwen3.5:4b")
        finally:
            engine.close()
        assert seen["model"] == "mlx-community/Qwen3.5-4B-OptiQ-4bit"

    @pytest.mark.asyncio
    async def test_stream_resolves_mlx_model_id(self) -> None:
        seen: dict = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen.update(json.loads(request.content))
            return httpx.Response(200, text="data: [DONE]\n")

        engine = MLXEngine(host="http://testhost:8080")
        engine._async_transport = httpx.MockTransport(handler)
        async for _ in engine.stream(
            [Message(role=Role.USER, content="hi")], model="qwen3.5:4b"
        ):
            pass
        engine.close()
        assert seen["model"] == "mlx-community/Qwen3.5-4B-OptiQ-4bit"

    @pytest.mark.asyncio
    async def test_stream_full_resolves_mlx_model_id(self) -> None:
        seen: dict = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen.update(json.loads(request.content))
            return httpx.Response(200, text="data: [DONE]\n")

        engine = MLXEngine(host="http://testhost:8080")
        engine._async_transport = httpx.MockTransport(handler)
        async for _ in engine.stream_full(
            [Message(role=Role.USER, content="hi")], model="qwen3.5:4b"
        ):
            pass
        engine.close()
        assert seen["model"] == "mlx-community/Qwen3.5-4B-OptiQ-4bit"

    def test_other_openai_compatible_engine_is_unchanged(self) -> None:
        engine = VLLMEngine(host="http://testhost:8000")
        assert engine._resolve_model_id("qwen3.5:4b") == "qwen3.5:4b"
        engine.close()


@requires_respx
class TestOpenAICompatGenerate:
    def test_generate_returns_content(self, engine: VLLMEngine) -> None:
        with respx.mock:
            respx.post("http://testhost:8000/v1/chat/completions").mock(
                return_value=httpx.Response(
                    200,
                    json={
                        "choices": [
                            {
                                "message": {"content": "4"},
                                "finish_reason": "stop",
                            }
                        ],
                        "usage": {
                            "prompt_tokens": 8,
                            "completion_tokens": 1,
                            "total_tokens": 9,
                        },
                        "model": "qwen3.5:9b",
                    },
                )
            )
            result = engine.generate(
                [Message(role=Role.USER, content="2+2")], model="qwen3.5:9b"
            )
        assert result["content"] == "4"
        assert result["usage"]["total_tokens"] == 9

    def test_empty_choices_returns_graceful_fallback(
        self,
        engine: VLLMEngine,
    ) -> None:
        with respx.mock:
            respx.post("http://testhost:8000/v1/chat/completions").mock(
                return_value=httpx.Response(
                    200,
                    json={
                        "choices": [],
                        "usage": {
                            "prompt_tokens": 5,
                            "completion_tokens": 0,
                            "total_tokens": 5,
                        },
                        "model": "test",
                    },
                )
            )
            result = engine.generate(
                [Message(role=Role.USER, content="hi")],
                model="test",
            )
        assert result["content"] == ""
        assert result["finish_reason"] == "error"

    def test_generate_connection_error(self, engine: VLLMEngine) -> None:
        with respx.mock:
            respx.post("http://testhost:8000/v1/chat/completions").mock(
                side_effect=httpx.ConnectError("refused")
            )
            with pytest.raises(EngineConnectionError):
                engine.generate(
                    [Message(role=Role.USER, content="Hi")], model="qwen3.5:9b"
                )


@requires_respx
class TestOpenAICompatListModels:
    def test_list_models(self, engine: VLLMEngine) -> None:
        with respx.mock:
            respx.get("http://testhost:8000/v1/models").mock(
                return_value=httpx.Response(
                    200,
                    json={"data": [{"id": "model-a"}, {"id": "model-b"}]},
                )
            )
            assert engine.list_models() == ["model-a", "model-b"]


@requires_respx
class TestOpenAICompatHealth:
    def test_health_true(self, engine: VLLMEngine) -> None:
        with respx.mock:
            respx.get("http://testhost:8000/v1/models").mock(
                return_value=httpx.Response(200, json={"data": []})
            )
            assert engine.health() is True

    def test_health_false(self, engine: VLLMEngine) -> None:
        with respx.mock:
            respx.get("http://testhost:8000/v1/models").mock(
                side_effect=httpx.ConnectError("refused")
            )
            assert engine.health() is False


@requires_respx
class TestOpenAICompatStream:
    @pytest.mark.asyncio
    async def test_stream_sse(self, engine: VLLMEngine) -> None:
        sse_lines = (
            'data: {"choices":[{"delta":{"content":"Hi"}}]}\n'
            'data: {"choices":[{"delta":{"content":" there"}}]}\n'
            "data: [DONE]\n"
        )
        with respx.mock:
            respx.post("http://testhost:8000/v1/chat/completions").mock(
                return_value=httpx.Response(200, text=sse_lines)
            )
            tokens = []
            async for tok in engine.stream(
                [Message(role=Role.USER, content="Hello")], model="m"
            ):
                tokens.append(tok)
        assert tokens == ["Hi", " there"]


class TestStreamIsAsyncAndBounded:
    """Regression pins for BC2: the stream path is async (never blocks the event
    loop on the SYNC httpx client) and a wedged/oversized upstream is bounded and
    mapped to a clean error instead of hanging or surfacing raw HTTP."""

    @pytest.mark.asyncio
    async def test_timeout_is_applied_to_async_stream_client(self) -> None:
        # HARDENED: assert the configured timeout is actually APPLIED to the async
        # stream client, not merely stored on the engine. Deleting
        # ``timeout=self._timeout`` from ``_make_async_client`` drops the client to
        # httpx's 5s default and fails this (a stored-only assertion would not).
        engine = VLLMEngine(host="http://testhost:8000", timeout=180.0)
        assert engine._timeout == 180.0
        client = engine._make_async_client()
        try:
            assert client.timeout == httpx.Timeout(180.0)
        finally:
            await client.aclose()

    @pytest.mark.asyncio
    async def test_stream_does_not_use_blocking_sync_client(self) -> None:
        # PIN: iterating ``self._client`` (a SYNC httpx.Client) inside this
        # ``async def`` would block the single uvicorn worker between tokens.
        # The async path must not touch the sync client at all.
        engine = VLLMEngine(host="http://localhost:8000")
        engine._async_transport = _sse_transport(
            [
                'data: {"choices":[{"delta":{"content":"Hi"}}]}',
                'data: {"choices":[{"delta":{"content":" there"}}]}',
                "data: [DONE]",
            ]
        )

        class _Boom:
            def stream(self, *a, **k):  # pragma: no cover - must never run
                raise AssertionError("streaming used the blocking sync client")

        engine._client = _Boom()  # type: ignore[assignment]
        tokens = [
            tok
            async for tok in engine.stream(
                [Message(role=Role.USER, content="Hello")], model="m"
            )
        ]
        assert tokens == ["Hi", " there"]

    @pytest.mark.asyncio
    async def test_wedged_read_is_bounded_by_timeout(self) -> None:
        # A wedged upstream read trips the (small, honoured) timeout and maps to a
        # clean EngineConnectionError rather than hanging the caller.
        seen: dict = {}

        def handler(request: httpx.Request) -> httpx.Response:
            # httpx populates request.extensions["timeout"] with the per-op timeouts
            # that were actually applied to THIS request; capturing it here proves
            # the configured 0.05s reached the wire, not just the engine attribute.
            seen["timeout"] = request.extensions["timeout"]
            raise httpx.ReadTimeout("wedged upstream", request=request)

        engine = VLLMEngine(host="http://localhost:8000", timeout=0.05)
        engine._async_transport = httpx.MockTransport(handler)
        with pytest.raises(EngineConnectionError):
            async for _ in engine.stream(
                [Message(role=Role.USER, content="Hello")], model="m"
            ):
                pass
        # HARDENED: the configured timeout was APPLIED to the request. Deleting
        # ``timeout=self._timeout`` from ``_make_async_client`` drops this to httpx's
        # 5.0s default and fails the assertion.
        assert seen["timeout"]["read"] == 0.05

    @pytest.mark.asyncio
    async def test_context_length_400_maps_to_context_error(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                400,
                text=(
                    "This model's maximum context length is 4096 tokens. "
                    "However, you requested 5200 tokens. Please reduce the length."
                ),
            )

        engine = VLLMEngine(host="http://localhost:8000")
        engine._async_transport = httpx.MockTransport(handler)
        with pytest.raises(EngineContextLengthError) as excinfo:
            async for _ in engine.stream(
                [Message(role=Role.USER, content="Hello")], model="m"
            ):
                pass
        assert getattr(excinfo.value, "is_context_length_error", False) is True

    @pytest.mark.asyncio
    async def test_other_upstream_error_maps_to_connection_error(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(500, text="internal server error")

        engine = VLLMEngine(host="http://localhost:8000")
        engine._async_transport = httpx.MockTransport(handler)
        with pytest.raises(EngineConnectionError) as excinfo:
            async for _ in engine.stream(
                [Message(role=Role.USER, content="Hello")], model="m"
            ):
                pass
        # A generic upstream failure is NOT reported as a context-length problem.
        assert not isinstance(excinfo.value, EngineContextLengthError)

    @pytest.mark.asyncio
    async def test_mid_stream_disconnect_maps_to_connection_error(self) -> None:
        # PIN: a server dying MID-STREAM raises httpx.RemoteProtocolError from
        # aiter_lines. Before the except tuple was widened it propagated raw; it
        # must now surface as a clean EngineConnectionError.
        class _MidStreamCrashStream(httpx.AsyncByteStream):
            def __init__(self, request: httpx.Request) -> None:
                self._request = request

            async def __aiter__(self):
                yield b'data: {"choices":[{"delta":{"content":"Hi"}}]}\n\n'
                raise httpx.RemoteProtocolError(
                    "peer closed connection mid-stream", request=self._request
                )

            async def aclose(self) -> None:  # pragma: no cover - trivial
                pass

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, stream=_MidStreamCrashStream(request))

        engine = VLLMEngine(host="http://localhost:8000")
        engine._async_transport = httpx.MockTransport(handler)
        tokens: list[str] = []
        with pytest.raises(EngineConnectionError) as excinfo:
            async for tok in engine.stream(
                [Message(role=Role.USER, content="Hello")], model="m"
            ):
                tokens.append(tok)
        # The disconnect happened AFTER the first token was delivered (mid-stream),
        # and did not masquerade as a context-length error.
        assert tokens == ["Hi"]
        assert not isinstance(excinfo.value, EngineContextLengthError)

    @pytest.mark.asyncio
    async def test_unrelated_400_is_not_context_error(self) -> None:
        # PIN: the context-length markers are anchored on "context" so generic
        # 400 bodies containing phrases like "please reduce" (max_tokens
        # validation, rate limiting, oversized images) are NOT misclassified
        # as "conversation too long" — that message would send the user off to
        # shorten a conversation that isn't the problem.
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                400,
                text=(
                    "Invalid max_tokens: the maximum number of tokens you can "
                    "request is 4096; please reduce max_tokens and retry."
                ),
            )

        engine = VLLMEngine(host="http://localhost:8000")
        engine._async_transport = httpx.MockTransport(handler)
        with pytest.raises(EngineConnectionError) as excinfo:
            async for _ in engine.stream(
                [Message(role=Role.USER, content="Hello")], model="m"
            ):
                pass
        assert not isinstance(excinfo.value, EngineContextLengthError)

    @pytest.mark.asyncio
    async def test_async_client_is_reused_across_streams(self) -> None:
        # PIN: consecutive streams on the same event loop share one AsyncClient
        # (connection pooling). A per-call client would pay a fresh TCP/TLS
        # handshake on every conversation turn.
        engine = VLLMEngine(host="http://localhost:8000")
        engine._async_transport = _sse_transport(
            [
                'data: {"choices":[{"delta":{"content":"Hi"}}]}',
                "data: [DONE]",
            ]
        )

        async def one_turn() -> list[str]:
            return [
                tok
                async for tok in engine.stream(
                    [Message(role=Role.USER, content="Hello")], model="m"
                )
            ]

        assert await one_turn() == ["Hi"]
        first_client = engine._async_client
        assert first_client is not None and not first_client.is_closed
        assert await one_turn() == ["Hi"]
        assert engine._async_client is first_client
        # close() tears the shared client down with the sync one.
        engine.close()
        assert engine._async_client is None


class TestAnswersThatAreNotWhatWasAsked:
    """Servers and proxies that leave fields empty or answer with a page."""

    @staticmethod
    def _engine(handler) -> VLLMEngine:
        transport = httpx.MockTransport(handler)
        engine = VLLMEngine(host="http://testhost:8000")
        engine._client.close()
        engine._client = httpx.Client(
            base_url="http://testhost:8000", transport=transport
        )
        engine._async_transport = transport
        return engine

    @pytest.mark.parametrize(
        "answer",
        [
            {"choices": [{"message": {"content": "ok"}}], "usage": None},
            {
                "choices": [
                    {
                        "message": {"content": "ok", "tool_calls": None},
                        "finish_reason": None,
                    }
                ],
                "usage": {"prompt_tokens": None, "completion_tokens": None},
            },
        ],
    )
    def test_null_fields_count_as_missing(self, answer: dict) -> None:
        engine = self._engine(lambda request: httpx.Response(200, json=answer))
        result = engine.generate([Message(role=Role.USER, content="q")], model="m")
        assert result["content"] == "ok"
        assert result["finish_reason"] == "stop"
        assert result["usage"]["completion_tokens"] == 0
        assert result["usage"]["prompt_tokens"] > 0

    @pytest.mark.asyncio
    async def test_a_web_page_is_a_clear_error(self) -> None:
        engine = self._engine(
            lambda request: httpx.Response(200, text="<html>proxy</html>")
        )
        messages = [Message(role=Role.USER, content="q")]
        with pytest.raises(EngineConnectionError, match="did not answer with JSON"):
            engine.generate(messages, model="m")
        for stream in (engine.stream, engine.stream_full):
            with pytest.raises(EngineConnectionError, match="event stream"):
                async for _ in stream(messages, model="m"):
                    pass


class TestStreamRetries:
    """A stream asks for its usage and goes without what the server refuses."""

    _TOOLS = [{"type": "function", "function": {"name": "f", "parameters": {}}}]

    @staticmethod
    async def _stream(refuses, **options) -> tuple[list, list[dict]]:
        """Stream from a server; *refuses* gives the error for a request, if any."""
        requests: list[dict] = []

        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content)
            requests.append(body)
            error = refuses(body)
            if error:
                return httpx.Response(400, json={"error": error})
            events = [
                {"choices": [{"delta": {"content": "hi"}}]},
                {"choices": [{"delta": {}, "finish_reason": "length"}]},
            ]
            if (body.get("stream_options") or {}).get("include_usage"):
                events.append({"choices": [], "usage": {"total_tokens": 124}})
            lines = [f"data: {json.dumps(event)}" for event in events]
            return httpx.Response(200, text="\n\n".join([*lines, "data: [DONE]\n"]))

        engine = VLLMEngine(host="http://testhost:8000")
        engine._async_transport = httpx.MockTransport(handler)
        chunks = [
            chunk
            async for chunk in engine.stream_full(
                [Message(role=Role.USER, content="q")], model="m", **options
            )
        ]
        assert "".join(chunk.content or "" for chunk in chunks) == "hi"
        return [chunk.usage for chunk in chunks if chunk.usage], requests

    @pytest.mark.asyncio
    async def test_usage_is_requested(self) -> None:
        usage, requests = await self._stream(lambda body: None)
        assert usage == [{"total_tokens": 124}]
        assert requests[0]["stream_options"] == {"include_usage": True}

    @pytest.mark.asyncio
    async def test_a_server_without_stream_options_keeps_the_tools(self) -> None:
        usage, requests = await self._stream(
            lambda body: "bad request" if "stream_options" in body else None,
            tools=self._TOOLS,
        )
        assert usage == []
        assert len(requests) == 2
        assert requests[1]["tools"] == self._TOOLS

    @pytest.mark.asyncio
    async def test_a_server_without_tools_keeps_the_usage(self) -> None:
        usage, requests = await self._stream(
            lambda body: "tools not supported" if "tools" in body else None,
            tools=self._TOOLS,
        )
        assert usage == [{"total_tokens": 124}]
        assert len(requests) == 2
        assert "tool_choice" not in requests[1]

    @pytest.mark.asyncio
    async def test_a_server_without_either_still_answers(self) -> None:
        usage, requests = await self._stream(
            lambda body: "no" if {"tools", "stream_options"} & body.keys() else None,
            tools=self._TOOLS,
        )
        assert usage == []
        assert len(requests) == 3

    @pytest.mark.asyncio
    async def test_tools_without_a_value_are_not_sent(self) -> None:
        _, requests = await self._stream(lambda body: None, tools=None)
        assert not {"tools", "tool_choice"} & requests[0].keys()


_TEXT = 'data: {"choices":[{"delta":{"content":"Take half of "}}]}'
_FINISH = 'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}'
_USAGE = 'data: {"choices":[],"usage":{"total_tokens":9}}'


class TestStreamEnd:
    """Regression: an error in the middle of an answer, or a connection that
    closed early, ended the stream like a whole answer."""

    @staticmethod
    async def _read(method: str, lines: list[str], **options) -> tuple[str, str]:
        """The text that arrived, and the error after it."""
        engine = VLLMEngine(host="http://testhost:8000", **options)
        engine._async_transport = _sse_transport(lines)
        text = ""
        try:
            async for item in getattr(engine, method)(
                [Message(role=Role.USER, content="Hello")], model="m"
            ):
                text += item if isinstance(item, str) else item.content or ""
        except EngineConnectionError as exc:
            return text, str(exc)
        return text, ""

    @pytest.mark.parametrize("method", ["stream", "stream_full"])
    @pytest.mark.parametrize(
        "error", ['{"message": "out of memory", "code": 500}', '"out of memory"']
    )
    @pytest.mark.asyncio
    async def test_an_error_in_mid_stream_is_raised(self, method, error) -> None:
        # vLLM and SGLang send [DONE] after the error as well.
        lines = [_TEXT, f'data: {{"error": {error}}}', "data: [DONE]"]

        assert await self._read(method, lines) == (
            "Take half of ",
            "vllm engine at http://testhost:8000 could not answer: out of memory",
        )

    @pytest.mark.asyncio
    async def test_the_error_shows_neither_the_key_nor_a_whole_request(self) -> None:
        message = "Bad key sk-secret-value for " + "the question " * 200
        lines = [f"data: {json.dumps({'error': {'message': message}})}"]

        _, error = await self._read("stream", lines, api_key="sk-secret-value")

        assert "Bad key *** for the question" in error
        assert len(error) < 400

    @pytest.mark.parametrize("method", ["stream", "stream_full"])
    @pytest.mark.asyncio
    async def test_an_answer_that_stops_before_its_end_is_raised(self, method) -> None:
        assert await self._read(method, [_TEXT, _USAGE]) == (
            "Take half of ",
            "The answer from vllm engine at http://testhost:8000 stopped before "
            "its end.",
        )

    @pytest.mark.parametrize("method", ["stream", "stream_full"])
    @pytest.mark.parametrize(
        "end",
        [
            ["data: [DONE]"],
            [_FINISH],
            [_FINISH, _USAGE],
            [_FINISH, _USAGE, "data: [DONE]"],
        ],
    )
    @pytest.mark.asyncio
    async def test_servers_end_an_answer_in_different_ways(self, method, end) -> None:
        assert await self._read(method, [_TEXT, *end]) == ("Take half of ", "")

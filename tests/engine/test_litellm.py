"""Tests for the LiteLLM engine backend."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest import mock

import pytest

from alp.core.registry import EngineRegistry
from alp.core.types import Message, Role
from alp.engine._base import EngineConnectionError
from alp.engine.litellm import LiteLLMEngine
from tests.engine.cloud_fakes import AsyncStream, chat_chunk, usage_chunk


class TestLiteLLMEngineHealth:
    def test_health_importable(self) -> None:
        fake_litellm = mock.MagicMock()
        with mock.patch.dict("sys.modules", {"litellm": fake_litellm}):
            engine = LiteLLMEngine()
            assert engine.health() is True

    def test_health_not_importable(self) -> None:
        with mock.patch.dict("sys.modules", {"litellm": None}):
            engine = LiteLLMEngine()
            assert engine.health() is False


class TestLiteLLMEngineGenerate:
    def test_generate(self) -> None:
        fake_usage = SimpleNamespace(
            prompt_tokens=10, completion_tokens=5, total_tokens=15
        )
        fake_choice = SimpleNamespace(
            message=SimpleNamespace(content="Hello!", tool_calls=None),
            finish_reason="stop",
        )
        fake_resp = SimpleNamespace(
            choices=[fake_choice], usage=fake_usage, model="gpt-6-luna"
        )

        fake_litellm = mock.MagicMock()
        fake_litellm.completion.return_value = fake_resp

        with mock.patch.dict("sys.modules", {"litellm": fake_litellm}):
            engine = LiteLLMEngine()
            result = engine.generate(
                [Message(role=Role.USER, content="Hi")], model="gpt-6-luna"
            )

        assert result["content"] == "Hello!"
        assert result["usage"]["prompt_tokens"] == 10
        assert result["usage"]["completion_tokens"] == 5
        assert result["usage"]["total_tokens"] == 15
        assert result["model"] == "gpt-6-luna"
        assert result["finish_reason"] == "stop"

    def test_generate_with_tools(self) -> None:
        fake_tool_call = SimpleNamespace(
            id="call_123",
            function=SimpleNamespace(
                name="calculator",
                arguments='{"expression": "2+2"}',
            ),
        )
        fake_usage = SimpleNamespace(
            prompt_tokens=20, completion_tokens=10, total_tokens=30
        )
        fake_choice = SimpleNamespace(
            message=SimpleNamespace(
                content="",
                tool_calls=[fake_tool_call],
            ),
            finish_reason="tool_calls",
        )
        fake_resp = SimpleNamespace(
            choices=[fake_choice], usage=fake_usage, model="gpt-6-luna"
        )

        fake_litellm = mock.MagicMock()
        fake_litellm.completion.return_value = fake_resp

        tools = [
            {
                "type": "function",
                "function": {
                    "name": "calculator",
                    "description": "Evaluate math",
                    "parameters": {"type": "object", "properties": {}},
                },
            }
        ]

        with mock.patch.dict("sys.modules", {"litellm": fake_litellm}):
            engine = LiteLLMEngine()
            result = engine.generate(
                [Message(role=Role.USER, content="What is 2+2?")],
                model="gpt-6-luna",
                tools=tools,
            )

        assert "tool_calls" in result
        assert len(result["tool_calls"]) == 1
        tc = result["tool_calls"][0]
        assert tc["id"] == "call_123"
        assert tc["name"] == "calculator"
        assert tc["arguments"] == '{"expression": "2+2"}'

    def test_generate_with_api_base(self) -> None:
        fake_usage = SimpleNamespace(
            prompt_tokens=5, completion_tokens=3, total_tokens=8
        )
        fake_choice = SimpleNamespace(
            message=SimpleNamespace(content="Hi!", tool_calls=None),
            finish_reason="stop",
        )
        fake_resp = SimpleNamespace(
            choices=[fake_choice], usage=fake_usage, model="custom-model"
        )

        fake_litellm = mock.MagicMock()
        fake_litellm.completion.return_value = fake_resp

        with mock.patch.dict("sys.modules", {"litellm": fake_litellm}):
            engine = LiteLLMEngine(api_base="http://localhost:8080")
            engine.generate(
                [Message(role=Role.USER, content="Hi")], model="custom-model"
            )

        call_kwargs = fake_litellm.completion.call_args
        assert call_kwargs[1]["api_base"] == "http://localhost:8080"

    def test_generate_result_keys(self) -> None:
        fake_usage = SimpleNamespace(
            prompt_tokens=10, completion_tokens=5, total_tokens=15
        )
        fake_choice = SimpleNamespace(
            message=SimpleNamespace(content="Hello!", tool_calls=None),
            finish_reason="stop",
        )
        fake_resp = SimpleNamespace(
            choices=[fake_choice], usage=fake_usage, model="unknown/model"
        )

        fake_litellm = mock.MagicMock()
        fake_litellm.completion.return_value = fake_resp

        with mock.patch.dict("sys.modules", {"litellm": fake_litellm}):
            engine = LiteLLMEngine()
            result = engine.generate(
                [Message(role=Role.USER, content="Hi")], model="unknown/model"
            )

        assert set(result) == {"content", "usage", "model", "finish_reason"}
        assert result["usage"]["total_tokens"] == 15


class TestLiteLLMEngineStream:
    def test_stream(self) -> None:
        # stream() must use the ASYNC litellm entry point (acompletion): the
        # sync litellm.completion makes blocking network reads inside an
        # ``async def``, stalling the event loop between tokens.
        chunk1 = SimpleNamespace(
            choices=[
                SimpleNamespace(
                    delta=SimpleNamespace(content="Hel", tool_calls=None),
                    finish_reason=None,
                )
            ]
        )
        chunk2 = SimpleNamespace(
            choices=[
                SimpleNamespace(
                    delta=SimpleNamespace(content="lo!", tool_calls=None),
                    finish_reason=None,
                )
            ]
        )
        chunk3 = SimpleNamespace(
            choices=[
                SimpleNamespace(
                    delta=SimpleNamespace(content=None, tool_calls=None),
                    finish_reason="stop",
                )
            ]
        )

        async def _chunks():
            for c in (chunk1, chunk2, chunk3):
                yield c

        fake_litellm = mock.MagicMock()
        fake_litellm.acompletion = mock.AsyncMock(return_value=_chunks())

        with mock.patch.dict("sys.modules", {"litellm": fake_litellm}):
            engine = LiteLLMEngine()

            async def collect() -> list[str]:
                tokens: list[str] = []
                async for token in engine.stream(
                    [Message(role=Role.USER, content="Hi")], model="gpt-6-luna"
                ):
                    tokens.append(token)
                return tokens

            tokens = asyncio.run(collect())

        assert tokens == ["Hel", "lo!"]
        fake_litellm.acompletion.assert_awaited_once()
        assert fake_litellm.completion.call_count == 0


class TestLiteLLMEngineStreamFull:
    # Regression: without its own stream_full the engine inherited the text-only
    # one, so a streamed tool call vanished and the answer looked complete.
    def test_tool_calls_finish_reason_and_usage(self) -> None:
        call = SimpleNamespace(
            index=0,
            id="call_1",
            function=SimpleNamespace(name="calculator", arguments="{}"),
        )
        stream = AsyncStream(
            [
                chat_chunk(tool_calls=[call]),
                chat_chunk(finish_reason="tool_calls"),
                usage_chunk(12, 3),
            ]
        )
        fake_litellm = mock.MagicMock()
        fake_litellm.acompletion = mock.AsyncMock(return_value=stream)
        tools = [{"type": "function", "function": {"name": "calculator"}}]

        async def collect() -> list:
            return [
                chunk
                async for chunk in LiteLLMEngine().stream_full(
                    [Message(role=Role.USER, content="Hi")],
                    model="gpt-6-luna",
                    tools=tools,
                )
            ]

        with mock.patch.dict("sys.modules", {"litellm": fake_litellm}):
            chunks = asyncio.run(collect())

        assert chunks[0].tool_calls == [
            {
                "index": 0,
                "id": "call_1",
                "function": {"name": "calculator", "arguments": "{}"},
            }
        ]
        assert chunks[1].finish_reason == "tool_calls"
        assert chunks[2].usage == {
            "prompt_tokens": 12,
            "completion_tokens": 3,
            "total_tokens": 15,
        }
        sent = fake_litellm.acompletion.call_args.kwargs
        assert sent["tools"] == tools
        assert sent["stream_options"] == {"include_usage": True}
        assert stream.closed

    def test_a_stream_without_a_finish_reason_was_cut_off(self) -> None:
        """Regression: the text so far looked like a whole answer."""
        fake_litellm = mock.MagicMock()
        fake_litellm.acompletion = mock.AsyncMock(
            return_value=AsyncStream([chat_chunk("Take half of "), usage_chunk(12, 3)])
        )

        async def read() -> None:
            async for _ in LiteLLMEngine().stream(
                [Message(role=Role.USER, content="Hi")], model="gpt-6-luna"
            ):
                pass

        with mock.patch.dict("sys.modules", {"litellm": fake_litellm}):
            with pytest.raises(EngineConnectionError, match="stopped before its end"):
                asyncio.run(read())


class TestLiteLLMEngineListModels:
    def test_list_models_default(self) -> None:
        engine = LiteLLMEngine()
        assert engine.list_models() == []

    def test_list_models_with_default_model(self) -> None:
        engine = LiteLLMEngine(default_model="anthropic/claude-sonnet-5-5")
        assert engine.list_models() == ["anthropic/claude-sonnet-5-5"]


class TestLiteLLMEngineRegistry:
    def test_registry_key(self) -> None:
        EngineRegistry.register_value("litellm", LiteLLMEngine)
        assert EngineRegistry.contains("litellm")
        cls = EngineRegistry.get("litellm")
        assert cls is LiteLLMEngine

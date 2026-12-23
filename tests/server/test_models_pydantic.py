"""Tests for server Pydantic models."""

from __future__ import annotations

import pytest

pydantic = pytest.importorskip("pydantic")
from pydantic import ValidationError  # noqa: E402

from alp.server.models import (  # noqa: E402
    ChatCompletionChunk,
    ChatCompletionRequest,
    ChatCompletionResponse,
    ChatMessage,
    Choice,
    ChoiceMessage,
    DeltaMessage,
    ModelListResponse,
    ModelObject,
    StreamChoice,
    UsageInfo,
)


class TestChatCompletionRequest:
    def test_minimal(self):
        req = ChatCompletionRequest(
            model="test-model",
            messages=[ChatMessage(role="user", content="Hello")],
        )
        assert req.model == "test-model"
        assert len(req.messages) == 1
        assert req.temperature == 0.7
        assert req.stream is False

    def test_with_options(self):
        req = ChatCompletionRequest(
            model="test",
            messages=[ChatMessage(role="user", content="Hi")],
            temperature=0.1,
            max_tokens=256,
            stream=True,
        )
        assert req.temperature == 0.1
        assert req.max_tokens == 256
        assert req.stream is True


class TestChatCompletionResponse:
    def test_defaults(self):
        resp = ChatCompletionResponse(
            model="test",
            choices=[Choice(message=ChoiceMessage(content="Hi"))],
        )
        assert resp.object == "chat.completion"
        assert resp.id.startswith("chatcmpl-")
        assert resp.created > 0
        assert len(resp.choices) == 1

    def test_usage(self):
        resp = ChatCompletionResponse(
            model="test",
            choices=[Choice(message=ChoiceMessage(content="Hi"))],
            usage=UsageInfo(prompt_tokens=5, completion_tokens=3, total_tokens=8),
        )
        assert resp.usage.total_tokens == 8


class TestChatCompletionChunk:
    def test_defaults(self):
        chunk = ChatCompletionChunk(
            id="test-id",
            model="test",
            choices=[StreamChoice(delta=DeltaMessage(content="Hi"))],
        )
        assert chunk.object == "chat.completion.chunk"
        assert chunk.choices[0].delta.content == "Hi"


class TestModelListResponse:
    def test_empty(self):
        resp = ModelListResponse()
        assert resp.object == "list"
        assert resp.data == []

    def test_with_models(self):
        resp = ModelListResponse(
            data=[
                ModelObject(id="model-a", location="local"),
                ModelObject(id="model-b", location="cloud"),
            ]
        )
        assert len(resp.data) == 2
        assert resp.data[0].id == "model-a"
        assert resp.data[0].object == "model"
        assert [m.location for m in resp.data] == ["local", "cloud"]

    def test_location_is_required_and_closed(self):
        # The UI labels models from this field, so the server must always say
        # where a model runs and may only say "local" or "cloud".
        with pytest.raises(pydantic.ValidationError):
            ModelObject(id="model-a")
        with pytest.raises(pydantic.ValidationError):
            ModelObject(id="model-a", location="unknown")


class TestChatMessage:
    def test_user_message(self):
        msg = ChatMessage(role="user", content="Hello")
        assert msg.role == "user"

    def test_with_tool_call_id(self):
        msg = ChatMessage(role="tool", content="result", tool_call_id="abc")
        assert msg.tool_call_id == "abc"


class TestNullContent:
    """OpenAI clients send ``content: null`` with an assistant's tool calls."""

    def test_an_assistant_message_may_omit_its_text(self):
        call = {"id": "1", "type": "function", "function": {"name": "f"}}
        message = ChatMessage(role="assistant", content=None, tool_calls=[call])
        assert message.content is None

    @pytest.mark.parametrize("role", ["user", "system", "tool"])
    def test_other_roles_need_text(self, role):
        with pytest.raises(ValidationError, match="content must be a string"):
            ChatMessage(role=role, content=None)

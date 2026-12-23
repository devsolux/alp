"""A truncated answer must say so, whichever provider cut it short.

Agents continue an answer that ends with ``length`` and take ``stop`` for a
complete one, so each engine translates its provider's reason to OpenAI's.
"""

from __future__ import annotations

import enum
import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx
import pytest

from alp.core.types import Message, Role
from alp.engine._base import normalize_finish_reason
from alp.engine.cloud import CloudEngine
from alp.engine.ollama import OllamaEngine
from tests.engine.cloud_fakes import AsyncStream, use_async_client

_PROMPT = [Message(role=Role.USER, content="hi")]


class _GoogleReason(enum.Enum):
    MAX_TOKENS = "MAX_TOKENS"


@pytest.mark.parametrize(
    ("reason", "expected"),
    [
        # OpenAI
        ("stop", "stop"),
        ("length", "length"),
        ("tool_calls", "tool_calls"),
        ("function_call", "tool_calls"),
        ("content_filter", "content_filter"),
        # Anthropic
        ("end_turn", "stop"),
        ("stop_sequence", "stop"),
        ("max_tokens", "length"),
        ("model_context_window_exceeded", "length"),
        ("pause_turn", "length"),
        ("tool_use", "tool_calls"),
        ("refusal", "content_filter"),
        ("schema_enforcement_failed", "error"),
        # Google
        ("STOP", "stop"),
        (_GoogleReason.MAX_TOKENS, "length"),
        ("SAFETY", "content_filter"),
        ("RECITATION", "content_filter"),
        ("MALFORMED_FUNCTION_CALL", "error"),
        # DeepSeek
        ("insufficient_system_resource", "length"),
        # Responses API
        ("max_output_tokens", "length"),
        # Nothing said, or something new
        (None, "stop"),
        ("", "stop"),
        ("eos", "stop"),
    ],
)
def test_reasons_are_translated_to_the_openai_ones(reason, expected) -> None:
    assert normalize_finish_reason(reason) == expected


def test_whole_tool_calls_decide_the_reason() -> None:
    assert normalize_finish_reason("STOP", tool_calls=True) == "tool_calls"


@pytest.mark.parametrize(
    ("message", "done_reason", "expected"),
    [
        ({"content": "trunc"}, "length", "length"),
        ({"content": "done"}, "stop", "stop"),
        ({"content": "old server"}, None, "stop"),
        (
            {"content": "", "tool_calls": [{"function": {"name": "f"}}]},
            "stop",
            "tool_calls",
        ),
    ],
)
@pytest.mark.asyncio
async def test_ollama(message, done_reason, expected) -> None:
    answer = {"message": message, "done": True, "done_reason": done_reason}
    transport = httpx.MockTransport(
        lambda request: httpx.Response(200, text=json.dumps(answer) + "\n")
    )
    engine = OllamaEngine(host="http://testhost:11434")
    engine._client = httpx.Client(base_url="http://testhost", transport=transport)
    engine._async_transport = transport

    assert engine.generate(_PROMPT, model="m")["finish_reason"] == expected
    reasons = [c.finish_reason async for c in engine.stream_full(_PROMPT, model="m")]
    assert reasons[-1] == expected


@pytest.mark.parametrize(
    ("stop_reason", "expected"),
    [
        ("end_turn", "stop"),
        ("max_tokens", "length"),
        ("model_context_window_exceeded", "length"),
        ("refusal", "content_filter"),
        ("tool_use", "tool_calls"),
    ],
)
@pytest.mark.asyncio
async def test_anthropic(stop_reason, expected) -> None:
    client = MagicMock()
    client.messages.create.return_value = SimpleNamespace(
        content=[SimpleNamespace(type="text", text="partial")],
        usage=SimpleNamespace(input_tokens=1, output_tokens=1),
        model="claude-opus-5-5",
        stop_reason=stop_reason,
    )
    client.messages.stream.return_value = AsyncStream(
        [
            SimpleNamespace(
                type="message_delta", delta=SimpleNamespace(stop_reason=stop_reason)
            )
        ]
    )
    engine = CloudEngine()
    engine._anthropic_client = client
    use_async_client(engine, "anthropic", client)

    result = engine.generate(_PROMPT, model="claude-opus-5-5")
    assert result["finish_reason"] == expected
    chunks = [c async for c in engine.stream_full(_PROMPT, model="claude-opus-5-5")]
    assert [c.finish_reason for c in chunks] == [expected]

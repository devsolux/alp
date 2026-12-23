"""Exercise the real Anthropic SDK against an in-memory HTTP transport."""

from __future__ import annotations

import json

import pytest

from alp.core.types import Message, Role
from alp.engine.cloud import CloudEngine
from tests.engine.cloud_fakes import use_async_client


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["generate", "stream", "stream_full"])
@pytest.mark.parametrize(
    "model",
    [
        "claude-sonnet-4-6",
        "claude-haiku-4-5-20251001",
        "claude-opus-4-7",
        "claude-opus-4-8",
        "claude-opus-5-6",
        "claude-sonnet-5-6",
        "claude-opus-5-5",
        "claude-sonnet-5-5",
        "claude-fable-5-1",
        "claude-haiku-5-5",
    ],
)
async def test_anthropic_sdk_sampling_parameters(mode: str, model: str) -> None:
    """API version 2026-10-21 rejects temperature on every model, so none is sent."""
    anthropic = pytest.importorskip("anthropic")
    http = pytest.importorskip("httpx2")
    requests = []
    message = {
        "id": "msg_test",
        "type": "message",
        "role": "assistant",
        "model": model,
        "content": [{"type": "text", "text": "Hello"}],
        "stop_reason": "max_tokens",
        "stop_sequence": None,
        "usage": {"input_tokens": 3, "output_tokens": 7},
    }

    versions = []

    def respond(request):
        body = json.loads(request.content)
        requests.append(body)
        versions.append(request.headers.get("anthropic-version"))
        if not body.get("stream"):
            return http.Response(200, json=message)
        events = [
            {
                "type": "message_start",
                "message": {
                    **message,
                    "content": [],
                    "stop_reason": None,
                    "usage": {"input_tokens": 3, "output_tokens": 1},
                },
            },
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "text", "text": ""},
            },
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "text_delta", "text": "Hello"},
            },
            {"type": "content_block_stop", "index": 0},
            {
                "type": "message_delta",
                "delta": {"stop_reason": "max_tokens", "stop_sequence": None},
                "usage": {"output_tokens": 7},
            },
            {"type": "message_stop"},
        ]
        content = "".join(
            f"event: {event['type']}\ndata: {json.dumps(event)}\n\n" for event in events
        )
        return http.Response(
            200, headers={"content-type": "text/event-stream"}, text=content
        )

    transport = http.MockTransport(respond)
    engine = CloudEngine()
    kwargs = {"model": model, "temperature": 0.35, "max_tokens": 42}
    messages = [Message(role=Role.USER, content="Hi")]
    finish = usage = None
    if mode == "generate":
        engine._anthropic_client = anthropic.Anthropic(
            api_key="test-key",
            http_client=anthropic.DefaultHttpxClient(transport=transport),
        )
        result = engine.generate(messages, **kwargs)
        text = result["content"]
        finish = result["finish_reason"]
        usage = result["usage"]
    else:
        client = anthropic.AsyncAnthropic(
            api_key="test-key",
            http_client=anthropic.DefaultAsyncHttpxClient(transport=transport),
        )
        use_async_client(engine, "anthropic", client)
        if mode == "stream":
            text = "".join([token async for token in engine.stream(messages, **kwargs)])
        else:
            chunks = [chunk async for chunk in engine.stream_full(messages, **kwargs)]
            text = "".join(chunk.content or "" for chunk in chunks)
            finish = next(c.finish_reason for c in chunks if c.finish_reason)
            usage = next(c.usage for c in chunks if c.usage)
        await client.close()
    engine.close()

    assert text == "Hello"
    if mode != "stream":
        assert finish == "length"
        assert usage == {
            "prompt_tokens": 3,
            "completion_tokens": 7,
            "total_tokens": 10,
        }
    assert len(requests) == 1
    assert versions == ["2026-10-21"]
    for name in ("temperature", "top_p", "top_k"):
        assert name not in requests[0]
    assert requests[0]["max_tokens"] == 42
    assert requests[0]["model"] == message["model"]

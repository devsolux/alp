"""Anthropic requests carry no sampling parameters.

The anthropic SDK this project requires sends API version 2026-10-21, which
answers ``temperature``, ``top_p`` or ``top_k`` with a 400 on every model.
"""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from alp.core.types import Message, Role
from alp.engine.cloud import _ANTHROPIC_MODELS, CloudEngine


class _Stream:
    text_stream = ("ok",)

    def __init__(self, response):
        self.response = response

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def __iter__(self):
        return iter(())

    def get_final_message(self):
        return self.response


def test_sdk_sends_the_api_version_that_rejects_sampling():
    from anthropic._constants import ANTHROPIC_API_VERSION

    assert ANTHROPIC_API_VERSION == "2026-10-21"


# Regression: Claude Opus 4.6, Sonnet 4.6 and Haiku 4.5 must not get
# extra_body={"temperature": ...}, or every one of their requests fails.
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "method", ["_generate_anthropic", "_stream_anthropic", "_stream_full_anthropic"]
)
@pytest.mark.parametrize("model", _ANTHROPIC_MODELS)
async def test_requests_omit_temperature(method, model):
    response = SimpleNamespace(
        content=[SimpleNamespace(type="text", text="ok")],
        usage=SimpleNamespace(input_tokens=2, output_tokens=1),
        model=model,
        stop_reason="end_turn",
    )
    client = MagicMock()
    client.messages.create.return_value = response
    client.messages.stream.return_value = _Stream(response)
    engine = CloudEngine.__new__(CloudEngine)
    engine._anthropic_client = client
    messages = [Message(role=Role.USER, content="Hi")]

    if method == "_generate_anthropic":
        result = engine._generate_anthropic(
            messages, model=model, temperature=0.4, max_tokens=32
        )
        assert result["content"] == "ok"
        sent = client.messages.create.call_args.kwargs
    else:
        _ = [
            chunk
            async for chunk in getattr(engine, method)(
                messages, model=model, temperature=0.4, max_tokens=32
            )
        ]
        sent = client.messages.stream.call_args.kwargs

    for name in ("temperature", "top_p", "top_k"):
        assert name not in sent
        assert name not in sent.get("extra_body", {})
    assert sent["model"] == model
    assert sent["max_tokens"] == 32

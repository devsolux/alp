"""Gemini replies with missing parts, and several calls in one reply.

google-genai is an optional dependency, so its types are stood in for by
objects that behave like them: every field is optional and ``None`` by default.
"""

from __future__ import annotations

import sys
from types import ModuleType, SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest

from alp.core.types import Message, Role
from alp.engine._base import EngineConnectionError
from alp.engine.cloud import CloudEngine
from tests.engine.cloud_fakes import async_stream, use_async_client

_PROMPT = [Message(role=Role.USER, content="hi")]
_MODEL = "gemini-3.8-flash"


class _Fields(SimpleNamespace):
    """A google-genai model: a field that was not set is ``None``."""

    def __getattr__(self, name: str) -> None:
        return None


@pytest.fixture(autouse=True)
def google_types(monkeypatch: pytest.MonkeyPatch) -> None:
    types = ModuleType("google.genai.types")
    types.GenerateContentConfig = _Fields
    genai = ModuleType("google.genai")
    genai.types = types
    google = ModuleType("google")
    google.genai = genai
    monkeypatch.setitem(sys.modules, "google", google)
    monkeypatch.setitem(sys.modules, "google.genai", genai)
    monkeypatch.setitem(sys.modules, "google.genai.types", types)


def _reply(*parts: Any, finish: str | None = "STOP", tokens: int | None = 5) -> _Fields:
    content = _Fields(role="model", parts=list(parts) or None)
    return _Fields(
        candidates=[_Fields(content=content, finish_reason=finish)],
        usage_metadata=_Fields(prompt_token_count=10, candidates_token_count=tokens),
    )


def _engine(reply: Any) -> tuple[CloudEngine, MagicMock]:
    client = MagicMock()
    client.models.generate_content.return_value = reply
    engine = CloudEngine()
    engine._google_client = client
    async_client = MagicMock()
    async_client.models.generate_content_stream = async_stream([reply])
    use_async_client(engine, "google", async_client)
    return engine, client


_BLOCKED = _Fields(
    prompt_feedback=_Fields(block_reason="SAFETY"),
    usage_metadata=_Fields(prompt_token_count=10),
)


@pytest.mark.parametrize(
    ("reply", "content", "finish", "completion_tokens"),
    [
        # All tokens went into thinking: content without parts, no token count.
        (_reply(finish="MAX_TOKENS", tokens=None), "", "length", 0),
        (
            _Fields(candidates=[_Fields(finish_reason="SAFETY")]),
            "",
            "content_filter",
            0,
        ),
        (_BLOCKED, "", "content_filter", 0),
        (_reply(_Fields(text="part"), finish="MAX_TOKENS"), "part", "length", 5),
        (_reply(_Fields(text="done")), "done", "stop", 5),
    ],
    ids=["no parts", "no content", "blocked prompt", "truncated", "complete"],
)
@pytest.mark.asyncio
async def test_incomplete_replies(reply, content, finish, completion_tokens) -> None:
    engine, _ = _engine(reply)

    result = engine.generate(_PROMPT, model=_MODEL)
    assert result["content"] == content
    assert result["finish_reason"] == finish
    assert result["usage"]["completion_tokens"] == completion_tokens
    assert "tool_calls" not in result

    chunks = [chunk async for chunk in engine.stream_full(_PROMPT, model=_MODEL)]
    assert "".join(chunk.content or "" for chunk in chunks) == content
    assert chunks[-1].finish_reason == finish


@pytest.mark.parametrize(
    "part",
    [_Fields(text="Take half of "), _Fields(function_call=_Fields(name="f", args={}))],
    ids=["text", "tool call"],
)
@pytest.mark.asyncio
async def test_a_stream_without_a_finish_reason_was_cut_off(part) -> None:
    """Regression: the text so far looked like a whole answer."""
    engine, _ = _engine(_reply(part, finish=None))

    with pytest.raises(EngineConnectionError, match="Google stopped before its end"):
        async for _ in engine.stream_full(_PROMPT, model=_MODEL):
            pass


# Regression: both calls got the ID "google_get_weather", so the second result
# and thought signature replaced the first.
def test_two_calls_of_one_function_have_different_ids() -> None:
    engine, _ = _engine(
        _reply(
            *[
                _Fields(
                    function_call=_Fields(name="get_weather", args={"city": city}),
                    thought_signature=city.encode(),
                )
                for city in ("Paris", "London")
            ]
        )
    )

    first = engine.generate(_PROMPT, model=_MODEL)
    second = engine.generate(_PROMPT, model=_MODEL)

    assert first["finish_reason"] == "tool_calls"
    calls = [*first["tool_calls"], *second["tool_calls"]]
    assert [call["name"] for call in calls] == ["get_weather"] * 4
    assert len({call["id"] for call in calls}) == 4
    assert [engine._thought_sigs[call["id"]] for call in calls] == [
        b"Paris",
        b"London",
    ] * 2


def test_every_system_message_is_sent() -> None:
    engine, client = _engine(_reply(_Fields(text="ok")))
    engine.generate(
        [
            Message(role=Role.SYSTEM, content="Operator instructions"),
            Message(role=Role.SYSTEM, content="Retrieved memory"),
            *_PROMPT,
        ],
        model=_MODEL,
    )
    config = client.models.generate_content.call_args.kwargs["config"]
    assert config.system_instruction == "Operator instructions\n\nRetrieved memory"

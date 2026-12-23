"""What the cloud engine sends: tools, every system message, and Codex turns."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest import mock

import httpx
import pytest

from alp.core.types import Message, Role, ToolCall
from alp.engine._base import EngineConnectionError
from alp.engine.cloud import CloudEngine
from tests.engine.cloud_fakes import async_chat_client, chat_chunk, use_async_client

_PROMPT = [Message(role=Role.USER, content="hi")]
_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "calculator",
            "description": "Evaluate math",
            "parameters": {"type": "object", "properties": {}},
        },
    }
]
_CHAT_MODELS = {
    "gpt-6.2-sol": "openai",
    "openrouter/x/y": "openrouter",
    "atlascloud/x/y": "atlascloud",
    "MiniMax-M4": "minimax",
    "deepseek-v4-pro": "deepseek",
}


# Regression: generate() left the tools out for DeepSeek and MiniMax, so their
# models could never call one.
@pytest.mark.parametrize("model", _CHAT_MODELS)
@pytest.mark.asyncio
async def test_every_chat_provider_gets_the_tools(model: str) -> None:
    provider = _CHAT_MODELS[model]
    call = SimpleNamespace(
        id="call_1",
        function=SimpleNamespace(name="calculator", arguments="{}"),
    )
    client = mock.MagicMock()
    client.chat.completions.create.return_value = SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(content=None, tool_calls=[call]),
                finish_reason="tool_calls",
            )
        ],
        usage=None,
        model=model,
    )
    streamed: list[dict] = []

    def create(**kwargs):
        streamed.append(kwargs)
        return [chat_chunk("ok", finish_reason="stop")]

    engine = CloudEngine()
    setattr(engine, f"_{provider}_client", client)
    use_async_client(engine, provider, async_chat_client(create))

    result = engine.generate(_PROMPT, model=model, tools=_TOOLS, tool_choice="auto")
    async for _ in engine.stream_full(
        _PROMPT, model=model, tools=_TOOLS, tool_choice="auto"
    ):
        pass

    assert result["finish_reason"] == "tool_calls"
    assert result["tool_calls"] == [
        {"id": "call_1", "name": "calculator", "arguments": "{}"}
    ]
    for sent in (client.chat.completions.create.call_args.kwargs, streamed[0]):
        assert sent["tools"] == _TOOLS
        assert sent["tool_choice"] == "auto"


def test_an_option_without_a_value_is_not_sent() -> None:
    client = mock.MagicMock()
    engine = CloudEngine()
    engine._openai_client = client
    engine.generate(_PROMPT, model="gpt-6.2-sol", tools=None)
    assert "tools" not in client.chat.completions.create.call_args.kwargs


# Regression: only the last system message was sent, so retrieved memory
# replaced the agent's instructions.
_TWO_SYSTEM_MESSAGES = [
    Message(role=Role.SYSTEM, content="Operator instructions"),
    Message(role=Role.SYSTEM, content=""),
    Message(role=Role.SYSTEM, content="Retrieved memory"),
    Message(role=Role.USER, content="hi"),
]
_JOINED = "Operator instructions\n\nRetrieved memory"


def test_anthropic_gets_every_system_message() -> None:
    client = mock.MagicMock()
    client.messages.create.return_value = SimpleNamespace(
        content=[], usage=None, model="m", stop_reason="end_turn"
    )
    engine = CloudEngine()
    engine._anthropic_client = client
    engine.generate(_TWO_SYSTEM_MESSAGES, model="claude-opus-5-5")
    sent = client.messages.create.call_args.kwargs
    assert sent["system"] == _JOINED
    assert sent["messages"] == [{"role": "user", "content": "hi"}]


# ---------------------------------------------------------------------------
# Codex: the Responses API
# ---------------------------------------------------------------------------


def _codex_engine() -> CloudEngine:
    engine = CloudEngine()
    engine._codex_client = {"token": "t", "url": "https://codex.test/v1/responses"}
    return engine


def _codex_generate(messages, answer: dict, **kwargs) -> tuple[dict, dict]:
    response = httpx.Response(
        200, json=answer, request=httpx.Request("POST", "https://codex.test")
    )
    with mock.patch("alp.engine.cloud.httpx.post", return_value=response) as post:
        result = _codex_engine().generate(messages, model="codex/gpt-6-luna", **kwargs)
    return result, post.call_args.kwargs["json"]


def test_codex_gets_every_system_message() -> None:
    _, sent = _codex_generate(_TWO_SYSTEM_MESSAGES, {"output": []})
    assert sent["instructions"] == _JOINED


def test_codex_gets_the_tools_and_the_tool_turns() -> None:
    history = [
        Message(role=Role.USER, content="2+2?"),
        Message(
            role=Role.ASSISTANT,
            content="Let me check.",
            tool_calls=[ToolCall("call_1", "calculator", '{"e":"2+2"}')],
        ),
        Message(role=Role.TOOL, content="4", tool_call_id="call_1"),
        Message(role=Role.USER, content="and 3+3?"),
    ]
    _, sent = _codex_generate(
        history,
        {"output": []},
        tools=_TOOLS,
        tool_choice={"type": "function", "function": {"name": "calculator"}},
    )

    assert sent["input"] == [
        {"role": "user", "content": [{"type": "input_text", "text": "2+2?"}]},
        # ``input_text`` is not allowed for the assistant.
        {"role": "assistant", "content": "Let me check."},
        {
            "type": "function_call",
            "call_id": "call_1",
            "name": "calculator",
            "arguments": '{"e":"2+2"}',
        },
        {"type": "function_call_output", "call_id": "call_1", "output": "4"},
        {"role": "user", "content": [{"type": "input_text", "text": "and 3+3?"}]},
    ]
    assert sent["tools"] == [
        {
            "type": "function",
            "name": "calculator",
            "description": "Evaluate math",
            "parameters": {"type": "object", "properties": {}},
            "strict": False,
        }
    ]
    assert sent["tool_choice"] == {"type": "function", "name": "calculator"}


_CODEX_CALL = {
    "type": "function_call",
    "call_id": "call_9",
    "name": "calculator",
    "arguments": "{}",
}


def _codex_text(text: str) -> dict:
    return {"type": "message", "content": [{"type": "output_text", "text": text}]}


@pytest.mark.parametrize(
    ("answer", "content", "finish"),
    [
        ({"status": "completed", "output": [_codex_text("ok")]}, "ok", "stop"),
        ({"status": "completed", "output": [_CODEX_CALL]}, "", "tool_calls"),
        (
            {
                "status": "incomplete",
                "incomplete_details": {"reason": "max_output_tokens"},
                "output": [_codex_text("part")],
            },
            "part",
            "length",
        ),
        (
            {
                "status": "incomplete",
                "incomplete_details": {"reason": "content_filter"},
                "output": [],
            },
            "",
            "content_filter",
        ),
    ],
)
@pytest.mark.asyncio
async def test_codex_answers(answer, content, finish) -> None:
    answer = {**answer, "usage": {"input_tokens": 3, "output_tokens": 2}}
    usage = {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5}

    result, _ = _codex_generate(_PROMPT, answer, tools=_TOOLS)
    assert (result["content"], result["finish_reason"]) == (content, finish)
    assert result["usage"] == usage
    calls = [{"id": "call_9", "name": "calculator", "arguments": "{}"}]
    assert result.get("tool_calls", []) == (calls if finish == "tool_calls" else [])

    chunks = await _codex_stream(
        [
            *[
                {"type": "response.output_text.delta", "delta": block["text"]}
                for item in answer["output"]
                for block in item.get("content", [])
            ],
            *[
                {"type": "response.output_item.done", "item": item}
                for item in answer["output"]
            ],
            {"type": f"response.{answer['status']}", "response": answer},
        ]
    )
    assert "".join(c.content or "" for c in chunks) == content
    assert (chunks[-1].finish_reason, chunks[-1].usage) == (finish, usage)
    streamed = [call for c in chunks for call in c.tool_calls or []]
    assert [(c["id"], c["function"]["name"]) for c in streamed] == [
        (c["id"], c["name"]) for c in result.get("tool_calls", [])
    ]


async def _codex_stream(events: list[dict]) -> list:
    body = "".join(f"event: x\ndata: {json.dumps(event)}\n\n" for event in events)
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, text=body))
    )
    with mock.patch("alp.engine.cloud.httpx.AsyncClient", return_value=client):
        stream = _codex_engine().stream_full(
            _PROMPT, model="codex/gpt-6-luna", tools=_TOOLS
        )
        return [chunk async for chunk in stream]


@pytest.mark.asyncio
async def test_a_failed_codex_answer_is_an_error() -> None:
    failed = {"status": "failed", "error": {"message": "out of credits"}}
    with pytest.raises(EngineConnectionError, match="out of credits"):
        _codex_generate(_PROMPT, failed)
    with pytest.raises(EngineConnectionError, match="out of credits"):
        await _codex_stream([{"type": "response.failed", "response": failed}])
    with pytest.raises(EngineConnectionError, match="overloaded"):
        await _codex_stream([{"type": "error", "message": "overloaded"}])

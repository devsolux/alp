"""Cloud inference engine.

OpenAI, Anthropic, Google, MiniMax, DeepSeek, and Atlas Cloud API backends.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
import uuid
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from contextlib import aclosing
from dataclasses import dataclass
from functools import partial
from typing import Any
from weakref import WeakKeyDictionary

import httpx

from alp.core.registry import EngineRegistry
from alp.core.types import Message, Role
from alp.engine._base import (
    EngineConnectionError,
    InferenceEngine,
    join_system_messages,
    messages_to_dicts,
    normalize_finish_reason,
    tool_call_deltas,
)
from alp.engine._http_async import require_stream_end
from alp.engine._sampling import SAMPLING_OPTIONS, take_sampling_options
from alp.engine._stubs import ResponseFormat, StreamChunk

logger = logging.getLogger(__name__)

# Well-known model IDs per provider, current models first. The desktop setup's model
# picker (frontend/src/lib/inference-sources.ts) offers a subset of these.
_OPENAI_MODELS = [
    "gpt-6.2-astra",
    "gpt-6.2-sol",
    "gpt-6.1-terra",
    "gpt-6-luna",
    "gpt-5.4",
]
_ANTHROPIC_MODELS = [
    "claude-opus-5-6",
    "claude-sonnet-5-6",
    "claude-opus-5-5",
    "claude-sonnet-5-5",
    "claude-haiku-5-5",
    "claude-fable-5-2",
    "claude-opus-5",
    "claude-sonnet-5",
    "claude-opus-4-8",
    "claude-opus-4-7",
    "claude-opus-4-6",
    "claude-sonnet-4-6",
    "claude-haiku-4-5",
    "claude-haiku-4-5-20251001",
]
# These models answer a forced tool_choice ("any" or "tool") with a 400, so
# structured output offers them the json_output tool without forcing it.
_ANTHROPIC_UNFORCED_TOOL_PREFIXES = (
    "claude-fable-5-1",
    "claude-fable-5-2",
    "claude-mythos-5-1",
    "claude-mythos-5-2",
    "claude-opus-5-5",
    "claude-opus-5-6",
    "claude-sonnet-5-5",
    "claude-sonnet-5-6",
)
_GOOGLE_MODELS = [
    "gemini-4-carbon",
    "gemini-4-neon",
    "gemini-4-hydrogen",
    "gemini-3.8-flash",
    "gemini-3.6-flash",
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
    "gemini-3.1-pro-preview",
    "gemini-3-flash-preview",
]
_MINIMAX_MODELS = [
    "MiniMax-M4",
    "MiniMax-M3.1-Flash",
    "MiniMax-M3",
]
_DEEPSEEK_MODELS = [
    "deepseek-flash",
    "deepseek-v4-pro",
]

# OpenRouter models — prefixed with "openrouter/" so they can be identified.
# IDs come from OpenRouter's catalog (GET https://openrouter.ai/api/v1/models);
# any ID from there works as "openrouter/<id>".
_OPENROUTER_POPULAR = [
    "openrouter/auto",
    "openrouter/anthropic/claude-sonnet-5.6",
    "openrouter/openai/gpt-6.2-sol",
    "openrouter/google/gemini-4-carbon",
    "openrouter/deepseek/deepseek-v4-pro",
    "openrouter/qwen/qwen4-max",
    "openrouter/moonshotai/kimi-k3",
    "openrouter/z-ai/glm-5.4",
    "openrouter/mistralai/mistral-large-4-0",
    "openrouter/meta-llama/llama-4-maverick",
]

# Atlas Cloud models — prefixed with "atlascloud/" so they can be identified.
# Atlas Cloud is an OpenAI-compatible aggregator whose own model IDs are
# already "vendor/model", so the prefix is what keeps
# "atlascloud/anthropic/claude-*" from being routed to the Anthropic SDK.
# The gateway serves many more than these — GET /v1/models lists what is
# currently routable, and any ID from there works as "atlascloud/<id>".
_ATLASCLOUD_POPULAR = [
    "atlascloud/deepseek-ai/deepseek-v4-pro",
    "atlascloud/qwen/qwen3.6-plus",
    "atlascloud/openai/gpt-5.4-mini",
    "atlascloud/deepseek-ai/deepseek-v3.2",
    "atlascloud/qwen/qwen3.5-35b-a3b",
    "atlascloud/zai-org/GLM-4.6",
    "atlascloud/moonshotai/kimi-k2.5",
    "atlascloud/minimaxai/minimax-m2.5",
]

# Environment variables that hold a provider key. ``_init_clients`` builds a
# client for each one that is set; any of them is reason to serve cloud models.
PROVIDER_KEY_ENV_VARS = (
    "OPENAI_API_KEY",
    "ANTHROPIC_API_KEY",
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "OPENROUTER_API_KEY",
    "ATLASCLOUD_API_KEY",
    "MINIMAX_API_KEY",
    "DEEPSEEK_API_KEY",
    "OPENAI_CODEX_API_KEY",
)


def provider_key_present() -> bool:
    """Whether any cloud provider key is set in the environment."""
    return any(os.environ.get(name) for name in PROVIDER_KEY_ENV_VARS)


# Codex models — prefixed with "codex/". They go to the OpenAI Responses API
# (api.openai.com, or chatgpt.com through OPENAI_CODEX_BASE_URL for ChatGPT
# Plus/Pro sign-ins), which serves the current OpenAI models.
_CODEX_MODELS = [
    "codex/gpt-6.2-sol",
    "codex/gpt-6.2-astra",
    "codex/gpt-6.1-terra",
    "codex/gpt-6-luna",
]


def _has_vendor_prefix(model: str, *prefixes: str) -> bool:
    """Whether *model* is a provider's own ID, starting with one of *prefixes*.

    Local models carry vendor names too. A ":" marks an Ollama tag such as
    "deepseek-r1:8b" or "minimax-m3:cloud", a "/" a Hugging Face ID such as
    "deepseek-ai/DeepSeek-R1", and gpt-oss is OpenAI's open-weight family. A
    prompt for one of them must never go to the vendor's API.
    """
    name = model.lower()
    if ":" in name or "/" in name or name.startswith("gpt-oss"):
        return False
    return name.startswith(prefixes)


def _is_minimax_model(model: str) -> bool:
    return _has_vendor_prefix(model, "minimax-")


def _is_deepseek_model(model: str) -> bool:
    return _has_vendor_prefix(model, "deepseek-")


def _is_openrouter_model(model: str) -> bool:
    return model.startswith("openrouter/")


def _openrouter_model_id(model: str) -> str:
    """The id OpenRouter expects for an ``openrouter/…`` model.

    The ``openrouter/`` routing prefix comes off when a ``vendor/model`` id
    remains. OpenRouter's own ids, such as ``openrouter/auto``, keep it.
    """
    candidate = model.removeprefix("openrouter/")
    return candidate if "/" in candidate else model


def _is_atlascloud_model(model: str) -> bool:
    return model.startswith("atlascloud/")


def _is_codex_model(model: str) -> bool:
    return model.startswith("codex/")


def _is_anthropic_model(model: str) -> bool:
    return _has_vendor_prefix(model, "claude-")


def _is_google_model(model: str) -> bool:
    return _has_vendor_prefix(model, "gemini-")


def _is_openai_model(model: str) -> bool:
    """True only for genuine OpenAI models (gpt-*, chatgpt-*, o1/o3/o4 series).

    Defined positively so that an unrecognized model name (a local Ollama model
    like ``qwen3.5:0.8b``, or a typo) is NOT treated as an OpenAI model. This is
    the routing surface ``can_serve`` relies on; ``generate``/``stream`` keep
    their OpenAI fall-through so an explicitly-requested unknown cloud model
    still errors loudly at call time.

    Caveat: a user may repoint the OpenAI client at an OpenAI-compatible server
    (vLLM/LM Studio) via ``OPENAI_BASE_URL`` and legitimately serve non-gpt
    names. That path is undocumented/untested in this engine; if it is added,
    this predicate (or ``_client_for_model``) should treat a configured custom
    base_url as "serves anything".
    """
    return model.lower() in ("o1", "o3", "o4") or _has_vendor_prefix(
        model, "gpt-", "chatgpt-", "o1-", "o3-", "o4-"
    )


def _is_openai_reasoning_model(model: str) -> bool:
    """Check if model is an OpenAI o-series reasoning model that restricts temperature.

    Other models that reject a temperature are caught at call time by
    ``_drop_rejected_option``.
    """
    return model.lower().startswith(("o1", "o3"))


@dataclass(frozen=True, slots=True)
class _ChatProvider:
    """How one provider's OpenAI-compatible chat API differs from the others."""

    label: str
    key_hint: str
    # Sampling options the provider documents, by its own name for them.
    sampling: Mapping[str, str]


# The options the OpenAI SDK takes as arguments. The others that a provider
# adds to the API travel in ``extra_body``.
_OPENAI_SAMPLING = {
    name: name for name in ("top_p", "stop", "frequency_penalty", "presence_penalty")
}
_CHAT_PROVIDERS = {
    "openai": _ChatProvider(
        "OpenAI",
        "OPENAI_API_KEY and install alp[inference-cloud]",
        _OPENAI_SAMPLING,
    ),
    "openrouter": _ChatProvider(
        "OpenRouter",
        "OPENROUTER_API_KEY",
        {name: name for name in SAMPLING_OPTIONS},
    ),
    "atlascloud": _ChatProvider(
        "Atlas Cloud",
        "ATLASCLOUD_API_KEY",
        {name: name for name in ("top_p", "top_k", "repetition_penalty")},
    ),
    # MiniMax fixes top_p for its models and ignores the penalties.
    "minimax": _ChatProvider("MiniMax", "MINIMAX_API_KEY", {}),
    "deepseek": _ChatProvider(
        "DeepSeek", "DEEPSEEK_API_KEY", {"top_p": "top_p", "stop": "stop"}
    ),
}


def _chat_provider_id(model: str) -> str:
    """The key in ``_CHAT_PROVIDERS`` that serves *model*.

    An unrecognized name falls through to OpenAI, which answers with an error.
    """
    if _is_openrouter_model(model):
        return "openrouter"
    if _is_atlascloud_model(model):
        return "atlascloud"
    if _is_minimax_model(model):
        return "minimax"
    if _is_deepseek_model(model):
        return "deepseek"
    return "openai"


def _drop_rejected_option(exc: Exception, create_kwargs: dict[str, Any]) -> bool:
    """Remove the option that *exc* says the model rejects from *create_kwargs*.

    Some models only accept the default temperature or no ``top_p`` at all, and
    answer with ``code: unsupported_value`` or ``unsupported_parameter`` (see
    #426, #1019). We can't enumerate every such model up front, so the caller
    tries again without the option. Returns ``False`` when no option is to blame.
    """
    message = str(exc).lower()
    if any(
        phrase in message
        for phrase in (
            "unsupported_value",
            "unsupported value",
            "only the default",
            "does not support",
            "unsupported parameter",
            "is not supported",
        )
    ):
        for option in ("temperature", *_OPENAI_SAMPLING):
            # Whole words only: "stop" is also part of other names.
            if option in create_kwargs and re.search(rf"\b{option}\b", message):
                del create_kwargs[option]
                return True
    # A compatible server that does not know ``stream_options`` need not name it.
    if getattr(exc, "status_code", None) in (400, 422):
        return create_kwargs.pop("stream_options", None) is not None
    return False


def _create_chat_completion(client: Any, create_kwargs: dict[str, Any]) -> Any:
    """Call ``chat.completions.create``, again without an option it rejects."""
    while True:
        try:
            return client.chat.completions.create(**create_kwargs)
        except Exception as exc:
            if not _drop_rejected_option(exc, create_kwargs):
                raise


async def _create_chat_stream(client: Any, create_kwargs: dict[str, Any]) -> Any:
    """``_create_chat_completion`` for an async client."""
    while True:
        try:
            return await client.chat.completions.create(**create_kwargs)
        except Exception as exc:
            if not _drop_rejected_option(exc, create_kwargs):
                raise


def _token_usage(prompt_tokens: Any, completion_tokens: Any) -> dict[str, int]:
    """Token counts in the shape every engine reports; ``None`` counts as zero."""
    prompt_tokens = prompt_tokens or 0
    completion_tokens = completion_tokens or 0
    return {
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": prompt_tokens + completion_tokens,
    }


def _chat_usage(usage: Any) -> dict[str, int]:
    """Token counts from a chat completion's ``usage``, which may be missing."""
    if not usage:
        return _token_usage(0, 0)
    return {
        **_token_usage(usage.prompt_tokens, usage.completion_tokens),
        "total_tokens": usage.total_tokens or 0,
    }


def _first_choice_or_raise(resp: Any, *, provider: str, model: str) -> Any:
    """Return the first completion choice or surface the provider error."""
    choices = getattr(resp, "choices", None)
    if choices:
        return choices[0]

    error = getattr(resp, "error", None)
    if isinstance(error, dict):
        detail = str(error.get("message") or error)
    elif error is not None:
        detail = str(getattr(error, "message", None) or error)
    else:
        detail = ""

    message = f"{provider} returned no choices for model {model!r}"
    raise EngineConnectionError(
        message + (f": {detail}" if detail else " and no error message")
    )


def _serialize_anthropic_block(block: Any) -> dict[str, Any]:
    """Turn an Anthropic content block into a JSON-safe dict for tracing.

    Handles every block type Anthropic returns today (text, tool_use,
    server_tool_use, web_search_tool_result, tool_result, thinking). Nested
    content (e.g. ``web_search_tool_result.content`` is itself a list of
    citation/result blocks) recurses so the trace has the full payload, not
    a truncated summary.
    """
    out: dict[str, Any] = {
        "type": getattr(block, "type", None) or type(block).__name__,
    }
    for attr in (
        "id",
        "name",
        "input",
        "text",
        "thinking",
        "signature",
        "tool_use_id",
        "content",
    ):
        if not hasattr(block, attr):
            continue
        val = getattr(block, attr)
        if attr == "content" and isinstance(val, list):
            out[attr] = [_serialize_anthropic_block(b) for b in val]
        elif hasattr(val, "model_dump"):
            try:
                out[attr] = val.model_dump()
            except Exception:
                out[attr] = str(val)
        else:
            out[attr] = val
    return out


def _annotate_anthropic_cache(messages: list[dict]) -> list[dict]:
    """Add cache_control to system message for Anthropic prompt caching."""
    result = []
    for msg in messages:
        if msg.get("role") == "system":
            content = msg["content"]
            if isinstance(content, str):
                content = [
                    {
                        "type": "text",
                        "text": content,
                        "cache_control": {"type": "ephemeral"},
                    }
                ]
            elif isinstance(content, list):
                content = [
                    {**block, "cache_control": {"type": "ephemeral"}}
                    for block in content
                ]
            result.append({**msg, "content": content})
        else:
            result.append(msg)
    return result


def _convert_tools_to_anthropic(
    openai_tools: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Convert OpenAI function-calling tools to Anthropic tool format."""
    result = []
    for tool in openai_tools:
        func = tool.get("function", {})
        result.append(
            {
                "name": func.get("name", ""),
                "description": func.get("description", ""),
                "input_schema": func.get("parameters", {}),
            }
        )
    return result


def _convert_tools_to_google(
    openai_tools: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Convert OpenAI function-calling tools to Google function declarations."""
    declarations = []
    for tool in openai_tools:
        func = tool.get("function", {})
        declarations.append(
            {
                "name": func.get("name", ""),
                "description": func.get("description", ""),
                "parameters": func.get("parameters", {}),
            }
        )
    return declarations


def _tool_arguments(arguments: Any) -> dict[str, Any]:
    """A tool call's arguments as the object Anthropic and Google expect."""
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        except json.JSONDecodeError:
            arguments = {"input": arguments}
    return arguments if isinstance(arguments, dict) else {}


def _convert_tools_to_codex(openai_tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Convert OpenAI function-calling tools to the flat Responses API format."""
    result = []
    for tool in openai_tools:
        func = tool.get("function", {})
        result.append(
            {
                "type": "function",
                "name": func.get("name", ""),
                "description": func.get("description", ""),
                "parameters": func.get("parameters", {}),
                # The Responses API is strict unless told otherwise, and then
                # refuses schemas with optional parameters.
                "strict": func.get("strict", False),
            }
        )
    return result


def codex_client_from_env() -> dict[str, str] | None:
    """Where and as whom to call the Responses API, or ``None`` without a key.

    Supports both standard API keys (api.openai.com) and ChatGPT OAuth tokens
    (chatgpt.com) via the OPENAI_CODEX_BASE_URL override.
    """
    token = os.environ.get("OPENAI_CODEX_API_KEY")
    if not token:
        return None
    url = os.environ.get("OPENAI_CODEX_BASE_URL", "https://api.openai.com/v1")
    url = url.rstrip("/")
    if not url.endswith("/responses"):
        url += "/responses"
    return {"token": token, "url": url}


def _codex_build_input(
    messages: Sequence[Message],
) -> tuple[str, list[dict[str, Any]]]:
    """Convert messages to the Responses API: (instructions, input items)."""
    items: list[dict[str, Any]] = []
    for m in messages:
        if m.role == Role.USER:
            items.append(
                {"role": "user", "content": [{"type": "input_text", "text": m.text}]}
            )
        elif m.role == Role.ASSISTANT:
            if m.text:
                items.append({"role": "assistant", "content": m.text})
            for tc in m.tool_calls or []:
                items.append(
                    {
                        "type": "function_call",
                        "call_id": tc.id,
                        "name": tc.name,
                        "arguments": tc.arguments,
                    }
                )
        elif m.role == Role.TOOL:
            items.append(
                {
                    "type": "function_call_output",
                    "call_id": m.tool_call_id or "",
                    "output": m.text,
                }
            )
    return join_system_messages(messages), items


def _codex_request(
    client: dict[str, str],
    messages: Sequence[Message],
    *,
    model: str,
    stream: bool,
    tools: list[dict[str, Any]] | None = None,
    tool_choice: Any = None,
) -> dict[str, Any]:
    """The httpx arguments of a Responses API call."""
    instructions, items = _codex_build_input(messages)
    body: dict[str, Any] = {
        "model": model.removeprefix("codex/"),
        "input": items,
        "store": False,
        "stream": stream,
    }
    if instructions:
        body["instructions"] = instructions
    if tools:
        body["tools"] = _convert_tools_to_codex(tools)
        if isinstance(tool_choice, dict) and "function" in tool_choice:
            # Flat like the tools: {"type": "function", "name": ...}.
            tool_choice = {"type": "function", **tool_choice["function"]}
        if tool_choice is not None:
            body["tool_choice"] = tool_choice
    headers = {
        "Authorization": f"Bearer {client['token']}",
        "Content-Type": "application/json",
        "OpenAI-Beta": "responses=experimental",
    }
    if stream:
        headers["Accept"] = "text/event-stream"
    return {"json": body, "headers": headers, "timeout": 120.0}


def _codex_outcome(
    response: dict[str, Any], *, tool_calls: bool
) -> tuple[str, dict[str, int]]:
    """The finish reason and the token usage of a finished response."""
    if response.get("status") == "failed":
        error = response.get("error") or {}
        raise EngineConnectionError(
            f"Codex could not answer: {error.get('message') or 'no error message'}"
        )
    if response.get("status") == "incomplete":
        details = response.get("incomplete_details") or {}
        finish = normalize_finish_reason(details.get("reason") or "length")
    else:
        finish = normalize_finish_reason("stop", tool_calls=tool_calls)
    usage = response.get("usage") or {}
    return finish, _token_usage(usage.get("input_tokens"), usage.get("output_tokens"))


async def stream_codex(
    client: dict[str, str], messages: Sequence[Message], **options: Any
) -> AsyncIterator[StreamChunk]:
    """Stream an answer from the Responses API (SSE).

    *options* are those of ``_codex_request``: ``model``, ``tools`` and
    ``tool_choice``.
    """
    tool_call_count = 0
    finish = ""
    usage: dict[str, int] | None = None
    request = _codex_request(client, messages, stream=True, **options)
    async with httpx.AsyncClient() as http:
        async with http.stream("POST", client["url"], **request) as resp:
            resp.raise_for_status()
            async for line in resp.aiter_lines():
                if not line.startswith("data:"):
                    continue
                payload = line[len("data:") :].strip()
                if payload == "[DONE]":
                    finish = finish or "stop"
                    break
                try:
                    event = json.loads(payload)
                except json.JSONDecodeError:
                    continue
                etype = event.get("type", "")
                item = event.get("item") or {}
                if etype == "response.output_text.delta":
                    if event.get("delta"):
                        yield StreamChunk(content=event["delta"])
                elif (
                    etype == "response.output_item.done"
                    and item.get("type") == "function_call"
                ):
                    yield StreamChunk(
                        tool_calls=[
                            {
                                "index": tool_call_count,
                                "id": item.get("call_id", ""),
                                "type": "function",
                                "function": {
                                    "name": item.get("name", ""),
                                    "arguments": item.get("arguments", ""),
                                },
                            }
                        ]
                    )
                    tool_call_count += 1
                elif etype == "error":
                    raise EngineConnectionError(
                        f"Codex could not answer: {event.get('message')}"
                    )
                elif etype in (
                    "response.completed",
                    "response.incomplete",
                    "response.failed",
                ):
                    finish, usage = _codex_outcome(
                        event.get("response") or {}, tool_calls=bool(tool_call_count)
                    )
    require_stream_end(bool(finish), "Codex")
    yield StreamChunk(finish_reason=finish, usage=usage)


class _AsyncClients:
    """The providers' async clients, which streaming uses.

    The synchronous clients would block the event loop between tokens. Pooled
    connections die with the loop that opened them, so every loop gets its own
    clients.
    """

    def __init__(self) -> None:
        self._factories: dict[str, Callable[[], Any]] = {}
        self._by_loop: WeakKeyDictionary[asyncio.AbstractEventLoop, dict[str, Any]] = (
            WeakKeyDictionary()
        )

    def register(self, provider: str, factory: Callable[[], Any]) -> None:
        """Build *provider*'s client with *factory* when a stream needs it."""
        self._factories[provider] = factory

    def get(self, provider: str) -> Any:
        """The client for the running loop, or ``None`` without a key for it."""
        clients = self._by_loop.setdefault(asyncio.get_running_loop(), {})
        if provider not in clients and provider in self._factories:
            clients[provider] = self._factories[provider]()
        return clients.get(provider)

    def close(self) -> None:
        """Best-effort close, on the loop each client belongs to."""
        self._factories.clear()
        by_loop = list(self._by_loop.items())
        self._by_loop.clear()
        for loop, clients in by_loop:
            for client in clients.values():
                # Google's async client calls it ``aclose``.
                close = getattr(client, "aclose", None) or client.close
                try:
                    if loop.is_running():
                        asyncio.run_coroutine_threadsafe(close(), loop)
                    elif not loop.is_closed():
                        loop.run_until_complete(close())
                except Exception:  # noqa: BLE001 — cleanup must never mask the close
                    logger.debug("Async client did not close cleanly", exc_info=True)


_ANTHROPIC_SAMPLING = {"stop": "stop_sequences"}
_GOOGLE_SAMPLING = {
    "top_p": "top_p",
    "top_k": "top_k",
    "frequency_penalty": "frequency_penalty",
    "presence_penalty": "presence_penalty",
    "stop": "stop_sequences",
}


def _google_usage(resp: Any) -> dict[str, int] | None:
    """Token counts of a Gemini reply, or ``None`` when it reports none."""
    usage = getattr(resp, "usage_metadata", None)
    if not usage:
        return None
    return _token_usage(
        getattr(usage, "prompt_token_count", 0),
        getattr(usage, "candidates_token_count", 0),
    )


def _google_stop_reason(resp: Any) -> Any:
    """Why Gemini stopped. A blocked prompt has a block reason, no candidates."""
    candidates = getattr(resp, "candidates", None)
    if candidates:
        return getattr(candidates[0], "finish_reason", None)
    feedback = getattr(resp, "prompt_feedback", None)
    return "content_filter" if getattr(feedback, "block_reason", None) else None


def _google_call_delta(index: int, call: dict[str, Any]) -> dict[str, Any]:
    """A tool call in the shape of an OpenAI stream delta."""
    delta = {
        "index": index,
        "id": call["id"],
        "type": "function",
        "function": {"name": call["name"], "arguments": call["arguments"]},
    }
    if "thought_signature" in call:
        delta["thought_signature"] = call["thought_signature"]
    return delta


@EngineRegistry.register("cloud")
class CloudEngine(InferenceEngine):
    """Cloud inference via OpenAI, Anthropic, Google, MiniMax, DeepSeek, and
    Atlas Cloud SDKs."""

    engine_id = "cloud"
    is_cloud = True

    def __init__(self) -> None:
        self._openai_client: Any = None
        self._anthropic_client: Any = None
        self._google_client: Any = None
        self._openrouter_client: Any = None
        self._atlascloud_client: Any = None
        self._minimax_client: Any = None
        self._deepseek_client: Any = None
        self._codex_client: Any = None
        self._async_clients = _AsyncClients()
        # Gemini thought_signatures: tool_call_id -> signature bytes
        self._thought_sigs: dict[str, bytes] = {}
        self._init_clients()

    def _init_clients(self) -> None:
        if os.environ.get("OPENAI_API_KEY"):
            try:
                import openai

                self._openai_client = openai.OpenAI()
                self._async_clients.register("openai", openai.AsyncOpenAI)
            except ImportError:
                pass
        if os.environ.get("ANTHROPIC_API_KEY"):
            try:
                import anthropic

                self._anthropic_client = anthropic.Anthropic()
                self._async_clients.register("anthropic", anthropic.AsyncAnthropic)
            except ImportError:
                pass
        gemini_key = os.environ.get("GEMINI_API_KEY") or os.environ.get(
            "GOOGLE_API_KEY"
        )
        if gemini_key:
            try:
                from google import genai

                self._google_client = genai.Client(api_key=gemini_key)
                self._async_clients.register(
                    "google", lambda: genai.Client(api_key=gemini_key).aio
                )
            except ImportError:
                pass
        self._init_compatible_client(
            "openrouter",
            "https://openrouter.ai/api/v1",
            os.environ.get("OPENROUTER_API_KEY"),
        )
        self._init_compatible_client(
            "atlascloud",
            "https://api.atlascloud.ai/v1",
            os.environ.get("ATLASCLOUD_API_KEY"),
        )
        self._init_compatible_client(
            "minimax",
            "https://api.minimax.io/v1",
            os.environ.get("MINIMAX_API_KEY"),
        )
        self._init_compatible_client(
            "deepseek",
            "https://api.deepseek.com/v1",
            os.environ.get("DEEPSEEK_API_KEY"),
        )
        self._codex_client = codex_client_from_env()

    def _init_compatible_client(
        self, provider: str, base_url: str, api_key: str | None
    ) -> None:
        """Set up the OpenAI SDK for another provider's compatible API."""
        if not api_key:
            return
        try:
            import openai
        except ImportError:
            return
        client = openai.OpenAI(base_url=base_url, api_key=api_key)
        setattr(self, f"_{provider}_client", client)
        self._async_clients.register(
            provider, partial(openai.AsyncOpenAI, base_url=base_url, api_key=api_key)
        )

    # -- OpenAI chat completions: OpenAI and the compatible providers --------

    @staticmethod
    def _chat_request(
        provider: str,
        messages: Sequence[Message],
        *,
        model: str,
        temperature: float,
        max_tokens: int,
        **kwargs: Any,
    ) -> dict[str, Any]:
        """The ``chat.completions.create`` arguments for *provider*."""
        sampling = take_sampling_options(kwargs, _CHAT_PROVIDERS[provider].sampling)
        response_format = kwargs.pop("response_format", None)
        if provider == "openai":
            request: dict[str, Any] = {
                "model": model,
                "messages": messages_to_dicts(messages),
                "max_completion_tokens": max_tokens,
                **{key: value for key, value in kwargs.items() if value is not None},
            }
            if _is_openai_reasoning_model(model):
                # The o-series accepts no sampling options at all.
                sampling = {}
            else:
                request["temperature"] = temperature
        else:
            if provider == "openrouter":
                model = _openrouter_model_id(model)
            elif provider == "atlascloud":
                # Strip the "atlascloud/" prefix to get the gateway's own ID.
                model = model.removeprefix("atlascloud/")
            elif provider == "minimax":
                # MiniMax requires temperature in (0.0, 1.0]; clamp zero
                temperature = min(max(temperature, 0.01), 1.0)
            request = {
                "model": model,
                "messages": messages_to_dicts(messages),
                "max_tokens": max_tokens,
                "temperature": temperature,
            }
            if kwargs.get("tools"):
                request["tools"] = kwargs["tools"]
            if kwargs.get("tool_choice") is not None:
                request["tool_choice"] = kwargs["tool_choice"]

        for option, value in sampling.items():
            if option in _OPENAI_SAMPLING:
                request[option] = value
            else:
                request.setdefault("extra_body", {})[option] = value

        # Structured output / JSON mode, for the providers that take it.
        if response_format is not None and provider in ("openai", "atlascloud"):
            if isinstance(response_format, ResponseFormat):
                if response_format.type == "json_schema" and response_format.schema:
                    response_format = {
                        "type": "json_schema",
                        "json_schema": {
                            "name": "response",
                            "schema": response_format.schema,
                        },
                    }
                else:
                    response_format = {"type": "json_object"}
            # An OpenAI-format response_format dict is sent unchanged.
            request["response_format"] = response_format
        return request

    def _generate_chat(
        self, messages: Sequence[Message], *, model: str, **kwargs: Any
    ) -> dict[str, Any]:
        provider = _chat_provider_id(model)
        spec = _CHAT_PROVIDERS[provider]
        client = getattr(self, f"_{provider}_client")
        if client is None:
            raise EngineConnectionError(
                f"{spec.label} client not available — set {spec.key_hint}"
            )
        request = self._chat_request(provider, messages, model=model, **kwargs)
        t0 = time.monotonic()
        resp = _create_chat_completion(client, request)
        elapsed = time.monotonic() - t0
        choice = _first_choice_or_raise(
            resp, provider=spec.label, model=request["model"]
        )
        result: dict[str, Any] = {
            "content": choice.message.content or "",
            "usage": _chat_usage(resp.usage),
            "model": resp.model,
            "finish_reason": normalize_finish_reason(choice.finish_reason),
            "ttft": elapsed,
        }
        if getattr(choice.message, "tool_calls", None):
            # Flat shape, like the other engines: agents read tc["name"].
            result["tool_calls"] = [
                {
                    "id": tc.id,
                    "name": tc.function.name,
                    "arguments": tc.function.arguments,
                }
                for tc in choice.message.tool_calls
            ]
        return result

    async def _stream_full_chat(
        self, messages: Sequence[Message], *, model: str, **kwargs: Any
    ) -> AsyncIterator[StreamChunk]:
        """Yield StreamChunks from an OpenAI-compatible streaming response."""
        provider = _chat_provider_id(model)
        client = self._async_clients.get(provider)
        if client is None:
            raise EngineConnectionError(
                f"{_CHAT_PROVIDERS[provider].label} client not available"
            )
        request = self._chat_request(provider, messages, model=model, **kwargs)
        request["stream"] = True
        request["stream_options"] = {"include_usage": True}
        ended = False
        async with await _create_chat_stream(client, request) as chunks:
            async for chunk in chunks:
                usage = _chat_usage(chunk.usage) if chunk.usage else None
                # The usage arrives in a last chunk that has no choices.
                choice = chunk.choices[0] if chunk.choices else None
                delta = choice.delta if choice else None
                tool_calls = tool_call_deltas(delta.tool_calls) if delta else None
                content = delta.content if delta else None
                finish = None
                if choice and choice.finish_reason:
                    finish = normalize_finish_reason(choice.finish_reason)
                    ended = True
                if content or tool_calls or finish or usage:
                    yield StreamChunk(
                        content=content,
                        tool_calls=tool_calls,
                        finish_reason=finish,
                        usage=usage,
                    )
        # The SDK raises for an error event, but not for a connection that closes.
        require_stream_end(ended, _CHAT_PROVIDERS[provider].label)

    # -- Codex: the OpenAI Responses API -------------------------------------

    def _generate_codex(
        self,
        messages: Sequence[Message],
        *,
        model: str,
        tools: list[dict[str, Any]] | None = None,
        tool_choice: Any = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        """Generate via Codex Responses API (ChatGPT Plus/Pro)."""
        if self._codex_client is None:
            raise EngineConnectionError(
                "Codex client not available — set OPENAI_CODEX_API_KEY"
            )
        request = _codex_request(
            self._codex_client,
            messages,
            model=model,
            stream=False,
            tools=tools,
            tool_choice=tool_choice,
        )
        t0 = time.monotonic()
        resp = httpx.post(self._codex_client["url"], **request)
        elapsed = time.monotonic() - t0
        resp.raise_for_status()
        data = resp.json()

        # The output array holds "reasoning", "message" and "function_call"
        # items; the text is in the content blocks of the messages.
        text_parts: list[str] = []
        tool_calls: list[dict[str, Any]] = []
        for item in data.get("output") or []:
            if item.get("type") == "function_call":
                tool_calls.append(
                    {
                        "id": item.get("call_id", ""),
                        "name": item.get("name", ""),
                        "arguments": item.get("arguments", ""),
                    }
                )
            elif item.get("type") in ("message", None):
                text_parts.extend(
                    block.get("text", "")
                    for block in item.get("content") or []
                    if block.get("type") == "output_text"
                )
        finish, usage = _codex_outcome(data, tool_calls=bool(tool_calls))
        result: dict[str, Any] = {
            "content": data.get("output_text") or "".join(text_parts),
            "usage": usage,
            "model": request["json"]["model"],
            "finish_reason": finish,
            "ttft": elapsed,
        }
        if tool_calls:
            result["tool_calls"] = tool_calls
        return result

    async def _stream_full_codex(
        self,
        messages: Sequence[Message],
        *,
        model: str,
        tools: list[dict[str, Any]] | None = None,
        tool_choice: Any = None,
        **kwargs: Any,
    ) -> AsyncIterator[StreamChunk]:
        """Stream via Codex Responses API (SSE)."""
        if self._codex_client is None:
            raise EngineConnectionError("Codex client not available")
        async with aclosing(
            stream_codex(
                self._codex_client,
                messages,
                model=model,
                tools=tools,
                tool_choice=tool_choice,
            )
        ) as chunks:
            async for chunk in chunks:
                yield chunk

    # -- Anthropic -------------------------------------------------------------

    def _prepare_anthropic_messages(
        self,
        messages: Sequence[Message],
    ) -> tuple[str, list[dict[str, Any]]]:
        """Extract system text and convert messages to Anthropic format."""
        chat_msgs: list[dict[str, Any]] = []
        for m in messages:
            if m.role.value == "system":
                continue
            if m.role.value == "tool":
                tool_result_block = {
                    "type": "tool_result",
                    "tool_use_id": m.tool_call_id or "",
                    "content": m.content,
                }
                if (
                    chat_msgs
                    and chat_msgs[-1]["role"] == "user"
                    and isinstance(chat_msgs[-1]["content"], list)
                    and chat_msgs[-1]["content"]
                    and chat_msgs[-1]["content"][-1].get("type") == "tool_result"
                ):
                    chat_msgs[-1]["content"].append(tool_result_block)
                else:
                    chat_msgs.append(
                        {
                            "role": "user",
                            "content": [tool_result_block],
                        }
                    )
            elif m.role.value == "assistant" and m.tool_calls:
                content_blocks: list[dict[str, Any]] = []
                if m.content:
                    content_blocks.append({"type": "text", "text": m.content})
                for tc in m.tool_calls:
                    content_blocks.append(
                        {
                            "type": "tool_use",
                            "id": tc.id,
                            "name": tc.name,
                            "input": _tool_arguments(tc.arguments),
                        }
                    )
                chat_msgs.append({"role": "assistant", "content": content_blocks})
            else:
                chat_msgs.append({"role": m.role.value, "content": m.content})
        return join_system_messages(messages), chat_msgs

    def _anthropic_request(
        self,
        messages: Sequence[Message],
        *,
        model: str,
        max_tokens: int,
        **kwargs: Any,
    ) -> dict[str, Any]:
        """The ``messages.create`` arguments, without structured output."""
        system_text, chat_msgs = self._prepare_anthropic_messages(messages)
        # No temperature: the SDK's API version, 2026-10-21, rejects
        # temperature, top_p and top_k on every Claude model.
        request: dict[str, Any] = {
            "model": model,
            "messages": chat_msgs,
            "max_tokens": max_tokens,
            **take_sampling_options(kwargs, _ANTHROPIC_SAMPLING),
        }
        if system_text:
            request["system"] = system_text
        if kwargs.get("tools"):
            request["tools"] = _convert_tools_to_anthropic(kwargs["tools"])
        return request

    def _generate_anthropic(
        self,
        messages: Sequence[Message],
        *,
        model: str,
        temperature: float,
        max_tokens: int,
        **kwargs: Any,
    ) -> dict[str, Any]:
        if self._anthropic_client is None:
            raise EngineConnectionError(
                "Anthropic client not available — set "
                "ANTHROPIC_API_KEY and install "
                "alp[inference-cloud]"
            )
        create_kwargs = self._anthropic_request(
            messages, model=model, max_tokens=max_tokens, **kwargs
        )

        # Apply structured output via Anthropic's tool_choice pattern
        response_format = kwargs.get("response_format")
        if isinstance(response_format, ResponseFormat):
            json_tool = {
                "name": "json_output",
                "description": "Output structured JSON response",
                "input_schema": response_format.schema or {"type": "object"},
            }
            create_kwargs.setdefault("tools", []).append(json_tool)
            if model.startswith(_ANTHROPIC_UNFORCED_TOOL_PREFIXES):
                create_kwargs["tool_choice"] = {"type": "auto"}
                instruction = (
                    "Answer only by calling the json_output tool with the "
                    "complete response."
                )
                system_text = create_kwargs.get("system")
                create_kwargs["system"] = (
                    f"{system_text}\n\n{instruction}" if system_text else instruction
                )
            else:
                create_kwargs["tool_choice"] = {
                    "type": "tool",
                    "name": "json_output",
                }

        t0 = time.monotonic()
        resp = self._anthropic_client.messages.create(**create_kwargs)
        elapsed = time.monotonic() - t0

        # Walk every block in resp.content. Anthropic returns several kinds:
        #   - text                       (plain assistant text)
        #   - tool_use                   (model wants the caller to run a tool)
        #   - server_tool_use            (model invoked a server-side tool,
        #                                 e.g. web_search; carries the actual
        #                                 query the model issued)
        #   - web_search_tool_result     (server-tool result body)
        #   - tool_result                (caller-side tool result echo)
        #   - thinking                   (Opus reasoning trace)
        # ``content_blocks`` keeps the full serialized list for trace
        # observability. ``tool_calls`` is the narrow caller-executable
        # surface — only ``tool_use`` blocks (server_tool_use lives in
        # content_blocks since Anthropic already ran it server-side).
        # ``tool_results`` aggregates both result kinds.
        content_parts: list[str] = []
        tool_calls: list[dict[str, Any]] = []
        tool_results: list[dict[str, Any]] = []
        content_blocks: list[dict[str, Any]] = []
        for block in resp.content:
            btype = getattr(block, "type", None) or type(block).__name__
            serialized = _serialize_anthropic_block(block)
            content_blocks.append(serialized)
            if btype == "tool_use":
                block_id = getattr(block, "id", None)
                if not block_id:
                    logger.warning(
                        "Anthropic tool_use block without an id; skipping. "
                        "Round-trip into the next assistant turn would fail "
                        "Anthropic's tool_use_id matching."
                    )
                    continue
                tool_calls.append(
                    {
                        "id": block_id,
                        "name": getattr(block, "name", ""),
                        "arguments": json.dumps(getattr(block, "input", None))
                        if isinstance(getattr(block, "input", None), dict)
                        else str(getattr(block, "input", "")),
                    }
                )
            elif btype in ("web_search_tool_result", "tool_result"):
                tool_results.append(serialized)
            elif hasattr(block, "text"):
                content_parts.append(block.text)

        usage = resp.usage
        result: dict[str, Any] = {
            "content": "\n".join(content_parts),
            "usage": (
                _token_usage(usage.input_tokens, usage.output_tokens)
                if usage
                else _token_usage(0, 0)
            ),
            "model": resp.model,
            "finish_reason": normalize_finish_reason(resp.stop_reason),
            "ttft": elapsed,
            "content_blocks": content_blocks,
        }

        if tool_calls:
            result["tool_calls"] = tool_calls
        if tool_results:
            result["tool_results"] = tool_results

        return result

    async def _stream_full_anthropic(
        self,
        messages: Sequence[Message],
        *,
        model: str,
        temperature: float,
        max_tokens: int,
        **kwargs: Any,
    ) -> AsyncIterator[StreamChunk]:
        """Yield StreamChunks from an Anthropic streaming response."""
        client = self._async_clients.get("anthropic")
        if client is None:
            raise EngineConnectionError("Anthropic client not available")
        request = self._anthropic_request(
            messages, model=model, max_tokens=max_tokens, **kwargs
        )

        async with client.messages.stream(**request) as stream:
            tool_index = -1
            ended = False
            async for event in stream:
                if event.type == "content_block_start":
                    block = event.content_block
                    if block.type == "tool_use":
                        tool_index += 1
                        yield StreamChunk(
                            tool_calls=[
                                {
                                    "index": tool_index,
                                    "id": block.id,
                                    "function": {"name": block.name, "arguments": ""},
                                }
                            ]
                        )
                elif event.type == "content_block_delta":
                    delta = event.delta
                    if delta.type == "text_delta":
                        yield StreamChunk(content=delta.text)
                    elif delta.type == "input_json_delta":
                        yield StreamChunk(
                            tool_calls=[
                                {
                                    "index": tool_index,
                                    "function": {"arguments": delta.partial_json},
                                }
                            ]
                        )
                elif event.type == "message_delta":
                    ended = ended or event.delta.stop_reason is not None
                    yield StreamChunk(
                        finish_reason=normalize_finish_reason(event.delta.stop_reason)
                    )

            require_stream_end(ended, "Anthropic")

            # End-of-stream parity with ``_generate_anthropic``: emit the
            # token usage, ``content_blocks`` (every block kind, including
            # server_tool_use and thinking) and ``tool_results``
            # (web_search_tool_result + tool_result) so streaming traces see
            # what non-streaming traces see.
            try:
                final_msg = await stream.get_final_message()
            except Exception as exc:  # noqa: BLE001 — SDK shape varies
                logger.debug("Anthropic stream.get_final_message() failed: %s", exc)
                return
            content_blocks: list[dict[str, Any]] = []
            tool_results: list[dict[str, Any]] = []
            for block in final_msg.content or []:
                btype = getattr(block, "type", None) or type(block).__name__
                serialized = _serialize_anthropic_block(block)
                content_blocks.append(serialized)
                if btype in ("web_search_tool_result", "tool_result"):
                    tool_results.append(serialized)
            usage = final_msg.usage
            yield StreamChunk(
                usage=_token_usage(usage.input_tokens, usage.output_tokens),
                content_blocks=content_blocks or None,
                tool_results=tool_results or None,
            )

    # -- Google ----------------------------------------------------------------

    def _google_request(
        self,
        messages: Sequence[Message],
        *,
        model: str,
        temperature: float,
        max_tokens: int,
        **kwargs: Any,
    ) -> dict[str, Any]:
        """The ``generate_content`` arguments, with tool roles for Gemini."""
        contents: list[dict[str, Any]] = []
        for m in messages:
            if m.role.value == "system":
                continue
            if m.role.value == "tool":
                # Gemini expects function responses as role="user" with
                # function_response parts
                fn_resp_part = {
                    "function_response": {
                        "name": m.name or "unknown",
                        "response": {"result": m.content},
                    }
                }
                # Merge consecutive tool results into a single user message
                if (
                    contents
                    and contents[-1]["role"] == "user"
                    and contents[-1]["parts"]
                    and "function_response" in contents[-1]["parts"][-1]
                ):
                    contents[-1]["parts"].append(fn_resp_part)
                else:
                    contents.append({"role": "user", "parts": [fn_resp_part]})
            elif m.role.value == "assistant" and m.tool_calls:
                # Convert assistant tool_calls to function_call parts
                parts: list[dict[str, Any]] = []
                if m.content:
                    parts.append({"text": m.content})
                for tc in m.tool_calls:
                    fc_part: dict[str, Any] = {
                        "function_call": {
                            "name": tc.name,
                            "args": _tool_arguments(tc.arguments),
                        }
                    }
                    # Replay thought_signature for Gemini reasoning models
                    sig = self._thought_sigs.get(tc.id)
                    if sig is not None:
                        fc_part["thought_signature"] = sig
                    parts.append(fc_part)
                contents.append({"role": "model", "parts": parts})
            elif m.role.value == "assistant":
                contents.append({"role": "model", "parts": [{"text": m.content}]})
            else:
                contents.append({"role": "user", "parts": [{"text": m.content}]})

        from google.genai import types as genai_types

        config = genai_types.GenerateContentConfig(
            temperature=temperature,
            max_output_tokens=max_tokens,
            **take_sampling_options(kwargs, _GOOGLE_SAMPLING),
        )
        system_text = join_system_messages(messages)
        if system_text:
            config.system_instruction = system_text

        # Convert and pass tools in Google format
        if kwargs.get("tools"):
            declarations = _convert_tools_to_google(kwargs["tools"])
            config.tools = [{"function_declarations": declarations}]

        # Apply structured output / JSON mode for Google
        response_format = kwargs.get("response_format")
        if isinstance(response_format, ResponseFormat):
            config.response_mime_type = "application/json"
            if response_format.schema:
                config.response_schema = response_format.schema
        return {"model": model, "contents": contents, "config": config}

    def _read_google_parts(
        self, resp: Any, *, reply_id: str, first_index: int = 0
    ) -> tuple[list[str], list[dict[str, Any]]]:
        """The text parts and the tool calls of a reply or of one of its chunks.

        Every level of a Gemini reply is optional: a blocked prompt has no
        candidates, and an answer that ran out of tokens while thinking has
        no parts.
        """
        candidates = getattr(resp, "candidates", None) or []
        content = getattr(candidates[0], "content", None) if candidates else None
        texts: list[str] = []
        tool_calls: list[dict[str, Any]] = []
        for part in getattr(content, "parts", None) or []:
            fc = getattr(part, "function_call", None)
            if fc:
                fc_args = dict(fc.args) if hasattr(fc.args, "items") else {}
                # Gemini emits complete function-call parts, so each part is a
                # distinct invocation, also of the same function. The engine is
                # shared across server requests and saved thought signatures are
                # keyed by tool-call ID, so *reply_id* keeps concurrent
                # conversations from overwriting each other's.
                tc_dict: dict[str, Any] = {
                    "id": f"google_{reply_id}_{first_index + len(tool_calls)}",
                    "name": fc.name,
                    "arguments": json.dumps(fc_args),
                }
                # Preserve thought_signature for Gemini reasoning models
                sig = getattr(part, "thought_signature", None)
                if sig is not None:
                    tc_dict["thought_signature"] = sig
                    self._thought_sigs[tc_dict["id"]] = sig
                tool_calls.append(tc_dict)
            elif getattr(part, "text", None):
                texts.append(part.text)

        if not texts:
            # resp.text raises ValueError when there are only function_call parts
            try:
                text = resp.text
            except (ValueError, AttributeError):
                text = None
            if text:
                texts.append(text)
        return texts, tool_calls

    def _generate_google(
        self, messages: Sequence[Message], **kwargs: Any
    ) -> dict[str, Any]:
        if self._google_client is None:
            raise EngineConnectionError(
                "Google client not available — set "
                "GEMINI_API_KEY or GOOGLE_API_KEY and install "
                "alp[inference-google]"
            )
        request = self._google_request(messages, **kwargs)
        t0 = time.monotonic()
        resp = self._google_client.models.generate_content(**request)
        elapsed = time.monotonic() - t0

        texts, tool_calls = self._read_google_parts(resp, reply_id=uuid.uuid4().hex)
        result: dict[str, Any] = {
            "content": "\n".join(texts),
            "usage": _google_usage(resp) or _token_usage(0, 0),
            "model": request["model"],
            "finish_reason": normalize_finish_reason(
                _google_stop_reason(resp), tool_calls=bool(tool_calls)
            ),
            "ttft": elapsed,
        }

        if tool_calls:
            result["tool_calls"] = tool_calls

        return result

    async def _stream_full_google(
        self, messages: Sequence[Message], **kwargs: Any
    ) -> AsyncIterator[StreamChunk]:
        """Stream Google text and function-call parts as full chunks."""
        client = self._async_clients.get("google")
        if client is None:
            raise EngineConnectionError("Google client not available")
        request = self._google_request(messages, **kwargs)

        reply_id = uuid.uuid4().hex
        tool_call_count = 0
        stop_reason: Any = None
        final_usage: dict[str, int] | None = None
        async with aclosing(
            await client.models.generate_content_stream(**request)
        ) as chunks:
            async for chunk in chunks:
                final_usage = _google_usage(chunk) or final_usage
                stop_reason = _google_stop_reason(chunk) or stop_reason
                texts, calls = self._read_google_parts(
                    chunk, reply_id=reply_id, first_index=tool_call_count
                )
                for text in texts:
                    yield StreamChunk(content=text)
                if calls:
                    yield StreamChunk(
                        tool_calls=[
                            _google_call_delta(tool_call_count + i, call)
                            for i, call in enumerate(calls)
                        ]
                    )
                    tool_call_count += len(calls)

        require_stream_end(stop_reason is not None, "Google")
        yield StreamChunk(
            finish_reason=normalize_finish_reason(
                stop_reason, tool_calls=bool(tool_call_count)
            ),
            usage=final_usage,
        )

    # -- InferenceEngine interface -------------------------------------------

    def generate(
        self,
        messages: Sequence[Message],
        *,
        model: str,
        temperature: float = 0.7,
        max_tokens: int = 1024,
        **kwargs: Any,
    ) -> dict[str, Any]:
        kw = dict(
            model=model,
            temperature=temperature,
            max_tokens=max_tokens,
            **kwargs,
        )
        if _is_codex_model(model):
            return self._generate_codex(messages, **kw)
        if _is_anthropic_model(model):
            return self._generate_anthropic(messages, **kw)
        if _is_google_model(model):
            return self._generate_google(messages, **kw)
        return self._generate_chat(messages, **kw)

    async def stream(
        self,
        messages: Sequence[Message],
        *,
        model: str,
        temperature: float = 0.7,
        max_tokens: int = 1024,
        **kwargs: Any,
    ) -> AsyncIterator[str]:
        """Yield the text of :meth:`stream_full`."""
        async with aclosing(
            self.stream_full(
                messages,
                model=model,
                temperature=temperature,
                max_tokens=max_tokens,
                **kwargs,
            )
        ) as chunks:
            async for chunk in chunks:
                if chunk.content:
                    yield chunk.content

    async def stream_full(
        self,
        messages: Sequence[Message],
        *,
        model: str,
        temperature: float = 0.7,
        max_tokens: int = 1024,
        **kwargs: Any,
    ) -> AsyncIterator[StreamChunk]:
        """Yield StreamChunks with content, tool_calls, and finish_reason.

        A caller that stops early closes this generator, and ``aclosing`` passes
        that on, so the provider's stream ends as well.
        """
        if _is_codex_model(model):
            source = self._stream_full_codex
        elif _is_anthropic_model(model):
            source = self._stream_full_anthropic
        elif _is_google_model(model):
            source = self._stream_full_google
        else:
            source = self._stream_full_chat
        async with aclosing(
            source(
                messages,
                model=model,
                temperature=temperature,
                max_tokens=max_tokens,
                **kwargs,
            )
        ) as chunks:
            async for chunk in chunks:
                yield chunk

    def list_models(self) -> list[str]:
        models: list[str] = []
        if self._openai_client is not None:
            models.extend(_OPENAI_MODELS)
        if self._anthropic_client is not None:
            models.extend(_ANTHROPIC_MODELS)
        if self._google_client is not None:
            models.extend(_GOOGLE_MODELS)
        if self._openrouter_client is not None:
            models.extend(_OPENROUTER_POPULAR)
        if self._atlascloud_client is not None:
            models.extend(_ATLASCLOUD_POPULAR)
        if self._minimax_client is not None:
            models.extend(_MINIMAX_MODELS)
        if self._deepseek_client is not None:
            models.extend(_DEEPSEEK_MODELS)
        if self._codex_client is not None:
            models.extend(_CODEX_MODELS)
        return models

    def _client_for_model(self, model: str) -> Any:
        """Return the provider client ``generate``/``stream`` will dispatch to
        for *model*, or ``None`` for a model this engine cannot route.

        Mirrors the routing in ``generate``/``stream``, but is intentionally
        *stricter* on the OpenAI fall-through: only genuine OpenAI models map to
        the OpenAI client. Unrecognized names (e.g. a local Ollama model like
        ``qwen3.5:0.8b``) return ``None`` so ``can_serve`` declines them and the
        cloud engine is not mis-selected as a fallback when the local engine is
        transiently down and any (even dummy) ``OPENAI_API_KEY`` is set (#335).
        ``generate``/``stream`` keep their OpenAI fall-through, so an
        explicitly-requested unknown cloud model still fails loudly at call time.
        """
        if _is_codex_model(model):
            return self._codex_client
        if _is_openrouter_model(model):
            return self._openrouter_client
        if _is_atlascloud_model(model):
            return self._atlascloud_client
        if _is_minimax_model(model):
            return self._minimax_client
        if _is_deepseek_model(model):
            return self._deepseek_client
        if _is_anthropic_model(model):
            return self._anthropic_client
        if _is_google_model(model):
            return self._google_client
        if _is_openai_model(model):
            return self._openai_client
        return None

    def can_serve(self, model: str) -> bool:
        """Return ``True`` only if the provider client for *model* exists.

        ``health()`` is ``True`` whenever *any* provider client is configured,
        but a request for, say, a ``gpt-*`` model still needs the OpenAI
        client specifically. Without this check the cloud engine gets picked
        as a fallback (when the local engine is down) for a model it can't
        serve, then dies at call time with "<provider> client not available"
        instead of the user getting a helpful "start your local engine"
        message (see #532).
        """
        return self._client_for_model(model) is not None

    def health(self) -> bool:
        return (
            self._openai_client is not None
            or self._anthropic_client is not None
            or self._google_client is not None
            or self._openrouter_client is not None
            or self._atlascloud_client is not None
            or self._minimax_client is not None
            or self._deepseek_client is not None
            or self._codex_client is not None
        )

    def close(self) -> None:
        for name in (
            "_openai_client",
            "_anthropic_client",
            "_google_client",
            "_openrouter_client",
            "_atlascloud_client",
            "_minimax_client",
            "_deepseek_client",
            "_codex_client",
        ):
            client = getattr(self, name)
            if hasattr(client, "close"):
                client.close()
            setattr(self, name, None)
        self._async_clients.close()


__all__ = [
    "CloudEngine",
    "_annotate_anthropic_cache",
    "codex_client_from_env",
    "stream_codex",
]

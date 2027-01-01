"""Direct cloud API router — bypasses the engine system entirely.

Reads API keys from the process environment (the desktop app injects the
keys it keeps in the OS keychain; ``POST /v1/cloud/reload`` updates them at
runtime). Uses httpx directly so no cloud SDK packages are required.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator, Sequence
from contextlib import aclosing
from typing import Any

import httpx

from alp.core.types import Message
from alp.engine._base import (
    join_system_messages,
    normalize_finish_reason,
)
from alp.engine._http_async import parse_stream_event, require_stream_end
from alp.engine._sampling import take_sampling_options
from alp.engine._stubs import StreamChunk
from alp.engine.cloud import (
    _ANTHROPIC_SAMPLING,
    _GOOGLE_SAMPLING,
    CloudEngine,
    _drop_rejected_option,
    _is_codex_model,
    codex_client_from_env,
    stream_codex,
)
from alp.engine.cloud_models import provider_for_model, provider_spec
from alp.engine.ollama import _ollama_request_options

# ---------------------------------------------------------------------------
# Key / provider detection
# ---------------------------------------------------------------------------

# HuggingFace orgs that host local-only quantised models, and the names Ollama
# gives to models it pulls from HuggingFace — never route to cloud.
_LOCAL_HF_ORGS = (
    "hf.co/",
    "huggingface.co/",
    "mlx-community/",
    "bartowski/",
    "unsloth/",
    "lmstudio-community/",
)


def _load_keys() -> dict[str, str]:
    """Read available cloud keys every call so live updates are picked up."""
    keys: dict[str, str] = {}
    for name in (
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
        "OPENROUTER_API_KEY",
        "MINIMAX_API_KEY",
        "DEEPSEEK_API_KEY",
        "ATLASCLOUD_API_KEY",
    ):
        val = os.environ.get(name)
        if val:
            keys[name] = val
    return keys


def get_provider(model: str) -> str | None:
    """Return the provider for a model name, or None if it's a local model.

    The cloud engine's rules decide, so both send a model to the same place.
    Only the bare OpenRouter IDs below are this router's own.
    """
    if _is_codex_model(model):
        return "codex"
    provider = provider_for_model(model)
    if provider is not None:
        return provider
    if any(model.startswith(org) for org in _LOCAL_HF_ORGS):
        return None  # local model, never route to cloud
    if "/" in model:  # openrouter format: "meta-llama/llama-3-8b"
        return "openrouter"
    return None


def is_cloud_model(model: str) -> bool:
    """Return True if the model is served by a cloud provider."""
    return get_provider(model) is not None


def _openrouter_model_id(model: str) -> str:
    """Return the provider-facing ID for an OpenRouter model."""
    prefix = "openrouter/"
    candidate = model.removeprefix(prefix)
    # OpenRouter owns IDs such as "openrouter/auto" itself. Only remove the
    # LiteLLM routing prefix when the remainder is still a provider/model ID.
    if model.startswith(prefix) and "/" in candidate:
        return candidate
    return model


# ---------------------------------------------------------------------------
# Message conversion
# ---------------------------------------------------------------------------


def _to_openai_msgs(messages: Sequence[Message]) -> list[dict[str, Any]]:
    out = []
    for m in messages:
        role = m.role.value if hasattr(m.role, "value") else str(m.role)
        out.append({"role": role, "content": m.content or ""})
    return out


def _to_anthropic_msgs(
    messages: Sequence[Message],
) -> tuple[str, list[dict[str, Any]]]:
    """Return (system_text, chat_messages) in Anthropic format."""
    chat: list[dict[str, Any]] = []
    for m in messages:
        role = m.role.value if hasattr(m.role, "value") else str(m.role)
        if role != "system":
            # Anthropic only allows "user" and "assistant"
            ar = "user" if role != "assistant" else "assistant"
            chat.append({"role": ar, "content": m.content or ""})
    return join_system_messages(messages), chat


def _to_google_contents(messages: Sequence[Message]) -> list[dict[str, Any]]:
    """Convert to Google Gemini content format."""
    contents = []
    for m in messages:
        role = m.role.value if hasattr(m.role, "value") else str(m.role)
        if role == "system":
            # Gemini doesn't have a system role in the contents array;
            # prepend as a user message.
            contents.append({"role": "user", "parts": [{"text": m.content or ""}]})
            contents.append({"role": "model", "parts": [{"text": "Understood."}]})
        elif role == "assistant":
            contents.append({"role": "model", "parts": [{"text": m.content or ""}]})
        else:
            contents.append({"role": "user", "parts": [{"text": m.content or ""}]})
    return contents


def _camel_case(name: str) -> str:
    """The name of a Gemini option in the REST API; the SDK uses snake case."""
    first, *rest = name.split("_")
    return first + "".join(part.capitalize() for part in rest)


def _provider_name(provider: str) -> str:
    spec = provider_spec(provider)
    return spec.name if spec is not None else provider


# ---------------------------------------------------------------------------
# Streaming generators
#
# ``**sampling`` takes the options in ``alp.engine._sampling.SAMPLING_OPTIONS``.
# Each generator sends the ones that the engine sends to the same provider.
# ---------------------------------------------------------------------------


async def _stream_openai(
    model: str,
    messages: Sequence[Message],
    temperature: float,
    max_tokens: int,
    provider: str = "openai",
    base_url: str = "https://api.openai.com/v1",
    api_key_name: str = "OPENAI_API_KEY",
    **sampling: Any,
) -> AsyncIterator[StreamChunk]:
    keys = _load_keys()
    api_key = keys.get(api_key_name, "")
    if not api_key:
        raise ValueError(f"{api_key_name} not set — add it in the Cloud Models tab")

    payload = CloudEngine._chat_request(
        provider,
        messages,
        model=model,
        temperature=temperature,
        max_tokens=max_tokens,
        **sampling,
    )
    # The OpenAI SDK merges ``extra_body`` into the request; so does this.
    payload.update(payload.pop("extra_body", {}))
    payload["stream"] = True

    async with httpx.AsyncClient(timeout=180) as client:
        while True:
            async with client.stream(
                "POST",
                f"{base_url}/chat/completions",
                json=payload,
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                },
            ) as resp:
                if resp.is_client_error:
                    await resp.aread()
                    if _drop_rejected_option(ValueError(resp.text), payload):
                        continue
                resp.raise_for_status()
                name = _provider_name(provider)
                ended = False
                async for line in resp.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    data = line.removeprefix("data:").strip()
                    if data == "[DONE]":
                        ended = True
                        break
                    event = parse_stream_event(data, name, api_key)
                    # The event with the token usage has no choice.
                    choice = (event.get("choices") or [{}])[0]
                    text = (choice.get("delta") or {}).get("content")
                    finish = choice.get("finish_reason")
                    if text:
                        yield StreamChunk(content=text)
                    if finish:
                        ended = True
                        yield StreamChunk(finish_reason=normalize_finish_reason(finish))
                require_stream_end(ended, name)
            return


async def _stream_anthropic(
    model: str,
    messages: Sequence[Message],
    max_tokens: int,
    **sampling: Any,
) -> AsyncIterator[StreamChunk]:
    keys = _load_keys()
    api_key = keys.get("ANTHROPIC_API_KEY", "")
    if not api_key:
        raise ValueError("ANTHROPIC_API_KEY not set — add it in the Cloud Models tab")

    system_text, chat_msgs = _to_anthropic_msgs(messages)
    # No temperature, like the engine: Claude 4.7 and later answer one other
    # than their default with a 400, also in the API version sent below.
    payload: dict[str, Any] = {
        "model": model,
        "messages": chat_msgs,
        "max_tokens": max_tokens,
        "stream": True,
        **take_sampling_options(sampling, _ANTHROPIC_SAMPLING),
    }
    if system_text:
        payload["system"] = system_text

    async with httpx.AsyncClient(timeout=180) as client:
        async with client.stream(
            "POST",
            "https://api.anthropic.com/v1/messages",
            json=payload,
            headers={
                "x-api-key": api_key,
                "anthropic-version": "2023-06-01",
                "Content-Type": "application/json",
            },
        ) as resp:
            resp.raise_for_status()
            name = _provider_name("anthropic")
            ended = False
            async for line in resp.aiter_lines():
                if not line.startswith("data:"):
                    continue
                event = parse_stream_event(line.removeprefix("data:"), name, api_key)
                kind = event.get("type")
                delta = event.get("delta") or {}
                if kind == "content_block_delta" and delta.get("text"):
                    yield StreamChunk(content=delta["text"])
                elif kind == "message_delta" and delta.get("stop_reason"):
                    ended = True
                    yield StreamChunk(
                        finish_reason=normalize_finish_reason(delta["stop_reason"])
                    )
                elif kind == "message_stop":
                    ended = True
            require_stream_end(ended, name)


async def _stream_google(
    model: str,
    messages: Sequence[Message],
    temperature: float,
    max_tokens: int,
    **sampling: Any,
) -> AsyncIterator[StreamChunk]:
    keys = _load_keys()
    api_key = keys.get("GEMINI_API_KEY") or keys.get("GOOGLE_API_KEY", "")
    if not api_key:
        raise ValueError("GEMINI_API_KEY not set — add it in the Cloud Models tab")

    contents = _to_google_contents(messages)
    options = take_sampling_options(sampling, _GOOGLE_SAMPLING)
    payload: dict[str, Any] = {
        "contents": contents,
        "generationConfig": {
            "temperature": temperature,
            "maxOutputTokens": max_tokens,
            **{_camel_case(name): value for name, value in options.items()},
        },
    }

    # The key travels in a header, never the query string: httpx copies the
    # request URL into HTTPStatusError messages, which reach the chat client.
    url = (
        f"https://generativelanguage.googleapis.com/v1beta/models/"
        f"{model}:streamGenerateContent?alt=sse"
    )
    headers = {"x-goog-api-key": api_key}

    async with httpx.AsyncClient(timeout=180) as client:
        async with client.stream("POST", url, json=payload, headers=headers) as resp:
            resp.raise_for_status()
            name = _provider_name("google")
            ended = False
            async for line in resp.aiter_lines():
                if not line.startswith("data:"):
                    continue
                event = parse_stream_event(line.removeprefix("data:"), name, api_key)
                candidate = (event.get("candidates") or [{}])[0]
                for part in (candidate.get("content") or {}).get("parts") or []:
                    if part.get("text"):
                        yield StreamChunk(content=part["text"])
                finish = candidate.get("finishReason")
                # A blocked prompt has a block reason and no candidates.
                if (event.get("promptFeedback") or {}).get("blockReason"):
                    finish = "content_filter"
                if finish:
                    ended = True
                    yield StreamChunk(finish_reason=normalize_finish_reason(finish))
            require_stream_end(ended, name)


# ---------------------------------------------------------------------------
# Local (Ollama) direct streaming — bypasses engine routing entirely
# ---------------------------------------------------------------------------


def _ollama_host() -> str:
    return os.environ.get("OLLAMA_HOST", "http://localhost:11434").rstrip("/")


async def stream_local(
    model: str,
    messages: Sequence[Message],
    temperature: float = 0.7,
    max_tokens: int = 1024,
    **sampling: Any,
) -> AsyncIterator[StreamChunk]:
    """Stream an answer directly from Ollama, bypassing the engine system."""
    payload = {
        "model": model,
        "messages": _to_openai_msgs(messages),
        "stream": True,
        # Disable extended thinking (Qwen3.5 etc.) — when enabled all tokens
        # go into the 'thinking' field and 'content' stays empty.
        "think": False,
        "options": _ollama_request_options(
            kwargs=sampling, temperature=temperature, max_tokens=max_tokens
        ),
    }
    host = _ollama_host()
    async with httpx.AsyncClient(timeout=300) as client:
        async with client.stream("POST", f"{host}/api/chat", json=payload) as resp:
            resp.raise_for_status()
            async for line in resp.aiter_lines():
                event = parse_stream_event(line, "Ollama")
                text = (event.get("message") or {}).get("content")
                if text:
                    yield StreamChunk(content=text)
                if event.get("done"):
                    yield StreamChunk(
                        finish_reason=normalize_finish_reason(event.get("done_reason"))
                    )
                    return
            require_stream_end(False, "Ollama")


async def list_local_models() -> list[str]:
    """Return Ollama model names directly from the Ollama API."""
    host = _ollama_host()
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.get(f"{host}/api/tags")
            resp.raise_for_status()
            data = resp.json()
            return [m["name"] for m in data.get("models", [])]
    except Exception:
        return []


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


async def stream_cloud(
    model: str,
    messages: Sequence[Message],
    temperature: float = 0.7,
    max_tokens: int = 1024,
    **sampling: Any,
) -> AsyncIterator[StreamChunk]:
    """Stream an answer from a cloud provider for the given model."""
    provider = get_provider(model)

    if provider == "openai":
        async for chunk in _stream_openai(
            model, messages, temperature, max_tokens, **sampling
        ):
            yield chunk

    elif provider == "anthropic":
        async for chunk in _stream_anthropic(model, messages, max_tokens, **sampling):
            yield chunk

    elif provider == "google":
        async for chunk in _stream_google(
            model, messages, temperature, max_tokens, **sampling
        ):
            yield chunk

    elif provider == "openrouter":
        keys = _load_keys()
        api_key = keys.get("OPENROUTER_API_KEY", "")
        if not api_key:
            raise ValueError(
                "OPENROUTER_API_KEY not set — add it in the Cloud Models tab"
            )
        async for chunk in _stream_openai(
            _openrouter_model_id(model),
            messages,
            temperature,
            max_tokens,
            provider="openrouter",
            base_url="https://openrouter.ai/api/v1",
            api_key_name="OPENROUTER_API_KEY",
            **sampling,
        ):
            yield chunk

    elif provider == "atlascloud":
        keys = _load_keys()
        api_key = keys.get("ATLASCLOUD_API_KEY", "")
        if not api_key:
            raise ValueError(
                "ATLASCLOUD_API_KEY not set — add it in the Cloud Models tab"
            )
        async for chunk in _stream_openai(
            model.removeprefix("atlascloud/"),
            messages,
            temperature,
            max_tokens,
            provider="atlascloud",
            base_url="https://api.atlascloud.ai/v1",
            api_key_name="ATLASCLOUD_API_KEY",
            **sampling,
        ):
            yield chunk

    elif provider == "minimax":
        keys = _load_keys()
        api_key = keys.get("MINIMAX_API_KEY", "")
        if not api_key:
            raise ValueError("MINIMAX_API_KEY not set — add it in the Cloud Models tab")
        async for chunk in _stream_openai(
            model,
            messages,
            temperature,
            max_tokens,
            provider="minimax",
            base_url="https://api.minimax.io/v1",
            api_key_name="MINIMAX_API_KEY",
            **sampling,
        ):
            yield chunk

    elif provider == "deepseek":
        keys = _load_keys()
        api_key = keys.get("DEEPSEEK_API_KEY", "")
        if not api_key:
            raise ValueError(
                "DEEPSEEK_API_KEY not set — add it in the Cloud Models tab"
            )
        async for chunk in _stream_openai(
            model,
            messages,
            temperature,
            max_tokens,
            provider="deepseek",
            base_url="https://api.deepseek.com/v1",
            api_key_name="DEEPSEEK_API_KEY",
            **sampling,
        ):
            yield chunk

    elif provider == "codex":
        # The engine sends the Responses API no sampling options either.
        client = codex_client_from_env()
        if client is None:
            raise ValueError("OPENAI_CODEX_API_KEY not set")
        async with aclosing(stream_codex(client, messages, model=model)) as chunks:
            async for chunk in chunks:
                yield chunk

    else:
        raise ValueError(f"Unknown cloud provider for model: {model!r}")

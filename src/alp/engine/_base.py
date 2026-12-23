"""Shared engine utilities and re-exports."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import httpx

from alp.core.types import Message, Role
from alp.engine._stubs import InferenceEngine


class EngineConnectionError(Exception):
    """Raised when an engine is unreachable."""


class EngineContextLengthError(EngineConnectionError):
    """The prompt exceeds the served model's maximum context window.

    Subclasses ``EngineConnectionError`` so existing ``except
    EngineConnectionError`` handlers keep catching it, while callers that want a
    distinct, user-facing "conversation too long" message can branch on this type
    (or the ``is_context_length_error`` marker) instead of surfacing a generic
    engine failure.
    """

    is_context_length_error: bool = True


# Substrings that identify an error body as a context-window overflow (vLLM,
# SGLang, and OpenAI-compatible servers phrase this a few different ways).
# Every marker is anchored on "context" on purpose: generic phrases like
# "please reduce" or "too many tokens" also appear in unrelated 400 bodies
# (max_tokens validation, rate limiting, oversized images) and would
# misclassify those as "conversation too long".
CONTEXT_LENGTH_MARKERS = (
    "context length",
    "maximum context",
    "context window",
    "maximum_context",
    "context_length_exceeded",
)


def looks_like_context_length_error(text: str) -> bool:
    """True when *text* reads like a context-window overflow error.

    The single shared heuristic for recognizing vendor context-overflow
    phrasings — used by the engine layer (typing upstream 400s), agent error
    classification, and the server stream bridge, so a new vendor phrasing
    only ever needs to be added here.
    """
    low = (text or "").lower()
    return any(marker in low for marker in CONTEXT_LENGTH_MARKERS)


# What each provider calls the end of an answer, in OpenAI's terms. ALP adds
# "error" for an answer that is not usable. Agents continue an answer that ends
# with "length", so everything that cuts one short belongs there.
_FINISH_REASONS = {
    "stop": "stop",
    "end_turn": "stop",
    "stop_sequence": "stop",
    # Cut short
    "length": "length",
    "max_tokens": "length",
    "max_output_tokens": "length",
    "model_context_window_exceeded": "length",
    "continuation": "length",
    "pause_turn": "length",
    "server_timeout": "length",
    "max_messages": "length",
    "reasoning_deadline_exceeded": "length",
    "steered": "length",
    "insufficient_system_resource": "length",
    "abort": "length",
    "aborted": "length",
    # Tool calls
    "tool_calls": "tool_calls",
    "tool_use": "tool_calls",
    "function_call": "tool_calls",
    # Withheld by the provider
    "content_filter": "content_filter",
    "refusal": "content_filter",
    "safety": "content_filter",
    "recitation": "content_filter",
    "language": "content_filter",
    "blocklist": "content_filter",
    "prohibited_content": "content_filter",
    "spii": "content_filter",
    "model_armor": "content_filter",
    # Not usable
    "error": "error",
    "other": "error",
    "schema_enforcement_failed": "error",
    "malformed_function_call": "error",
    "malformed_response": "error",
    "unexpected_tool_call": "error",
    "too_many_tool_calls": "error",
    "missing_thought_signature": "error",
}


def normalize_finish_reason(reason: Any, *, tool_calls: bool = False) -> str:
    """Translate a provider's finish *reason* to the one OpenAI uses.

    Pass *tool_calls* for a provider that sends whole tool calls but has no
    finish reason of its own for them. A missing or unknown reason is "stop".
    """
    if tool_calls:
        return "tool_calls"
    # Google's SDK returns an enum.
    name = str(getattr(reason, "value", reason) or "stop").lower()
    return _FINISH_REASONS.get(name, "stop")


def join_system_messages(messages: Sequence[Message]) -> str:
    """One system text for providers that take it apart from the conversation."""
    return "\n\n".join(m.text for m in messages if m.role == Role.SYSTEM and m.text)


_REASONING_METADATA_KEYS = ("reasoning_content", "thinking")


def _message_estimated_chars(message: Message) -> int:
    parts = [message.text]
    for key in _REASONING_METADATA_KEYS:
        value = message.metadata.get(key)
        if isinstance(value, str):
            parts.append(value)
    for tc in message.tool_calls or []:
        parts.extend((tc.id, tc.name, tc.arguments))
    if message.tool_call_id:
        parts.append(message.tool_call_id)
    return sum(len(part) for part in parts)


def messages_to_dicts(messages: Sequence[Message]) -> list[dict[str, Any]]:
    """Convert ``Message`` objects to OpenAI-format dicts."""
    out: list[dict[str, Any]] = []
    for m in messages:
        d: dict[str, Any] = {"role": m.role.value, "content": m.content}
        if m.name:
            d["name"] = m.name
        if m.tool_calls:
            d["tool_calls"] = [
                {
                    "id": tc.id,
                    "type": "function",
                    "function": {
                        "name": tc.name,
                        "arguments": tc.arguments,
                    },
                }
                for tc in m.tool_calls
            ]
        if m.tool_call_id:
            d["tool_call_id"] = m.tool_call_id
        # Vision: forward base64 images to the engine. Ollama's /api/chat
        # accepts an "images" array on a message; text messages skip this.
        if getattr(m, "images", None):
            d["images"] = list(m.images)
        out.append(d)
    return out


def tool_call_deltas(tool_calls: Any) -> list[dict[str, Any]] | None:
    """A stream delta's tool calls, from OpenAI SDK objects to dicts."""
    return [
        {
            "index": tc.index,
            "id": tc.id or "",
            "function": {
                "name": (tc.function.name or "") if tc.function else "",
                "arguments": (tc.function.arguments or "") if tc.function else "",
            },
        }
        for tc in tool_calls or []
    ] or None


def json_object_or_raise(resp: httpx.Response, server: str) -> dict[str, Any]:
    """The JSON object in *resp*.

    A proxy or another web service on the same port answers with a page and
    status 200. *server* names the engine and its address in the error.
    """
    try:
        data = resp.json()
    except ValueError:
        data = None
    if not isinstance(data, dict):
        raise EngineConnectionError(
            f"{server} did not answer with JSON. Make sure the address belongs to "
            f"the model server: {resp.text.strip()[:200]!r}"
        )
    return data


def estimate_prompt_tokens(messages: Sequence[Message]) -> int:
    """Estimate full prompt token count from message content.

    Ollama's ``prompt_eval_count`` may report only *newly evaluated*
    tokens when KV-cache hits occur, under-counting the system prompt
    and earlier conversation turns.  This helper provides a
    cache-agnostic estimate so that downstream token / FLOPs / energy
    calculations reflect the true prompt size — matching what a cloud
    provider would count.

    Uses ~4 characters per token (standard BPE average for English) plus
    a small per-message overhead for role markers and separators. Counts
    content, reasoning metadata, tool-call payloads, and tool result IDs
    because all are replayed into later prompt turns when present.
    """
    total_chars = sum(_message_estimated_chars(m) for m in messages)
    # ~4 tokens overhead per message for role markers / separators
    overhead = len(messages) * 4
    return max(1, total_chars // 4 + overhead)


__all__ = [
    "CONTEXT_LENGTH_MARKERS",
    "EngineConnectionError",
    "EngineContextLengthError",
    "InferenceEngine",
    "estimate_prompt_tokens",
    "join_system_messages",
    "json_object_or_raise",
    "looks_like_context_length_error",
    "messages_to_dicts",
    "normalize_finish_reason",
    "tool_call_deltas",
]

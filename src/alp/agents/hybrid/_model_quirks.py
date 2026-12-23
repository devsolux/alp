"""Per-family request quirks for the hybrid paradigm agents.

Cloud providers differ in which sampling parameters they accept and how much
output budget a reasoning model needs before it emits visible text. The
helpers here keep those rules in one place so every agent builds the same
request for the same model.
"""

from __future__ import annotations

from alp.engine.cloud import _ANTHROPIC_UNFORCED_TOOL_PREFIXES

# Models whose API rejects an explicit ``temperature``: callers omit it for any
# model whose name starts with one of these prefixes. The Anthropic SDK's API
# version (2026-10-21) rejects temperature, top_p and top_k on every Claude
# model.
NO_TEMP_PREFIXES: tuple[str, ...] = ("claude-",)

# OpenAI reasoning models take ``max_completion_tokens`` and only the default
# temperature (1.0).
_OPENAI_REASONING_PREFIXES: tuple[str, ...] = ("gpt-5", "gpt-6")

# Gemini models that think before they answer.
_GEMINI_THINKING_PREFIXES: tuple[str, ...] = ("gemini-3", "gemini-4")


def supports_temperature(model: str) -> bool:
    """False when the provider rejects an explicit ``temperature`` for *model*."""
    return not model.startswith(NO_TEMP_PREFIXES)


def supports_forced_tool_choice(model: str) -> bool:
    """False when *model* may only decide by itself whether to call a tool."""
    return not model.startswith(_ANTHROPIC_UNFORCED_TOOL_PREFIXES)


def is_openai_reasoning_model(model: str) -> bool:
    """OpenAI reasoning models need ``max_completion_tokens`` and temperature 1."""
    return model.startswith(_OPENAI_REASONING_PREFIXES)


def is_reasoning_model(model: str) -> bool:
    """Models that spend output tokens on hidden reasoning before the answer.

    With a 4,096-token cap these can run out of budget and return an empty
    answer, so they get a larger default (see ``default_max_output_tokens``).
    """
    # Drop a router prefix such as ``google/`` so OpenRouter IDs match too.
    name = (model or "").lower().rsplit("/", 1)[-1]
    return is_openai_reasoning_model(name) or name.startswith(_GEMINI_THINKING_PREFIXES)


def default_max_output_tokens(model: str) -> int:
    """Default ``max_tokens`` for one cloud call to *model*.

    Reasoning models get a larger budget so their hidden thinking doesn't
    crowd out the answer.
    """
    return 16384 if is_reasoning_model(model) else 4096


__all__ = [
    "NO_TEMP_PREFIXES",
    "default_max_output_tokens",
    "is_openai_reasoning_model",
    "is_reasoning_model",
    "supports_forced_tool_choice",
    "supports_temperature",
]

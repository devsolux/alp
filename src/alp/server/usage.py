"""Token usage summary, with energy and FLOPs estimates for cloud reference models.

ALP reports token counts, never prices. Next to the session's local token
usage, the summary estimates the energy and compute the same tokens would
have taken on a few large cloud models, so the dashboard can compare them.

FLOPs use ``2 * P * T_evaluated`` (KV-cache-aware): only the tokens a model
actually evaluates need compute.
"""

from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field
from typing import Any

# ---------------------------------------------------------------------------
# Cloud reference models for the energy and FLOPs comparison.
# params_b: model size in billions (an estimate; providers don't publish it)
# energy_wh_per_1k_tokens / flops_per_token: published per-token estimates
# ---------------------------------------------------------------------------

CLOUD_REFERENCE_MODELS: dict[str, dict[str, Any]] = {
    "gpt-6.2-sol": {
        "label": "GPT-6.2 Sol",
        "provider": "OpenAI",
        "params_b": 200.0,
        "energy_wh_per_1k_tokens": 0.4,
        "flops_per_token": 3.0e12,
    },
    "claude-fable-5-2": {
        "label": "Claude Fable 5.2",
        "provider": "Anthropic",
        "params_b": 137.0,
        "energy_wh_per_1k_tokens": 0.5,
        "flops_per_token": 4.0e12,
    },
    "gemini-3.1-pro-preview": {
        "label": "Gemini 3.1 Pro",
        "provider": "Google",
        "params_b": 137.0,
        "energy_wh_per_1k_tokens": 0.35,
        "flops_per_token": 2.5e12,
    },
}


@dataclass(slots=True)
class ProviderComparison:
    """Estimated energy and compute of one cloud reference model."""

    provider: str = ""
    label: str = ""
    energy_wh: float = 0.0
    energy_joules: float = 0.0
    flops: float = 0.0


@dataclass(slots=True)
class UsageSummary:
    """Token usage of the session, with the cloud reference comparisons."""

    total_calls: int = 0
    total_prompt_tokens: int = 0
    total_completion_tokens: int = 0
    total_tokens: int = 0
    session_start_ts: float = 0.0
    session_duration_hours: float = 0.0
    per_provider: list[ProviderComparison] = field(default_factory=list)


def compute_usage(
    prompt_tokens: int,
    completion_tokens: int,
    total_calls: int = 0,
    session_start: float = 0.0,
    prompt_tokens_evaluated: int = 0,
) -> UsageSummary:
    """Summarize token usage and estimate the cloud reference comparisons.

    Two prompt token counts are used:

    - ``prompt_tokens`` — full prompt size (system prompt + all history),
      as a cloud provider would count it on every request. Reported as the
      session's prompt tokens.
    - ``prompt_tokens_evaluated`` — actual tokens processed (KV-cache-
      aware). In multi-turn conversations, later turns only evaluate new
      tokens; the system prompt and prior context come from the KV cache.
      Used for the **FLOPs** and **energy** estimates, since these reflect
      actual compute.

    When ``prompt_tokens_evaluated`` is 0, the FLOPs/energy estimate
    counts only ``completion_tokens``. It never falls back to
    ``prompt_tokens``: routes.py sums each turn's full prompt, which
    counts the system prompt N times in an N-turn conversation, so that
    fallback would make the estimates N times too high. Under-estimating
    compute is the conservative choice.
    """
    prompt_tokens_evaluated = max(prompt_tokens_evaluated, 0)
    total_tokens = prompt_tokens + completion_tokens
    total_tokens_evaluated = prompt_tokens_evaluated + completion_tokens

    now = time.time()
    session_duration_hours = (now - session_start) / 3600 if session_start > 0 else 0.0

    providers: list[ProviderComparison] = []
    for key, reference in CLOUD_REFERENCE_MODELS.items():
        # KV-cache-aware FLOPs: 2 * P * T_evaluated
        params = float(reference["params_b"]) * 1e9
        flops = (
            2.0 * params * total_tokens_evaluated if total_tokens_evaluated > 0 else 0.0
        )
        # Derive Wh-per-FLOP from the model's per-token constants:
        #   energy_wh_per_1k_tokens / (1000 * flops_per_token) = Wh per FLOP
        wh_per_flop = float(reference["energy_wh_per_1k_tokens"]) / (
            1000 * float(reference["flops_per_token"])
        )
        energy_wh = flops * wh_per_flop
        providers.append(
            ProviderComparison(
                provider=key,
                label=str(reference["label"]),
                energy_wh=energy_wh,
                energy_joules=energy_wh * 3600,  # 1 Wh = 3600 J
                flops=flops,
            )
        )

    return UsageSummary(
        total_calls=total_calls,
        total_prompt_tokens=prompt_tokens,
        total_completion_tokens=completion_tokens,
        total_tokens=total_tokens,
        session_start_ts=session_start,
        session_duration_hours=session_duration_hours,
        per_provider=providers,
    )


def usage_to_dict(summary: UsageSummary) -> dict[str, Any]:
    """Convert a UsageSummary to a JSON-serializable dict."""
    return asdict(summary)


__all__ = [
    "CLOUD_REFERENCE_MODELS",
    "ProviderComparison",
    "UsageSummary",
    "compute_usage",
    "usage_to_dict",
]

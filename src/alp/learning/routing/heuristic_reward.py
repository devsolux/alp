"""Heuristic reward function — weighted score from latency, tokens, efficiency."""

from __future__ import annotations

from typing import Any

from alp.core.types import RoutingContext
from alp.learning._stubs import RewardFunction


class HeuristicRewardFunction(RewardFunction):
    """Computes a scalar reward based on latency, token usage and efficiency.

    Each component is normalised to ``[0, 1]`` and combined via a weighted sum.
    The token score is ``1 - (prompt_tokens + completion_tokens) / max_tokens``,
    clamped at ``0``: a response that used no tokens scores ``1``, one that used
    ``max_tokens`` or more scores ``0``. With ``max_tokens = 0`` the token score
    is ``0``, as in the Rust ``alp_rust.HeuristicRewardFunction``.
    """

    def __init__(
        self,
        *,
        weight_latency: float = 0.4,
        weight_tokens: float = 0.3,
        weight_efficiency: float = 0.3,
        max_latency: float = 30.0,
        max_tokens: int = 8192,
    ) -> None:
        self.weight_latency = weight_latency
        self.weight_tokens = weight_tokens
        self.weight_efficiency = weight_efficiency
        self.max_latency = max_latency
        self.max_tokens = max_tokens

    def compute(
        self,
        context: RoutingContext,
        model_key: str,
        response: str,
        **kwargs: Any,
    ) -> float:
        latency = kwargs.get("latency_seconds", 0.0)
        prompt_tokens = kwargs.get("prompt_tokens", 0)
        completion_tokens = kwargs.get("completion_tokens", 0)
        total_tokens = prompt_tokens + completion_tokens

        latency_score = max(0.0, 1.0 - latency / self.max_latency)
        token_score = (
            max(0.0, 1.0 - total_tokens / self.max_tokens)
            if self.max_tokens > 0
            else 0.0
        )
        efficiency_score = completion_tokens / total_tokens if total_tokens > 0 else 0.5

        reward = (
            self.weight_latency * latency_score
            + self.weight_tokens * token_score
            + self.weight_efficiency * efficiency_score
        )
        return max(0.0, min(1.0, reward))


__all__ = ["HeuristicRewardFunction"]

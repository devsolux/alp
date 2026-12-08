"""Bounds shared by every run of a team.

The instance limits come from ``[teams]``. A team's settings may lower the
run limits for that team, never raise them: an override above the instance
limit is clamped to it.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass, fields, replace
from typing import Any

logger = logging.getLogger(__name__)

# The limits a team's settings may lower.
TEAM_OVERRIDABLE = (
    "max_depth",
    "max_delegations",
    "max_active_delegations",
    "run_timeout_seconds",
    "run_token_budget",
    "delegation_token_reservation",
)


@dataclass(frozen=True, slots=True)
class TeamLimits:
    max_members: int = 8
    max_depth: int = 2
    max_delegations: int = 12
    max_active_delegations: int = 3
    max_root_runs: int = 2
    run_timeout_seconds: float = 600.0
    run_token_budget: int = 40_000
    delegation_token_reservation: int = 4_000

    @classmethod
    def from_config(cls, config: Any) -> TeamLimits:
        """The instance limits of ``[teams]``; non-positive values keep the
        default (with a warning)."""
        section = getattr(config, "teams", None)
        defaults = cls()
        values: dict[str, Any] = {}
        for item in fields(cls):
            default = getattr(defaults, item.name)
            raw = getattr(section, item.name, default)
            value = _positive(raw, type(default))
            if value is None:
                logger.warning(
                    "[teams] %s must be a positive number; using %s",
                    item.name,
                    default,
                )
                value = default
            values[item.name] = value
        return cls(**values)

    def for_team(self, settings: Mapping[str, Any] | None) -> TeamLimits:
        """These limits, lowered by a team's settings where it sets them."""
        if not settings:
            return self
        changes: dict[str, Any] = {}
        for name in TEAM_OVERRIDABLE:
            if name not in settings:
                continue
            current = getattr(self, name)
            value = _positive(settings[name], type(current))
            if value is not None and value < current:
                changes[name] = value
        return replace(self, **changes) if changes else self

    def to_json(self) -> dict[str, Any]:
        return {item.name: getattr(self, item.name) for item in fields(self)}


def _positive(raw: Any, kind: type) -> int | float | None:
    if isinstance(raw, bool):
        return None
    try:
        value = kind(raw)
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


def check_override(name: str, raw: Any) -> str | None:
    """Why a team setting *name* = *raw* is invalid, or ``None``."""
    if name not in TEAM_OVERRIDABLE:
        return f"Unknown team limit {name!r}."
    kind = type(getattr(TeamLimits(), name))
    if _positive(raw, kind) is None:
        return f"{name} must be a positive number."
    return None


__all__ = ["TEAM_OVERRIDABLE", "TeamLimits", "check_override"]

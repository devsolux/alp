"""Sampling options, from the configuration to the name each provider uses.

Callers pass them to ``generate``/``stream``/``stream_full`` as keyword
arguments named like :data:`SAMPLING_OPTIONS`, next to ``temperature``. Each
engine sends the ones its provider supports and leaves out the rest, because
several providers answer an unknown one with a 400.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from alp.core.config import IntelligenceConfig

#: ``stop`` is a list of strings, the others are numbers.
SAMPLING_OPTIONS = (
    "top_p",
    "top_k",
    "min_p",
    "repetition_penalty",
    "frequency_penalty",
    "presence_penalty",
    "stop",
)


def take_sampling_options(
    kwargs: dict[str, Any], supported: Mapping[str, str]
) -> dict[str, Any]:
    """Move the sampling options out of *kwargs*.

    *supported* maps an option to the provider's name for it. Options that are
    not in it, and options without a value, are dropped.
    """
    options: dict[str, Any] = {}
    for option in SAMPLING_OPTIONS:
        value = kwargs.pop(option, None)
        if value is not None and option in supported:
            options[supported[option]] = value
    return options


def configured_sampling(intelligence: IntelligenceConfig) -> dict[str, Any]:
    """The ``[intelligence]`` sampling options that are set, for an engine.

    An unset one is left out, so that the model's own default applies.
    """
    options: dict[str, Any] = {
        key: value
        for key in ("top_p", "top_k", "repetition_penalty")
        if (value := getattr(intelligence, key)) is not None
    }
    # Only spaces are trimmed: a newline is a common stop string.
    stop = [part.strip(" ") for part in intelligence.stop_sequences.split(",")]
    if stop := [part for part in stop if part]:
        options["stop"] = stop
    return options


__all__ = ["SAMPLING_OPTIONS", "configured_sampling", "take_sampling_options"]

"""Human-readable numbers for CLI and report output."""

from __future__ import annotations

_UNITS = (
    (1_000, "K"),
    (1_000_000, "M"),
    (1_000_000_000, "B"),
    (1_000_000_000_000, "T"),
)


def format_tokens(count: int | float | None) -> str:
    """A token count in short form: ``950``, ``1.2K``, ``12.3K``, ``123K``, ``4.5M``.

    Counts below 1,000 stay exact. Larger counts keep one decimal below 100 of
    their unit and none above it, so a column of counts stays narrow. A count
    that rounds up to 1,000 of a unit moves to the next one (``1M``, not
    ``1000K``). ``None`` and negative values read as ``0``.
    """
    value = max(int(count or 0), 0)
    if value < 1_000:
        return str(value)
    for size, suffix in _UNITS:
        scaled = value / size
        if scaled >= 100:
            text = f"{scaled:.0f}"
        else:
            text = f"{scaled:.1f}".rstrip("0").rstrip(".")
        if float(text) < 1_000 or suffix == _UNITS[-1][1]:
            return f"{text}{suffix}"
    raise AssertionError("unreachable")


def format_token_usage(prompt_tokens: int | None, completion_tokens: int | None) -> str:
    """``"1.2K in · 340 out · 1.5K total"`` for one request or a run."""
    prompt = max(int(prompt_tokens or 0), 0)
    completion = max(int(completion_tokens or 0), 0)
    return (
        f"{format_tokens(prompt)} in · {format_tokens(completion)} out · "
        f"{format_tokens(prompt + completion)} total"
    )


__all__ = ["format_token_usage", "format_tokens"]

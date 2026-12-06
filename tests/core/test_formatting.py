"""Tests for human-readable token counts."""

from __future__ import annotations

import pytest

from alp.core.formatting import format_token_usage, format_tokens


@pytest.mark.parametrize(
    ("count", "expected"),
    [
        (0, "0"),
        (7, "7"),
        (999, "999"),
        (1_000, "1K"),
        (1_234, "1.2K"),
        (12_345, "12.3K"),
        (99_999, "100K"),
        (123_456, "123K"),
        # Rounding up to 1,000 of a unit moves to the next unit.
        (999_499, "999K"),
        (999_950, "1M"),
        (999_999_999, "1B"),
        (1_000_000, "1M"),
        (4_560_000, "4.6M"),
        (2_500_000_000, "2.5B"),
        (3_000_000_000_000, "3T"),
        (4_200_000_000_000_000, "4200T"),
    ],
)
def test_format_tokens(count: int, expected: str) -> None:
    assert format_tokens(count) == expected


@pytest.mark.parametrize("count", [None, -5])
def test_missing_or_negative_counts_read_as_zero(count: int | None) -> None:
    assert format_tokens(count) == "0"


def test_format_token_usage() -> None:
    assert format_token_usage(1_234, 340) == "1.2K in · 340 out · 1.6K total"
    assert format_token_usage(None, None) == "0 in · 0 out · 0 total"

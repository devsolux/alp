"""Tests for splitting long channel messages."""

from __future__ import annotations

import pytest

from alp.channels._split import split_message


@pytest.mark.parametrize("content", ["", " ", "\n\t"])
def test_blank_text_has_no_parts(content):
    assert split_message(content, 10) == []


def test_text_that_fits_is_unchanged():
    content = "a\tb\n\n  c  "
    assert split_message(content, len(content)) == [content]


def test_long_text_is_broken_between_words():
    assert split_message("one two three\nfour", 9) == ["one two", "three", "four"]


def test_a_word_over_the_limit_is_broken():
    parts = split_message("x" * 25, 10)
    assert parts == ["x" * 10, "x" * 10, "x" * 5]

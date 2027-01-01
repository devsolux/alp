"""Tests for alp.core.text."""

from __future__ import annotations

from alp.core.text import replace_lone_surrogates


def test_replaces_lone_surrogates_at_every_depth():
    half = "x\ud800y\udcff"
    clean = "x\ufffdy\ufffd"
    value = {half: [half, (half, {"deep": half})], "count": 3, "none": None}
    assert replace_lone_surrogates(half) == clean
    assert replace_lone_surrogates(value) == {
        clean: [clean, (clean, {"deep": clean})],
        "count": 3,
        "none": None,
    }


def test_keeps_valid_text_and_other_objects():
    marker = object()
    assert replace_lone_surrogates("caf\u00e9 \U0001f600") == "caf\u00e9 \U0001f600"
    assert replace_lone_surrogates(marker) is marker

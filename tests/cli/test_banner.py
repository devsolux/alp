from __future__ import annotations

from alp.cli._banner import _TAGLINE, _WORDMARK, print_banner


def test_banner_prints_the_wordmark_then_the_tagline(capsys):
    print_banner()

    lines = [line.rstrip() for line in capsys.readouterr().out.splitlines()]
    height = len(_WORDMARK)
    assert lines[:height] == [line.rstrip() for line in _WORDMARK]
    assert lines[height] == "Local-first AI agents"


def test_banner_tagline_fits_under_the_wordmark():
    widths = {len(line) for line in _WORDMARK}

    assert len(widths) == 1
    assert len(_TAGLINE) <= widths.pop()


def test_quiet_banner_prints_nothing(capsys):
    print_banner(quiet=True)

    assert capsys.readouterr().out == ""

"""Tests for the chat background-work status line."""

from __future__ import annotations

from pathlib import Path

from alp.cli import _bg_state
from alp.cli._chat_status import render_background_status


def test_status_empty_when_all_ready(tmp_alp_home: Path, write_model_marker) -> None:
    (tmp_alp_home / ".state" / "extension-built").write_text("")
    write_model_marker("qwen3.5:9b", "ready")
    s = _bg_state.get_status()
    line = render_background_status(s)
    assert line == ""


def test_status_shows_rust_building(tmp_alp_home: Path) -> None:
    """Pending rust ext (no marker file) is shown as 'building'."""
    s = _bg_state.get_status()  # all pending
    line = render_background_status(s)
    assert "Rust extension" in line
    assert "building" in line.lower()


def test_status_shows_model_downloading(tmp_alp_home: Path, write_model_marker) -> None:
    (tmp_alp_home / ".state" / "extension-built").write_text("")
    write_model_marker("qwen3.5:9b", "downloading")
    s = _bg_state.get_status()
    line = render_background_status(s)
    assert "qwen3.5:9b" in line
    assert "downloading" in line.lower()


def test_status_shows_failed_in_dim_warning(tmp_alp_home: Path) -> None:
    (tmp_alp_home / ".state" / "extension-failed").write_text("error tail")
    s = _bg_state.get_status()
    line = render_background_status(s)
    assert "failed" in line.lower()
    assert "doctor" in line.lower()

"""``alp ask --screen`` leaves no picture of the screen behind."""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from alp.cli import _screen


class _Shot:
    """Stands in for ``mss.mss()``."""

    def __init__(self, data: bytes | None) -> None:
        self._data = data

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> None:
        return None

    def shot(self, *, mon: int, output: str) -> None:
        if self._data is None:
            raise OSError("no display")
        Path(output).write_bytes(self._data)


@pytest.fixture
def temp_folder(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(sys, "platform", "linux")
    return tmp_path


def test_the_picture_is_gone_after_a_capture(temp_folder: Path, monkeypatch) -> None:
    monkeypatch.setitem(
        sys.modules, "mss", SimpleNamespace(mss=lambda: _Shot(b"png data"))
    )
    assert _screen.capture_screen_png() == b"png data"
    assert list(temp_folder.iterdir()) == []


def test_a_failed_capture_leaves_no_file(temp_folder: Path, monkeypatch) -> None:
    monkeypatch.setitem(sys.modules, "mss", SimpleNamespace(mss=lambda: _Shot(None)))
    with pytest.raises(OSError, match="no display"):
        _screen.capture_screen_png()
    assert list(temp_folder.iterdir()) == []


def test_a_failed_windows_capture_leaves_no_file(
    temp_folder: Path, monkeypatch
) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(
        _screen.subprocess,
        "run",
        lambda *a, **k: SimpleNamespace(returncode=1, stderr="denied"),
    )
    with pytest.raises(RuntimeError, match="denied"):
        _screen.capture_screen_png()
    assert list(temp_folder.iterdir()) == []

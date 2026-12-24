"""scripts/ci/lib.sh packs this repository and nothing around it."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
LIB = ROOT / "scripts/ci/lib.sh"


def _source(shell: str, lib: Path, cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [shell, "-c", f'. "{lib}"; printf "root=%s" "$ROOT"'],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )


def test_bash_finds_the_repository(tmp_path: Path) -> None:
    result = _source("bash", LIB, tmp_path)
    assert result.stdout == f"root={ROOT}", result.stderr


@pytest.mark.skipif(shutil.which("zsh") is None, reason="needs zsh")
def test_another_shell_is_refused() -> None:
    """zsh has no BASH_SOURCE. ROOT was the folder two levels up, and source_tar packed
    everything in it."""
    result = _source("zsh", LIB, ROOT)
    assert result.returncode != 0
    assert "root=" not in result.stdout

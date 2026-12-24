"""One source for the version, and every copy of it."""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest
import version

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def copy(tmp_path: Path, monkeypatch) -> Path:
    """Every file with the version, in a folder of its own."""
    for path in (*version.COPIES, *version.LOCKFILES):
        target = tmp_path / path
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / path, target)
    monkeypatch.setattr(version, "ROOT", tmp_path)
    return tmp_path


def test_every_file_of_this_repository_has_the_same_version(capsys):
    assert version.main(["check"]) == 0


def test_no_package_of_this_repository_is_forgotten():
    """A manifest with the version of the app belongs to COPIES, or it stays behind."""
    manifests = subprocess.run(
        ["git", "ls-files", "*Cargo.toml", "*pyproject.toml", "*package.json"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    current = re.escape(version.common_version())
    line = re.compile(rf'^\s*"?version"?\s*[=:]\s*"{current}"', re.MULTILINE)
    found = {path for path in manifests if line.search((ROOT / path).read_text())}
    assert found and found <= set(version.COPIES)


@pytest.mark.parametrize("path", version.COPIES)
def test_one_file_with_another_version_is_named(copy: Path, capsys, path: str):
    file = copy / path
    text = file.read_text()
    match = version.COPIES[path].search(text)
    file.write_text(text[: match.start(1)] + "9.9.9" + text[match.end(1) :])
    assert version.main(["check"]) == 1
    assert version.SOURCE in (error := capsys.readouterr().err)
    assert path in error


def test_a_lockfile_with_another_version_is_named(copy: Path, capsys):
    lock = copy / "frontend/package-lock.json"
    current = version.common_version()
    lock.write_text(
        lock.read_text().replace(f'"version": "{current}"', '"version": "9.9.9"', 2)
    )
    assert version.main(["check"]) == 1
    assert "frontend/package-lock.json" in capsys.readouterr().err


def test_set_writes_every_copy_and_lets_the_tools_write_the_lockfiles(
    copy: Path, monkeypatch
):
    commands = []
    monkeypatch.setattr(
        subprocess, "run", lambda command, **_: commands.append(command)
    )
    monkeypatch.setattr(version, "common_version", lambda: "7.8.9")
    version.set_version("7.8.9")
    for path, pattern in version.COPIES.items():
        assert pattern.search((copy / path).read_text())[1] == "7.8.9", path
    assert commands == [command for _, command in version.LOCKFILES.values()]


@pytest.mark.parametrize(
    "wrong", ["1.2", "v1.2.3", "01.2.3", "1.2.3-rc.1", "1.2.3+4", "", "1.2.3\n"]
)
def test_only_three_plain_numbers_are_a_version(copy: Path, capsys, wrong: str):
    before = (copy / version.SOURCE).read_text()
    assert version.main(["set", wrong]) == 1
    assert (copy / version.SOURCE).read_text() == before

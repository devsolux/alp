"""The one list of release files: the workflow and the acceptance use this script."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

import files
import pytest

VERSION = "1.2.3"
EXPECTED = {
    "ALP-1.2.3-linux-x86_64.AppImage",
    "ALP-1.2.3-linux-aarch64.AppImage",
    "ALP-1.2.3-macos-aarch64.app.tar.gz",
    "ALP-1.2.3-macos-aarch64.dmg",
    "ALP-1.2.3-macos-x86_64.app.tar.gz",
    "ALP-1.2.3-macos-x86_64.dmg",
    "ALP-1.2.3-windows-x64.exe",
    "ALP-1.2.3-windows-arm64.exe",
}


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    built = tmp_path / "release"
    built.mkdir()
    for name in files.names(VERSION):
        (built / name).write_bytes(name.encode())
    return built


def test_a_release_has_exactly_these_files():
    assert set(files.names(VERSION)) == EXPECTED
    assert set(files.signed_names(VERSION)) == {
        name + suffix
        for name in (*EXPECTED, "SHA256SUMS")
        for suffix in ("", ".sigstore.json")
    }
    assert all(re.fullmatch(r"[A-Za-z0-9._-]+", name) for name in EXPECTED)


def test_a_complete_folder_gets_checksums(folder: Path, capsys):
    assert files.main(["checksums", str(folder), VERSION]) == 0
    lines = (folder / "SHA256SUMS").read_text().splitlines()
    assert sorted(line[66:] for line in lines) == sorted(EXPECTED)
    for line in lines:
        digest, name = line.split("  ")
        assert digest == hashlib.sha256((folder / name).read_bytes()).hexdigest()


def test_a_signed_release_is_complete_only_with_every_bundle(folder: Path, capsys):
    files.main(["checksums", str(folder), VERSION])
    for name in (*EXPECTED, "SHA256SUMS"):
        (folder / f"{name}.sigstore.json").write_text("{}")
    assert files.main(["signed", str(folder), VERSION]) == 0
    (folder / "SHA256SUMS.sigstore.json").unlink()
    assert files.main(["signed", str(folder), VERSION]) == 1
    assert "missing: SHA256SUMS.sigstore.json" in capsys.readouterr().out


def test_a_missing_file_is_refused(folder: Path, capsys):
    (folder / "ALP-1.2.3-macos-x86_64.dmg").unlink()
    assert files.main(["checksums", str(folder), VERSION]) == 1
    assert "::error::missing: ALP-1.2.3-macos-x86_64.dmg" in capsys.readouterr().out
    assert not (folder / "SHA256SUMS").exists()


@pytest.mark.parametrize(
    "extra",
    [
        "ALP-1.2.3-linux-x86_64.deb",
        "ALP-1.2.3-windows-x64.msi",
        "ALP-1.2.3-macos-universal.dmg",
        "ALP-1.2.3-windows-x64.exe.sig",
        "latest.json",
        ".DS_Store",
    ],
)
def test_an_additional_file_is_refused(folder: Path, capsys, extra: str):
    (folder / extra).write_text("x")
    assert files.main(["checksums", str(folder), VERSION]) == 1
    assert f"::error::not part of a release: {extra}" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("right", "wrong"),
    [
        ("ALP-1.2.3-windows-x64.exe", "ALP_1.2.3_x64-setup.exe"),
        ("ALP-1.2.3-linux-x86_64.AppImage", "ALP-1.2.3-linux-amd64.AppImage"),
        ("ALP-1.2.3-linux-aarch64.AppImage", "ALP-1.2.4-linux-aarch64.AppImage"),
    ],
)
def test_a_wrong_name_is_refused(folder: Path, capsys, right: str, wrong: str):
    (folder / right).rename(folder / wrong)
    assert files.main(["check", str(folder), VERSION]) == 1
    out = capsys.readouterr().out
    assert f"missing: {right}" in out
    assert f"not part of a release: {wrong}" in out


def test_an_empty_file_and_a_link_are_refused(folder: Path, capsys):
    (folder / "ALP-1.2.3-windows-x64.exe").write_bytes(b"")
    link = folder / "ALP-1.2.3-windows-arm64.exe"
    link.unlink()
    link.symlink_to(folder / "ALP-1.2.3-windows-x64.exe")
    assert files.main(["check", str(folder), VERSION]) == 1
    out = capsys.readouterr().out
    assert "empty: ALP-1.2.3-windows-x64.exe" in out
    assert "not a file: ALP-1.2.3-windows-arm64.exe" in out


def test_one_target_delivers_only_its_own_files(folder: Path, tmp_path: Path, capsys):
    one = tmp_path / "one"
    one.mkdir()
    for name in files.names(VERSION, "macos-aarch64"):
        (folder / name).rename(one / name)
    assert files.main(["check", str(one), VERSION, "macos-aarch64"]) == 0
    assert files.main(["check", str(one), VERSION, "macos-x86_64"]) == 1

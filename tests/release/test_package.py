"""SoluxHub refuses these packages, so the build has to refuse them first."""

from __future__ import annotations

import io
import plistlib
import struct
import tarfile
from pathlib import Path

import package
import pytest

INFO = {
    "CFBundleIdentifier": "com.devsolux.alp",
    "CFBundleShortVersionString": "1.2.3",
    "LSMinimumSystemVersion": "10.15",
}


def program(arch: str = "aarch64", size: int = 64) -> bytes:
    return struct.pack("<II", package.MACH_O_64, package.CPU[arch]).ljust(size, b"\1")


def archive(tmp_path: Path, extra: list | None = None, info: dict | None = None):
    """A small app; ``extra`` adds (name, content or link target) to it."""
    path = tmp_path / "ALP.app.tar.gz"
    with tarfile.open(path, "w:gz") as tar:

        def add(name: str, content: bytes | str | None):
            member = tarfile.TarInfo(name)
            if content is None:
                member.type = tarfile.DIRTYPE
                tar.addfile(member)
            elif isinstance(content, str):
                member.type, member.linkname = tarfile.SYMTYPE, content
                tar.addfile(member)
            else:
                member.size = len(content)
                tar.addfile(member, io.BytesIO(content))

        add("ALP.app", None)
        add("ALP.app/Contents/Info.plist", plistlib.dumps({**INFO, **(info or {})}))
        add("ALP.app/Contents/MacOS/alp-desktop", program())
        for name, content in extra or []:
            add(name, content)
    return path


def test_a_good_mac_archive_passes(tmp_path: Path):
    link = [("ALP.app/Contents/Current", "MacOS/alp-desktop")]
    assert package.mac(archive(tmp_path, link), "1.2.3", "aarch64") == []


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        ([("README.md", b"x")], "README.md is outside ALP.app"),
        ([("ALP.app/../../x", b"x")], "is outside ALP.app"),
        ([("ALP.app/Contents/._Info.plist", b"x")], "is a hidden macOS file"),
        ([("ALP.app/Contents/INFO.plist", b"x")], "only in its case"),
        ([("ALP.app/link", "/etc/passwd")], "leaves the app"),
        ([("ALP.app/link", "../other")], "leaves the app"),
        ([("ALP.app/Contents/MacOS/tool", program("x86_64"))], "not built for aarch64"),
        (
            [("ALP.app/Contents/MacOS/tool", bytes.fromhex("cafebabe00000002"))],
            "is a universal binary",
        ),
        ([("ALP.app/big", bytes(20_000_000))], "too much for its size"),
    ],
)
def test_a_bad_mac_archive_is_refused(tmp_path: Path, extra: list, message: str):
    found = package.mac(archive(tmp_path, extra), "1.2.3", "aarch64")
    assert len(found) == 1
    assert message in found[0]


@pytest.mark.parametrize(
    ("info", "message"),
    [
        ({"CFBundleIdentifier": "com.example"}, "the bundle ID is com.example"),
        ({"CFBundleShortVersionString": "1.2.4"}, "the version is 1.2.4, not 1.2.3"),
        ({"LSMinimumSystemVersion": "15.0"}, "is 15.0, not 14.4 or lower"),
        ({"LSMinimumSystemVersion": ""}, "is missing, not 14.4 or lower"),
    ],
)
def test_a_bad_info_plist_is_refused(tmp_path: Path, info: dict, message: str):
    (found,) = package.mac(archive(tmp_path, info=info), "1.2.3", "aarch64")
    assert message in found


def appimage(
    tmp_path: Path, *, machine=183, interpreter=False, update=b"", kind=b"AI\2"
) -> Path:
    """The parts of an AppImage's ELF header that the check reads."""
    names = b"\0.shstrtab\0.upd_info\0"
    header_size, program_size, section_size = 64, 56, 64
    info = update.ljust(32, b"\0")
    names_at = header_size + program_size
    info_at = names_at + len(names)
    sections_at = info_at + len(info)
    ident = b"\x7fELF\2\1\1\0" + kind + bytes(5)
    header = ident + struct.pack(
        "<HHIQQQIHHHHHH",
        *(2, machine, 1, 0, header_size, sections_at, 0),
        *(header_size, program_size, 1, section_size, 3, 1),
    )
    segment = struct.pack("<I", package.PT_INTERP if interpreter else 1)
    sections = [
        (0, 0, 0, 0, 0, 0),
        (1, 3, 0, 0, names_at, len(names)),
        (11, 1, 0, 0, info_at, len(info)),
    ]
    table = b"".join(
        struct.pack("<IIQQQQ", *section).ljust(section_size, b"\0")
        for section in sections
    )
    path = tmp_path / "ALP.AppImage"
    path.write_bytes(header + segment.ljust(program_size, b"\0") + names + info + table)
    return path


def test_a_good_appimage_passes(tmp_path: Path):
    assert package.linux(appimage(tmp_path), "aarch64") == []


@pytest.mark.parametrize(
    ("options", "message"),
    [
        ({"machine": 62}, "is not built for aarch64"),
        ({"interpreter": True}, "which needs libfuse2"),
        ({"update": b"gh-releases-zsync|devsolux"}, "contains update information"),
        ({"kind": b"AI\1"}, "is not a type 2 AppImage"),
    ],
)
def test_a_bad_appimage_is_refused(tmp_path: Path, options: dict, message: str):
    (found,) = package.linux(appimage(tmp_path, **options), "aarch64")
    assert message in found


def test_a_file_that_is_no_program_is_refused(tmp_path: Path, capsys):
    file = tmp_path / "ALP-1.2.3-linux-aarch64.AppImage"
    file.write_bytes(b"<!doctype html>")
    assert package.main(["linux", str(file), "aarch64"]) == 1
    assert "::error::ALP-1.2.3-linux-aarch64.AppImage: " in capsys.readouterr().out


def test_the_windows_installer_needs_no_administrator(tmp_path: Path):
    file = tmp_path / "ALP.exe"
    file.write_bytes(b'MZ...<requestedExecutionLevel level="asInvoker"/>')
    assert package.windows(file) == []
    file.write_bytes(b'MZ...<requestedExecutionLevel level="requireAdministrator"/>')
    assert package.windows(file) == ["asks for administrator rights"]

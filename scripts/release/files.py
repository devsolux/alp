"""The files of a release, and the one check that a folder holds exactly them.

    files.py names VERSION [TARGET]
        print the names, all of them or those of one target
    files.py check FOLDER VERSION [TARGET]
        fail unless the folder holds exactly these files
    files.py checksums FOLDER VERSION
        check, then write SHA256SUMS
    files.py signed FOLDER VERSION
        fail unless the folder is a complete signed release

SoluxHub finds a package by its name, so the names below never change. A missing, an
additional and a wrongly named file all fail.
"""

from __future__ import annotations

import hashlib
import sys
from pathlib import Path

APP_NAME = "ALP"
APP_ID = "com.devsolux.alp"
CHECKSUMS = "SHA256SUMS"
BUNDLE = ".sigstore.json"

# Target -> the extensions of its files.
TARGETS = {
    "linux-x86_64": ("AppImage",),
    "linux-aarch64": ("AppImage",),
    "macos-aarch64": ("app.tar.gz", "dmg"),
    "macos-x86_64": ("app.tar.gz", "dmg"),
    "windows-x64": ("exe",),
    "windows-arm64": ("exe",),
}


def names(version: str, target: str | None = None) -> list[str]:
    """The files the builds deliver, without SHA256SUMS and the signatures."""
    if target is not None and target not in TARGETS:
        raise ValueError(f"unknown target {target!r}; known: {', '.join(TARGETS)}")
    return [
        f"{APP_NAME}-{version}-{name}.{extension}"
        for name, extensions in TARGETS.items()
        for extension in extensions
        if target in (None, name)
    ]


def signed_names(version: str) -> list[str]:
    """Every file of a published release."""
    files = [*names(version), CHECKSUMS]
    return [*files, *(file + BUNDLE for file in files)]


def problems(folder: Path, expected: list[str]) -> list[str]:
    """What keeps ``folder`` from holding exactly ``expected``."""
    if not folder.is_dir():
        return [f"{folder} is not a folder"]
    found = {entry.name: entry for entry in folder.iterdir()}
    listed = [f"missing: {name}" for name in expected if name not in found]
    listed += [
        f"not part of a release: {name}" for name in sorted(found.keys() - expected)
    ]
    for name in expected:
        entry = found.get(name)
        if entry is None:
            continue
        if entry.is_symlink() or not entry.is_file():
            listed.append(f"not a file: {name}")
        elif entry.stat().st_size == 0:
            listed.append(f"empty: {name}")
    return listed


def digest(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def write_checksums(folder: Path, version: str) -> None:
    """SHA256SUMS in the format of sha256sum, each file once, sorted by name."""
    lines = [f"{digest(folder / name)}  {name}\n" for name in sorted(names(version))]
    (folder / CHECKSUMS).write_text("".join(lines), encoding="utf-8", newline="\n")


def main(argv: list[str]) -> int:
    match argv:
        case ["names", version, *target] if len(target) < 2:
            print("\n".join(names(version, *target)))
            return 0
        case ["check", folder, version, *target] if len(target) < 2:
            expected = names(version, *target)
        case ["checksums", folder, version]:
            expected = names(version)
        case ["signed", folder, version]:
            expected = signed_names(version)
        case _:
            print(__doc__, file=sys.stderr)
            return 2
    listed = problems(Path(folder), expected)
    for problem in listed:
        print(f"::error::{problem}")
    if listed:
        return 1
    if argv[0] == "checksums":
        write_checksums(Path(folder), version)
    print(f"{folder}: exactly the {len(expected)} expected files")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

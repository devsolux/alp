"""The version of a release: one source, every copy, and a command that sets them all.

    version.py check          fail unless every file names the same version
    version.py print          print that version alone
    version.py set X.Y.Z      write it into every file and refresh the lockfiles

The source is ``frontend/src-tauri/tauri.conf.json``: SoluxHub reads this number out of
the installed app. The Python package takes its version from the git tag (hatch-vcs),
and every other file in ``COPIES`` repeats the source.

Standard library only: it runs outside the project venv and on the release runners.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SOURCE = "frontend/src-tauri/tauri.conf.json"
# Three numbers without leading zeros and without a suffix.
RELEASE = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")

# Hand-written copies: the file, and the pattern whose group 1 is the version. The
# standard library cannot write TOML, and mkdocs.yml has Python tags (!!python/name), so
# they are all read and written by pattern.
COPIES = {
    SOURCE: re.compile(r'^  "version": "([^"]+)"', re.MULTILINE),
    "frontend/package.json": re.compile(r'^  "version": "([^"]+)"', re.MULTILINE),
    "frontend/src-tauri/Cargo.toml": re.compile(
        r'^\[package\]\n(?:[^\[].*\n)*?version = "([^"]+)"', re.MULTILINE
    ),
    "rust/Cargo.toml": re.compile(
        r'^\[workspace\.package\]\n(?:[^\[].*\n)*?version = "([^"]+)"', re.MULTILINE
    ),
    "rust/crates/alp-python/pyproject.toml": re.compile(
        r'^\[project\]\n(?:[^\[].*\n)*?version = "([^"]+)"', re.MULTILINE
    ),
    "pyproject.toml": re.compile(r'^fallback_version = "([^"]+)"', re.MULTILINE),
    "server.json": re.compile(r'^  "version": "([^"]+)"', re.MULTILINE),
    "mkdocs.yml": re.compile(
        r"^extra:\n(?:[ #].*\n|\n)*?  version:\n    default: v(\S+)[ \t]*$",
        re.MULTILINE,
    ),
}

# Lockfiles repeat the version of the packages in this repository. Only their own tools
# write them.
LOCKFILES = {
    "rust/Cargo.lock": ("rust", ["cargo", "update", "--workspace"]),
    "frontend/src-tauri/Cargo.lock": (
        "frontend/src-tauri",
        ["cargo", "update", "--workspace"],
    ),
    "frontend/package-lock.json": (
        "frontend",
        ["npm", "install", "--package-lock-only", "--ignore-scripts"],
    ),
    "uv.lock": (".", ["uv", "lock"]),
}


class VersionError(ValueError):
    """A file has no version where one belongs, or the files disagree."""


def _locked(path: str) -> str:
    """The version a lockfile records for the packages of this repository."""
    if path.endswith(".json"):
        lock = json.loads((ROOT / path).read_text(encoding="utf-8"))
        found = {lock["version"], lock["packages"][""]["version"]}
    else:
        with (ROOT / path).open("rb") as handle:
            packages = tomllib.load(handle)["package"]
        # Cargo gives a workspace member no source, uv a local package a directory. The
        # Python package itself has no version in uv.lock: git supplies it.
        found = {
            package["version"]
            for package in packages
            if package["name"].startswith("alp")
            and "version" in package
            and ("source" not in package or "directory" in package["source"])
        }
    if len(found) != 1:
        raise VersionError(f"{path}: expected one version, found {sorted(found)}")
    return found.pop()


def read_versions() -> dict[str, str]:
    """The version in each file, keyed by its path."""
    versions = {}
    for path, pattern in COPIES.items():
        match = pattern.search((ROOT / path).read_text(encoding="utf-8"))
        if not match:
            raise VersionError(f"{path}: no version found")
        versions[path] = match[1]
    for path in LOCKFILES:
        versions[path] = _locked(path)
    return versions


def common_version() -> str:
    """The version every file agrees on."""
    versions = read_versions()
    version = versions[SOURCE]
    others = {path: found for path, found in versions.items() if found != version}
    if others:
        lines = [f"  {found:<12} {path}" for path, found in others.items()]
        raise VersionError(
            f"these files do not have the version {version} of {SOURCE}:\n"
            + "\n".join(lines)
        )
    if not RELEASE.fullmatch(version):
        raise VersionError(
            f"{version!r} is not MAJOR.MINOR.PATCH without leading zeros"
        )
    return version


def set_version(version: str) -> None:
    if not RELEASE.fullmatch(version):
        raise VersionError(
            f"{version!r} is not MAJOR.MINOR.PATCH without leading zeros"
        )
    for path, pattern in COPIES.items():
        file = ROOT / path
        text = file.read_text(encoding="utf-8")
        match = pattern.search(text)
        if not match:
            raise VersionError(f"{path}: no version found")
        file.write_text(
            text[: match.start(1)] + version + text[match.end(1) :], encoding="utf-8"
        )
    for path, (folder, command) in LOCKFILES.items():
        print(f"{path}: {' '.join(command)}")
        subprocess.run(command, cwd=ROOT / folder, check=True)
    print(f"every file has version {common_version()}")


def main(argv: list[str]) -> int:
    try:
        match argv:
            case ["check"]:
                print(f"every file has version {common_version()}")
            case ["print"]:
                print(common_version())
            case ["set", version]:
                set_version(version)
            case _:
                print(__doc__, file=sys.stderr)
                return 2
    except (OSError, KeyError, ValueError, subprocess.CalledProcessError) as error:
        print(f"version: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

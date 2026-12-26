"""What GitHub already published.

    releases.py mac-app ARCH
        tag and file of the newest stable release with a Mac app for ARCH (aarch64 or
        x86_64), separated by a space; nothing if there is none

``GITHUB_REPOSITORY`` names the repository, and gh needs ``GH_TOKEN``. A release counts
when it is published and not a pre-release, also with a prefix before its version tag or
with other file names: a new version must be higher than all of them, and its Mac app
must not be signed more weakly. Without any release there is nothing to compare.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys

TAG = re.compile(r"(?:^|-)v([0-9]+)\.([0-9]+)\.([0-9]+)$")
Version = tuple[int, int, int]


class ReleaseError(RuntimeError):
    """GitHub did not answer, so nothing is known about the published releases."""


def parse(text: str) -> Version:
    major, minor, patch = text.split(".")
    return int(major), int(minor), int(patch)


def stable_releases(repository: str) -> list[tuple[Version, str, list[str]]]:
    """Version, tag and file names of every published stable release, newest first."""
    command = ["gh", "api", "--paginate", "--slurp"]
    result = subprocess.run(
        [*command, f"repos/{repository}/releases?per_page=100"],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise ReleaseError(f"cannot list the releases: {result.stderr.strip()}")
    releases = []
    for page in json.loads(result.stdout):
        for release in page:
            tag = TAG.search(release["tag_name"])
            if tag and not release["draft"] and not release["prerelease"]:
                version = (int(tag[1]), int(tag[2]), int(tag[3]))
                files = [asset["name"] for asset in release["assets"]]
                releases.append((version, release["tag_name"], files))
    return sorted(releases, reverse=True)


def mac_app(files: list[str], arch: str) -> str | None:
    """The best file with a Mac app for ``arch``: its own before a universal one, and
    the archive before the disk image."""
    aliases = {"aarch64": ("aarch64", "arm64"), "x86_64": ("x86_64", "x64")}[arch]
    for names in (aliases, ("universal",)):
        for extension in (".app.tar.gz", ".dmg"):
            for file in sorted(files):
                if file.endswith(extension) and any(name in file for name in names):
                    return file
    return None


def main(argv: list[str]) -> int:
    if len(argv) != 2 or argv[0] != "mac-app" or argv[1] not in ("aarch64", "x86_64"):
        print(__doc__, file=sys.stderr)
        return 2
    try:
        releases = stable_releases(os.environ["GITHUB_REPOSITORY"])
    except ReleaseError as error:
        print(f"::error::{error}", file=sys.stderr)
        return 1
    for _, tag, files in releases:
        file = mac_app(files, argv[1])
        if file:
            print(tag, file)
            break
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

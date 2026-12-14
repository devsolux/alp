"""Fail unless every hand-written version field names the same release.

The Python version comes from git tags (hatch-vcs). The manifests below carry the
release line by hand, and AGENTS.md requires them to move together:

- ``fallback_version`` in ``pyproject.toml``
- ``[workspace.package] version`` in ``rust/Cargo.toml``
- ``[package] version`` in ``frontend/src-tauri/Cargo.toml``
- ``version`` in ``frontend/package.json``
- ``version`` in ``frontend/src-tauri/tauri.conf.json``
- ``extra.version.default`` in ``mkdocs.yml``, the docs site's ``vX.Y.Z`` badge
- ``version`` in ``server.json``, the MCP registry descriptor

``--print`` prints the shared version alone (``make github-release`` tags it).
Standard library only: the Makefile runs it outside the project venv.
"""

from __future__ import annotations

import json
import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RELEASE = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+$")
# mkdocs.yml holds Python tags (!!python/name), so the badge is read by pattern rather
# than parsed: `extra:` at the top level, then its `version:` mapping's `default:` key.
DOCS_BADGE = re.compile(
    r"^extra:\n(?:[ #].*\n|\n)*?  version:\n    default: v(\S+)[ \t]*$", re.MULTILINE
)


def _toml(path: str) -> dict:
    with (ROOT / path).open("rb") as handle:
        return tomllib.load(handle)


def _json(path: str) -> dict:
    return json.loads((ROOT / path).read_text(encoding="utf-8"))


def _docs_badge() -> str:
    match = DOCS_BADGE.search((ROOT / "mkdocs.yml").read_text(encoding="utf-8"))
    if not match:
        raise KeyError("mkdocs.yml extra.version.default (vX.Y.Z)")
    return match[1]


def read_versions() -> dict[str, str]:
    """Each manifest's version, keyed by where it lives."""
    hatch = _toml("pyproject.toml")["tool"]["hatch"]["version"]["raw-options"]
    return {
        "pyproject.toml fallback_version": hatch["fallback_version"],
        "rust/Cargo.toml": _toml("rust/Cargo.toml")["workspace"]["package"]["version"],
        "frontend/src-tauri/Cargo.toml": _toml("frontend/src-tauri/Cargo.toml")[
            "package"
        ]["version"],
        "frontend/package.json": _json("frontend/package.json")["version"],
        "frontend/src-tauri/tauri.conf.json": _json(
            "frontend/src-tauri/tauri.conf.json"
        )["version"],
        "mkdocs.yml extra.version.default": _docs_badge(),
        "server.json": _json("server.json")["version"],
    }


def main(argv: list[str]) -> int:
    try:
        versions = read_versions()
    except (OSError, KeyError, ValueError) as exc:
        print(f"versions: cannot read a manifest: {exc!r}", file=sys.stderr)
        return 1
    found = set(versions.values())
    if len(found) != 1:
        print("versions: the manifests disagree:", file=sys.stderr)
        for where, version in versions.items():
            print(f"  {version:<12} {where}", file=sys.stderr)
        return 1
    (version,) = found
    if not RELEASE.match(version):
        print(f"versions: {version!r} is not a release version X.Y.Z", file=sys.stderr)
        return 1
    if "--print" in argv:
        print(version)
    else:
        print(f"every manifest is at version {version}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

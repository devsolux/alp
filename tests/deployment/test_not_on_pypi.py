"""ALP ships from GitHub only: the ``alp`` name on PyPI belongs to another project.

``pip install alp`` (any case, with or without extras) would install that
project and, in an ALP environment, replace ALP with it. No hint, doc or
script may tell anyone to run it, and no release workflow uploads to PyPI.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

SCANNED = [
    "src",
    "docs",
    "scripts",
    "configs",
    "deploy",
    "examples",
    "frontend/src",
    "frontend/src-tauri/src",
    "README.md",
    "CONTRIBUTING.md",
    "AGENTS.md",
]
SUFFIXES = {".py", ".md", ".sh", ".ps1", ".ts", ".tsx", ".rs", ".toml", ".yml", ".yaml"}
SKIPPED_DIRS = {"node_modules", "target", ".venv", "__pycache__", "dist", "gen"}

# An installer command whose package argument is the bare name ``alp``: not a
# path (``/opt/alp``, ``git+https://…/alp``) and not another package
# (``alp-rust``, ``alp_rust``).
PYPI_INSTALL = re.compile(
    r"\b(?:pip3?|pipx|uv\s+pip|uv\s+tool)\s+install\b[^\n]*?"
    r"(?<![\w./+-])['\"]?alp(?:\[[^\]\n]*\])?['\"]?(?=$|[\s'\"`),;=<>~!])",
    re.IGNORECASE,
)

# Lines that name the command only to warn against it.
WARNINGS = {
    (
        "src/alp/cli/_install_detect.py",
        "no upgrade path may ever run ``pip install alp``",
    ),
    (
        "docs/getting-started/install.md",
        "install or upgrade ALP with `pip install alp`",
    ),
    (
        "src/alp/recipes/data/operators/alp_twitter_bot_prompt.md",
        '- Bad: "pip install alp" (wrong',
    ),
}


def _files():
    for entry in SCANNED:
        path = ROOT / entry
        if path.is_file():
            yield path
            continue
        for file in path.rglob("*"):
            if (
                file.is_file()
                and file.suffix in SUFFIXES
                and not SKIPPED_DIRS.intersection(file.relative_to(ROOT).parts)
            ):
                yield file


def _is_warning(relative: str, line: str) -> bool:
    return any(path == relative and text in line for path, text in WARNINGS)


def test_the_pattern_finds_pypi_installs_and_spares_the_rest():
    for line in (
        "pip install alp",
        "Install with: pip install 'ALP[speech]'",
        'pip install "alp[inference-mlx]"',
        "pip install -e alp[learning-ace]",
        "pip install --upgrade alp",
        "pipx install alp",
        "uv tool install alp",
        "uv pip install -U alp==1.0.0",
    ):
        assert PYPI_INSTALL.search(line), line
    for line in (
        "uv pip install -e .",
        'uv pip install --system ".[server]"',
        "uv pip install --python /opt/alp/venv/bin/python --no-deps .",
        "uv tool install git+https://github.com/devsolux/alp",
        "uv pip install --system --no-deps /tmp/alp-rust-wheel/*.whl",
        "uv sync --extra speech",
        "pip install alpaca",
        "uv tool upgrade alp",
    ):
        assert not PYPI_INSTALL.search(line), line


def test_nothing_tells_anyone_to_install_alp_from_pypi():
    found = []
    for file in _files():
        relative = file.relative_to(ROOT).as_posix()
        try:
            text = file.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        for number, line in enumerate(text.splitlines(), 1):
            if PYPI_INSTALL.search(line) and not _is_warning(relative, line):
                found.append(f"{relative}:{number}: {line.strip()}")
    assert not found, (
        "ALP is not on PyPI; the `alp` package there is another project. "
        "Use `uv sync --extra <name>` for extras:\n" + "\n".join(found)
    )


def test_every_warning_still_exists():
    """A stale allowance would let the command back in under its cover."""
    for relative, text in WARNINGS:
        assert text in (ROOT / relative).read_text(encoding="utf-8"), relative


def test_no_workflow_publishes_to_pypi():
    for workflow in (ROOT / ".github/workflows").glob("*.y*ml"):
        text = workflow.read_text(encoding="utf-8")
        for marker in ("pypi-publish", "uv publish", "twine upload", "pypi.org/legacy"):
            assert marker not in text, f"{workflow.name} mentions {marker!r}"

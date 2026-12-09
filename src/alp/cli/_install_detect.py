"""Detect how ALP was installed so we can show the right upgrade
command (and run the right upgrade command for ``alp self-update``).

ALP is not published to PyPI: the ``alp`` name there belongs to another
project, so no upgrade path may ever run ``pip install alp``. Two install
paths can update themselves:

- **Editable git checkout** (the installer, ``uv sync`` or ``pip install -e .``
  from a cloned repo). The package's ``__file__`` is inside a working tree
  with a ``.git`` directory at the repo root. ``alp self-update`` repairs
  shallow Git history, fast-forwards the checkout, and rebuilds package metadata
  in the running environment without removing extras.
- **uv tool** (``uv tool install git+https://github.com/devsolux/alp``). Lives
  in a uv-managed isolated venv under ``~/.local/share/uv/tools/``. Upgrade
  with ``uv tool upgrade alp``, which reinstalls from the recorded git source.

Anything else (a wheel in ``site-packages``, or an install we can't place) is
updated by running the installer again; ``alp self-update`` only prints that
command and never runs it.

We detect by inspecting ``alp.__file__``.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

REINSTALL_COMMAND = "curl -fsSL https://devsolux.github.io/alp/install.sh | bash"


@dataclass(frozen=True)
class InstallInfo:
    """How ALP was installed."""

    kind: str  # "editable-git" | "uv-tool" | "package" | "unknown"
    upgrade_command: str
    repo_root: Path | None = None  # only set for editable-git

    @property
    def self_updates(self) -> bool:
        """Whether ``alp self-update`` can update this install by itself."""
        return self.kind in {"editable-git", "uv-tool"}


def detect_install() -> InstallInfo:
    """Return an :class:`InstallInfo` for the running interpreter.

    Cheap: just walks the parent directories of ``alp.__file__``
    once and checks for marker directories. No subprocess calls.
    """
    try:
        import alp

        pkg_file = Path(alp.__file__).resolve()
    except Exception:
        return InstallInfo(kind="unknown", upgrade_command=REINSTALL_COMMAND)

    parts = [p.lower() for p in pkg_file.parts]

    if "uv" in parts and "tools" in parts:
        return InstallInfo(
            kind="uv-tool",
            upgrade_command="uv tool upgrade alp",
        )

    # Editable install: a ``.git`` dir within a few parents of the
    # package source. Walk up at most ~8 levels — enough for typical
    # ``<repo>/src/alp/__init__.py`` layouts plus headroom, but
    # not so deep we wander into home or root.
    candidate = pkg_file.parent
    for _ in range(8):
        if (candidate / ".git").exists() and (candidate / "pyproject.toml").exists():
            return InstallInfo(
                kind="editable-git",
                upgrade_command="alp self-update",
                repo_root=candidate,
            )
        if candidate.parent == candidate:
            break
        candidate = candidate.parent

    if "site-packages" in parts:
        return InstallInfo(kind="package", upgrade_command=REINSTALL_COMMAND)

    return InstallInfo(kind="unknown", upgrade_command=REINSTALL_COMMAND)

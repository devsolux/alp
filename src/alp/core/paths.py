"""Central, env-aware resolution of ALP' home directory.

ALP keeps all of its runtime state (config, databases, caches, logs,
credentials, skills, recipes, …) under a single root so it never clutters the
user's home directory beyond one directory. That root is resolved here, with
the following precedence (highest first):

1. ``$ALP_HOME`` — explicit override (also honored by the shell
   installer, see ``scripts/install/install.sh``).
2. ``$XDG_DATA_HOME/alp`` — when ``$XDG_DATA_HOME`` is set, follow the
   XDG Base Directory spec by nesting a single ``alp`` directory under
   it. We deliberately use ONE directory rather than splitting across XDG
   config/data/cache so the install tree stays self-contained and relocatable.
3. ``~/.alp`` — the default when no env var is set.

``config.py`` exposes the resolved paths as the import-time constants
``DEFAULT_CONFIG_DIR``/``DEFAULT_CONFIG_PATH``. Code that needs the path at
call time should call :func:`get_config_dir` (or :func:`get_data_dir` /
:func:`get_cache_dir`) instead of hardcoding ``Path.home() / ".alp"``.

Defense in depth: the resolved root must never live inside the ALP
source tree (a misconfigured ``$ALP_HOME`` pointing at the repo would
otherwise scatter runtime artifacts into the working tree). This mirrors the
guard in ``learning/spec_search/storage/paths.py`` and fails loudly per
REVIEW.md's no-silent-failure discipline.
"""

from __future__ import annotations

import os
from pathlib import Path

_DEFAULT_DIR_NAME = ".alp"
_XDG_SUBDIR_NAME = "alp"


class ConfigurationError(RuntimeError):
    """Raised when the resolved home directory would violate isolation guarantees."""


def _find_source_root() -> Path | None:
    """Walk upward from this module to find the ALP source root.

    Returns the directory containing the ALP ``pyproject.toml`` (the one
    whose ``name = "alp"``), or ``None`` when running from an installed
    wheel rather than a source checkout.
    """
    here = Path(__file__).resolve()
    for candidate in (here, *here.parents):
        py = candidate / "pyproject.toml"
        if py.exists():
            try:
                content = py.read_text(encoding="utf-8")
            except OSError:
                continue
            if 'name = "alp"' in content.lower():
                return candidate
    return None


def _reject_source_tree(path: Path) -> Path:
    """Raise if ``path`` resolves inside the ALP source tree."""
    source_root = _find_source_root()
    if source_root is not None:
        try:
            path.relative_to(source_root)
        except ValueError:
            pass  # Good — not inside the source tree.
        else:
            raise ConfigurationError(
                f"ALP home ({path}) is inside the source tree "
                f"({source_root}). ALP refuses to write runtime state "
                "inside its own repo. Set ALP_HOME (or XDG_DATA_HOME) "
                "to a directory outside the repo (default: ~/.alp)."
            )
    return path


def get_config_dir() -> Path:
    """Resolve ALP' single root directory, honoring env overrides.

    Precedence: ``$ALP_HOME`` > ``$XDG_DATA_HOME/alp`` >
    ``~/.alp``. The result is always absolute and is rejected if it
    falls inside the ALP source tree.
    """
    env_home = os.environ.get("ALP_HOME")
    if env_home:
        resolved = Path(env_home).expanduser().resolve()
        return _reject_source_tree(resolved)

    xdg_data = os.environ.get("XDG_DATA_HOME")
    if xdg_data:
        resolved = (Path(xdg_data).expanduser() / _XDG_SUBDIR_NAME).resolve()
        return _reject_source_tree(resolved)

    return (Path.home() / _DEFAULT_DIR_NAME).resolve()


def get_config_path() -> Path:
    """Resolve the path to ``config.toml`` under the ALP root."""
    return get_config_dir() / "config.toml"


def get_active_config_path() -> Path:
    """Resolve the config file ALP loads: ``$ALP_CONFIG``, else ``config.toml``."""
    if custom_path := os.environ.get("ALP_CONFIG"):
        return Path(custom_path).expanduser().resolve()
    return get_config_path()


def get_data_dir() -> Path:
    """Resolve the directory for persistent data (databases, blobs, …).

    Consolidated under the single root; identical to :func:`get_config_dir`.
    Provided as a distinct name so call sites read intentionally.
    """
    return get_config_dir()


def get_cache_dir() -> Path:
    """Resolve the directory for regenerable caches (eval datasets, etc.).

    Lives at ``<root>/cache`` so caches stay inside the single ALP
    directory instead of scattering across ``~/.cache``.
    """
    return get_config_dir() / "cache"

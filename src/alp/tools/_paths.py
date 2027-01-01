"""Default directory allow-list for the filesystem tools."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

# Tools that write files and take the ``[security] allowed_dirs`` list.
_FILE_TOOLS = frozenset(
    {"file_read", "file_write", "apply_patch", "browser_screenshot", "image_generate"}
)


def validate_allowed_dirs(allowed_dirs: object) -> list[str]:
    """Validate an active policy without interpreting None as an ambient default."""
    if not isinstance(allowed_dirs, (list, tuple)) or any(
        not isinstance(directory, (str, os.PathLike))
        or not isinstance(os.fspath(directory), str)
        or not os.fspath(directory).strip()
        for directory in allowed_dirs
    ):
        raise ValueError("security.allowed_dirs must be a list of non-empty paths")
    return [os.fspath(directory) for directory in allowed_dirs]


def file_tool_kwargs(name: str, config: Any = None) -> dict[str, list[str]]:
    """Bind native file tools to the caller's config when one was supplied."""
    if name not in _FILE_TOOLS or config is None:
        return {}
    return {"allowed_dirs": validate_allowed_dirs(config.security.allowed_dirs)}


def resolve_allowed_dirs(allowed_dirs: list[str] | None) -> list[str]:
    """Return *allowed_dirs*, or ``[security] allowed_dirs`` from the config.

    An explicit empty list keeps the historical unrestricted behaviour. Invalid
    or unreadable configuration must never silently remove a restriction.
    """
    if allowed_dirs is None:
        from alp.core.config import load_config

        allowed_dirs = load_config().security.allowed_dirs
    return validate_allowed_dirs(allowed_dirs)


def _component_names(path: Path) -> list[str]:
    """Path components as Windows and macOS compare them.

    Lowercase, with NTFS stream suffixes (``name:stream``) and trailing dots
    and spaces dropped, so ``.GIT``, ``.git.`` and ``.git::$INDEX_ALLOCATION``
    all read as ``.git``.
    """
    return [part.lower().partition(":")[0].rstrip(" .") for part in path.parts]


def is_git_metadata_path(path: str | os.PathLike[str]) -> bool:
    """True when *path* is inside a ``.git`` directory, or is a ``.git`` file.

    A repository's ``.git/config`` and hooks name programs git runs, so the
    file tools never write there. Checks the path as given and with symlinks
    resolved, and treats ``git~1`` (the NTFS short name of ``.git``) alike.
    """
    given = Path(path)
    candidates = [given]
    try:
        candidates.append(given.resolve(strict=False))
    except (OSError, RuntimeError):
        pass
    return any(
        name in (".git", "git~1")
        for candidate in candidates
        for name in _component_names(candidate)
    )


def write_path_error(path: Path, display: str, allowed_dirs: list[Path]) -> str | None:
    """Why a file tool must not write *path*, or ``None`` when it may.

    The one write policy for ``file_write``, ``apply_patch``,
    ``browser_screenshot`` and ``image_generate``: no secrets or credentials,
    nothing inside ``.git``, and only inside *allowed_dirs* when the list is
    not empty.
    """
    from alp.security.file_policy import is_sensitive_file

    if is_sensitive_file(path):
        return f"Access denied: {display} is a sensitive file."
    if is_git_metadata_path(path):
        return f"Access denied: {display} is inside a .git directory."
    if allowed_dirs:
        resolved = path.resolve()
        if not any(
            resolved == directory or resolved.is_relative_to(directory)
            for directory in allowed_dirs
        ):
            return f"Access denied: {display} is outside allowed directories."
    return None

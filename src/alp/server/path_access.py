"""Which files and folders of this machine an API client may have indexed."""

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from starlette.requests import Request


def require_path_access(request: Request, raw_path: str) -> Path:
    """Return the path *raw_path* names, or refuse it with HTTP 401 or 403.

    What ``POST /v1/memory/index`` and the folder connectors index can be read
    back through search, chat and agent tools, so a freely chosen path would
    let any client read any file. With workspace roots in ``ALP_WORKSPACE``
    (separated by ``os.pathsep``) any client may choose a path inside them and
    nobody one outside. Without them only the operator may choose a path.
    ALP's own directory, which holds OAuth tokens, MCP secrets and the vault
    key, is refused for everyone.

    A refused client does not learn whether the path exists. Symlinks in the
    returned path are resolved: use it, not *raw_path*.
    """
    from fastapi import HTTPException

    from alp.core.paths import get_config_dir
    from alp.server.operator import require_operator

    roots = [
        Path(root).expanduser().resolve()
        for root in os.environ.get("ALP_WORKSPACE", "").split(os.pathsep)
        if root.strip()
    ]
    if not roots:
        require_operator(request)
    target = Path(raw_path.strip()).expanduser().resolve()
    if roots and not any(target.is_relative_to(root) for root in roots):
        raise HTTPException(
            status_code=403,
            detail="Path is outside the allowed workspace directories.",
        )
    # Compared as files, not as text: ``~/.ALP`` is the same directory on a
    # case-insensitive disk (macOS, Windows).
    config_dir = get_config_dir()
    if config_dir.exists() and any(
        path.exists() and path.samefile(config_dir)
        for path in (target, *target.parents)
    ):
        raise HTTPException(
            status_code=403, detail="ALP's own data directory cannot be indexed."
        )
    return target


__all__ = ["require_path_access"]

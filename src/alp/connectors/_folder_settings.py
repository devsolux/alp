"""Saved folders for the filesystem connectors (Obsidian, WhatsApp).

A filesystem connector reads one folder that the user chose. The folder is
checked here and saved owner-only (mode 0600) to
``<config dir>/connectors/<connector id>.json`` as ``{"path": "<folder>"}``, so
the connection survives a server restart. The connector loads it when it is
constructed.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

from alp.core.paths import get_config_dir
from alp.security.file_utils import secure_write_json

logger = logging.getLogger(__name__)

_PATH_KEY = "path"


def folder_settings_path(connector_id: str) -> Path:
    """Return ``<config dir>/connectors/<connector_id>.json``."""
    return get_config_dir() / "connectors" / f"{connector_id}.json"


def validate_folder(raw: str) -> Path:
    """Return the canonical path of the existing folder that *raw* names.

    *raw* must be an absolute path (``~`` is expanded) without ``..``
    segments. Symlinks are resolved, so the returned path is the folder that
    is read. Raises :class:`ValueError` with a message for the user otherwise.
    """
    text = raw.strip() if isinstance(raw, str) else ""
    if not text:
        raise ValueError("A folder path is required")
    if "\x00" in text:
        raise ValueError("The folder path contains an invalid character")
    try:
        candidate = Path(text).expanduser()
    except RuntimeError:
        raise ValueError("Enter the full path of the folder") from None
    if not candidate.is_absolute():
        raise ValueError("Enter the full path of the folder, not a relative path")
    if ".." in candidate.parts:
        raise ValueError("The folder path must not contain '..'")
    try:
        folder = candidate.resolve(strict=True)
    except (OSError, RuntimeError):
        raise ValueError(f"Folder not found: {candidate}") from None
    if not folder.is_dir():
        raise ValueError(f"Not a folder: {candidate}")
    return folder


def load_folder(settings_path: Path) -> str:
    """Return the saved folder, or ``""`` when none is saved or it is unusable."""
    try:
        data = json.loads(settings_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return ""
    except (OSError, ValueError):
        logger.warning("Ignoring unreadable folder settings in %s", settings_path)
        return ""
    value = data.get(_PATH_KEY) if isinstance(data, dict) else None
    if not isinstance(value, str) or not value:
        return ""
    folder = Path(value)
    if not folder.is_absolute() or ".." in folder.parts:
        logger.warning("Ignoring an invalid saved folder in %s", settings_path)
        return ""
    return value


def save_folder(settings_path: Path, folder: Path) -> None:
    """Save *folder* owner-only to *settings_path*."""
    secure_write_json(settings_path, {_PATH_KEY: str(folder)})


def forget_folder(settings_path: Path) -> None:
    """Delete the saved folder, if any."""
    settings_path.unlink(missing_ok=True)

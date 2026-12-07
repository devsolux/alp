"""The JSON file that holds the operator's MCP servers.

``[tools.mcp] servers`` names a file (``mcp-servers.json`` in the ALP home
directory unless config.toml names another one) holding a JSON list of
server objects. ``alp add`` writes it; the API server reads it at startup
and, with ``[tools.mcp] auto_update`` on, re-pins package versions in it.
Every read -> modify -> write cycle holds :func:`locked` so the two
processes cannot drop each other's changes. The file is written owner-only
because entries may hold secrets.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

DEFAULT_SERVERS_FILE = "mcp-servers.json"


class ServersFileError(ValueError):
    """The servers file cannot be used. The message is safe to show."""


@dataclass(frozen=True)
class ServersFile:
    path: Path
    config_path: Path
    config_dir: Path
    # True when config.toml does not name a servers file yet.
    needs_config_entry: bool


def _default_config_path() -> Path:
    from alp.core.paths import get_config_path

    return Path(os.environ.get("ALP_CONFIG") or get_config_path())


def locate_servers_file(config: Any) -> ServersFile:
    """Where ``[tools.mcp] servers`` keeps the servers.

    Raises :class:`ServersFileError` when the setting holds inline JSON or
    a relative path that leaves the config folder.
    """
    config_path = Path(getattr(config, "_config_path", None) or _default_config_path())
    config_dir = Path(getattr(config, "_config_dir", None) or config_path.parent)
    raw = (config.tools.mcp.servers or "").strip()
    if not raw:
        return ServersFile(
            path=config_dir / DEFAULT_SERVERS_FILE,
            config_path=config_path,
            config_dir=config_dir,
            needs_config_entry=True,
        )
    if raw[0] in "[{":
        raise ServersFileError(
            f"{config_path} lists MCP servers inline in [tools.mcp] servers. "
            f"Move that JSON list into a file (for example {DEFAULT_SERVERS_FILE} "
            f'next to config.toml), set servers = "{DEFAULT_SERVERS_FILE}", '
            "and run this command again."
        )
    candidate = Path(raw).expanduser()
    if not candidate.is_absolute():
        candidate = (config_dir / candidate).resolve()
        if not candidate.is_relative_to(config_dir.resolve()):
            raise ServersFileError(
                f"[tools.mcp] servers = {raw!r} points outside {config_dir}; "
                "use an absolute path or a file inside that folder."
            )
    return ServersFile(
        path=candidate,
        config_path=config_path,
        config_dir=config_dir,
        needs_config_entry=False,
    )


@contextmanager
def locked(path: Path) -> Iterator[None]:
    """Hold the servers file's cross-process lock."""
    from alp.core.file_lock import cross_process_lock

    with cross_process_lock(path.with_name(f".{path.name}.lock")):
        yield


def read_entries(path: Path) -> list[dict[str, Any]]:
    """The file's server objects; ``[]`` when it does not exist or is empty."""
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    except OSError as exc:
        raise ServersFileError(f"Cannot read {path}: {exc.strerror or exc}") from None
    if not raw.strip():
        return []
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ServersFileError(
            f"{path} is not valid JSON (line {exc.lineno}); fix or remove it first."
        ) from None
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list) or not all(isinstance(e, dict) for e in data):
        raise ServersFileError(f"{path} must contain a JSON list of server objects.")
    return data


def write_entries(path: Path, entries: Sequence[Mapping[str, Any]]) -> None:
    """Replace the file atomically, owner-only."""
    from alp.security.file_utils import secure_write_text

    secure_write_text(path, json.dumps(list(entries), indent=2) + "\n")


def entry_name(entry: Mapping[str, Any], index: int) -> str:
    name = entry.get("name")
    return name if isinstance(name, str) and name.strip() else f"server-{index + 1}"


def find_entry(entries: Sequence[Mapping[str, Any]], name: str) -> int | None:
    """Index of the entry called *name* (case-insensitive), or ``None``."""
    wanted = name.strip().lower()
    for index, entry in enumerate(entries):
        if entry_name(entry, index).strip().lower() == wanted:
            return index
    return None


__all__ = [
    "DEFAULT_SERVERS_FILE",
    "ServersFile",
    "ServersFileError",
    "entry_name",
    "find_entry",
    "locate_servers_file",
    "locked",
    "read_entries",
    "write_entries",
]

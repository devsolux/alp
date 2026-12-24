"""Owner-only storage for managed MCP server secrets.

Bearer tokens and environment variable values of UI-managed MCP servers are
kept out of ``agents.db``. They live in ``~/.alp/mcp-secrets.json`` (mode
0600, written atomically), keyed by a reference the catalog stores. A
reference names one immutable version of a server's secrets
(``<server id>.<n>``): an update writes a new reference, commits the catalog
row that points to it, and only then deletes the old one, so a failure at any
step leaves a consistent pair. References no catalog row points to are
removed by :meth:`McpSecretStore.collect_garbage`.
"""

from __future__ import annotations

import json
import logging
import threading
import uuid
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from alp.mcp.specs import ServerSecrets

logger = logging.getLogger(__name__)

_FILE_VERSION = 1


def default_secrets_path() -> Path:
    from alp.core.paths import get_config_dir

    return get_config_dir() / "mcp-secrets.json"


class McpSecretStore:
    """A small JSON secret file with versioned references."""

    def __init__(self, path: Path | None = None) -> None:
        self._path = Path(path) if path is not None else default_secrets_path()
        self._lock = threading.RLock()

    @property
    def path(self) -> Path:
        return self._path

    def _load(self) -> dict[str, Any]:
        try:
            raw = self._path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return {}
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            # nosemgrep: python-logger-credential-disclosure -- only its path
            logger.error(
                "MCP secret file %s is not valid JSON; managed servers with "
                "credentials cannot connect until it is fixed or removed",
                self._path,
            )
            raise
        secrets = data.get("secrets") if isinstance(data, dict) else None
        return dict(secrets) if isinstance(secrets, dict) else {}

    def _save(self, secrets: dict[str, Any]) -> None:
        from alp.security.file_utils import secure_write_text

        secure_write_text(
            self._path,
            json.dumps({"version": _FILE_VERSION, "secrets": secrets}, indent=2),
        )

    @staticmethod
    def new_ref(server_id: str) -> str:
        return f"{server_id}.{uuid.uuid4().hex[:8]}"

    def get(self, ref: str | None) -> ServerSecrets:
        if not ref:
            return ServerSecrets()
        with self._lock:
            return ServerSecrets.from_json(self._load().get(ref))

    def put(self, ref: str, secrets: ServerSecrets) -> None:
        with self._lock:
            data = self._load()
            data[ref] = secrets.to_json()
            self._save(data)

    def delete(self, *refs: str | None) -> None:
        wanted = {ref for ref in refs if ref}
        if not wanted:
            return
        with self._lock:
            data = self._load()
            if not wanted & data.keys():
                return
            for ref in wanted:
                data.pop(ref, None)
            self._save(data)

    def collect_garbage(self, live_refs: Iterable[str]) -> int:
        """Delete references no catalog row uses; return how many."""
        live = set(live_refs)
        with self._lock:
            try:
                data = self._load()
            except json.JSONDecodeError:
                return 0
            stale = [ref for ref in data if ref not in live]
            if not stale:
                return 0
            for ref in stale:
                data.pop(ref, None)
            self._save(data)
            return len(stale)


__all__ = ["McpSecretStore", "default_secrets_path"]

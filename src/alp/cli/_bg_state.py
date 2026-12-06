"""Read background-work state from ``~/.alp/.state/``.

Pure-function reader used by the chat status line, completion-notification
dispatcher, and ``alp doctor``.  No side effects — safe to call
between every chat turn.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from pathlib import Path

from alp.core import config


@dataclass(slots=True)
class BgStatus:
    """Snapshot of background-work state."""

    rust_extension: str = "pending"  # pending | ready | failed
    rust_error: str = ""
    models: dict[str, str] = field(
        default_factory=dict
    )  # id -> pending|downloading|ready|failed

    def all_ready(self) -> bool:
        if self.rust_extension != "ready":
            return False
        if any(s != "ready" for s in self.models.values()):
            return False
        return True


def _safe_read(path: Path) -> str | None:
    """Read a file, returning None if it disappears mid-read (race)."""
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return None


def _read_model_markers(models_dir: Path) -> dict[str, str]:
    """Read model state markers written by ``scripts/install/pull-model.sh``.

    Marker names are fixed-size lowercase SHA-256 hashes of the model ID,
    avoiding reserved characters and case-fold collisions. The first line of
    each marker holds the original model ID, which must hash to the name.
    """
    seen: dict[str, str] = {}
    if not models_dir.is_dir():
        return seen

    for marker in models_dir.iterdir():
        if not marker.is_file() or marker.suffix not in (
            ".downloading",
            ".ready",
            ".failed",
        ):
            continue

        key = marker.name[: -len(marker.suffix)]
        try:
            # Only metadata is needed here; failure details can be large.
            with marker.open(encoding="utf-8", errors="replace") as stream:
                model_id = stream.readline(65536).rstrip("\r\n")
        except OSError:
            continue
        if not model_id or hashlib.sha256(model_id.encode()).hexdigest() != key:
            continue

        new_state = marker.suffix.lstrip(".")
        current = seen.get(model_id, "")
        # Precedence: ready > failed > downloading.
        if current == "ready":
            continue
        if new_state == "ready":
            seen[model_id] = "ready"
        elif new_state == "failed" and current != "ready":
            seen[model_id] = "failed"
        elif new_state == "downloading" and current == "":
            seen[model_id] = "downloading"
    return seen


def get_status(home: Path | None = None) -> BgStatus:
    """Snapshot the background-work state from the state directory."""
    home = home or config.DEFAULT_CONFIG_DIR
    state_dir = home / ".state"
    models_dir = state_dir / "models"

    status = BgStatus()

    # Rust extension: ready supersedes failed; failed supersedes pending.
    # The ``extension-built`` marker is only written by the installer scripts,
    # so editable/dev installs (``uv sync`` + ``maturin develop``) never get
    # one. Fall back to the runtime import check so those installs don't show
    # "building" forever (and a stale ``extension-failed`` doesn't lie once the
    # extension has actually been built).
    from alp import _rust_bridge

    if (state_dir / "extension-built").exists() or _rust_bridge.RUST_AVAILABLE:
        status.rust_extension = "ready"
    elif (state_dir / "extension-failed").exists():
        contents = _safe_read(state_dir / "extension-failed")
        if contents is not None:
            status.rust_extension = "failed"
            status.rust_error = contents

    status.models = _read_model_markers(models_dir / "v1")

    return status

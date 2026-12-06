"""Re-embed the knowledge store with the current embedding model.

After ``[tools.storage] embedding_model`` changes, chunks embedded by the old
model are only found by keyword search. :class:`EmbeddingReindexer` walks the
store in a background thread and embeds every chunk the current model has not,
reporting progress so Settings can show it. One run at a time.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from alp.tools.storage.embeddings import Embedder

logger = logging.getLogger(__name__)

ReindexState = Literal["idle", "running", "complete", "failed", "cancelled"]

_BATCH_SIZE = 32


@dataclass(slots=True)
class ReindexProgress:
    """Where the latest run stands. ``done`` counts chunks now embedded."""

    state: ReindexState = "idle"
    model_version: str = ""
    done: int = 0
    total: int = 0
    error: str = ""
    started_at: float | None = None
    finished_at: float | None = None


class EmbeddingReindexer:
    """Runs one background re-embedding of a knowledge store at a time."""

    def __init__(self, db_path: str | Path = "") -> None:
        self._db_path = db_path
        self._lock = threading.Lock()
        self._progress = ReindexProgress()
        self._cancel = threading.Event()
        self._thread: threading.Thread | None = None

    def progress(self) -> dict[str, object]:
        with self._lock:
            return asdict(self._progress)

    @property
    def running(self) -> bool:
        with self._lock:
            return self._progress.state == "running"

    def start(self, embedder: Embedder) -> bool:
        """Start re-embedding with *embedder*. False when a run is in progress."""
        from alp.connectors.store import KnowledgeStore

        with self._lock:
            if self._progress.state == "running":
                return False
            with KnowledgeStore(self._db_path) as store:
                coverage = store.embedding_coverage(embedder.model_version)
            self._cancel.clear()
            self._progress = ReindexProgress(
                state="running",
                model_version=embedder.model_version,
                total=coverage["stale"] + coverage["missing"],
                started_at=time.time(),
            )
            self._thread = threading.Thread(
                target=self._run, args=(embedder,), name="alp-reindex", daemon=True
            )
            self._thread.start()
        return True

    def cancel(self) -> None:
        """Ask a running job to stop after its current batch."""
        self._cancel.set()

    def join(self, timeout: float | None = None) -> None:
        """Wait for the current run to finish (tests and shutdown)."""
        thread = self._thread
        if thread is not None:
            thread.join(timeout)

    def _finish(self, state: ReindexState, error: str = "") -> None:
        with self._lock:
            self._progress.state = state
            self._progress.error = error
            self._progress.finished_at = time.time()

    def _run(self, embedder: Embedder) -> None:
        import numpy as np

        from alp.connectors.store import KnowledgeStore

        version = embedder.model_version
        try:
            with KnowledgeStore(self._db_path) as store:
                after = 0
                while not self._cancel.is_set():
                    batch = store.chunks_to_embed(
                        version, after=after, limit=_BATCH_SIZE
                    )
                    if not batch:
                        break
                    after = batch[-1][0]
                    vectors = embedder.embed([content for _, _, content in batch])
                    store.set_embeddings(
                        (
                            chunk_id,
                            np.asarray(vector, dtype=np.float32).tobytes(),
                            version,
                        )
                        for (_, chunk_id, _), vector in zip(batch, vectors, strict=True)
                    )
                    with self._lock:
                        self._progress.done += len(batch)
        except Exception as exc:  # noqa: BLE001 -- reported to the user in Settings
            logger.warning("reindex with %s failed: %s", version, exc)
            self._finish("failed", str(exc) or type(exc).__name__)
            return
        self._finish("cancelled" if self._cancel.is_set() else "complete")


__all__ = ["EmbeddingReindexer", "ReindexProgress"]

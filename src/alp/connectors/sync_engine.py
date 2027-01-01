"""SyncEngine — checkpoint/resume orchestration for connector syncs.

Wraps ``IngestionPipeline`` with a lightweight SQLite state database so that
long-running syncs can be interrupted and resumed from the last saved cursor.

Typical usage::

    store = KnowledgeStore(db_path=":memory:")
    pipeline = IngestionPipeline(store)
    engine = SyncEngine(pipeline)

    items = engine.sync(connector)        # first run
    items = engine.sync(connector)        # resumes from saved cursor
    cp = engine.get_checkpoint(connector.connector_id)
"""

from __future__ import annotations

import logging
import sqlite3
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from alp.connectors._stubs import BaseConnector
from alp.connectors.pipeline import IngestionPipeline
from alp.core.config import DEFAULT_CONFIG_DIR
from alp.core.sqlite_migrations import Migration, add_columns, execute_all, migrate

# ---------------------------------------------------------------------------
# DDL
# ---------------------------------------------------------------------------

_CREATE_STATE_TABLE = """
CREATE TABLE IF NOT EXISTS sync_state (
    connector_id  TEXT PRIMARY KEY,
    items_synced  INTEGER NOT NULL DEFAULT 0,
    cursor        TEXT,
    last_sync     TEXT,
    error         TEXT
);
"""

# An interrupted run saved before step 2 has no start time. Dropping its cursor
# makes the next run read everything since ``last_sync`` again; the pipeline
# skips what is already indexed. Only Dropbox and Outlook keep a cursor after a
# completed run: it means "changes since" and misses nothing.
_RESTART_INTERRUPTED_RUNS = (
    "UPDATE sync_state SET cursor = NULL "
    "WHERE connector_id NOT IN ('dropbox', 'outlook')"
)

# WhatsApp exports added after the first sync were skipped by the age of their
# messages. Without the watermark the next sync reads every export once.
_READ_EVERY_WHATSAPP_EXPORT = (
    "UPDATE sync_state SET last_sync = NULL WHERE connector_id = 'whatsapp'"
)

# Schema history, oldest first. Append new steps; never edit released ones
# (see alp.core.sqlite_migrations). The table is older than its version, so
# step 1 also runs on files that already have it.
MIGRATIONS = (
    Migration(1, "sync_state table", execute_all(_CREATE_STATE_TABLE)),
    Migration(
        2,
        "start time of an interrupted run",
        add_columns("sync_state", [("run_started_at", "TEXT")]),
    ),
    Migration(
        3,
        "re-read what earlier syncs skipped",
        execute_all(_RESTART_INTERRUPTED_RUNS, _READ_EVERY_WHATSAPP_EXPORT),
    ),
)

_BATCH_SIZE = 100

logger = logging.getLogger(__name__)


def _reported(connector: BaseConnector, field: str) -> str | None:
    """Return *field* of ``sync_status()``: the ``cursor`` or the ``error``."""
    try:
        value = getattr(connector.sync_status(), field)
    except Exception:  # noqa: BLE001 - a status bug must not fail the sync
        logger.debug("sync_status() failed for %s", connector.connector_id)
        return None
    return value if isinstance(value, str) and value else None


def sync_error_message(exc: Exception) -> str:
    """Map a failed sync's exception to a short message for the user.

    The server's sync status and ``alp connect --sync`` both show it. A
    :class:`ReconnectRequiredError` or :class:`SetupRequiredError` is already
    written for the user and is shown unchanged.
    """
    from alp.connectors.oauth import ReconnectRequiredError, SetupRequiredError

    raw = str(exc)
    if isinstance(exc, (ReconnectRequiredError, SetupRequiredError)):
        return raw
    if "401" in raw or "Unauthorized" in raw:
        return "Authentication failed — credentials may have expired."
    if "429" in raw or "Too Many Requests" in raw or "rate limited" in raw.lower():
        return "Rate limited — wait a minute and try again."
    if "403" in raw or "Forbidden" in raw:
        return "Permission denied — check API scopes."
    if "timeout" in raw.lower():
        return "Connection timed out."
    return raw


class SyncEngine:
    """Orchestrate connector syncs with checkpoint/resume tracking.

    Parameters
    ----------
    pipeline:
        The ``IngestionPipeline`` that documents are fed into.
    state_db:
        Path to the SQLite database used for checkpoint state.  If empty,
        defaults to ``DEFAULT_CONFIG_DIR / "sync_state.db"``.
    """

    def __init__(self, pipeline: IngestionPipeline, *, state_db: str = "") -> None:
        self._pipeline = pipeline

        if not state_db:
            db_path = DEFAULT_CONFIG_DIR / "sync_state.db"
        else:
            db_path = Path(state_db)

        # Ensure parent directory exists (skip for :memory:)
        if str(db_path) != ":memory:":
            db_path.parent.mkdir(parents=True, exist_ok=True)

        self._conn = sqlite3.connect(str(db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL;")
        migrate(self._conn, MIGRATIONS, store="sync_state")

    def __enter__(self) -> SyncEngine:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def sync(
        self,
        connector: BaseConnector,
        *,
        cancel_event: threading.Event | None = None,
    ) -> int:
        """Run a full sync for *connector* and return the number of items ingested.

        Resumes from the last saved cursor if one exists.  Documents are
        batched in groups of 100 before being handed to the pipeline; a
        checkpoint is saved after every batch and once more at the end.

        The cursor saved is the one the connector reports in
        ``sync_status().cursor``: after each ingested batch (every document
        yielded so far is stored, so resuming there loses nothing) and when the
        sync completes. A connector that reports ``None`` on completion starts
        the next sync from ``since``; one that reports a change cursor (Dropbox)
        continues from it. ``reset_sync_cursor()`` runs first, so a cursor left
        over from an earlier run on the same instance is never saved. A run
        that resumed from a saved cursor and failed before yielding anything
        drops that cursor, so an expired page token cannot block every later
        sync. A connector whose cursor can't expire (``cursor_expires``) keeps it.

        A completed run moves ``last_sync`` to its own start time. A run that
        resumed from the cursor of an interrupted one moves it to the start of
        the first interrupted run instead: it never re-read the pages before
        the cursor, so items that appeared there since then are still unread
        and belong to the next sync. Until then ``since`` stays what it was,
        which keeps the query that the cursor belongs to.

        On error the checkpoint is updated with the error message and the
        exception is re-raised so callers can handle it. A completed run stores
        the error the connector reports in ``sync_status()``, if any: the part
        of the source it could not read.
        """
        connector_id: str = connector.connector_id

        # Load any previous checkpoint so we can resume.
        checkpoint = self.get_checkpoint(connector_id)
        prior_cursor: str | None = checkpoint["cursor"] if checkpoint else None
        prior_items: int = checkpoint["items_synced"] if checkpoint else 0

        since: datetime | None = None
        if checkpoint and checkpoint.get("last_sync"):
            try:
                since = datetime.fromisoformat(checkpoint["last_sync"])
            except (ValueError, TypeError):
                pass

        # Captured before the first fetch, not at completion, so items
        # created/modified while this sync was running are still covered
        # by the *next* sync's `since` filter instead of being skipped.
        # An interrupted run left its start time next to its cursor.
        interrupted_at = checkpoint["run_started_at"] if checkpoint else None
        run_started_at: str = interrupted_at or datetime.now(tz=UTC).isoformat()

        items_ingested = 0
        docs_seen = 0
        current_cursor: str | None = prior_cursor

        try:
            # The router keeps connector instances across runs and across a
            # disconnect, so the cursor an earlier run reported is still set
            # until this run reaches its first page boundary.
            connector.reset_sync_cursor()
            doc_iter = connector.sync(since=since, cursor=prior_cursor)

            batch = []
            for doc in doc_iter:
                if cancel_event is not None and cancel_event.is_set():
                    break
                batch.append(doc)
                docs_seen += 1

                if len(batch) >= _BATCH_SIZE:
                    items_ingested += self._pipeline.ingest(batch)
                    batch = []
                    current_cursor = _reported(connector, "cursor") or current_cursor
                    # Progress checkpoint: track cursor/items so a later
                    # retry can resume from here, but must NOT advance
                    # last_sync -- this sync hasn't completed yet, and
                    # advancing the watermark on a checkpoint that isn't a
                    # successful completion would permanently skip
                    # whatever wasn't reached if the sync then fails (#782).
                    self._save_checkpoint(
                        connector_id,
                        prior_items + items_ingested,
                        cursor=current_cursor,
                        run_started_at=run_started_at,
                    )

            # Ingest any remaining documents.
            if batch and not (cancel_event is not None and cancel_event.is_set()):
                items_ingested += self._pipeline.ingest(batch)

        except Exception as exc:
            if docs_seen == 0 and connector.cursor_expires:
                current_cursor = None
            self._save_checkpoint(
                connector_id,
                prior_items + items_ingested,
                cursor=current_cursor,
                error=str(exc),
                run_started_at=run_started_at,
            )
            raise

        if cancel_event is not None and cancel_event.is_set():
            # Cancellation means the source was not exhausted. Preserve the
            # prior successful watermark exactly as failure checkpoints do;
            # advancing it here could make the next sync skip documents that
            # the cancelled run never reached (#782).
            self._save_checkpoint(
                connector_id,
                prior_items + items_ingested,
                cursor=current_cursor,
                error=None,
                run_started_at=run_started_at,
            )
            return items_ingested

        # Final checkpoint on successful completion — advance the watermark to
        # when this sync (or the interrupted one it resumed) started and keep
        # the cursor the connector reports now (None once pagination finished).
        # An error it reports names a part it could not read, such as one of
        # several feeds; otherwise this clears the previous run's error.
        self._save_checkpoint(
            connector_id,
            prior_items + items_ingested,
            cursor=_reported(connector, "cursor"),
            error=_reported(connector, "error"),
            last_sync=run_started_at,
        )
        return items_ingested

    def close(self) -> None:
        """Close the checkpoint database connection."""
        self._conn.close()

    def get_checkpoint(self, connector_id: str) -> dict[str, Any] | None:
        """Return the last checkpoint, or ``None`` if never synced."""
        sql = (
            "SELECT items_synced, cursor, last_sync, error, run_started_at"
            " FROM sync_state WHERE connector_id = ?"
        )
        row = self._conn.execute(sql, (connector_id,)).fetchone()

        if row is None:
            return None

        return {
            "items_synced": row["items_synced"],
            "cursor": row["cursor"],
            "last_sync": row["last_sync"],
            "error": row["error"],
            "run_started_at": row["run_started_at"],
        }

    def reset_checkpoint(self, connector_id: str) -> None:
        """Clear the saved checkpoint for *connector_id*.

        Must be called whenever a connector is reconfigured to point at a
        different underlying source (e.g. disconnect/reconnect with a
        new Obsidian vault path). Without this, the next sync would resume
        from the old source's cursor/``since`` watermark, inflating
        ``items_synced`` with the old source's count and potentially
        skipping new items whose timestamps predate that watermark.
        """
        self._conn.execute(
            "DELETE FROM sync_state WHERE connector_id = ?", (connector_id,)
        )
        self._conn.commit()

    def restore_checkpoint(
        self,
        connector_id: str,
        checkpoint: dict[str, Any] | None,
    ) -> None:
        """Restore an exact checkpoint snapshot after a failed cleanup."""
        if checkpoint is None:
            self.reset_checkpoint(connector_id)
            return
        self._conn.execute(
            """
            INSERT INTO sync_state
                (connector_id, items_synced, cursor, last_sync, error,
                 run_started_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(connector_id) DO UPDATE SET
                items_synced   = excluded.items_synced,
                cursor         = excluded.cursor,
                last_sync      = excluded.last_sync,
                error          = excluded.error,
                run_started_at = excluded.run_started_at
            """,
            (
                connector_id,
                checkpoint["items_synced"],
                checkpoint.get("cursor"),
                checkpoint.get("last_sync"),
                checkpoint.get("error"),
                checkpoint.get("run_started_at"),
            ),
        )
        self._conn.commit()

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _save_checkpoint(
        self,
        connector_id: str,
        items_synced: int,
        *,
        cursor: str | None = None,
        error: str | None = None,
        last_sync: str | None = None,
        run_started_at: str | None = None,
    ) -> None:
        """UPSERT a checkpoint row into the state database.

        ``last_sync`` only advances when the caller explicitly passes a
        value (a successful sync completion). ``COALESCE`` preserves the
        existing watermark on progress/error checkpoints, so a failed or
        still-in-progress sync can never permanently skip unprocessed
        items (#782).

        ``run_started_at`` is when an unfinished run started. It is kept only
        next to a cursor: without one, the next run reads everything since
        ``last_sync`` again and its own start time is right.
        """
        self._conn.execute(
            """
            INSERT INTO sync_state
                (connector_id, items_synced, cursor, last_sync, error,
                 run_started_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(connector_id) DO UPDATE SET
                items_synced   = excluded.items_synced,
                cursor         = excluded.cursor,
                last_sync      = COALESCE(excluded.last_sync, sync_state.last_sync),
                error          = excluded.error,
                run_started_at = excluded.run_started_at
            """,
            (
                connector_id,
                items_synced,
                cursor,
                last_sync,
                error,
                run_started_at if cursor is not None else None,
            ),
        )
        self._conn.commit()


__all__ = ["SyncEngine", "sync_error_message"]

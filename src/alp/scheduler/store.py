"""SQLite-backed persistence for scheduled tasks and run logs."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import TYPE_CHECKING, Any

from alp.core.sqlite_migrations import Migration, execute_all, migrate

if TYPE_CHECKING:
    from alp.core.config import ALPConfig

_CREATE_TASKS_TABLE = """\
CREATE TABLE IF NOT EXISTS scheduled_tasks (
    id              TEXT PRIMARY KEY,
    prompt          TEXT    NOT NULL,
    schedule_type   TEXT    NOT NULL,
    schedule_value  TEXT    NOT NULL,
    context_mode    TEXT    NOT NULL DEFAULT 'isolated',
    status          TEXT    NOT NULL DEFAULT 'active',
    next_run        TEXT,
    last_run        TEXT,
    agent           TEXT    NOT NULL DEFAULT 'simple',
    tools           TEXT    NOT NULL DEFAULT '',
    metadata        TEXT    NOT NULL DEFAULT '{}'
);
"""

_CREATE_LOGS_TABLE = """\
CREATE TABLE IF NOT EXISTS task_run_logs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id     TEXT    NOT NULL,
    started_at  TEXT    NOT NULL,
    finished_at TEXT,
    success     INTEGER NOT NULL DEFAULT 0,
    result      TEXT    NOT NULL DEFAULT '',
    error       TEXT    NOT NULL DEFAULT ''
);
"""

# Schema history, oldest first. Append new steps; never edit released ones
# (see alp.core.sqlite_migrations).
MIGRATIONS = (
    Migration(
        1,
        "scheduled_tasks and task_run_logs tables",
        execute_all(_CREATE_TASKS_TABLE, _CREATE_LOGS_TABLE),
    ),
)

_INSERT_TASK = """\
INSERT OR REPLACE INTO scheduled_tasks
    (id, prompt, schedule_type, schedule_value, context_mode,
     status, next_run, last_run, agent, tools, metadata)
VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
"""

_INSERT_LOG = """\
INSERT INTO task_run_logs
    (task_id, started_at, finished_at, success, result, error)
VALUES (?, ?, ?, ?, ?, ?)
"""


def open_configured_store(config: ALPConfig | None = None) -> SchedulerStore:
    """Open the task database that ``[scheduler] db_path`` names."""
    from alp.core.config import load_config
    from alp.core.paths import get_config_dir

    config = config or load_config()
    path = Path(config.scheduler.db_path or get_config_dir() / "scheduler.db")
    path = path.expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    return SchedulerStore(path)


class SchedulerStore:
    """SQLite CRUD store for scheduled tasks and their run logs."""

    def __init__(self, db_path: str | Path) -> None:
        self._db_path = str(db_path)
        self._conn = sqlite3.connect(self._db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        migrate(self._conn, MIGRATIONS, store="scheduler")

    # -- Task CRUD -----------------------------------------------------------

    def save_task(self, task: dict[str, Any]) -> None:
        """Insert or replace a scheduled task record."""
        self._conn.execute(
            _INSERT_TASK,
            (
                task["id"],
                task["prompt"],
                task["schedule_type"],
                task["schedule_value"],
                task.get("context_mode", "isolated"),
                task.get("status", "active"),
                task.get("next_run"),
                task.get("last_run"),
                task.get("agent", "simple"),
                task.get("tools", ""),
                json.dumps(task.get("metadata", {})),
            ),
        )
        self._conn.commit()

    def get_task(self, task_id: str) -> dict[str, Any] | None:
        """Retrieve a single task by ID, or ``None`` if not found."""
        row = self._conn.execute(
            "SELECT * FROM scheduled_tasks WHERE id = ?", (task_id,)
        ).fetchone()
        if row is None:
            return None
        return self._row_to_dict(row)

    def list_tasks(self, status: str | None = None) -> list[dict[str, Any]]:
        """Return all tasks, optionally filtered by *status*."""
        if status is not None:
            rows = self._conn.execute(
                "SELECT * FROM scheduled_tasks WHERE status = ?", (status,)
            ).fetchall()
        else:
            rows = self._conn.execute("SELECT * FROM scheduled_tasks").fetchall()
        return [self._row_to_dict(r) for r in rows]

    def get_due_tasks(self, now_iso: str) -> list[dict[str, Any]]:
        """Return active tasks whose ``next_run`` is at or before *now_iso*."""
        rows = self._conn.execute(
            "SELECT * FROM scheduled_tasks WHERE status = 'active' "
            "AND next_run IS NOT NULL AND next_run <= ?",
            (now_iso,),
        ).fetchall()
        return [self._row_to_dict(r) for r in rows]

    def update_task(self, task: dict[str, Any]) -> None:
        """Update an existing task (same as save_task — uses INSERT OR REPLACE)."""
        self.save_task(task)

    def delete_task(self, task_id: str) -> None:
        """Delete a task by ID."""
        self._conn.execute("DELETE FROM scheduled_tasks WHERE id = ?", (task_id,))
        self._conn.commit()

    def claim_task(self, task_id: str, due: str | None, next_run: str) -> bool:
        """Move an active task from *due* to *next_run*, in one statement.

        Of several schedulers that saw the task due, only one gets ``True``.
        """
        cursor = self._conn.execute(
            "UPDATE scheduled_tasks SET next_run = ? "
            "WHERE id = ? AND status = 'active' AND next_run IS ?",
            (next_run, task_id, due),
        )
        self._conn.commit()
        return cursor.rowcount == 1

    def settle_task(
        self, task_id: str, last_run: str, next_run: str | None, status: str | None
    ) -> None:
        """Record a run on its task: the next run, and a final *status* if any.

        A task cancelled during the run stays cancelled.
        """
        self._conn.execute(
            "UPDATE scheduled_tasks SET last_run = ?, "
            "next_run = CASE status WHEN 'cancelled' THEN NULL ELSE ? END, "
            "status = CASE status WHEN 'cancelled' THEN status "
            "ELSE COALESCE(?, status) END WHERE id = ?",
            (last_run, next_run, status, task_id),
        )
        self._conn.commit()

    # -- Run logs ------------------------------------------------------------

    def start_run(self, task_id: str, started_at: str) -> int:
        """Log a run that starts now (no ``finished_at``); return the log ID."""
        cursor = self._conn.execute(
            "INSERT INTO task_run_logs (task_id, started_at) VALUES (?, ?)",
            (task_id, started_at),
        )
        self._conn.commit()
        return int(cursor.lastrowid or 0)

    def finish_run(
        self, run_id: int, finished_at: str, success: bool, result: str, error: str
    ) -> None:
        """Record how the run that :meth:`start_run` logged ended."""
        self._conn.execute(
            "UPDATE task_run_logs SET finished_at = ?, success = ?, result = ?, "
            "error = ? WHERE id = ?",
            (finished_at, int(success), result, error, run_id),
        )
        self._conn.commit()

    def interrupt_runs(self, task_id: str, finished_at: str, error: str) -> int:
        """End *task_id*'s unfinished runs with *error*; return how many."""
        cursor = self._conn.execute(
            "UPDATE task_run_logs SET finished_at = ?, error = ? "
            "WHERE task_id = ? AND finished_at IS NULL",
            (finished_at, error, task_id),
        )
        self._conn.commit()
        return cursor.rowcount

    def log_run(
        self,
        task_id: str,
        started_at: str,
        finished_at: str,
        success: bool,
        result: str = "",
        error: str = "",
    ) -> None:
        """Record a finished execution of a task."""
        self._conn.execute(
            _INSERT_LOG,
            (task_id, started_at, finished_at, int(success), result, error),
        )
        self._conn.commit()

    def get_run_logs(self, task_id: str, limit: int = 10) -> list[dict[str, Any]]:
        """Return the most recent run logs for *task_id*."""
        rows = self._conn.execute(
            "SELECT * FROM task_run_logs WHERE task_id = ? ORDER BY id DESC LIMIT ?",
            (task_id, limit),
        ).fetchall()
        return [dict(r) for r in rows]

    # -- Lifecycle -----------------------------------------------------------

    def close(self) -> None:
        """Close the underlying SQLite connection."""
        self._conn.close()

    # -- Helpers -------------------------------------------------------------

    @staticmethod
    def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        if "metadata" in d and isinstance(d["metadata"], str):
            try:
                d["metadata"] = json.loads(d["metadata"])
            except (json.JSONDecodeError, TypeError):
                d["metadata"] = {}
        return d


__all__ = ["MIGRATIONS", "SchedulerStore"]

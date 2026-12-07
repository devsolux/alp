"""Persistent agent lifecycle manager.

Composition layer — stores agent state in SQLite, delegates all computation
to the five existing primitives (Intelligence, Agent, Tools, Engine, Learning).
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
import uuid
from functools import wraps
from types import EllipsisType
from typing import Any
from uuid import uuid4

from alp.core.paths import get_config_dir
from alp.core.sqlite_migrations import Migration, execute_all, migrate

logger = logging.getLogger(__name__)

_CREATE_AGENTS = """\
CREATE TABLE IF NOT EXISTS managed_agents (
    id              TEXT PRIMARY KEY,
    name            TEXT NOT NULL,
    agent_type      TEXT NOT NULL DEFAULT 'monitor_operative',
    config_json     TEXT NOT NULL DEFAULT '{}',
    status          TEXT NOT NULL DEFAULT 'idle',
    summary_memory  TEXT NOT NULL DEFAULT '',
    created_at      REAL NOT NULL,
    updated_at      REAL NOT NULL,
    total_tokens    INTEGER DEFAULT 0,
    total_runs      INTEGER DEFAULT 0,
    last_run_at     REAL,
    last_activity_at REAL,
    stall_retries   INTEGER DEFAULT 0,
    current_activity TEXT DEFAULT '',
    input_tokens    INTEGER DEFAULT 0,
    output_tokens   INTEGER DEFAULT 0
);
"""

_CREATE_TASKS = """\
CREATE TABLE IF NOT EXISTS agent_tasks (
    id              TEXT PRIMARY KEY,
    agent_id        TEXT NOT NULL REFERENCES managed_agents(id),
    description     TEXT NOT NULL,
    status          TEXT NOT NULL DEFAULT 'pending',
    progress_json   TEXT NOT NULL DEFAULT '{}',
    findings_json   TEXT NOT NULL DEFAULT '[]',
    created_at      REAL NOT NULL
);
"""

_CREATE_BINDINGS = """\
CREATE TABLE IF NOT EXISTS channel_bindings (
    id              TEXT PRIMARY KEY,
    agent_id        TEXT NOT NULL REFERENCES managed_agents(id),
    channel_type    TEXT NOT NULL,
    config_json     TEXT NOT NULL DEFAULT '{}',
    session_id      TEXT,
    routing_mode    TEXT NOT NULL DEFAULT 'dedicated'
);
"""

_CREATE_CHECKPOINTS = """\
CREATE TABLE IF NOT EXISTS agent_checkpoints (
    id TEXT PRIMARY KEY,
    agent_id TEXT NOT NULL REFERENCES managed_agents(id),
    tick_id TEXT NOT NULL,
    conversation_state TEXT NOT NULL DEFAULT '{}',
    tool_state TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL
);
"""

_CREATE_MESSAGES = """\
CREATE TABLE IF NOT EXISTS agent_messages (
    id TEXT PRIMARY KEY,
    agent_id TEXT NOT NULL REFERENCES managed_agents(id),
    direction TEXT NOT NULL,
    content TEXT NOT NULL,
    mode TEXT NOT NULL DEFAULT 'queued',
    status TEXT NOT NULL DEFAULT 'pending',
    created_at REAL NOT NULL,
    -- JSON array of {tool, arguments, result, success, latency}
    tool_calls TEXT
);
"""

_CREATE_LEARNING_LOG = """\
CREATE TABLE IF NOT EXISTS agent_learning_log (
    id TEXT PRIMARY KEY,
    agent_id TEXT NOT NULL,
    event_type TEXT NOT NULL,
    description TEXT,
    data TEXT,
    created_at REAL NOT NULL
);
"""

# UI-managed MCP servers and their per-agent grants. Secrets are not stored
# here: ``secret_ref`` points into alp.mcp.secrets. ``revision`` increases on
# every change to a server's connection settings or active state, so a
# discovery started before the change can tell that its result is stale.
_CREATE_MCP_SERVERS = """\
CREATE TABLE IF NOT EXISTS mcp_servers (
    id          TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    transport   TEXT NOT NULL CHECK (transport IN ('stdio', 'streamable_http')),
    config_json TEXT NOT NULL DEFAULT '{}',
    secret_ref  TEXT,
    active      INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    revision    INTEGER NOT NULL DEFAULT 1,
    created_at  REAL NOT NULL,
    updated_at  REAL NOT NULL
);
"""

_CREATE_MCP_SERVER_NAME_INDEX = """\
CREATE UNIQUE INDEX IF NOT EXISTS idx_mcp_servers_name
    ON mcp_servers (name COLLATE NOCASE);
"""

# ``tool_selection`` NULL grants every tool the server's filters permit; a
# JSON array (possibly empty) grants exactly those tools.
_CREATE_AGENT_MCP_BINDINGS = """\
CREATE TABLE IF NOT EXISTS agent_mcp_bindings (
    agent_id       TEXT NOT NULL REFERENCES managed_agents(id) ON DELETE CASCADE,
    server_id      TEXT NOT NULL REFERENCES mcp_servers(id) ON DELETE CASCADE,
    active         INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    tool_selection TEXT,
    created_at     REAL NOT NULL,
    updated_at     REAL NOT NULL,
    PRIMARY KEY (agent_id, server_id)
);
"""

_CREATE_AGENT_MCP_BINDINGS_SERVER_INDEX = """\
CREATE INDEX IF NOT EXISTS idx_agent_mcp_bindings_server
    ON agent_mcp_bindings (server_id);
"""

# Schema history, oldest first. Append new steps; never edit released ones
# (see alp.core.sqlite_migrations).
MIGRATIONS = (
    Migration(
        1,
        "agent, task, binding, checkpoint, message and learning-log tables",
        execute_all(
            _CREATE_AGENTS,
            _CREATE_TASKS,
            _CREATE_BINDINGS,
            _CREATE_CHECKPOINTS,
            _CREATE_MESSAGES,
            _CREATE_LEARNING_LOG,
        ),
    ),
    Migration(
        2,
        "MCP server catalog and per-agent MCP server grants",
        execute_all(
            _CREATE_MCP_SERVERS,
            _CREATE_MCP_SERVER_NAME_INDEX,
            _CREATE_AGENT_MCP_BINDINGS,
            _CREATE_AGENT_MCP_BINDINGS_SERVER_INDEX,
        ),
    ),
)

# MCP catalog updates use ``...`` for "leave unchanged": unlike a module-level
# object() sentinel it stays the same object if this module is reloaded.


class McpCatalogError(Exception):
    """A catalog operation failed; *code* is stable for API responses."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class McpNotFound(McpCatalogError):
    """The MCP server, agent or binding does not exist."""


class McpConflict(McpCatalogError):
    """The request conflicts with the catalog's current state."""


# Rolling summary fed back into the next tick's prompt, so it stays bounded.
# The findings the UI/CLI show come from here, so it must hold a full research
# report: 16k chars (~4k tokens) does, while keeping per-tick prompt growth in
# check.
_SUMMARY_MAX = 16000


def _db_locked(func):
    """Serialize access to the connection shared by manager worker threads."""

    @wraps(func)
    def wrapped(self, *args, **kwargs):
        with self._db_lock:
            return func(self, *args, **kwargs)

    return wrapped


class AgentManager:
    """Persistent agent lifecycle manager with SQLite backing."""

    # A tick that hasn't touched its DB row in this many seconds is treated
    # as a zombie (its worker died without running end_tick). start_tick()
    # will overtake such a lock instead of refusing forever. The executor
    # bumps updated_at at start and on every tool/inference event, so a live
    # tick stays well under this window.
    _STALE_TICK_SECONDS = 600

    def __init__(self, db_path: str, *, clear_stale_running: bool = False) -> None:
        self._db_path = str(db_path)
        self._db_lock = threading.RLock()
        self._conn = sqlite3.connect(self._db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        migrate(self._conn, MIGRATIONS, store="agents")
        # Only the authoritative long-running process (the API server, which
        # owns the scheduler) may sweep running→idle on boot. Short-lived CLI
        # commands (`alp agents list/info/...`) and the SystemBuilder path
        # used by `run`/`ask` MUST NOT: they share this DB with a server that
        # may be mid-tick, and an unconditional sweep here flips an actively
        # running agent back to "idle" — which is exactly why `list` reported
        # "idle" while a tick was running elsewhere. Zombies left by a crashed
        # worker are recovered lazily by start_tick()'s stale-lock overtake.
        if clear_stale_running:
            self._clear_stale_running_state()

    @_db_locked
    def _clear_stale_running_state(self) -> None:
        """Reset any agent stuck in ``status='running'`` on startup.

        Tick worker threads are ``daemon=True`` — when the server process
        exits (SIGTERM, crash, restart), they die without running the
        ``finally`` clause that calls :meth:`end_tick`, leaving the DB row
        in ``running`` forever. The :meth:`start_tick` guard then rejects
        every subsequent run with "Agent is already running".

        The server boot holds zero tick locks by definition, so any persisted
        ``running`` is a zombie. Sweep it back to ``idle`` and clear the
        activity string so the UI doesn't show a stale "Preparing tick..."
        indicator. Call this only from a process that owns tick execution.
        """
        cur = self._conn.execute(
            "UPDATE managed_agents SET status = 'idle', current_activity = '',"
            " updated_at = ? WHERE status = 'running'",
            (time.time(),),
        )
        self._conn.commit()
        if cur.rowcount:
            logger.info(
                "AgentManager: cleared stale 'running' status on %d agent(s)",
                cur.rowcount,
            )

    @_db_locked
    def close(self) -> None:
        self._conn.close()

    # ── Agent CRUD ────────────────────────────────────────────────

    @_db_locked
    def create_agent(
        self,
        name: str,
        agent_type: str = "monitor_operative",
        config: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        agent_id = uuid.uuid4().hex[:12]
        now = time.time()
        config = dict(config or {})
        config_json = json.dumps(config)
        self._conn.execute(
            "INSERT INTO managed_agents"
            " (id, name, agent_type, config_json,"
            " status, summary_memory, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, 'idle', '', ?, ?)",
            (agent_id, name, agent_type, config_json, now, now),
        )
        self._conn.commit()
        return self.get_agent(agent_id)  # type: ignore[return-value]

    @_db_locked
    def list_agents(self, include_archived: bool = False) -> list[dict[str, Any]]:
        query = "SELECT * FROM managed_agents"
        if not include_archived:
            query += " WHERE status != 'archived'"
        query += " ORDER BY updated_at DESC"
        rows = self._conn.execute(query).fetchall()
        return [self._row_to_agent(r) for r in rows]

    @_db_locked
    def get_agent(self, agent_id: str) -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT * FROM managed_agents WHERE id = ?", (agent_id,)
        ).fetchone()
        return self._row_to_agent(row) if row else None

    @_db_locked
    def update_agent(self, agent_id: str, **kwargs: Any) -> dict[str, Any]:
        sets: list[str] = []
        vals: list[Any] = []
        for key in ("name", "agent_type", "status", "current_activity"):
            if key in kwargs:
                sets.append(f"{key} = ?")
                vals.append(kwargs[key])
        if "config" in kwargs:
            sets.append("config_json = ?")
            vals.append(json.dumps(kwargs["config"]))
        total_runs_increment = kwargs.get("total_runs_increment", 0)
        if total_runs_increment:
            sets.append("total_runs = total_runs + ?")
            vals.append(total_runs_increment)
            sets.append("last_run_at = ?")
            vals.append(time.time())
        total_tokens_increment = kwargs.get("total_tokens_increment", 0)
        if total_tokens_increment:
            sets.append("total_tokens = total_tokens + ?")
            vals.append(total_tokens_increment)
        input_tokens_increment = kwargs.get("input_tokens_increment", 0)
        if input_tokens_increment:
            sets.append("input_tokens = input_tokens + ?")
            vals.append(input_tokens_increment)
        output_tokens_increment = kwargs.get("output_tokens_increment", 0)
        if output_tokens_increment:
            sets.append("output_tokens = output_tokens + ?")
            vals.append(output_tokens_increment)
        if "last_activity_at" in kwargs:
            sets.append("last_activity_at = ?")
            vals.append(kwargs["last_activity_at"])
        if "stall_retries" in kwargs:
            sets.append("stall_retries = ?")
            vals.append(kwargs["stall_retries"])
        sets.append("updated_at = ?")
        vals.append(time.time())
        vals.append(agent_id)
        self._conn.execute(
            f"UPDATE managed_agents SET {', '.join(sets)} WHERE id = ?", vals
        )
        if kwargs.get("status") == "archived":
            # Same rule as delete_agent: archiving drops MCP grants, in the
            # same transaction as the status change.
            self._conn.execute(
                "DELETE FROM agent_mcp_bindings WHERE agent_id = ?", (agent_id,)
            )
        self._conn.commit()
        return self.get_agent(agent_id)  # type: ignore[return-value]

    @_db_locked
    def delete_agent(self, agent_id: str) -> None:
        """Archive an agent and drop its MCP server grants in one transaction.

        An archived agent never runs again with MCP access; if it is resumed
        later, its MCP servers must be attached again.
        """
        with self._conn:
            self._conn.execute(
                "UPDATE managed_agents SET status = 'archived', updated_at = ? "
                "WHERE id = ?",
                (time.time(), agent_id),
            )
            self._conn.execute(
                "DELETE FROM agent_mcp_bindings WHERE agent_id = ?", (agent_id,)
            )

    @_db_locked
    def pause_agent(self, agent_id: str) -> None:
        self._set_status(agent_id, "paused")

    @_db_locked
    def resume_agent(self, agent_id: str) -> None:
        self._set_status(agent_id, "idle")

    @_db_locked
    def _set_status(self, agent_id: str, status: str) -> None:
        self._conn.execute(
            "UPDATE managed_agents SET status = ?, updated_at = ? WHERE id = ?",
            (status, time.time(), agent_id),
        )
        self._conn.commit()

    # ── Tick concurrency guard ────────────────────────────────────

    @_db_locked
    def start_tick(self, agent_id: str) -> None:
        """Mark agent as running. Raises ValueError if already running.

        A row that has been ``running`` longer than ``_STALE_TICK_SECONDS``
        without any update is treated as a zombie left by a dead worker and
        overtaken rather than refused — otherwise a crash with no server
        around to sweep it would wedge the agent forever.

        The state transition is a single conditional SQLite update.  The
        read-before-write approach is racy when two workers start together:
        both can observe ``idle`` and then mark the row ``running``.  The
        conditional update lets SQLite choose exactly one winner, including
        when workers use separate connections or processes.
        """
        while True:
            now = time.time()
            stale_before = now - self._STALE_TICK_SECONDS
            agent = self.get_agent(agent_id)
            if agent is None:
                return

            was_stale = (
                agent["status"] == "running"
                and (agent.get("updated_at") or 0) <= stale_before
            )
            cursor = self._conn.execute(
                "UPDATE managed_agents SET status = 'running', "
                "updated_at = ? WHERE id = ? AND "
                "(status != 'running' OR updated_at <= ?)",
                (now, agent_id, stale_before),
            )
            self._conn.commit()
            if cursor.rowcount:
                if was_stale:
                    age = time.time() - (agent.get("updated_at") or 0)
                    logger.warning(
                        "Agent %s: overtaking stale tick lock "
                        "(running, idle for %.0fs)",
                        agent_id,
                        age,
                    )
                return

            # Another connection acquired the lock after our read.  If that
            # lock is still fresh, this caller loses; if it ended between the
            # failed update and this read, retry so the caller never proceeds
            # without owning the tick lock.
            current = self.get_agent(agent_id)
            if current is None:
                return
            if current["status"] == "running":
                age = time.time() - (current.get("updated_at") or 0)
                if age < self._STALE_TICK_SECONDS:
                    raise ValueError(f"Agent {agent_id} is already executing a tick")

    @_db_locked
    def end_tick(self, agent_id: str) -> None:
        self._conn.execute(
            "UPDATE managed_agents SET status = 'idle', "
            "current_activity = '', updated_at = ? "
            "WHERE id = ? AND status = 'running'",
            (time.time(), agent_id),
        )
        self._conn.commit()

    # ── Checkpoints ───────────────────────────────────────────────

    _CHECKPOINT_RETENTION = 5

    @_db_locked
    def save_checkpoint(
        self,
        agent_id: str,
        tick_id: str,
        conversation_state: dict,
        tool_state: dict,
    ) -> dict:
        cp_id = uuid4().hex[:16]
        now = time.time()
        self._conn.execute(
            "INSERT INTO agent_checkpoints"
            " (id, agent_id, tick_id, conversation_state, tool_state, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (
                cp_id,
                agent_id,
                tick_id,
                json.dumps(conversation_state),
                json.dumps(tool_state),
                now,
            ),
        )
        # Prune old checkpoints beyond retention limit
        self._conn.execute(
            "DELETE FROM agent_checkpoints WHERE agent_id = ? AND id NOT IN "
            "(SELECT id FROM agent_checkpoints WHERE agent_id = ?"
            " ORDER BY created_at DESC LIMIT ?)",
            (agent_id, agent_id, self._CHECKPOINT_RETENTION),
        )
        self._conn.commit()
        return {
            "id": cp_id,
            "agent_id": agent_id,
            "tick_id": tick_id,
            "created_at": now,
        }

    @_db_locked
    def list_checkpoints(self, agent_id: str) -> list:
        rows = self._conn.execute(
            "SELECT * FROM agent_checkpoints"
            " WHERE agent_id = ? ORDER BY created_at DESC",
            (agent_id,),
        ).fetchall()
        return [self._row_to_checkpoint(r) for r in rows]

    @_db_locked
    def get_latest_checkpoint(self, agent_id: str) -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT * FROM agent_checkpoints"
            " WHERE agent_id = ? ORDER BY created_at DESC LIMIT 1",
            (agent_id,),
        ).fetchone()
        return self._row_to_checkpoint(row) if row else None

    @_db_locked
    def recover_agent(self, agent_id: str) -> dict[str, Any] | None:
        checkpoint = self.get_latest_checkpoint(agent_id)
        # Always reset to idle — clearing the error state is the primary purpose
        self.update_agent(agent_id, status="idle")
        return checkpoint

    @staticmethod
    def _row_to_checkpoint(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "agent_id": row["agent_id"],
            "tick_id": row["tick_id"],
            "conversation_state": json.loads(row["conversation_state"]),
            "tool_state": json.loads(row["tool_state"]),
            "created_at": row["created_at"],
        }

    # ── Summary memory ────────────────────────────────────────────

    @_db_locked
    def update_summary_memory(self, agent_id: str, summary: str) -> None:
        truncated = summary[:_SUMMARY_MAX]
        self._conn.execute(
            "UPDATE managed_agents SET summary_memory = ?, updated_at = ? WHERE id = ?",
            (truncated, time.time(), agent_id),
        )
        self._conn.commit()

    # ── Task CRUD ─────────────────────────────────────────────────

    @_db_locked
    def create_task(
        self, agent_id: str, description: str, status: str = "pending"
    ) -> dict[str, Any]:
        task_id = uuid.uuid4().hex[:12]
        now = time.time()
        self._conn.execute(
            "INSERT INTO agent_tasks (id, agent_id, description, status, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (task_id, agent_id, description, status, now),
        )
        self._conn.commit()
        return self._get_task(task_id)  # type: ignore[return-value]

    @_db_locked
    def list_tasks(
        self, agent_id: str, status: str | None = None
    ) -> list[dict[str, Any]]:
        query = "SELECT * FROM agent_tasks WHERE agent_id = ?"
        params: list[Any] = [agent_id]
        if status:
            query += " AND status = ?"
            params.append(status)
        query += " ORDER BY created_at DESC"
        rows = self._conn.execute(query, params).fetchall()
        return [self._row_to_task(r) for r in rows]

    @_db_locked
    def update_task(self, task_id: str, **kwargs: Any) -> dict[str, Any]:
        sets: list[str] = []
        vals: list[Any] = []
        for key in ("description", "status"):
            if key in kwargs:
                sets.append(f"{key} = ?")
                vals.append(kwargs[key])
        if "progress" in kwargs:
            sets.append("progress_json = ?")
            vals.append(json.dumps(kwargs["progress"]))
        if "findings" in kwargs:
            sets.append("findings_json = ?")
            vals.append(json.dumps(kwargs["findings"]))
        if not sets:
            return self._get_task(task_id)  # type: ignore[return-value]
        vals.append(task_id)
        self._conn.execute(
            f"UPDATE agent_tasks SET {', '.join(sets)} WHERE id = ?", vals
        )
        self._conn.commit()
        return self._get_task(task_id)  # type: ignore[return-value]

    @_db_locked
    def delete_task(self, task_id: str) -> None:
        self._conn.execute("DELETE FROM agent_tasks WHERE id = ?", (task_id,))
        self._conn.commit()

    @_db_locked
    def _get_task(self, task_id: str) -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT * FROM agent_tasks WHERE id = ?", (task_id,)
        ).fetchone()
        return self._row_to_task(row) if row else None

    # ── Channel bindings ──────────────────────────────────────────

    @_db_locked
    def bind_channel(
        self,
        agent_id: str,
        channel_type: str,
        config: dict[str, Any] | None = None,
        routing_mode: str = "dedicated",
    ) -> dict[str, Any]:
        binding_id = uuid.uuid4().hex[:12]
        session_id = uuid.uuid4().hex[:16]
        config_json = json.dumps(config or {})
        self._conn.execute(
            "INSERT INTO channel_bindings "
            "(id, agent_id, channel_type, config_json, session_id, routing_mode) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (binding_id, agent_id, channel_type, config_json, session_id, routing_mode),
        )
        self._conn.commit()
        return self._get_binding(binding_id)  # type: ignore[return-value]

    @_db_locked
    def list_channel_bindings(self, agent_id: str) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM channel_bindings WHERE agent_id = ?", (agent_id,)
        ).fetchall()
        return [self._row_to_binding(r) for r in rows]

    @_db_locked
    def unbind_channel(self, binding_id: str) -> None:
        self._conn.execute("DELETE FROM channel_bindings WHERE id = ?", (binding_id,))
        self._conn.commit()

    @_db_locked
    def _get_binding(self, binding_id: str) -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT * FROM channel_bindings WHERE id = ?", (binding_id,)
        ).fetchone()
        return self._row_to_binding(row) if row else None

    @_db_locked
    def find_binding_for_channel(
        self, channel_type: str, channel_id: str
    ) -> dict[str, Any] | None:
        """Find a dedicated binding for a specific channel."""
        rows = self._conn.execute(
            "SELECT * FROM channel_bindings WHERE channel_type = ?",
            (channel_type,),
        ).fetchall()
        for row in rows:
            binding = self._row_to_binding(row)
            config = binding.get("config", {})
            if config.get("channel") == channel_id:
                return binding
        return None

    # ── MCP server catalog ────────────────────────────────────────

    @staticmethod
    def _row_to_mcp_server(row: sqlite3.Row) -> dict[str, Any]:
        raw = row["config_json"]
        return {
            "id": row["id"],
            "name": row["name"],
            "transport": row["transport"],
            "config": json.loads(raw) if raw else {},
            "secret_ref": row["secret_ref"],
            "active": bool(row["active"]),
            "revision": int(row["revision"]),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    @staticmethod
    def _row_to_mcp_binding(row: sqlite3.Row) -> dict[str, Any]:
        raw = row["tool_selection"]
        selection = None
        if raw is not None:
            try:
                parsed = json.loads(raw)
            except (json.JSONDecodeError, TypeError):
                parsed = []
            selection = [str(n) for n in parsed] if isinstance(parsed, list) else []
        return {
            "agent_id": row["agent_id"],
            "server_id": row["server_id"],
            "active": bool(row["active"]),
            "tool_selection": selection,
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def _name_conflict(self, name: str, exclude_id: str | None = None) -> bool:
        row = self._conn.execute(
            "SELECT id FROM mcp_servers WHERE name = ? COLLATE NOCASE", (name,)
        ).fetchone()
        return row is not None and row["id"] != exclude_id

    def _require_attachable_agent(self, agent_id: str) -> None:
        row = self._conn.execute(
            "SELECT status FROM managed_agents WHERE id = ?", (agent_id,)
        ).fetchone()
        if row is None:
            raise McpNotFound("agent_not_found", "Agent not found")
        if row["status"] == "archived":
            raise McpConflict(
                "agent_archived", "Archived agents cannot use MCP servers"
            )

    @staticmethod
    def _selection_json(tool_selection: list[str] | None) -> str | None:
        if tool_selection is None:
            return None
        return json.dumps(sorted(dict.fromkeys(tool_selection)))

    @_db_locked
    def list_mcp_servers(self) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM mcp_servers ORDER BY name COLLATE NOCASE"
        ).fetchall()
        return [self._row_to_mcp_server(r) for r in rows]

    @_db_locked
    def get_mcp_server(self, server_id: str) -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT * FROM mcp_servers WHERE id = ?", (server_id,)
        ).fetchone()
        return self._row_to_mcp_server(row) if row else None

    @_db_locked
    def mcp_secret_refs(self) -> set[str]:
        rows = self._conn.execute(
            "SELECT secret_ref FROM mcp_servers WHERE secret_ref IS NOT NULL"
        ).fetchall()
        return {r["secret_ref"] for r in rows}

    @_db_locked
    def create_mcp_server(
        self,
        *,
        server_id: str,
        name: str,
        transport: str,
        config: dict[str, Any],
        secret_ref: str | None = None,
        active: bool = True,
        attach_agent_id: str | None = None,
        binding_active: bool = True,
        tool_selection: list[str] | None = None,
    ) -> dict[str, Any]:
        """Insert a server, optionally attaching it to an agent atomically."""
        now = time.time()
        with self._conn:
            if self._name_conflict(name):
                raise McpConflict(
                    "name_taken", f"An MCP server named {name!r} already exists"
                )
            if attach_agent_id is not None:
                self._require_attachable_agent(attach_agent_id)
            self._conn.execute(
                "INSERT INTO mcp_servers (id, name, transport, config_json,"
                " secret_ref, active, revision, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?)",
                (
                    server_id,
                    name,
                    transport,
                    json.dumps(config),
                    secret_ref,
                    int(active),
                    now,
                    now,
                ),
            )
            if attach_agent_id is not None:
                self._conn.execute(
                    "INSERT INTO agent_mcp_bindings (agent_id, server_id, active,"
                    " tool_selection, created_at, updated_at)"
                    " VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        attach_agent_id,
                        server_id,
                        int(binding_active),
                        self._selection_json(tool_selection),
                        now,
                        now,
                    ),
                )
        return self.get_mcp_server(server_id)  # type: ignore[return-value]

    @_db_locked
    def update_mcp_server(
        self,
        server_id: str,
        *,
        expected_revision: int | None = None,
        name: str | None = None,
        config: dict[str, Any] | None = None,
        secret_ref: str | None | EllipsisType = ...,
        active: bool | None = None,
    ) -> tuple[dict[str, Any], str | None]:
        """Update a server; return ``(server, replaced_secret_ref)``.

        Connection settings, secrets and the active flag bump ``revision``; a
        rename alone does not. With *expected_revision*, a concurrent change
        raises :class:`McpConflict` instead of being overwritten.
        """
        with self._conn:
            current = self._conn.execute(
                "SELECT * FROM mcp_servers WHERE id = ?", (server_id,)
            ).fetchone()
            if current is None:
                raise McpNotFound("server_not_found", "MCP server not found")
            if (
                expected_revision is not None
                and int(current["revision"]) != expected_revision
            ):
                raise McpConflict(
                    "revision_conflict",
                    "The MCP server was changed elsewhere; reload and try again",
                )
            sets: list[str] = []
            vals: list[Any] = []
            bump = False
            if name is not None and name != current["name"]:
                if self._name_conflict(name, exclude_id=server_id):
                    raise McpConflict(
                        "name_taken", f"An MCP server named {name!r} already exists"
                    )
                sets.append("name = ?")
                vals.append(name)
            if config is not None:
                encoded = json.dumps(config)
                if encoded != current["config_json"]:
                    sets.append("config_json = ?")
                    vals.append(encoded)
                    bump = True
            replaced_ref: str | None = None
            if secret_ref is not ... and secret_ref != current["secret_ref"]:
                sets.append("secret_ref = ?")
                vals.append(secret_ref)
                replaced_ref = current["secret_ref"]
                bump = True
            if active is not None and int(active) != int(current["active"]):
                sets.append("active = ?")
                vals.append(int(active))
                bump = True
            if sets:
                if bump:
                    sets.append("revision = revision + 1")
                sets.append("updated_at = ?")
                vals.append(time.time())
                vals.append(server_id)
                self._conn.execute(
                    f"UPDATE mcp_servers SET {', '.join(sets)} WHERE id = ?", vals
                )
        return self.get_mcp_server(server_id), replaced_ref  # type: ignore[return-value]

    @_db_locked
    def delete_mcp_server(self, server_id: str) -> tuple[dict[str, Any], list[str]]:
        """Delete a server and every grant of it; return it and the agent ids."""
        with self._conn:
            row = self._conn.execute(
                "SELECT * FROM mcp_servers WHERE id = ?", (server_id,)
            ).fetchone()
            if row is None:
                raise McpNotFound("server_not_found", "MCP server not found")
            agent_ids = [
                r["agent_id"]
                for r in self._conn.execute(
                    "SELECT agent_id FROM agent_mcp_bindings WHERE server_id = ?"
                    " ORDER BY agent_id",
                    (server_id,),
                ).fetchall()
            ]
            self._conn.execute(
                "DELETE FROM agent_mcp_bindings WHERE server_id = ?", (server_id,)
            )
            self._conn.execute("DELETE FROM mcp_servers WHERE id = ?", (server_id,))
        return self._row_to_mcp_server(row), agent_ids

    @_db_locked
    def list_mcp_bindings(
        self, *, agent_id: str | None = None, server_id: str | None = None
    ) -> list[dict[str, Any]]:
        query = "SELECT * FROM agent_mcp_bindings"
        clauses: list[str] = []
        params: list[Any] = []
        if agent_id is not None:
            clauses.append("agent_id = ?")
            params.append(agent_id)
        if server_id is not None:
            clauses.append("server_id = ?")
            params.append(server_id)
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += " ORDER BY created_at, server_id"
        rows = self._conn.execute(query, params).fetchall()
        return [self._row_to_mcp_binding(r) for r in rows]

    @_db_locked
    def get_mcp_binding(self, agent_id: str, server_id: str) -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT * FROM agent_mcp_bindings WHERE agent_id = ? AND server_id = ?",
            (agent_id, server_id),
        ).fetchone()
        return self._row_to_mcp_binding(row) if row else None

    @_db_locked
    def upsert_mcp_binding(
        self,
        agent_id: str,
        server_id: str,
        *,
        active: bool | None = None,
        tool_selection: list[str] | None | EllipsisType = ...,
    ) -> tuple[dict[str, Any], bool]:
        """Attach a server to an agent or update the attachment.

        Returns ``(binding, created)``. A new attachment is active and grants
        every permitted tool unless told otherwise.
        """
        now = time.time()
        with self._conn:
            self._require_attachable_agent(agent_id)
            if (
                self._conn.execute(
                    "SELECT 1 FROM mcp_servers WHERE id = ?", (server_id,)
                ).fetchone()
                is None
            ):
                raise McpNotFound("server_not_found", "MCP server not found")
            existing = self._conn.execute(
                "SELECT * FROM agent_mcp_bindings WHERE agent_id = ? AND server_id = ?",
                (agent_id, server_id),
            ).fetchone()
            if existing is None:
                selection = None if tool_selection is ... else tool_selection
                self._conn.execute(
                    "INSERT INTO agent_mcp_bindings (agent_id, server_id, active,"
                    " tool_selection, created_at, updated_at)"
                    " VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        agent_id,
                        server_id,
                        int(True if active is None else active),
                        self._selection_json(selection),
                        now,
                        now,
                    ),
                )
                created = True
            else:
                sets = ["updated_at = ?"]
                vals: list[Any] = [now]
                if active is not None:
                    sets.append("active = ?")
                    vals.append(int(active))
                if tool_selection is not ...:
                    sets.append("tool_selection = ?")
                    vals.append(self._selection_json(tool_selection))
                vals.extend([agent_id, server_id])
                self._conn.execute(
                    f"UPDATE agent_mcp_bindings SET {', '.join(sets)}"
                    " WHERE agent_id = ? AND server_id = ?",
                    vals,
                )
                created = False
        return self.get_mcp_binding(agent_id, server_id), created  # type: ignore[return-value]

    @_db_locked
    def delete_mcp_binding(self, agent_id: str, server_id: str) -> bool:
        with self._conn:
            cur = self._conn.execute(
                "DELETE FROM agent_mcp_bindings WHERE agent_id = ? AND server_id = ?",
                (agent_id, server_id),
            )
        return cur.rowcount > 0

    @_db_locked
    def mcp_grant_state(self, agent_id: str, server_id: str) -> dict[str, Any] | None:
        """Return the live grant of *server_id* to *agent_id*, or ``None``.

        A grant exists only while the agent is not archived, the attachment
        and the server are active, and both rows exist. Callers check this
        immediately before every tool call.
        """
        row = self._conn.execute(
            "SELECT s.*, b.tool_selection AS b_tool_selection"
            " FROM agent_mcp_bindings b"
            " JOIN mcp_servers s ON s.id = b.server_id"
            " JOIN managed_agents a ON a.id = b.agent_id"
            " WHERE b.agent_id = ? AND b.server_id = ?"
            " AND b.active = 1 AND s.active = 1 AND a.status != 'archived'",
            (agent_id, server_id),
        ).fetchone()
        if row is None:
            return None
        server = self._row_to_mcp_server(row)
        raw = row["b_tool_selection"]
        selection = None
        if raw is not None:
            try:
                parsed = json.loads(raw)
            except (json.JSONDecodeError, TypeError):
                parsed = []
            selection = [str(n) for n in parsed] if isinstance(parsed, list) else []
        server["tool_selection"] = selection
        return server

    # ── Templates ─────────────────────────────────────────────────

    @staticmethod
    def list_templates() -> list[dict[str, Any]]:
        """Discover built-in and user templates."""
        import importlib.resources
        import tomllib

        templates: list[dict[str, Any]] = []

        # Built-in templates
        try:
            tpl_dir = importlib.resources.files("alp.agents") / "templates"
            for item in tpl_dir.iterdir():
                if str(item).endswith(".toml"):
                    data = tomllib.loads(item.read_text(encoding="utf-8"))
                    tpl = data.get("template", {})
                    tpl["source"] = "built-in"
                    templates.append(tpl)
        except Exception:
            pass

        # User templates
        user_dir = get_config_dir() / "templates"
        if user_dir.is_dir():
            for f in user_dir.glob("*.toml"):
                try:
                    data = tomllib.loads(f.read_text(encoding="utf-8"))
                    tpl = data.get("template", {})
                    tpl["source"] = "user"
                    templates.append(tpl)
                except Exception:
                    pass

        return templates

    def create_from_template(
        self, template_id: str, name: str, overrides: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Create an agent from a template with optional overrides."""
        templates = self.list_templates()
        tpl = next((t for t in templates if t.get("id") == template_id), None)
        if not tpl:
            raise ValueError(f"Template not found: {template_id}")
        skip = {"id", "name", "description", "source"}
        config = {k: v for k, v in tpl.items() if k not in skip}
        if overrides:
            config.update(overrides)
        agent_type = config.pop("agent_type", "monitor_operative")

        # Expand system_prompt_template with instruction
        prompt_tpl = config.pop("system_prompt_template", "")
        if prompt_tpl:
            instruction = config.get("instruction", "")
            config["system_prompt"] = prompt_tpl.format(
                instruction=instruction or "(No specific instruction provided)",
            )

        return self.create_agent(name=name, agent_type=agent_type, config=config)

    # ── Message queue ─────────────────────────────────────────────

    @_db_locked
    def send_message(self, agent_id: str, content: str, mode: str = "queued") -> dict:
        msg_id = uuid4().hex[:16]
        now = time.time()
        _sql = (
            "INSERT INTO agent_messages"
            " (id, agent_id, direction, content, mode, status, created_at)"
            " VALUES (?, ?, 'user_to_agent', ?, ?, 'pending', ?)"
        )
        self._conn.execute(_sql, (msg_id, agent_id, content, mode, now))
        self._conn.commit()
        return {
            "id": msg_id,
            "agent_id": agent_id,
            "direction": "user_to_agent",
            "content": content,
            "mode": mode,
            "status": "pending",
            "created_at": now,
        }

    @_db_locked
    def store_agent_response(
        self,
        agent_id: str,
        content: str,
        tool_calls: list | None = None,
    ) -> dict:
        """Store an agent-to-user response message.

        ``tool_calls`` is an optional list of ``{tool, arguments, result,
        success, latency}`` dicts captured during the turn. They are stored
        as JSON alongside the message so the UI can replay them after a
        page reload.
        """
        msg_id = uuid4().hex[:16]
        now = time.time()
        tool_calls_json = json.dumps(tool_calls) if tool_calls else None
        self._conn.execute(
            "INSERT INTO agent_messages"
            " (id, agent_id, direction, content, mode, status, created_at,"
            " tool_calls)"
            " VALUES (?, ?, 'agent_to_user', ?, 'immediate', 'delivered', ?, ?)",
            (msg_id, agent_id, content, now, tool_calls_json),
        )
        self._conn.commit()
        return {
            "id": msg_id,
            "agent_id": agent_id,
            "direction": "agent_to_user",
            "content": content,
            "mode": "immediate",
            "status": "delivered",
            "created_at": now,
            "tool_calls": tool_calls or None,
        }

    @_db_locked
    def list_messages(self, agent_id: str, limit: int = 50) -> list[dict]:
        rows = self._conn.execute(
            "SELECT * FROM agent_messages"
            " WHERE agent_id = ? ORDER BY created_at DESC LIMIT ?",
            (agent_id, limit),
        ).fetchall()
        return [self._row_to_message(r) for r in rows]

    @_db_locked
    def get_pending_messages(self, agent_id: str) -> list[dict]:
        rows = self._conn.execute(
            "SELECT * FROM agent_messages"
            " WHERE agent_id = ? AND direction = 'user_to_agent'"
            " AND status = 'pending' ORDER BY created_at ASC",
            (agent_id,),
        ).fetchall()
        return [self._row_to_message(r) for r in rows]

    @_db_locked
    def mark_message_delivered(self, message_id: str) -> None:
        self._conn.execute(
            "UPDATE agent_messages SET status = 'delivered' WHERE id = ?",
            (message_id,),
        )
        self._conn.commit()

    @_db_locked
    def add_agent_response(self, agent_id: str, content: str) -> dict:
        msg_id = uuid4().hex[:16]
        now = time.time()
        _sql = (
            "INSERT INTO agent_messages"
            " (id, agent_id, direction, content, mode, status, created_at)"
            " VALUES (?, ?, 'agent_to_user', ?, 'immediate', 'responded', ?)"
        )
        self._conn.execute(_sql, (msg_id, agent_id, content, now))
        self._conn.commit()
        return {
            "id": msg_id,
            "agent_id": agent_id,
            "direction": "agent_to_user",
            "content": content,
            "mode": "immediate",
            "status": "responded",
            "created_at": now,
        }

    @staticmethod
    def _row_to_message(row: sqlite3.Row) -> dict:
        tool_calls = None
        raw = row["tool_calls"]
        if raw:
            try:
                tool_calls = json.loads(raw)
            except (json.JSONDecodeError, TypeError):
                tool_calls = None
        return {
            "id": row["id"],
            "agent_id": row["agent_id"],
            "direction": row["direction"],
            "content": row["content"],
            "mode": row["mode"],
            "status": row["status"],
            "created_at": row["created_at"],
            "tool_calls": tool_calls,
        }

    # ── Learning log ──────────────────────────────────────────

    @_db_locked
    def add_learning_log(
        self,
        agent_id: str,
        event_type: str,
        description: str = "",
        data: dict | None = None,
    ) -> dict:
        log_id = uuid4().hex[:16]
        now = time.time()
        self._conn.execute(
            "INSERT INTO agent_learning_log"
            " (id, agent_id, event_type, description, data, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (log_id, agent_id, event_type, description, json.dumps(data or {}), now),
        )
        self._conn.commit()
        return {
            "id": log_id,
            "agent_id": agent_id,
            "event_type": event_type,
            "description": description,
            "data": data or {},
            "created_at": now,
        }

    @_db_locked
    def list_learning_log(self, agent_id: str, limit: int = 50) -> list[dict]:
        rows = self._conn.execute(
            "SELECT * FROM agent_learning_log"
            " WHERE agent_id = ? ORDER BY created_at DESC LIMIT ?",
            (agent_id, limit),
        ).fetchall()
        return [
            {
                "id": r["id"],
                "agent_id": r["agent_id"],
                "event_type": r["event_type"],
                "description": r["description"],
                "data": json.loads(r["data"] or "{}"),
                "created_at": r["created_at"],
            }
            for r in rows
        ]

    # ── Row converters ────────────────────────────────────────────

    @staticmethod
    def _row_to_agent(row: sqlite3.Row) -> dict[str, Any]:
        config_raw = row["config_json"]
        return {
            "id": row["id"],
            "name": row["name"],
            "agent_type": row["agent_type"],
            "config": json.loads(config_raw) if config_raw else {},
            "status": row["status"],
            "summary_memory": row["summary_memory"] or "",
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "total_tokens": row["total_tokens"] or 0,
            "total_runs": row["total_runs"] or 0,
            "last_run_at": row["last_run_at"],
            "last_activity_at": row["last_activity_at"],
            "stall_retries": row["stall_retries"] or 0,
            "current_activity": row["current_activity"] or "",
            "input_tokens": row["input_tokens"] or 0,
            "output_tokens": row["output_tokens"] or 0,
        }

    @staticmethod
    def _row_to_task(row: sqlite3.Row) -> dict[str, Any]:
        progress_raw = row["progress_json"]
        findings_raw = row["findings_json"]
        return {
            "id": row["id"],
            "agent_id": row["agent_id"],
            "description": row["description"],
            "status": row["status"],
            "progress": json.loads(progress_raw) if progress_raw else {},
            "findings": json.loads(findings_raw) if findings_raw else [],
            "created_at": row["created_at"],
        }

    @staticmethod
    def _row_to_binding(row: sqlite3.Row) -> dict[str, Any]:
        config_raw = row["config_json"]
        return {
            "id": row["id"],
            "agent_id": row["agent_id"],
            "channel_type": row["channel_type"],
            "config": json.loads(config_raw) if config_raw else {},
            "session_id": row["session_id"] or "",
            "routing_mode": row["routing_mode"] or "auto",
        }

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
from collections.abc import Iterator
from contextlib import contextmanager
from functools import wraps
from types import EllipsisType
from typing import Any
from uuid import uuid4

from alp.agents.grants import (
    AgentChanges,
    AgentGrants,
    McpChange,
    RevisionEntry,
    StoreConflict,
    StoreNotFound,
    agents_without_grants,
    apply_changes,
    live_grant,
    parse_selection,
    read_grants,
    read_revisions,
    read_skill_assignments,
    record_revision,
)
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

# Version 3: access is explicit. ``revision`` counts changes to an agent's
# settings and grants (see alp.agents.grants); each change is logged in
# ``agent_config_revisions``. Grants of ``[tools.mcp] servers`` entries are by
# server name, connector grants by connector ID, skill assignments by package
# ID. A skill slot names its server by ID: a managed server's ID or
# ``config:<name>``, so it carries no foreign key and is removed with its
# server explicitly.
_ADD_AGENT_REVISION = """\
ALTER TABLE managed_agents ADD COLUMN revision INTEGER NOT NULL DEFAULT 1;
"""

_CREATE_AGENT_CONFIG_REVISIONS = """\
CREATE TABLE IF NOT EXISTS agent_config_revisions (
    agent_id     TEXT NOT NULL REFERENCES managed_agents(id) ON DELETE CASCADE,
    revision     INTEGER NOT NULL,
    actor        TEXT NOT NULL DEFAULT '',
    summary_json TEXT NOT NULL DEFAULT '{}',
    created_at   REAL NOT NULL,
    PRIMARY KEY (agent_id, revision)
);
"""

_CREATE_AGENT_CONFIG_MCP_GRANTS = """\
CREATE TABLE IF NOT EXISTS agent_config_mcp_grants (
    agent_id       TEXT NOT NULL REFERENCES managed_agents(id) ON DELETE CASCADE,
    server_name    TEXT NOT NULL,
    active         INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    tool_selection TEXT,
    created_at     REAL NOT NULL,
    updated_at     REAL NOT NULL,
    PRIMARY KEY (agent_id, server_name)
);
"""

_CREATE_AGENT_CONNECTOR_GRANTS = """\
CREATE TABLE IF NOT EXISTS agent_connector_grants (
    agent_id       TEXT NOT NULL REFERENCES managed_agents(id) ON DELETE CASCADE,
    connector_id   TEXT NOT NULL,
    active         INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    tool_selection TEXT,
    search         INTEGER NOT NULL DEFAULT 1 CHECK (search IN (0, 1)),
    created_at     REAL NOT NULL,
    updated_at     REAL NOT NULL,
    PRIMARY KEY (agent_id, connector_id)
);
"""

_CREATE_AGENT_SKILL_ASSIGNMENTS = """\
CREATE TABLE IF NOT EXISTS agent_skill_assignments (
    agent_id    TEXT NOT NULL REFERENCES managed_agents(id) ON DELETE CASCADE,
    skill_id    TEXT NOT NULL,
    active      INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    created_at  REAL NOT NULL,
    updated_at  REAL NOT NULL,
    PRIMARY KEY (agent_id, skill_id)
);
"""

_CREATE_AGENT_SKILL_ASSIGNMENTS_SKILL_INDEX = """\
CREATE INDEX IF NOT EXISTS idx_agent_skill_assignments_skill
    ON agent_skill_assignments (skill_id);
"""

_CREATE_AGENT_SKILL_MCP_SLOTS = """\
CREATE TABLE IF NOT EXISTS agent_skill_mcp_slots (
    agent_id   TEXT NOT NULL,
    skill_id   TEXT NOT NULL,
    slot       TEXT NOT NULL,
    server_id  TEXT NOT NULL,
    PRIMARY KEY (agent_id, skill_id, slot),
    FOREIGN KEY (agent_id, skill_id)
        REFERENCES agent_skill_assignments (agent_id, skill_id) ON DELETE CASCADE
);
"""

_CREATE_AGENT_SKILL_MCP_SLOTS_SERVER_INDEX = """\
CREATE INDEX IF NOT EXISTS idx_agent_skill_mcp_slots_server
    ON agent_skill_mcp_slots (server_id);
"""

# Version 4: teams. A team has one lead (also a member row) and members that
# the lead may delegate to; an agent can be on several teams. Teams, members
# and runs are archived, never deleted, so run history keeps its references.
# A run is a tree: ``team_runs`` holds the root run, ``team_delegations`` each
# delegated task with its parent delegation (NULL for the lead's own).
_CREATE_TEAMS = """\
CREATE TABLE IF NOT EXISTS teams (
    id             TEXT PRIMARY KEY,
    name           TEXT NOT NULL,
    description    TEXT NOT NULL DEFAULT '',
    lead_agent_id  TEXT NOT NULL REFERENCES managed_agents(id),
    status         TEXT NOT NULL DEFAULT 'active'
                   CHECK (status IN ('active', 'paused', 'archived')),
    revision       INTEGER NOT NULL DEFAULT 1,
    settings_json  TEXT NOT NULL DEFAULT '{}',
    schedule_type  TEXT NOT NULL DEFAULT 'manual'
                   CHECK (schedule_type IN ('manual', 'cron', 'interval')),
    schedule_value TEXT NOT NULL DEFAULT '',
    schedule_task  TEXT NOT NULL DEFAULT '',
    created_at     REAL NOT NULL,
    updated_at     REAL NOT NULL
);
"""

_CREATE_TEAMS_LEAD_INDEX = """\
CREATE INDEX IF NOT EXISTS idx_teams_lead ON teams (lead_agent_id);
"""

_CREATE_TEAM_MEMBERS = """\
CREATE TABLE IF NOT EXISTS team_members (
    team_id        TEXT NOT NULL REFERENCES teams(id),
    agent_id       TEXT NOT NULL REFERENCES managed_agents(id),
    role           TEXT NOT NULL CHECK (role IN ('lead', 'member')),
    description    TEXT NOT NULL DEFAULT '',
    tool_scope     TEXT NOT NULL DEFAULT '[]',
    share_context  INTEGER NOT NULL DEFAULT 0 CHECK (share_context IN (0, 1)),
    leads_team_id  TEXT REFERENCES teams(id),
    active         INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    created_at     REAL NOT NULL,
    updated_at     REAL NOT NULL,
    PRIMARY KEY (team_id, agent_id)
);
"""

_CREATE_TEAM_REVISIONS = """\
CREATE TABLE IF NOT EXISTS team_revisions (
    team_id      TEXT NOT NULL REFERENCES teams(id),
    revision     INTEGER NOT NULL,
    actor        TEXT NOT NULL DEFAULT '',
    changes_json TEXT NOT NULL DEFAULT '[]',
    created_at   REAL NOT NULL,
    PRIMARY KEY (team_id, revision)
);
"""

_CREATE_TEAM_MEMBERS_AGENT_INDEX = """\
CREATE INDEX IF NOT EXISTS idx_team_members_agent ON team_members (agent_id);
"""

_CREATE_TEAM_RUNS = """\
CREATE TABLE IF NOT EXISTS team_runs (
    id              TEXT PRIMARY KEY,
    team_id         TEXT NOT NULL REFERENCES teams(id),
    team_revision   INTEGER NOT NULL,
    lead_agent_id   TEXT NOT NULL,
    actor           TEXT NOT NULL,
    trigger         TEXT NOT NULL DEFAULT 'api',
    owner           TEXT NOT NULL DEFAULT '',
    idempotency_key TEXT,
    request_digest  TEXT NOT NULL DEFAULT '',
    task            TEXT NOT NULL,
    status          TEXT NOT NULL,
    reason          TEXT NOT NULL DEFAULT '',
    result          TEXT NOT NULL DEFAULT '',
    tokens_used     INTEGER NOT NULL DEFAULT 0,
    delegations     INTEGER NOT NULL DEFAULT 0,
    trace_id        TEXT NOT NULL DEFAULT '',
    started_at      REAL NOT NULL,
    ended_at        REAL
);
"""

_CREATE_TEAM_RUNS_TEAM_INDEX = """\
CREATE INDEX IF NOT EXISTS idx_team_runs_team ON team_runs (team_id, started_at);
"""

_CREATE_TEAM_RUNS_STATUS_INDEX = """\
CREATE INDEX IF NOT EXISTS idx_team_runs_status ON team_runs (status);
"""

_CREATE_TEAM_RUNS_IDEMPOTENCY_INDEX = """\
CREATE UNIQUE INDEX IF NOT EXISTS idx_team_runs_idempotency
    ON team_runs (actor, idempotency_key) WHERE idempotency_key IS NOT NULL;
"""

_CREATE_TEAM_DELEGATIONS = """\
CREATE TABLE IF NOT EXISTS team_delegations (
    id              TEXT PRIMARY KEY,
    run_id          TEXT NOT NULL REFERENCES team_runs(id),
    parent_id       TEXT REFERENCES team_delegations(id),
    team_id         TEXT NOT NULL,
    from_agent_id   TEXT NOT NULL,
    agent_id        TEXT NOT NULL,
    depth           INTEGER NOT NULL,
    task            TEXT NOT NULL,
    context         TEXT NOT NULL DEFAULT '',
    status          TEXT NOT NULL,
    reason          TEXT NOT NULL DEFAULT '',
    result          TEXT NOT NULL DEFAULT '',
    tokens_reserved INTEGER NOT NULL DEFAULT 0,
    tokens_used     INTEGER NOT NULL DEFAULT 0,
    trace_id        TEXT NOT NULL DEFAULT '',
    started_at      REAL NOT NULL,
    ended_at        REAL
);
"""

_CREATE_TEAM_DELEGATIONS_RUN_INDEX = """\
CREATE INDEX IF NOT EXISTS idx_team_delegations_run
    ON team_delegations (run_id, started_at);
"""

_CREATE_TEAM_DELEGATIONS_PARENT_INDEX = """\
CREATE INDEX IF NOT EXISTS idx_team_delegations_parent
    ON team_delegations (parent_id);
"""

_CREATE_TEAM_DELEGATIONS_STATUS_INDEX = """\
CREATE INDEX IF NOT EXISTS idx_team_delegations_status
    ON team_delegations (status);
"""

# Version 5: ``running`` is the lock of a tick. Its token says which tick holds it,
# so a tick that lost the lock cannot release the one of its successor.
_ADD_AGENT_TICK_TOKEN = """\
ALTER TABLE managed_agents ADD COLUMN tick_token TEXT NOT NULL DEFAULT '';
"""

# A pause during a tick waits here until end_tick() applies it. A column and not
# memory: `alp agents pause` runs in another process than the server that runs
# the tick.
_ADD_AGENT_PAUSE_PENDING = """\
ALTER TABLE managed_agents ADD COLUMN pause_pending INTEGER NOT NULL DEFAULT 0
    CHECK (pause_pending IN (0, 1));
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
    Migration(
        3,
        "explicit grants: revisions, connector and config-server grants, skills",
        execute_all(
            _ADD_AGENT_REVISION,
            _CREATE_AGENT_CONFIG_REVISIONS,
            _CREATE_AGENT_CONFIG_MCP_GRANTS,
            _CREATE_AGENT_CONNECTOR_GRANTS,
            _CREATE_AGENT_SKILL_ASSIGNMENTS,
            _CREATE_AGENT_SKILL_ASSIGNMENTS_SKILL_INDEX,
            _CREATE_AGENT_SKILL_MCP_SLOTS,
            _CREATE_AGENT_SKILL_MCP_SLOTS_SERVER_INDEX,
        ),
    ),
    Migration(
        4,
        "teams, team members, team runs and delegations",
        execute_all(
            _CREATE_TEAMS,
            _CREATE_TEAMS_LEAD_INDEX,
            _CREATE_TEAM_MEMBERS,
            _CREATE_TEAM_MEMBERS_AGENT_INDEX,
            _CREATE_TEAM_REVISIONS,
            _CREATE_TEAM_RUNS,
            _CREATE_TEAM_RUNS_TEAM_INDEX,
            _CREATE_TEAM_RUNS_STATUS_INDEX,
            _CREATE_TEAM_RUNS_IDEMPOTENCY_INDEX,
            _CREATE_TEAM_DELEGATIONS,
            _CREATE_TEAM_DELEGATIONS_RUN_INDEX,
            _CREATE_TEAM_DELEGATIONS_PARENT_INDEX,
            _CREATE_TEAM_DELEGATIONS_STATUS_INDEX,
        ),
    ),
    Migration(
        5,
        "the tick's owner and a pause that waits for the tick",
        execute_all(_ADD_AGENT_TICK_TOKEN, _ADD_AGENT_PAUSE_PENDING),
    ),
)

# MCP catalog updates use ``...`` for "leave unchanged": unlike a module-level
# object() sentinel it stays the same object if this module is reloaded.


# Rolling summary fed back into the next tick's prompt, so it stays bounded.
# The findings the UI/CLI show come from here, so it must hold a full research
# report: 16k chars (~4k tokens) does, while keeping per-tick prompt growth in
# check.
_SUMMARY_MAX = 16000

# The status of an agent once its tick is over.
_STATUS_AFTER_TICK = "CASE WHEN pause_pending THEN 'paused' ELSE 'idle' END"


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
    # bumps updated_at at start and on every tool/inference event, and a chat
    # turn holds keep_tick_alive(), so a live tick stays well under this window.
    _STALE_TICK_SECONDS = 600
    _TICK_HEARTBEAT_SECONDS = 10.0

    # What a tick reports when it fails. None of these lifts an operator's
    # pause: the scheduler retries an agent in ``error``, but not a paused one.
    _FAILURE_STATUSES = frozenset({"error", "needs_attention", "budget_exceeded"})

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

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """The store's connection, locked, in one transaction.

        For stores that share ``agents.db`` (teams): the block commits on
        success and rolls back on an exception.
        """
        with self._db_lock, self._conn:
            yield self._conn

    @contextmanager
    def reading(self) -> Iterator[sqlite3.Connection]:
        """The store's connection, locked, for reads."""
        with self._db_lock:
            yield self._conn

    @_db_locked
    def _clear_stale_running_state(self) -> None:
        """Reset any agent stuck in ``status='running'`` on startup.

        Tick worker threads are ``daemon=True`` — when the server process
        exits (SIGTERM, crash, restart), they die without running the
        ``finally`` clause that calls :meth:`end_tick`, leaving the DB row
        in ``running`` forever. The :meth:`start_tick` guard then rejects
        every subsequent run with "Agent is already running".

        The server boot holds zero tick locks by definition, so any persisted
        ``running`` is a zombie. Sweep it back to ``idle`` (``paused`` if a
        pause was waiting for the tick) and clear the activity string so the
        UI doesn't show a stale "Preparing tick..." indicator. Call this only
        from a process that owns tick execution.
        """
        cur = self._conn.execute(
            f"UPDATE managed_agents SET status = {_STATUS_AFTER_TICK},"
            " pause_pending = 0, current_activity = '',"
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
        *,
        grants: AgentChanges | None = None,
        actor: str = "",
    ) -> dict[str, Any]:
        """Create an agent, with its first grants in the same transaction."""
        agent_id = uuid.uuid4().hex[:12]
        now = time.time()
        config_json = json.dumps(dict(config or {}))
        with self._conn:
            self._conn.execute(
                "INSERT INTO managed_agents"
                " (id, name, agent_type, config_json,"
                " status, summary_memory, created_at, updated_at, revision)"
                " VALUES (?, ?, ?, ?, 'idle', '', ?, ?, 1)",
                (agent_id, name, agent_type, config_json, now, now),
            )
            record_revision(self._conn, agent_id, 1, actor, {"created": True}, now=now)
            if grants is not None and not grants.is_empty():
                apply_changes(
                    self._conn,
                    agent_id,
                    grants,
                    expected_revision=1,
                    actor=actor,
                    now=now,
                )
        return self.get_agent(agent_id)  # type: ignore[return-value]

    @_db_locked
    def apply_changes(
        self,
        agent_id: str,
        changes: AgentChanges,
        *,
        expected_revision: int | None,
        actor: str,
    ) -> dict[str, Any]:
        """Apply settings and grant changes atomically; return the agent.

        Raises :class:`StoreConflict` when *expected_revision* is stale.
        """
        with self._conn:
            apply_changes(
                self._conn,
                agent_id,
                changes,
                expected_revision=expected_revision,
                actor=actor,
            )
        return self.get_agent(agent_id)  # type: ignore[return-value]

    @_db_locked
    def grants(self, agent_id: str) -> AgentGrants:
        """Every grant row of *agent_id* (also of an archived agent)."""
        return read_grants(self._conn, agent_id)

    @_db_locked
    def revisions(self, agent_id: str, *, limit: int = 50) -> list[RevisionEntry]:
        return read_revisions(self._conn, agent_id, limit=limit)

    @_db_locked
    def list_skill_assignments(
        self, *, skill_id: str | None = None, agent_id: str | None = None
    ) -> list[dict[str, Any]]:
        """Skill assignments of agents that are not archived."""
        return read_skill_assignments(self._conn, agent_id=agent_id, skill_id=skill_id)

    @_db_locked
    def connector_grant(
        self, agent_id: str, connector_id: str
    ) -> dict[str, Any] | None:
        """The live connector grant, or ``None`` (missing, off, or archived)."""
        return live_grant(
            self._conn, "agent_connector_grants", "connector_id", agent_id, connector_id
        )

    @_db_locked
    def config_mcp_grant(
        self, agent_id: str, server_name: str
    ) -> dict[str, Any] | None:
        """The live grant of a ``[tools.mcp] servers`` entry, or ``None``."""
        return live_grant(
            self._conn,
            "agent_config_mcp_grants",
            "server_name",
            agent_id,
            server_name.strip().lower(),
        )

    @_db_locked
    def config_mcp_grantees(self, server_name: str) -> list[dict[str, Any]]:
        """``{agent_id, active}`` of every agent granted a ``[tools.mcp]`` server."""
        rows = self._conn.execute(
            "SELECT agent_id, active FROM agent_config_mcp_grants "
            "WHERE server_name = ?",
            (server_name.strip().lower(),),
        ).fetchall()
        return [{"agent_id": r["agent_id"], "active": bool(r["active"])} for r in rows]

    @_db_locked
    def agents_without_grants(self) -> list[dict[str, Any]]:
        """Live agents with no grant at all (to re-grant after the upgrade)."""
        return agents_without_grants(self._conn)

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
        """Update runtime state: status, activity and usage counters.

        Settings (name, type, config) and grants change only through
        :meth:`apply_changes`, which checks and bumps the revision.
        """
        settings = {"name", "agent_type", "config"} & kwargs.keys()
        if settings:
            raise TypeError(
                f"update_agent does not change {sorted(settings)}; use apply_changes"
            )
        sets: list[str] = []
        vals: list[Any] = []
        if "status" in kwargs:
            # Runtime updates never bring an archived agent back (a tick that
            # ends after the agent was archived must not reactivate it), and a
            # failed tick leaves a paused agent paused. ``running`` is the lock
            # of a tick, which only end_tick() releases.
            status = kwargs["status"]
            sets.append(
                "status = CASE WHEN status IN ('archived', 'running')"
                " OR (status = 'paused' AND ?) THEN status ELSE ? END"
            )
            vals.extend([status in self._FAILURE_STATUSES, status])
        if "current_activity" in kwargs:
            sets.append("current_activity = ?")
            vals.append(kwargs["current_activity"])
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
        self._conn.commit()
        return self.get_agent(agent_id)  # type: ignore[return-value]

    @_db_locked
    def delete_agent(self, agent_id: str, *, actor: str = "") -> None:
        """Archive an agent.

        An archived agent can be read but not changed, and none of its grants
        give access (they are kept as a record of what it had).
        """
        with self._conn:
            apply_changes(
                self._conn,
                agent_id,
                AgentChanges(archive=True),
                expected_revision=None,
                actor=actor,
            )

    @_db_locked
    def pause_agent(self, agent_id: str) -> dict[str, Any]:
        """Pause the agent, now or when its running tick ends; return the agent.

        ``pause_pending`` is true in the second case.
        """
        return self._set_status(agent_id, "paused")

    @_db_locked
    def resume_agent(self, agent_id: str) -> dict[str, Any]:
        """Lift a pause, also one that waits for the tick; return the agent."""
        return self._set_status(agent_id, "idle")

    @_db_locked
    def _set_status(self, agent_id: str, status: str) -> dict[str, Any]:
        """Set an operator-chosen status; an archived agent stays archived.

        ``running`` is the lock of a tick: writing over it would let a second
        tick start beside the first. While the tick is alive, only the wish is
        stored, and :meth:`end_tick` applies it. ``updated_at`` stays as it is
        then, because it is the tick's sign of life.
        """
        now = time.time()
        stale_before = now - self._STALE_TICK_SECONDS
        # One transaction: no tick can start between the two statements.
        with self._conn:
            cursor = self._conn.execute(
                "UPDATE managed_agents SET pause_pending = ?"
                " WHERE id = ? AND status = 'running' AND updated_at > ?",
                (int(status == "paused"), agent_id, stale_before),
            )
            if cursor.rowcount == 0:
                cursor = self._conn.execute(
                    "UPDATE managed_agents SET status = ?, pause_pending = 0,"
                    " updated_at = ? WHERE id = ? AND status != 'archived'",
                    (status, now, agent_id),
                )
            if cursor.rowcount == 0:
                self._refuse_missing_or_archived(agent_id)
        return self.get_agent(agent_id)  # type: ignore[return-value]

    def _refuse_missing_or_archived(self, agent_id: str) -> None:
        row = self._conn.execute(
            "SELECT status FROM managed_agents WHERE id = ?", (agent_id,)
        ).fetchone()
        if row is None:
            raise StoreNotFound("agent_not_found", f"No agent {agent_id!r}")
        if row["status"] == "archived":
            raise StoreConflict(
                "agent_archived", "The agent is archived and cannot be changed"
            )

    # ── Tick concurrency guard ────────────────────────────────────

    @_db_locked
    def start_tick(self, agent_id: str) -> str:
        """Mark agent as running. Raises ValueError if already running.

        Returns the token that :meth:`end_tick` needs to release this tick.

        An archived agent never runs: ``StoreConflict``. A paused one may
        (someone wrote to it), and :meth:`end_tick` pauses it again.

        A row that has been ``running`` longer than ``_STALE_TICK_SECONDS``
        without any update is treated as a zombie left by a dead worker and
        overtaken rather than refused — otherwise a crash with no server
        around to sweep it would wedge the agent forever.

        The state transition is a single conditional SQLite update.  The
        read-before-write approach is racy when two workers start together:
        both can observe ``idle`` and then mark the row ``running``.  The
        conditional update lets SQLite choose exactly one winner, including
        when workers use separate connections or processes.  It also requires
        the status that was read, so an agent that is archived or paused in
        between is looked at again instead of being overwritten.
        """
        token = uuid4().hex
        while True:
            now = time.time()
            stale_before = now - self._STALE_TICK_SECONDS
            agent = self.get_agent(agent_id)
            if agent is None or agent["status"] == "archived":
                self._refuse_missing_or_archived(agent_id)

            was_stale = (
                agent["status"] == "running"
                and (agent.get("updated_at") or 0) <= stale_before
            )
            cursor = self._conn.execute(
                "UPDATE managed_agents SET status = 'running', tick_token = ?, "
                # A paused agent is paused again after the tick, and a pause
                # that waited for the overtaken tick now waits for this one.
                "pause_pending = CASE status WHEN 'paused' THEN 1 "
                "WHEN 'running' THEN pause_pending ELSE 0 END, "
                "updated_at = ?, last_activity_at = ? "
                "WHERE id = ? AND status = ? AND "
                "(status != 'running' OR updated_at <= ?)",
                (token, now, now, agent_id, agent["status"], stale_before),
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
                return token

            # Another connection acquired the lock after our read.  If that
            # lock is still fresh, this caller loses; if it ended between the
            # failed update and this read, retry so the caller never proceeds
            # without owning the tick lock.
            current = self.get_agent(agent_id)
            if current is not None and current["status"] == "running":
                age = time.time() - (current.get("updated_at") or 0)
                if age < self._STALE_TICK_SECONDS:
                    raise ValueError(f"Agent {agent_id} is already executing a tick")

    def end_tick(self, agent_id: str, token: str) -> None:
        """Release the tick: to ``paused`` if a pause is pending, else ``idle``.

        Does nothing when the tick of *token* no longer holds the lock, because
        it was taken for dead and another tick may run by now.
        """
        self._release_tick(agent_id, "tick_token = ?", token)

    def release_stalled_tick(self, agent_id: str, last_activity_at: float) -> bool:
        """Release a tick without a sign of life since *last_activity_at*.

        False when it has ended or moved on in the meantime.
        """
        return self._release_tick(agent_id, "last_activity_at = ?", last_activity_at)

    @_db_locked
    def _release_tick(self, agent_id: str, condition: str, value: Any) -> bool:
        with self._conn:
            cursor = self._conn.execute(
                f"UPDATE managed_agents SET status = {_STATUS_AFTER_TICK}, "
                "pause_pending = 0, current_activity = '', updated_at = ? "
                f"WHERE id = ? AND status = 'running' AND {condition}",
                (time.time(), agent_id, value),
            )
        return cursor.rowcount > 0

    @contextmanager
    def keep_tick_alive(self, agent_id: str, token: str) -> Iterator[None]:
        """Show signs of life for the tick of *token* while the block runs.

        For a chat turn, whose caller waits for it: a model call or an approval
        may take longer than a tick can be silent before it is taken for dead.
        """
        ended = threading.Event()

        def beat() -> None:
            while not ended.wait(self._TICK_HEARTBEAT_SECONDS):
                try:
                    if not self._touch_tick(agent_id, token):
                        return
                except sqlite3.Error:
                    logger.warning(
                        "Agent %s: could not refresh the tick", agent_id, exc_info=True
                    )

        threading.Thread(
            target=beat, name=f"agent-tick-heartbeat-{agent_id}", daemon=True
        ).start()
        try:
            yield
        finally:
            ended.set()

    @_db_locked
    def _touch_tick(self, agent_id: str, token: str) -> bool:
        now = time.time()
        with self._conn:
            cursor = self._conn.execute(
                "UPDATE managed_agents SET updated_at = ?, last_activity_at = ?"
                " WHERE id = ? AND status = 'running' AND tick_token = ?",
                (now, now, agent_id, token),
            )
        return cursor.rowcount > 0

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
        """Clear an error state back to idle.

        Refused (:class:`StoreConflict`) for an archived agent and while a tick
        is alive; the lock of a dead tick is released.
        """
        checkpoint = self.get_latest_checkpoint(agent_id)
        now = time.time()
        with self._conn:
            cursor = self._conn.execute(
                "UPDATE managed_agents SET status = CASE WHEN status = 'running'"
                f" THEN {_STATUS_AFTER_TICK} ELSE 'idle' END,"
                " pause_pending = 0, updated_at = ?"
                " WHERE id = ? AND status != 'archived'"
                " AND (status != 'running' OR updated_at <= ?)",
                (now, agent_id, now - self._STALE_TICK_SECONDS),
            )
            if cursor.rowcount == 0:
                self._refuse_missing_or_archived(agent_id)
                raise StoreConflict(
                    "agent_running",
                    "The agent is running. Recover it after the run ends",
                )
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
        return {
            "agent_id": row["agent_id"],
            "server_id": row["server_id"],
            "active": bool(row["active"]),
            "tool_selection": parse_selection(row["tool_selection"]),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def _name_conflict(self, name: str, exclude_id: str | None = None) -> bool:
        row = self._conn.execute(
            "SELECT id FROM mcp_servers WHERE name = ? COLLATE NOCASE", (name,)
        ).fetchone()
        return row is not None and row["id"] != exclude_id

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
        actor: str = "",
    ) -> dict[str, Any]:
        """Insert a server, optionally attaching it to an agent atomically."""
        now = time.time()
        with self._conn:
            if self._name_conflict(name):
                raise StoreConflict(
                    "name_taken", f"An MCP server named {name!r} already exists"
                )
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
                apply_changes(
                    self._conn,
                    attach_agent_id,
                    AgentChanges(
                        mcp=(
                            McpChange(
                                server_id,
                                active=binding_active,
                                tool_selection=tool_selection,
                            ),
                        )
                    ),
                    expected_revision=None,
                    actor=actor,
                    now=now,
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
        raises :class:`StoreConflict` instead of being overwritten.
        """
        with self._conn:
            current = self._conn.execute(
                "SELECT * FROM mcp_servers WHERE id = ?", (server_id,)
            ).fetchone()
            if current is None:
                raise StoreNotFound("server_not_found", "MCP server not found")
            if (
                expected_revision is not None
                and int(current["revision"]) != expected_revision
            ):
                raise StoreConflict(
                    "revision_conflict",
                    "The MCP server was changed elsewhere; reload and try again",
                )
            sets: list[str] = []
            vals: list[Any] = []
            bump = False
            if name is not None and name != current["name"]:
                if self._name_conflict(name, exclude_id=server_id):
                    raise StoreConflict(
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
    def delete_mcp_server(
        self, server_id: str, *, actor: str = ""
    ) -> tuple[dict[str, Any], list[str]]:
        """Delete a server, every grant of it and every skill slot bound to it.

        Returns the server and the IDs of the agents that lost a grant or a
        slot binding; each live one gets a new revision.
        """
        now = time.time()
        with self._conn:
            row = self._conn.execute(
                "SELECT * FROM mcp_servers WHERE id = ?", (server_id,)
            ).fetchone()
            if row is None:
                raise StoreNotFound("server_not_found", "MCP server not found")
            agent_ids = sorted(
                {
                    r["agent_id"]
                    for r in self._conn.execute(
                        "SELECT agent_id FROM agent_mcp_bindings WHERE server_id = ?"
                        " UNION SELECT agent_id FROM agent_skill_mcp_slots"
                        " WHERE server_id = ?",
                        (server_id, server_id),
                    ).fetchall()
                }
            )
            self._conn.execute(
                "DELETE FROM agent_skill_mcp_slots WHERE server_id = ?", (server_id,)
            )
            self._conn.execute(
                "DELETE FROM agent_mcp_bindings WHERE server_id = ?", (server_id,)
            )
            self._conn.execute("DELETE FROM mcp_servers WHERE id = ?", (server_id,))
            for agent_id in agent_ids:
                live = self._conn.execute(
                    "SELECT revision FROM managed_agents"
                    " WHERE id = ? AND status != 'archived'",
                    (agent_id,),
                ).fetchone()
                if live is None:
                    continue
                revision = int(live["revision"]) + 1
                self._conn.execute(
                    "UPDATE managed_agents SET revision = ?, updated_at = ?"
                    " WHERE id = ?",
                    (revision, now, agent_id),
                )
                record_revision(
                    self._conn,
                    agent_id,
                    revision,
                    actor,
                    {"mcp_server_deleted": server_id},
                    now=now,
                )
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
        expected_revision: int | None = None,
        actor: str = "",
    ) -> tuple[dict[str, Any], bool]:
        """Grant a managed server to an agent or update the grant.

        Returns ``(binding, created)``. A new grant is active and covers every
        permitted tool unless told otherwise.
        """
        with self._conn:
            created = (
                self._conn.execute(
                    "SELECT 1 FROM agent_mcp_bindings"
                    " WHERE agent_id = ? AND server_id = ?",
                    (agent_id, server_id),
                ).fetchone()
                is None
            )
            apply_changes(
                self._conn,
                agent_id,
                AgentChanges(
                    mcp=(
                        McpChange(
                            server_id, active=active, tool_selection=tool_selection
                        ),
                    )
                ),
                expected_revision=expected_revision,
                actor=actor,
            )
        return self.get_mcp_binding(agent_id, server_id), created  # type: ignore[return-value]

    @_db_locked
    def delete_mcp_binding(
        self,
        agent_id: str,
        server_id: str,
        *,
        expected_revision: int | None = None,
        actor: str = "",
    ) -> bool:
        """Revoke a managed server from an agent. Its slot bindings stay."""
        with self._conn:
            if (
                self._conn.execute(
                    "SELECT 1 FROM agent_mcp_bindings"
                    " WHERE agent_id = ? AND server_id = ?",
                    (agent_id, server_id),
                ).fetchone()
                is None
            ):
                return False
            apply_changes(
                self._conn,
                agent_id,
                AgentChanges(mcp=(McpChange(server_id, remove=True),)),
                expected_revision=expected_revision,
                actor=actor,
            )
        return True

    @_db_locked
    def mcp_grant_state(self, agent_id: str, server_id: str) -> dict[str, Any] | None:
        """Return the live grant of *server_id* to *agent_id*, or ``None``.

        The agent must not be archived, the server must be active, and the
        agent needs an active grant row; its tool selection limits the tools
        (``None``: every permitted tool). Callers check this immediately
        before every tool call.
        """
        row = self._conn.execute(
            "SELECT s.*, b.tool_selection AS b_tool_selection"
            " FROM mcp_servers s"
            " JOIN agent_mcp_bindings b ON b.server_id = s.id"
            " JOIN managed_agents a ON a.id = b.agent_id"
            " WHERE b.agent_id = ? AND s.id = ? AND s.active = 1 AND b.active = 1"
            " AND a.status != 'archived'",
            (agent_id, server_id),
        ).fetchone()
        if row is None:
            return None
        server = self._row_to_mcp_server(row)
        server["tool_selection"] = parse_selection(row["b_tool_selection"])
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
            # The running tick goes on, and the agent is paused after it.
            "pause_pending": row["status"] == "running" and bool(row["pause_pending"]),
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
            "revision": int(row["revision"]),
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

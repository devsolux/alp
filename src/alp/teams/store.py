"""Teams, memberships, runs and delegations in ``agents.db``.

The tables come from the agent store's schema (version 4). Team history is
never deleted: a member taken off a team keeps its row with ``active = 0``,
and an archived team keeps its runs and delegations.
"""

from __future__ import annotations

import json
import os
import socket
import sqlite3
import time
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from alp.agents.grants import StoreConflict, StoreInvalid, StoreNotFound

TEAM_STATUSES = ("active", "paused", "archived")
SCHEDULE_TYPES = ("manual", "cron", "interval")

# Run and delegation outcomes.
RUN_RUNNING = "running"
RUN_COMPLETED = "completed"
RUN_FAILED = "failed"
RUN_CANCELLED = "cancelled"
RUN_TIMEOUT = "timeout"
RUN_REVIEW_NEEDED = "review_needed"
RUN_INTERRUPTED = "interrupted"
RUN_FINAL = frozenset(
    {
        RUN_COMPLETED,
        RUN_FAILED,
        RUN_CANCELLED,
        RUN_TIMEOUT,
        RUN_REVIEW_NEEDED,
        RUN_INTERRUPTED,
    }
)


def new_team_id() -> str:
    return f"team_{uuid.uuid4().hex[:16]}"


def new_team_run_id() -> str:
    return f"trun_{uuid.uuid4().hex}"


def new_delegation_id() -> str:
    return f"dlg_{uuid.uuid4().hex}"


def process_owner() -> str:
    """This process, as recorded on the runs it starts."""
    return f"{socket.gethostname()}:{os.getpid()}"


def owner_alive(owner: str) -> bool:
    """Whether the process that recorded *owner* is still running.

    A run owned by another host is left alone: this machine cannot tell.
    """
    host, _, pid = owner.rpartition(":")
    if not host:
        return False
    if host != socket.gethostname():
        return True
    try:
        pid_value = int(pid)
    except ValueError:
        return False
    if pid_value == os.getpid():
        return True
    try:
        os.kill(pid_value, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


@dataclass(frozen=True, slots=True)
class MemberSpec:
    """One membership as written: the lead or a member."""

    agent_id: str
    role: str = "member"  # lead or member
    description: str = ""
    tool_scope: tuple[str, ...] = ()
    share_context: bool = False
    leads_team_id: str | None = None

    def to_json(self) -> dict[str, Any]:
        return {
            "agent_id": self.agent_id,
            "role": self.role,
            "description": self.description,
            "tool_scope": list(self.tool_scope),
            "share_context": self.share_context,
            "leads_team_id": self.leads_team_id,
        }


@dataclass(frozen=True, slots=True)
class TeamSpec:
    """A whole team as written: the lead is one of *members*."""

    name: str
    lead_agent_id: str
    description: str = ""
    settings: Mapping[str, Any] = field(default_factory=dict)
    schedule_type: str = "manual"
    schedule_value: str = ""
    schedule_task: str = ""
    members: Sequence[MemberSpec] = ()

    def to_json(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "lead_agent_id": self.lead_agent_id,
            "settings": dict(self.settings),
            "schedule": {
                "type": self.schedule_type,
                "value": self.schedule_value,
                "task": self.schedule_task,
            },
            "members": [m.to_json() for m in self.members],
        }


def find_cycle(start: str, links: Mapping[str, Iterable[str]]) -> list[str] | None:
    """A path of team IDs from *start* back to itself through *links*.

    *links* maps a team to the teams its members lead for nested delegation.
    """
    path: list[str] = [start]
    on_path = {start}
    done: set[str] = set()

    def visit(team: str) -> list[str] | None:
        for nxt in links.get(team, ()):
            if nxt == start:
                return [*path, start]
            if nxt in on_path or nxt in done:
                continue
            path.append(nxt)
            on_path.add(nxt)
            found = visit(nxt)
            if found:
                return found
            on_path.discard(path.pop())
            done.add(nxt)
        return None

    return visit(start)


class TeamStore:
    """SQL for teams over the agent store's connection and lock."""

    def __init__(self, manager: Any) -> None:
        self._manager = manager

    @property
    def manager(self) -> Any:
        return self._manager

    # ── Teams ────────────────────────────────────────────────────

    def get(self, team_id: str, *, history: bool = False) -> dict[str, Any] | None:
        """The team with its active members.

        With *history*: every member, current or removed, and the revision
        log (who changed the team, and what), newest first.
        """
        with self._manager.reading() as conn:
            row = conn.execute(
                "SELECT * FROM teams WHERE id = ?", (team_id,)
            ).fetchone()
            if row is None:
                return None
            team = self._team(conn, row, history=history)
            if history:
                team["revisions"] = [
                    {
                        "revision": int(r["revision"]),
                        "actor": r["actor"],
                        "changes": _json(r["changes_json"], []),
                        "created_at": r["created_at"],
                    }
                    for r in conn.execute(
                        "SELECT * FROM team_revisions WHERE team_id = ? "
                        "ORDER BY revision DESC LIMIT 100",
                        (team_id,),
                    ).fetchall()
                ]
            return team

    def find(self, name_or_id: str) -> dict[str, Any] | None:
        """A team by ID, or by a unique case-insensitive name (not archived)."""
        team = self.get(name_or_id)
        if team is not None:
            return team
        with self._manager.reading() as conn:
            rows = conn.execute(
                "SELECT * FROM teams WHERE lower(name) = lower(?) "
                "AND status != 'archived'",
                (name_or_id.strip(),),
            ).fetchall()
            if len(rows) != 1:
                return None
            return self._team(conn, rows[0], history=False)

    def list(self, *, include_archived: bool = False) -> list[dict[str, Any]]:
        sql = "SELECT * FROM teams"
        if not include_archived:
            sql += " WHERE status != 'archived'"
        sql += " ORDER BY name COLLATE NOCASE, id"
        with self._manager.reading() as conn:
            rows = conn.execute(sql).fetchall()
            return [self._team(conn, row, history=False) for row in rows]

    def teams_led_by(
        self, agent_id: str, *, statuses: Sequence[str] = ("active", "paused")
    ) -> list[dict[str, Any]]:
        marks = ",".join("?" for _ in statuses)
        with self._manager.reading() as conn:
            rows = conn.execute(
                f"SELECT id, name, status FROM teams WHERE lead_agent_id = ? "
                f"AND status IN ({marks}) ORDER BY name",
                (agent_id, *statuses),
            ).fetchall()
        return [dict(row) for row in rows]

    def memberships(self, agent_id: str) -> list[dict[str, Any]]:
        """Active memberships of *agent_id* on teams that are not archived."""
        with self._manager.reading() as conn:
            rows = conn.execute(
                "SELECT m.team_id, t.name AS team_name, t.status AS team_status, "
                "m.role FROM team_members m JOIN teams t ON t.id = m.team_id "
                "WHERE m.agent_id = ? AND m.active = 1 AND t.status != 'archived' "
                "ORDER BY t.name",
                (agent_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def links(self) -> dict[str, list[str]]:
        """Team -> teams its active members lead for nested delegation."""
        with self._manager.reading() as conn:
            return _links(conn)

    def create(
        self,
        team_id: str,
        spec: TeamSpec,
        *,
        actor: str,
        changes: Sequence[str] = (),
    ) -> dict[str, Any]:
        now = time.time()
        with self._manager.transaction() as conn:
            if conn.execute("SELECT 1 FROM teams WHERE id = ?", (team_id,)).fetchone():
                raise StoreConflict("team_exists", "A team with this ID exists.")
            conn.execute(
                "INSERT INTO teams (id, name, description, lead_agent_id, status, "
                "revision, settings_json, schedule_type, schedule_value, "
                "schedule_task, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, 'active', 1, ?, ?, ?, ?, ?, ?)",
                (
                    team_id,
                    spec.name,
                    spec.description,
                    spec.lead_agent_id,
                    json.dumps(dict(spec.settings), sort_keys=True),
                    spec.schedule_type,
                    spec.schedule_value,
                    spec.schedule_task,
                    now,
                    now,
                ),
            )
            self._write_members(conn, team_id, spec.members, now)
            self._check_links(conn, team_id)
            _log_revision(conn, team_id, 1, actor, changes, now)
            row = conn.execute(
                "SELECT * FROM teams WHERE id = ?", (team_id,)
            ).fetchone()
            return self._team(conn, row, history=False)

    def replace(
        self,
        team_id: str,
        spec: TeamSpec,
        *,
        expected_revision: int | None,
        actor: str,
        changes: Sequence[str] = (),
    ) -> dict[str, Any]:
        """Write *spec* over the team in one transaction (revision + 1)."""
        now = time.time()
        with self._manager.transaction() as conn:
            row = self._locked_team(conn, team_id, expected_revision)
            if row["status"] == "archived":
                raise StoreConflict("team_archived", "The team is archived.")
            conn.execute(
                "UPDATE teams SET name = ?, description = ?, lead_agent_id = ?, "
                "settings_json = ?, schedule_type = ?, schedule_value = ?, "
                "schedule_task = ?, revision = revision + 1, updated_at = ? "
                "WHERE id = ?",
                (
                    spec.name,
                    spec.description,
                    spec.lead_agent_id,
                    json.dumps(dict(spec.settings), sort_keys=True),
                    spec.schedule_type,
                    spec.schedule_value,
                    spec.schedule_task,
                    now,
                    team_id,
                ),
            )
            self._write_members(conn, team_id, spec.members, now)
            self._check_links(conn, team_id)
            _log_revision(conn, team_id, int(row["revision"]) + 1, actor, changes, now)
            row = conn.execute(
                "SELECT * FROM teams WHERE id = ?", (team_id,)
            ).fetchone()
            return self._team(conn, row, history=False)

    def set_status(
        self,
        team_id: str,
        status: str,
        *,
        expected_revision: int | None,
        actor: str,
        changes: Sequence[str] = (),
    ) -> dict[str, Any]:
        if status not in TEAM_STATUSES:
            raise StoreInvalid("invalid_status", f"Unknown team status {status!r}.")
        with self._manager.transaction() as conn:
            row = self._locked_team(conn, team_id, expected_revision)
            if row["status"] == "archived" and status != "archived":
                raise StoreConflict("team_archived", "The team is archived.")
            if row["status"] != status:
                now = time.time()
                conn.execute(
                    "UPDATE teams SET status = ?, revision = revision + 1, "
                    "updated_at = ? WHERE id = ?",
                    (status, now, team_id),
                )
                _log_revision(
                    conn,
                    team_id,
                    int(row["revision"]) + 1,
                    actor,
                    list(changes) or [f"Status: {row['status']} -> {status}"],
                    now,
                )
                if status == "archived":
                    # Links into an archived team stop at once.
                    conn.execute(
                        "UPDATE team_members SET leads_team_id = NULL, "
                        "updated_at = ? WHERE leads_team_id = ?",
                        (time.time(), team_id),
                    )
            row = conn.execute(
                "SELECT * FROM teams WHERE id = ?", (team_id,)
            ).fetchone()
            return self._team(conn, row, history=False)

    # ── Runs ─────────────────────────────────────────────────────

    def run_by_key(self, actor: str, key: str) -> dict[str, Any] | None:
        with self._manager.reading() as conn:
            row = conn.execute(
                "SELECT * FROM team_runs WHERE actor = ? AND idempotency_key = ?",
                (actor, key),
            ).fetchone()
        return _run(row) if row is not None else None

    def insert_run(
        self,
        *,
        run_id: str,
        team: Mapping[str, Any],
        actor: str,
        trigger: str,
        task: str,
        idempotency_key: str | None,
        request_digest: str,
    ) -> dict[str, Any]:
        """Record a new running run; a reused key raises ``StoreConflict``."""
        now = time.time()
        try:
            with self._manager.transaction() as conn:
                conn.execute(
                    "INSERT INTO team_runs (id, team_id, team_revision, "
                    "lead_agent_id, actor, trigger, owner, idempotency_key, "
                    "request_digest, task, status, trace_id, started_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        run_id,
                        team["id"],
                        int(team["revision"]),
                        team["lead_agent_id"],
                        actor,
                        trigger,
                        process_owner(),
                        idempotency_key,
                        request_digest,
                        task,
                        RUN_RUNNING,
                        run_id,
                        now,
                    ),
                )
        except sqlite3.IntegrityError:
            raise StoreConflict(
                "idempotency_key_used", "This idempotency key was already used."
            ) from None
        found = self.get_run(run_id)
        assert found is not None
        return found

    def finish_run(
        self,
        run_id: str,
        *,
        status: str,
        reason: str = "",
        result: str = "",
        tokens_used: int = 0,
        delegations: int = 0,
    ) -> None:
        with self._manager.transaction() as conn:
            conn.execute(
                "UPDATE team_runs SET status = ?, reason = ?, result = ?, "
                "tokens_used = ?, delegations = ?, ended_at = ? "
                "WHERE id = ? AND status = ?",
                (
                    status,
                    reason,
                    result,
                    max(0, int(tokens_used)),
                    max(0, int(delegations)),
                    time.time(),
                    run_id,
                    RUN_RUNNING,
                ),
            )

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        with self._manager.reading() as conn:
            row = conn.execute(
                "SELECT * FROM team_runs WHERE id = ?", (run_id,)
            ).fetchone()
        return _run(row) if row is not None else None

    def list_runs(
        self, team_id: str | None = None, *, limit: int = 50
    ) -> list[dict[str, Any]]:
        sql = "SELECT * FROM team_runs"
        params: tuple[Any, ...] = ()
        if team_id is not None:
            sql += " WHERE team_id = ?"
            params = (team_id,)
        sql += " ORDER BY started_at DESC LIMIT ?"
        with self._manager.reading() as conn:
            rows = conn.execute(sql, (*params, max(1, min(int(limit), 500)))).fetchall()
        return [_run(row) for row in rows]

    def running_runs(self) -> list[dict[str, Any]]:
        with self._manager.reading() as conn:
            rows = conn.execute(
                "SELECT * FROM team_runs WHERE status = ?", (RUN_RUNNING,)
            ).fetchall()
        return [_run(row) for row in rows]

    def interrupt_orphans(
        self, alive: Callable[[str], bool] = owner_alive
    ) -> list[str]:
        """Mark runs whose process is gone ``interrupted`` (no replay)."""
        now = time.time()
        reason = "The process running it stopped; nothing was replayed."
        with self._manager.transaction() as conn:
            rows = conn.execute(
                "SELECT id, owner FROM team_runs WHERE status = ?", (RUN_RUNNING,)
            ).fetchall()
            orphans = [row["id"] for row in rows if not alive(row["owner"])]
            for run_id in orphans:
                conn.execute(
                    "UPDATE team_runs SET status = ?, reason = ?, ended_at = ? "
                    "WHERE id = ?",
                    (RUN_INTERRUPTED, reason, now, run_id),
                )
                conn.execute(
                    "UPDATE team_delegations SET status = ?, reason = ?, "
                    "ended_at = ? WHERE run_id = ? AND status = ?",
                    (RUN_INTERRUPTED, reason, now, run_id, RUN_RUNNING),
                )
        return orphans

    # ── Delegations ──────────────────────────────────────────────

    def insert_delegation(
        self,
        *,
        delegation_id: str,
        run_id: str,
        parent_id: str | None,
        team_id: str,
        from_agent_id: str,
        agent_id: str,
        depth: int,
        task: str,
        context: str,
        status: str,
        reason: str = "",
        tokens_reserved: int = 0,
    ) -> None:
        now = time.time()
        with self._manager.transaction() as conn:
            conn.execute(
                "INSERT INTO team_delegations (id, run_id, parent_id, team_id, "
                "from_agent_id, agent_id, depth, task, context, status, reason, "
                "tokens_reserved, started_at, ended_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    delegation_id,
                    run_id,
                    parent_id,
                    team_id,
                    from_agent_id,
                    agent_id,
                    depth,
                    task,
                    context,
                    status,
                    reason,
                    tokens_reserved,
                    now,
                    None if status == RUN_RUNNING else now,
                ),
            )

    def finish_delegation(
        self,
        delegation_id: str,
        *,
        status: str,
        reason: str = "",
        result: str = "",
        tokens_used: int = 0,
        trace_id: str = "",
    ) -> None:
        with self._manager.transaction() as conn:
            conn.execute(
                "UPDATE team_delegations SET status = ?, reason = ?, result = ?, "
                "tokens_used = ?, trace_id = ?, ended_at = ? "
                "WHERE id = ? AND status = ?",
                (
                    status,
                    reason,
                    result,
                    max(0, int(tokens_used)),
                    trace_id,
                    time.time(),
                    delegation_id,
                    RUN_RUNNING,
                ),
            )

    def delegations(self, run_id: str) -> list[dict[str, Any]]:
        with self._manager.reading() as conn:
            rows = conn.execute(
                "SELECT * FROM team_delegations WHERE run_id = ? "
                "ORDER BY started_at, id",
                (run_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    # ── Internals ────────────────────────────────────────────────

    def _locked_team(
        self, conn: sqlite3.Connection, team_id: str, expected_revision: int | None
    ) -> sqlite3.Row:
        row = conn.execute("SELECT * FROM teams WHERE id = ?", (team_id,)).fetchone()
        if row is None:
            raise StoreNotFound("team_not_found", "Team not found.")
        if expected_revision is not None and int(row["revision"]) != int(
            expected_revision
        ):
            raise StoreConflict(
                "revision_conflict",
                f"The team changed (revision {row['revision']}, expected "
                f"{expected_revision}). Reload it and try again.",
            )
        return row

    def _write_members(
        self,
        conn: sqlite3.Connection,
        team_id: str,
        members: Sequence[MemberSpec],
        now: float,
    ) -> None:
        listed = {m.agent_id for m in members}
        for member in members:
            conn.execute(
                "INSERT INTO team_members (team_id, agent_id, role, description, "
                "tool_scope, share_context, leads_team_id, active, created_at, "
                "updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?) "
                "ON CONFLICT (team_id, agent_id) DO UPDATE SET role = excluded.role, "
                "description = excluded.description, "
                "tool_scope = excluded.tool_scope, "
                "share_context = excluded.share_context, "
                "leads_team_id = excluded.leads_team_id, active = 1, "
                "updated_at = excluded.updated_at",
                (
                    team_id,
                    member.agent_id,
                    member.role,
                    member.description,
                    json.dumps(list(member.tool_scope)),
                    1 if member.share_context else 0,
                    member.leads_team_id,
                    now,
                    now,
                ),
            )
        rows = conn.execute(
            "SELECT agent_id FROM team_members WHERE team_id = ? AND active = 1",
            (team_id,),
        ).fetchall()
        for row in rows:
            if row["agent_id"] not in listed:
                # Kept for the run history; no longer on the team.
                conn.execute(
                    "UPDATE team_members SET active = 0, role = 'member', "
                    "leads_team_id = NULL, updated_at = ? "
                    "WHERE team_id = ? AND agent_id = ?",
                    (now, team_id, row["agent_id"]),
                )

    def _check_links(self, conn: sqlite3.Connection, team_id: str) -> None:
        cycle = find_cycle(team_id, _links(conn))
        if cycle:
            raise StoreConflict(
                "team_cycle",
                "Nested delegation would loop: " + " -> ".join(cycle) + ".",
            )

    def _team(
        self, conn: sqlite3.Connection, row: sqlite3.Row, *, history: bool
    ) -> dict[str, Any]:
        sql = "SELECT * FROM team_members WHERE team_id = ?"
        if not history:
            sql += " AND active = 1"
        sql += " ORDER BY CASE role WHEN 'lead' THEN 0 ELSE 1 END, created_at"
        members = [_member(m) for m in conn.execute(sql, (row["id"],)).fetchall()]
        return {
            "id": row["id"],
            "name": row["name"],
            "description": row["description"],
            "lead_agent_id": row["lead_agent_id"],
            "status": row["status"],
            "revision": int(row["revision"]),
            "settings": _json(row["settings_json"], {}),
            "schedule": {
                "type": row["schedule_type"],
                "value": row["schedule_value"],
                "task": row["schedule_task"],
            },
            "members": members,
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }


def _log_revision(
    conn: sqlite3.Connection,
    team_id: str,
    revision: int,
    actor: str,
    changes: Sequence[str],
    now: float,
) -> None:
    conn.execute(
        "INSERT INTO team_revisions (team_id, revision, actor, changes_json, "
        "created_at) VALUES (?, ?, ?, ?, ?)",
        (team_id, revision, actor, json.dumps([str(c) for c in changes]), now),
    )


def _links(conn: sqlite3.Connection) -> dict[str, list[str]]:
    rows = conn.execute(
        "SELECT m.team_id, m.leads_team_id FROM team_members m "
        "JOIN teams t ON t.id = m.leads_team_id "
        "WHERE m.active = 1 AND m.leads_team_id IS NOT NULL "
        "AND t.status != 'archived'"
    ).fetchall()
    links: dict[str, list[str]] = {}
    for row in rows:
        links.setdefault(row["team_id"], []).append(row["leads_team_id"])
    return links


def _json(raw: Any, default: Any) -> Any:
    try:
        value = json.loads(raw) if raw else default
    except (TypeError, ValueError):
        return default
    return value if isinstance(value, type(default)) else default


def _member(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "agent_id": row["agent_id"],
        "role": row["role"],
        "description": row["description"],
        "tool_scope": [str(t) for t in _json(row["tool_scope"], [])],
        "share_context": bool(row["share_context"]),
        "leads_team_id": row["leads_team_id"],
        "active": bool(row["active"]),
    }


def _run(row: sqlite3.Row) -> dict[str, Any]:
    out = dict(row)
    out.pop("owner", None)
    return out


__all__ = [
    "RUN_CANCELLED",
    "RUN_COMPLETED",
    "RUN_FAILED",
    "RUN_FINAL",
    "RUN_INTERRUPTED",
    "RUN_REVIEW_NEEDED",
    "RUN_RUNNING",
    "RUN_TIMEOUT",
    "SCHEDULE_TYPES",
    "TEAM_STATUSES",
    "MemberSpec",
    "TeamSpec",
    "TeamStore",
    "find_cycle",
    "new_delegation_id",
    "new_team_id",
    "new_team_run_id",
    "owner_alive",
    "process_owner",
]

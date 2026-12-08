"""What a managed agent may use: skills, MCP servers and connectors.

Access is explicit. An agent uses a service only through a grant row:

* ``agent_mcp_bindings``: a managed MCP server (by server ID).
* ``agent_config_mcp_grants``: an MCP server from ``[tools.mcp] servers``
  (by server name).
* ``agent_connector_grants``: a connector (by connector ID), with whether the
  connector's synced data is part of the agent's ``connectors_search``.
* ``agent_skill_assignments``: a skill package (by package ID), with the MCP
  server bound to each of the skill's slots (``agent_skill_mcp_slots``).

A missing or inactive grant gives no access. A ``NULL`` tool selection grants
every tool the service's own filters permit; ``[]`` grants none. Global kill
switches (a server's active flag, ``config["mcp_tools"] = false``,
``config["connector_tools"] = false``) still win.

Every change to an agent's settings or grants bumps ``managed_agents.revision``
and appends a row to ``agent_config_revisions``, so an edit or approval
prepared against one revision fails cleanly when another change landed first.
All of one :class:`AgentChanges` applies in one transaction.
"""

from __future__ import annotations

import json
import re
import sqlite3
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import EllipsisType
from typing import Any

from alp.skills.requirements import CONFIG_SERVER_PREFIX, parse_skill_id

KEEP = ...
"""Leave a field unchanged (``None`` means "all tools" for a selection)."""

_CONNECTOR_ID_RE = re.compile(r"^[a-z0-9_]{1,64}$")
_SLOT_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_TOOL_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")
MAX_SELECTED_TOOLS = 256


class AgentStoreError(Exception):
    """An agent store operation failed; *code* is stable for API responses."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class StoreNotFound(AgentStoreError):
    """The agent, server, grant or assignment does not exist."""


class StoreConflict(AgentStoreError):
    """The request conflicts with the store's current state."""


class StoreInvalid(AgentStoreError):
    """The request is malformed."""


# ── Change sets ───────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class SkillChange:
    """Assign, update or unassign one skill package."""

    skill_id: str
    remove: bool = False
    active: bool | None = None
    # Slot -> server ID ("<managed id>" or "config:<name>"); a None value
    # unbinds the slot. Slots not named keep their binding.
    slots: Mapping[str, str | None] | None = None


@dataclass(frozen=True, slots=True)
class McpChange:
    """Attach, update or detach a managed MCP server."""

    server_id: str
    remove: bool = False
    active: bool | None = None
    tool_selection: list[str] | None | EllipsisType = KEEP


@dataclass(frozen=True, slots=True)
class ConfigMcpChange:
    """Grant, update or revoke a ``[tools.mcp] servers`` entry, by name."""

    server_name: str
    remove: bool = False
    active: bool | None = None
    tool_selection: list[str] | None | EllipsisType = KEEP


@dataclass(frozen=True, slots=True)
class ConnectorChange:
    """Grant, update or revoke a connector."""

    connector_id: str
    remove: bool = False
    active: bool | None = None
    tool_selection: list[str] | None | EllipsisType = KEEP
    search: bool | None = None


@dataclass(frozen=True, slots=True)
class AgentChanges:
    """One atomic edit of an agent's settings and grants."""

    name: str | None = None
    agent_type: str | None = None
    # The complete new config (the service merges a PATCH before this).
    config: dict[str, Any] | None = None
    archive: bool = False
    skills: tuple[SkillChange, ...] = ()
    mcp: tuple[McpChange, ...] = ()
    config_mcp: tuple[ConfigMcpChange, ...] = ()
    connectors: tuple[ConnectorChange, ...] = ()

    def is_empty(self) -> bool:
        return (
            self.name is None
            and self.agent_type is None
            and self.config is None
            and not self.archive
            and not (self.skills or self.mcp or self.config_mcp or self.connectors)
        )

    def summary(self) -> dict[str, Any]:
        """A short, secret-free description for the revision log."""
        out: dict[str, Any] = {}
        fields = [
            key
            for key, value in (
                ("name", self.name),
                ("agent_type", self.agent_type),
                ("config", self.config),
            )
            if value is not None
        ]
        if fields:
            out["fields"] = fields
        if self.archive:
            out["archive"] = True
        for key, items, ident in (
            ("skills", self.skills, "skill_id"),
            ("mcp", self.mcp, "server_id"),
            ("config_mcp", self.config_mcp, "server_name"),
            ("connectors", self.connectors, "connector_id"),
        ):
            if items:
                out[key] = [
                    {"id": getattr(item, ident), "remove": item.remove}
                    for item in items
                ]
        return out


# ── Validation helpers ────────────────────────────────────────────


def normalize_selection(
    selection: object, *, where: str = "tools"
) -> list[str] | None | EllipsisType:
    """Validate a tool selection: ``None`` (all), a list of names, or KEEP."""
    if selection is KEEP or selection is None:
        return selection  # type: ignore[return-value]
    if not isinstance(selection, list | tuple):
        raise StoreInvalid("invalid_selection", f"{where} must be a list of names")
    if len(selection) > MAX_SELECTED_TOOLS:
        raise StoreInvalid("invalid_selection", f"{where} lists too many tools")
    names: list[str] = []
    for name in selection:
        if not isinstance(name, str) or not _TOOL_NAME_RE.match(name):
            raise StoreInvalid("invalid_selection", f"{where} has an invalid name")
        names.append(name)
    return sorted(dict.fromkeys(names))


def _selection_json(selection: list[str] | None) -> str | None:
    return None if selection is None else json.dumps(selection)


def parse_selection(raw: str | None) -> list[str] | None:
    if raw is None:
        return None
    try:
        parsed = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return []
    return [str(n) for n in parsed] if isinstance(parsed, list) else []


def is_config_server_id(server_id: str) -> bool:
    return server_id.startswith(CONFIG_SERVER_PREFIX)


def config_server_id(name: str) -> str:
    return f"{CONFIG_SERVER_PREFIX}{name.strip().lower()}"


# ── Applying a change set ─────────────────────────────────────────


def _agent_row(conn: sqlite3.Connection, agent_id: str) -> sqlite3.Row:
    row = conn.execute(
        "SELECT * FROM managed_agents WHERE id = ?", (agent_id,)
    ).fetchone()
    if row is None:
        raise StoreNotFound("agent_not_found", "Agent not found")
    return row


def _upsert(
    conn: sqlite3.Connection,
    table: str,
    keys: dict[str, Any],
    *,
    create_defaults: dict[str, Any],
    updates: dict[str, Any],
    now: float,
) -> bool:
    """Insert or update one grant row; return whether it was created."""
    where = " AND ".join(f"{k} = ?" for k in keys)
    exists = conn.execute(
        f"SELECT 1 FROM {table} WHERE {where}", tuple(keys.values())
    ).fetchone()
    if exists is None:
        row = {
            **keys,
            **create_defaults,
            **updates,
            "created_at": now,
            "updated_at": now,
        }
        cols = ", ".join(row)
        marks = ", ".join("?" for _ in row)
        conn.execute(
            f"INSERT INTO {table} ({cols}) VALUES ({marks})", tuple(row.values())
        )
        return True
    if updates:
        sets = ", ".join(f"{k} = ?" for k in updates)
        conn.execute(
            f"UPDATE {table} SET {sets}, updated_at = ? WHERE {where}",
            (*updates.values(), now, *keys.values()),
        )
    return False


def _grant_updates(
    active: bool | None, selection: list[str] | None | EllipsisType
) -> dict[str, Any]:
    updates: dict[str, Any] = {}
    if active is not None:
        updates["active"] = int(active)
    if selection is not KEEP:
        updates["tool_selection"] = _selection_json(normalize_selection(selection))  # type: ignore[arg-type]
    return updates


def _require_server(conn: sqlite3.Connection, server_id: str) -> None:
    if is_config_server_id(server_id):
        return
    if (
        conn.execute("SELECT 1 FROM mcp_servers WHERE id = ?", (server_id,)).fetchone()
        is None
    ):
        raise StoreNotFound("server_not_found", f"MCP server {server_id!r} not found")


def apply_changes(
    conn: sqlite3.Connection,
    agent_id: str,
    changes: AgentChanges,
    *,
    expected_revision: int | None,
    actor: str,
    now: float | None = None,
) -> int:
    """Apply *changes* inside the caller's transaction; return the new revision.

    Raises :class:`StoreConflict` when *expected_revision* is stale or the
    agent is archived (an archived agent can only be read).
    """
    now = time.time() if now is None else now
    row = _agent_row(conn, agent_id)
    revision = int(row["revision"])
    if expected_revision is not None and expected_revision != revision:
        raise StoreConflict(
            "revision_conflict",
            "The agent was changed elsewhere; reload and review the change again",
        )
    if row["status"] == "archived":
        raise StoreConflict("agent_archived", "Archived agents cannot be changed")
    if changes.is_empty():
        return revision

    sets: list[str] = []
    vals: list[Any] = []
    if changes.name is not None:
        sets.append("name = ?")
        vals.append(changes.name)
    if changes.agent_type is not None:
        sets.append("agent_type = ?")
        vals.append(changes.agent_type)
    if changes.config is not None:
        sets.append("config_json = ?")
        vals.append(json.dumps(changes.config))
    if changes.archive:
        sets.append("status = 'archived'")

    for change in changes.mcp:
        _require_server(conn, change.server_id)
        keys = {"agent_id": agent_id, "server_id": change.server_id}
        if change.remove:
            conn.execute(
                "DELETE FROM agent_mcp_bindings WHERE agent_id = ? AND server_id = ?",
                tuple(keys.values()),
            )
            continue
        _upsert(
            conn,
            "agent_mcp_bindings",
            keys,
            create_defaults={"active": 1, "tool_selection": None},
            updates=_grant_updates(change.active, change.tool_selection),
            now=now,
        )

    for change in changes.config_mcp:
        name = change.server_name.strip().lower()
        if not name:
            raise StoreInvalid("invalid_server", "A config server needs a name")
        keys = {"agent_id": agent_id, "server_name": name}
        if change.remove:
            conn.execute(
                "DELETE FROM agent_config_mcp_grants"
                " WHERE agent_id = ? AND server_name = ?",
                tuple(keys.values()),
            )
            continue
        _upsert(
            conn,
            "agent_config_mcp_grants",
            keys,
            create_defaults={"active": 1, "tool_selection": None},
            updates=_grant_updates(change.active, change.tool_selection),
            now=now,
        )

    for change in changes.connectors:
        if not _CONNECTOR_ID_RE.match(change.connector_id):
            raise StoreInvalid("invalid_connector", "Invalid connector ID")
        keys = {"agent_id": agent_id, "connector_id": change.connector_id}
        if change.remove:
            conn.execute(
                "DELETE FROM agent_connector_grants"
                " WHERE agent_id = ? AND connector_id = ?",
                tuple(keys.values()),
            )
            continue
        updates = _grant_updates(change.active, change.tool_selection)
        if change.search is not None:
            updates["search"] = int(change.search)
        _upsert(
            conn,
            "agent_connector_grants",
            keys,
            create_defaults={"active": 1, "tool_selection": None, "search": 1},
            updates=updates,
            now=now,
        )

    for change in changes.skills:
        try:
            parse_skill_id(change.skill_id)
        except ValueError as exc:
            raise StoreInvalid("invalid_skill", str(exc)) from None
        keys = {"agent_id": agent_id, "skill_id": change.skill_id}
        if change.remove:
            conn.execute(
                "DELETE FROM agent_skill_mcp_slots WHERE agent_id = ? AND skill_id = ?",
                tuple(keys.values()),
            )
            conn.execute(
                "DELETE FROM agent_skill_assignments"
                " WHERE agent_id = ? AND skill_id = ?",
                tuple(keys.values()),
            )
            continue
        updates = {} if change.active is None else {"active": int(change.active)}
        _upsert(
            conn,
            "agent_skill_assignments",
            keys,
            create_defaults={"active": 1},
            updates=updates,
            now=now,
        )
        for slot, server_id in (change.slots or {}).items():
            if not isinstance(slot, str) or not _SLOT_RE.match(slot):
                raise StoreInvalid("invalid_slot", f"Invalid slot name {slot!r}")
            if server_id is None:
                conn.execute(
                    "DELETE FROM agent_skill_mcp_slots"
                    " WHERE agent_id = ? AND skill_id = ? AND slot = ?",
                    (agent_id, change.skill_id, slot),
                )
                continue
            _require_server(conn, server_id)
            conn.execute(
                "INSERT INTO agent_skill_mcp_slots (agent_id, skill_id, slot,"
                " server_id) VALUES (?, ?, ?, ?) ON CONFLICT (agent_id, skill_id,"
                " slot) DO UPDATE SET server_id = excluded.server_id",
                (agent_id, change.skill_id, slot, server_id),
            )

    new_revision = revision + 1
    sets.extend(["revision = ?", "updated_at = ?"])
    vals.extend([new_revision, now, agent_id])
    conn.execute(f"UPDATE managed_agents SET {', '.join(sets)} WHERE id = ?", vals)
    record_revision(conn, agent_id, new_revision, actor, changes.summary(), now=now)
    return new_revision


def record_revision(
    conn: sqlite3.Connection,
    agent_id: str,
    revision: int,
    actor: str,
    summary: Mapping[str, Any],
    *,
    now: float,
) -> None:
    conn.execute(
        "INSERT INTO agent_config_revisions (agent_id, revision, actor,"
        " summary_json, created_at) VALUES (?, ?, ?, ?, ?)",
        (agent_id, revision, actor[:200], json.dumps(dict(summary)), now),
    )


# ── Reading grants ────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class AgentGrants:
    """Every grant row of one agent, as stored."""

    mcp: tuple[dict[str, Any], ...] = ()
    config_mcp: tuple[dict[str, Any], ...] = ()
    connectors: tuple[dict[str, Any], ...] = ()
    skills: tuple[dict[str, Any], ...] = ()

    def to_json(self) -> dict[str, Any]:
        return {
            "mcp": list(self.mcp),
            "config_mcp": list(self.config_mcp),
            "connectors": list(self.connectors),
            "skills": list(self.skills),
        }


def _grant_row(row: sqlite3.Row, ident: str) -> dict[str, Any]:
    out = {
        ident: row[ident],
        "active": bool(row["active"]),
        "tool_selection": parse_selection(row["tool_selection"]),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }
    if "search" in row.keys():
        out["search"] = bool(row["search"])
    return out


def read_grants(conn: sqlite3.Connection, agent_id: str) -> AgentGrants:
    mcp = tuple(
        _grant_row(r, "server_id")
        for r in conn.execute(
            "SELECT * FROM agent_mcp_bindings WHERE agent_id = ? ORDER BY server_id",
            (agent_id,),
        )
    )
    config_mcp = tuple(
        _grant_row(r, "server_name")
        for r in conn.execute(
            "SELECT * FROM agent_config_mcp_grants WHERE agent_id = ?"
            " ORDER BY server_name",
            (agent_id,),
        )
    )
    connectors = tuple(
        _grant_row(r, "connector_id")
        for r in conn.execute(
            "SELECT * FROM agent_connector_grants WHERE agent_id = ?"
            " ORDER BY connector_id",
            (agent_id,),
        )
    )
    return AgentGrants(
        mcp=mcp,
        config_mcp=config_mcp,
        connectors=connectors,
        skills=tuple(read_skill_assignments(conn, agent_id=agent_id)),
    )


def read_skill_assignments(
    conn: sqlite3.Connection,
    *,
    agent_id: str | None = None,
    skill_id: str | None = None,
) -> list[dict[str, Any]]:
    """Assignments of agents that are not archived, with their slot bindings."""
    clauses = ["a.status != 'archived'"]
    params: list[Any] = []
    if agent_id is not None:
        clauses.append("s.agent_id = ?")
        params.append(agent_id)
    if skill_id is not None:
        clauses.append("s.skill_id = ?")
        params.append(skill_id)
    rows = conn.execute(
        "SELECT s.*, a.name AS agent_name FROM agent_skill_assignments s"
        " JOIN managed_agents a ON a.id = s.agent_id"
        f" WHERE {' AND '.join(clauses)} ORDER BY a.name, s.skill_id",
        params,
    ).fetchall()
    out: list[dict[str, Any]] = []
    for row in rows:
        slots = {
            r["slot"]: r["server_id"]
            for r in conn.execute(
                "SELECT slot, server_id FROM agent_skill_mcp_slots"
                " WHERE agent_id = ? AND skill_id = ? ORDER BY slot",
                (row["agent_id"], row["skill_id"]),
            )
        }
        out.append(
            {
                "agent_id": row["agent_id"],
                "agent_name": row["agent_name"],
                "skill_id": row["skill_id"],
                "active": bool(row["active"]),
                "slots": slots,
                "created_at": row["created_at"],
                "updated_at": row["updated_at"],
            }
        )
    return out


def live_grant(
    conn: sqlite3.Connection,
    table: str,
    ident: str,
    agent_id: str,
    value: str,
) -> dict[str, Any] | None:
    """The active grant row of a live (not archived) agent, or ``None``."""
    row = conn.execute(
        f"SELECT g.* FROM {table} g JOIN managed_agents a ON a.id = g.agent_id"
        f" WHERE g.agent_id = ? AND g.{ident} = ? AND g.active = 1"
        " AND a.status != 'archived'",
        (agent_id, value),
    ).fetchone()
    return _grant_row(row, ident) if row is not None else None


@dataclass(frozen=True, slots=True)
class RevisionEntry:
    revision: int
    actor: str
    summary: dict[str, Any] = field(default_factory=dict)
    created_at: float = 0.0

    def to_json(self) -> dict[str, Any]:
        return {
            "revision": self.revision,
            "actor": self.actor,
            "summary": self.summary,
            "created_at": self.created_at,
        }


def read_revisions(
    conn: sqlite3.Connection, agent_id: str, *, limit: int = 50
) -> list[RevisionEntry]:
    rows = conn.execute(
        "SELECT * FROM agent_config_revisions WHERE agent_id = ?"
        " ORDER BY revision DESC LIMIT ?",
        (agent_id, max(1, min(500, limit))),
    ).fetchall()
    out: list[RevisionEntry] = []
    for row in rows:
        try:
            summary = json.loads(row["summary_json"] or "{}")
        except json.JSONDecodeError:
            summary = {}
        out.append(
            RevisionEntry(
                revision=int(row["revision"]),
                actor=row["actor"],
                summary=summary if isinstance(summary, dict) else {},
                created_at=row["created_at"],
            )
        )
    return out


def agents_without_grants(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Live agents with no MCP, connector or skill grant at all.

    Lists the agents to re-grant after access became explicit.
    """
    rows = conn.execute(
        "SELECT id, name, agent_type FROM managed_agents a"
        " WHERE status != 'archived'"
        " AND NOT EXISTS (SELECT 1 FROM agent_mcp_bindings g WHERE g.agent_id = a.id)"
        " AND NOT EXISTS (SELECT 1 FROM agent_config_mcp_grants g"
        "  WHERE g.agent_id = a.id)"
        " AND NOT EXISTS (SELECT 1 FROM agent_connector_grants g"
        "  WHERE g.agent_id = a.id)"
        " AND NOT EXISTS (SELECT 1 FROM agent_skill_assignments g"
        "  WHERE g.agent_id = a.id)"
        " ORDER BY name"
    ).fetchall()
    return [dict(row) for row in rows]


__all__ = [
    "KEEP",
    "AgentChanges",
    "AgentGrants",
    "AgentStoreError",
    "ConfigMcpChange",
    "ConnectorChange",
    "McpChange",
    "RevisionEntry",
    "SkillChange",
    "StoreConflict",
    "StoreInvalid",
    "StoreNotFound",
    "agents_without_grants",
    "apply_changes",
    "config_server_id",
    "is_config_server_id",
    "live_grant",
    "normalize_selection",
    "parse_selection",
    "read_grants",
    "read_revisions",
    "read_skill_assignments",
    "record_revision",
]

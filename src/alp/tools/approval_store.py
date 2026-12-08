"""ApprovalStore — SQLite store for actions that wait for the operator's decision.

Two kinds of action share one table:

``proactive``
    A typed action the proactive agent proposed (archive an email, send a
    text). It stays queued for hours, is decided in the Approval Bell or by a
    channel reply, and runs later through ``execute_pending_actions``. Its
    payload is stored, so only explicitly supported typed actions are queued.
``interactive``
    One guarded tool call of a live run. The run waits for the decision; the
    store keeps a digest and a redacted preview of the arguments, never the
    arguments themselves.

Every change of state is one conditional ``UPDATE``, so an action is approved
once and claimed once: two decisions, a decision racing the expiry, or two
executors racing for the same action cannot both win. The lifecycle is::

    pending ─┬─> approved ─┬─> claimed ─┬─> executed
             │             │            ├─> failed
             │             │            ├─> unknown   (dispatched, outcome lost)
             │             │            └─> conflict  (recheck failed, not run)
             │             └─> cancelled
             ├─> denied
             ├─> expired
             └─> cancelled

Each transition writes an audit outbox row in the same transaction.
:meth:`ApprovalStore.deliver_audit` copies undelivered rows to the
``AuditLogger``; a crash between the two repeats an audit row, never the
action.

``permission_memory`` holds remembered decisions for proactive action patterns.
Permission key format: ``"{action_type}:{fingerprint}"``, e.g.
``"email_archive:domain:noreply.github.com"``.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from alp.core.paths import get_config_dir
from alp.core.sqlite_migrations import Migration, execute_all, migrate

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

DECISION_ALWAYS_APPROVE = "always_approve"
DECISION_ALWAYS_DENY = "always_deny"
DECISION_ASK = "ask"

KIND_PROACTIVE = "proactive"
KIND_INTERACTIVE = "interactive"

STATUS_PENDING = "pending"
STATUS_APPROVED = "approved"
STATUS_DENIED = "denied"
STATUS_EXPIRED = "expired"
STATUS_CANCELLED = "cancelled"
STATUS_CLAIMED = "claimed"
STATUS_EXECUTED = "executed"
STATUS_FAILED = "failed"
STATUS_UNKNOWN = "unknown"
STATUS_CONFLICT = "conflict"

OUTCOME_STATUSES = frozenset(
    {STATUS_EXECUTED, STATUS_FAILED, STATUS_UNKNOWN, STATUS_CONFLICT}
)
FINAL_STATUSES = OUTCOME_STATUSES | {STATUS_DENIED, STATUS_EXPIRED, STATUS_CANCELLED}

# Tiers govern default ask behavior for proactive actions.
TIER_TRIVIAL = "trivial"  # Model's claim only: never enough on its own for effects
TIER_LOW = "low"  # Ask once, then remember
TIER_MEDIUM = "medium"  # Ask each time unless remembered
TIER_HIGH = "high"  # Always ask, never auto-remember

_CREATE_PENDING_V1 = """
    CREATE TABLE IF NOT EXISTS pending_actions (
        id TEXT PRIMARY KEY,
        action_type TEXT NOT NULL,
        description TEXT NOT NULL,
        payload TEXT NOT NULL,
        permission_key TEXT NOT NULL,
        tier TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'pending',
        created_at TEXT NOT NULL,
        expires_at TEXT NOT NULL,
        notification_sent INTEGER NOT NULL DEFAULT 0,
        decision_at TEXT
    )
"""

_CREATE_PERMISSIONS_V1 = """
    CREATE TABLE IF NOT EXISTS permission_memory (
        permission_key TEXT PRIMARY KEY,
        decision TEXT NOT NULL,
        times_approved INTEGER NOT NULL DEFAULT 0,
        times_denied INTEGER NOT NULL DEFAULT 0,
        last_updated TEXT NOT NULL,
        notes TEXT NOT NULL DEFAULT ''
    )
"""

_V2_COLUMNS = (
    ("kind", "TEXT NOT NULL DEFAULT 'proactive'"),
    ("run_id", "TEXT NOT NULL DEFAULT ''"),
    ("root_run_id", "TEXT NOT NULL DEFAULT ''"),
    ("actor_id", "TEXT NOT NULL DEFAULT ''"),
    ("operator_id", "TEXT NOT NULL DEFAULT ''"),
    ("target", "TEXT NOT NULL DEFAULT ''"),
    ("effect", "TEXT NOT NULL DEFAULT ''"),
    ("args_digest", "TEXT NOT NULL DEFAULT ''"),
    ("expected_revision", "TEXT NOT NULL DEFAULT ''"),
    ("preview", "TEXT NOT NULL DEFAULT ''"),
    ("decided_by", "TEXT NOT NULL DEFAULT ''"),
    ("claimed_at", "TEXT"),
    ("finished_at", "TEXT"),
    ("outcome_detail", "TEXT NOT NULL DEFAULT ''"),
)


def _v2(conn: sqlite3.Connection) -> None:
    existing = {row[1] for row in conn.execute("PRAGMA table_info(pending_actions)")}
    for name, ddl in _V2_COLUMNS:
        if name not in existing:
            conn.execute(f"ALTER TABLE pending_actions ADD COLUMN {name} {ddl}")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_pending_actions_status "
        "ON pending_actions (status, expires_at)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_pending_actions_run ON pending_actions (run_id)"
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS audit_outbox (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            created_at TEXT NOT NULL,
            event TEXT NOT NULL,
            action_id TEXT NOT NULL,
            kind TEXT NOT NULL,
            action_type TEXT NOT NULL,
            target TEXT NOT NULL,
            run_id TEXT NOT NULL,
            actor_id TEXT NOT NULL,
            status TEXT NOT NULL,
            detail TEXT NOT NULL DEFAULT '',
            delivered_at TEXT
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_audit_outbox_undelivered "
        "ON audit_outbox (delivered_at, id)"
    )


MIGRATIONS: tuple[Migration, ...] = (
    Migration(
        1,
        "pending_actions and permission_memory",
        execute_all(_CREATE_PENDING_V1, _CREATE_PERMISSIONS_V1),
    ),
    Migration(
        2,
        "interactive approvals, atomic claims and the audit outbox",
        _v2,
    ),
)

_COLUMNS = (
    "id, action_type, description, payload, permission_key, tier, status, "
    "created_at, expires_at, notification_sent, decision_at, kind, run_id, "
    "root_run_id, actor_id, operator_id, target, effect, args_digest, "
    "expected_revision, preview, decided_by, claimed_at, finished_at, "
    "outcome_detail"
)


def _now() -> datetime:
    return datetime.now(UTC)


def _iso(value: datetime) -> str:
    return value.isoformat()


@dataclass
class PendingAction:
    """An action waiting for, or past, the operator's decision."""

    id: str
    action_type: str
    description: str
    payload: dict[str, Any]
    permission_key: str
    tier: str
    status: str = STATUS_PENDING
    created_at: str = ""
    expires_at: str = ""
    notification_sent: bool = False
    decision_at: str | None = None
    kind: str = KIND_PROACTIVE
    run_id: str = ""
    root_run_id: str = ""
    actor_id: str = ""
    operator_id: str = ""
    target: str = ""
    effect: str = ""
    args_digest: str = ""
    expected_revision: str = ""
    preview: dict[str, Any] | None = None
    decided_by: str = ""
    claimed_at: str | None = None
    finished_at: str | None = None
    outcome_detail: str = ""

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> PendingAction:
        payload_json = row["payload"]
        preview_json = row["preview"]
        return cls(
            id=row["id"],
            action_type=row["action_type"],
            description=row["description"],
            payload=json.loads(payload_json) if payload_json else {},
            permission_key=row["permission_key"],
            tier=row["tier"],
            status=row["status"],
            created_at=row["created_at"] or "",
            expires_at=row["expires_at"] or "",
            notification_sent=bool(row["notification_sent"]),
            decision_at=row["decision_at"],
            kind=row["kind"],
            run_id=row["run_id"],
            root_run_id=row["root_run_id"],
            actor_id=row["actor_id"],
            operator_id=row["operator_id"],
            target=row["target"],
            effect=row["effect"],
            args_digest=row["args_digest"],
            expected_revision=row["expected_revision"],
            preview=json.loads(preview_json) if preview_json else None,
            decided_by=row["decided_by"],
            claimed_at=row["claimed_at"],
            finished_at=row["finished_at"],
            outcome_detail=row["outcome_detail"],
        )

    @property
    def is_final(self) -> bool:
        return self.status in FINAL_STATUSES

    def to_public_json(self) -> dict[str, Any]:
        """The fields an approval card shows. Interactive payloads are never stored."""
        data: dict[str, Any] = {
            "id": self.id,
            "kind": self.kind,
            "action_type": self.action_type,
            "description": self.description,
            "permission_key": self.permission_key,
            "tier": self.tier,
            "status": self.status,
            "created_at": self.created_at,
            "expires_at": self.expires_at,
            "decision_at": self.decision_at,
            "target": self.target,
            "effect": self.effect,
            "run_id": self.run_id,
            "preview": self.preview,
        }
        if self.kind == KIND_PROACTIVE:
            data["payload"] = self.payload
        if self.status in OUTCOME_STATUSES:
            data["outcome_detail"] = self.outcome_detail
        return data


@dataclass
class PermissionRule:
    """A remembered user decision for a permission pattern."""

    permission_key: str
    decision: str  # always_approve | always_deny
    times_approved: int = 0
    times_denied: int = 0
    last_updated: str = ""
    notes: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "permission_key": self.permission_key,
            "decision": self.decision,
            "times_approved": self.times_approved,
            "times_denied": self.times_denied,
            "last_updated": self.last_updated,
            "notes": self.notes,
        }


@dataclass(frozen=True)
class Transition:
    """The result of one conditional state change."""

    ok: bool
    status: str  # The action's status after the attempt ("" if not found).
    reason: str = ""  # not_found | final | expired | forbidden | wrong_state

    @property
    def not_found(self) -> bool:
        return self.reason == "not_found"


class ApprovalStore:
    """SQLite store for approvals; see the module docstring."""

    def __init__(self, db_path: str = "") -> None:
        if not db_path:
            db_path = str(get_config_dir() / "approvals.db")
        self._db_path = db_path
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(
            db_path, check_same_thread=False, timeout=30.0, isolation_level=None
        )
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA busy_timeout = 30000")
        migrate(self._conn, MIGRATIONS, store="approvals")

    @property
    def db_path(self) -> str:
        return self._db_path

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield self._conn
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
            self._conn.execute("COMMIT")

    def _outbox(
        self,
        conn: sqlite3.Connection,
        event: str,
        action: PendingAction,
        status: str,
        detail: str = "",
    ) -> None:
        conn.execute(
            "INSERT INTO audit_outbox (created_at, event, action_id, kind, "
            "action_type, target, run_id, actor_id, status, detail) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                _iso(_now()),
                event,
                action.id,
                action.kind,
                action.action_type,
                action.target,
                action.run_id,
                action.actor_id,
                status,
                detail[:500],
            ),
        )

    def _get(self, conn: sqlite3.Connection, action_id: str) -> PendingAction | None:
        row = conn.execute(
            f"SELECT {_COLUMNS} FROM pending_actions WHERE id = ?", (action_id,)
        ).fetchone()
        return PendingAction.from_row(row) if row else None

    # -- Creating actions ------------------------------------------------------

    def queue_action(
        self,
        action_type: str,
        description: str,
        payload: dict[str, Any],
        permission_key: str,
        tier: str,
        ttl_hours: int = 24,
        effect: str = "",
    ) -> PendingAction:
        """Queue a proactive action. Callers validate *payload* first."""
        now = _now()
        action = PendingAction(
            id=uuid.uuid4().hex[:12],
            action_type=action_type,
            description=description,
            payload=payload,
            permission_key=permission_key,
            tier=tier,
            created_at=_iso(now),
            expires_at=_iso(now + timedelta(hours=ttl_hours)),
            kind=KIND_PROACTIVE,
            target=action_type,
            effect=effect,
            actor_id="proactive_agent",
        )
        with self._tx() as conn:
            self._insert(conn, action)
            self._outbox(conn, "queued", action, STATUS_PENDING)
        return action

    def create_interactive(
        self,
        *,
        action_type: str,
        description: str,
        target: str,
        effect: str,
        run_id: str,
        root_run_id: str,
        actor_id: str,
        operator_id: str,
        args_digest: str,
        expected_revision: str,
        preview: dict[str, Any],
        ttl_seconds: float,
    ) -> PendingAction:
        """Record one guarded call of a live run. The arguments stay in memory."""
        now = _now()
        action = PendingAction(
            id=f"apr_{uuid.uuid4().hex[:16]}",
            action_type=action_type,
            description=description,
            payload={},
            permission_key="",
            tier=TIER_HIGH,
            created_at=_iso(now),
            expires_at=_iso(now + timedelta(seconds=max(1.0, ttl_seconds))),
            kind=KIND_INTERACTIVE,
            run_id=run_id,
            root_run_id=root_run_id,
            actor_id=actor_id,
            operator_id=operator_id,
            target=target,
            effect=effect,
            args_digest=args_digest,
            expected_revision=expected_revision,
            preview=preview,
        )
        with self._tx() as conn:
            self._insert(conn, action)
            self._outbox(conn, "requested", action, STATUS_PENDING)
        return action

    @staticmethod
    def _insert(conn: sqlite3.Connection, action: PendingAction) -> None:
        conn.execute(
            f"INSERT INTO pending_actions ({_COLUMNS}) VALUES "
            "(" + ", ".join("?" * 25) + ")",
            (
                action.id,
                action.action_type,
                action.description,
                json.dumps(action.payload),
                action.permission_key,
                action.tier,
                action.status,
                action.created_at,
                action.expires_at,
                int(action.notification_sent),
                action.decision_at,
                action.kind,
                action.run_id,
                action.root_run_id,
                action.actor_id,
                action.operator_id,
                action.target,
                action.effect,
                action.args_digest,
                action.expected_revision,
                json.dumps(action.preview) if action.preview is not None else "",
                action.decided_by,
                action.claimed_at,
                action.finished_at,
                action.outcome_detail,
            ),
        )

    # -- Reading ---------------------------------------------------------------

    def get_action(self, action_id: str) -> PendingAction | None:
        with self._lock:
            return self._get(self._conn, action_id)

    def list_pending(
        self, *, kind: str | None = KIND_PROACTIVE, operator_id: str | None = None
    ) -> list[PendingAction]:
        """Pending, unexpired actions, oldest first.

        *kind* ``None`` lists both kinds. Interactive actions are listed only
        for their operator: pass *operator_id* to include them.
        """
        clauses = ["status = ?", "expires_at > ?"]
        args: list[Any] = [STATUS_PENDING, _iso(_now())]
        if kind is not None:
            clauses.append("kind = ?")
            args.append(kind)
        if kind != KIND_PROACTIVE:
            clauses.append("(kind = ? OR operator_id = ?)")
            args.extend([KIND_PROACTIVE, operator_id or "\x00"])
        with self._lock:
            rows = self._conn.execute(
                f"SELECT {_COLUMNS} FROM pending_actions WHERE "
                + " AND ".join(clauses)
                + " ORDER BY created_at",
                args,
            ).fetchall()
        return [PendingAction.from_row(r) for r in rows]

    def list_approved(self) -> list[PendingAction]:
        """Approved, unclaimed proactive actions, oldest first."""
        with self._lock:
            rows = self._conn.execute(
                f"SELECT {_COLUMNS} FROM pending_actions "
                "WHERE status = ? AND kind = ? ORDER BY created_at",
                (STATUS_APPROVED, KIND_PROACTIVE),
            ).fetchall()
        return [PendingAction.from_row(r) for r in rows]

    def list_for_run(self, run_id: str) -> list[PendingAction]:
        with self._lock:
            rows = self._conn.execute(
                f"SELECT {_COLUMNS} FROM pending_actions WHERE root_run_id = ? "
                "OR run_id = ? ORDER BY created_at",
                (run_id, run_id),
            ).fetchall()
        return [PendingAction.from_row(r) for r in rows]

    # -- Transitions -----------------------------------------------------------

    def _expire_if_due(self, conn: sqlite3.Connection, action: PendingAction) -> bool:
        if action.status != STATUS_PENDING or action.expires_at > _iso(_now()):
            return False
        cur = conn.execute(
            "UPDATE pending_actions SET status = ?, decision_at = ? "
            "WHERE id = ? AND status = ?",
            (STATUS_EXPIRED, _iso(_now()), action.id, STATUS_PENDING),
        )
        if cur.rowcount:
            self._outbox(conn, "expired", action, STATUS_EXPIRED)
            return True
        return False

    def decide(
        self,
        action_id: str,
        *,
        approved: bool,
        decided_by: str,
        operator_id: str = "",
    ) -> Transition:
        """Approve or deny a pending action exactly once.

        An interactive action can be decided only by the operator whose run
        asked for it: *operator_id* must match.
        """
        new_status = STATUS_APPROVED if approved else STATUS_DENIED
        with self._tx() as conn:
            action = self._get(conn, action_id)
            if action is None:
                return Transition(False, "", "not_found")
            if action.kind == KIND_INTERACTIVE and (
                not operator_id or operator_id != action.operator_id
            ):
                return Transition(False, action.status, "forbidden")
            if self._expire_if_due(conn, action):
                return Transition(False, STATUS_EXPIRED, "expired")
            cur = conn.execute(
                "UPDATE pending_actions SET status = ?, decision_at = ?, "
                "decided_by = ? WHERE id = ? AND status = ?",
                (new_status, _iso(_now()), decided_by, action_id, STATUS_PENDING),
            )
            if not cur.rowcount:
                return Transition(False, action.status, "final")
            self._outbox(conn, "decided", action, new_status, decided_by)
        return Transition(True, new_status)

    def approve_by_rule(self, action_id: str, rule: str) -> Transition:
        """Approve a proactive action from a remembered operator decision."""
        with self._tx() as conn:
            action = self._get(conn, action_id)
            if action is None:
                return Transition(False, "", "not_found")
            if action.kind != KIND_PROACTIVE:
                return Transition(False, action.status, "forbidden")
            cur = conn.execute(
                "UPDATE pending_actions SET status = ?, decision_at = ?, "
                "decided_by = ? WHERE id = ? AND status = ?",
                (STATUS_APPROVED, _iso(_now()), rule, action_id, STATUS_PENDING),
            )
            if not cur.rowcount:
                return Transition(False, action.status, "final")
            self._outbox(conn, "decided", action, STATUS_APPROVED, rule)
        return Transition(True, STATUS_APPROVED)

    def claim(self, action_id: str) -> Transition:
        """Take an approved action for execution. Only one caller ever wins."""
        with self._tx() as conn:
            action = self._get(conn, action_id)
            if action is None:
                return Transition(False, "", "not_found")
            cur = conn.execute(
                "UPDATE pending_actions SET status = ?, claimed_at = ? "
                "WHERE id = ? AND status = ?",
                (STATUS_CLAIMED, _iso(_now()), action_id, STATUS_APPROVED),
            )
            if not cur.rowcount:
                return Transition(False, action.status, "wrong_state")
            self._outbox(conn, "claimed", action, STATUS_CLAIMED)
        return Transition(True, STATUS_CLAIMED)

    def finish(self, action_id: str, status: str, detail: str = "") -> Transition:
        """Record the outcome of a claimed action."""
        if status not in OUTCOME_STATUSES:
            raise ValueError(f"not an outcome: {status!r}")
        with self._tx() as conn:
            action = self._get(conn, action_id)
            if action is None:
                return Transition(False, "", "not_found")
            cur = conn.execute(
                "UPDATE pending_actions SET status = ?, finished_at = ?, "
                "outcome_detail = ? WHERE id = ? AND status = ?",
                (status, _iso(_now()), detail[:2000], action_id, STATUS_CLAIMED),
            )
            if not cur.rowcount:
                return Transition(False, action.status, "wrong_state")
            self._outbox(conn, "finished", action, status, detail)
        return Transition(True, status)

    def cancel(self, action_id: str, reason: str = "cancelled") -> Transition:
        """Cancel an action that has not been claimed. It then never runs."""
        with self._tx() as conn:
            action = self._get(conn, action_id)
            if action is None:
                return Transition(False, "", "not_found")
            cur = conn.execute(
                "UPDATE pending_actions SET status = ?, decision_at = ?, "
                "outcome_detail = ? WHERE id = ? AND status IN (?, ?)",
                (
                    STATUS_CANCELLED,
                    _iso(_now()),
                    reason,
                    action_id,
                    STATUS_PENDING,
                    STATUS_APPROVED,
                ),
            )
            if not cur.rowcount:
                return Transition(False, action.status, "final")
            self._outbox(conn, "cancelled", action, STATUS_CANCELLED, reason)
        return Transition(True, STATUS_CANCELLED)

    def expire(self, action_id: str) -> Transition:
        """Expire a still-pending action (its wait ran out)."""
        with self._tx() as conn:
            action = self._get(conn, action_id)
            if action is None:
                return Transition(False, "", "not_found")
            cur = conn.execute(
                "UPDATE pending_actions SET status = ?, decision_at = ? "
                "WHERE id = ? AND status = ?",
                (STATUS_EXPIRED, _iso(_now()), action_id, STATUS_PENDING),
            )
            if not cur.rowcount:
                return Transition(False, action.status, "final")
            self._outbox(conn, "expired", action, STATUS_EXPIRED)
        return Transition(True, STATUS_EXPIRED)

    def expire_stale(self) -> int:
        """Expire every pending action past its expiry. Returns the count."""
        with self._tx() as conn:
            rows = conn.execute(
                f"SELECT {_COLUMNS} FROM pending_actions "
                "WHERE status = ? AND expires_at <= ?",
                (STATUS_PENDING, _iso(_now())),
            ).fetchall()
            count = 0
            for row in rows:
                if self._expire_if_due(conn, PendingAction.from_row(row)):
                    count += 1
        return count

    def recover_interactive(self) -> dict[str, int]:
        """After a restart, close every interactive action of a dead run.

        Unclaimed actions are cancelled, so they never run. A claimed action
        without an outcome may have run: it is marked ``unknown``.
        """
        counts = {"cancelled": 0, "unknown": 0}
        with self._tx() as conn:
            rows = conn.execute(
                f"SELECT {_COLUMNS} FROM pending_actions WHERE kind = ? "
                "AND status IN (?, ?, ?)",
                (KIND_INTERACTIVE, STATUS_PENDING, STATUS_APPROVED, STATUS_CLAIMED),
            ).fetchall()
            for row in rows:
                action = PendingAction.from_row(row)
                if action.status == STATUS_CLAIMED:
                    status, key = STATUS_UNKNOWN, "unknown"
                    detail = "server restarted while the action was running"
                    conn.execute(
                        "UPDATE pending_actions SET status = ?, finished_at = ?, "
                        "outcome_detail = ? WHERE id = ? AND status = ?",
                        (status, _iso(_now()), detail, action.id, STATUS_CLAIMED),
                    )
                else:
                    status, key = STATUS_CANCELLED, "cancelled"
                    detail = "server restarted before the action ran"
                    conn.execute(
                        "UPDATE pending_actions SET status = ?, decision_at = ?, "
                        "outcome_detail = ? WHERE id = ? AND status = ?",
                        (status, _iso(_now()), detail, action.id, action.status),
                    )
                self._outbox(conn, "recovered", action, status, detail)
                counts[key] += 1
        return counts

    def mark_notified(self, action_id: str) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE pending_actions SET notification_sent = 1 WHERE id = ?",
                (action_id,),
            )

    # -- Audit outbox ----------------------------------------------------------

    def undelivered_audit(self, limit: int = 200) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, created_at, event, action_id, kind, action_type, target, "
                "run_id, actor_id, status, detail FROM audit_outbox "
                "WHERE delivered_at IS NULL ORDER BY id LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(row) for row in rows]

    def deliver_audit(self, audit_logger: Any) -> int:
        """Copy undelivered outbox rows to *audit_logger*; return how many."""
        if audit_logger is None:
            return 0
        from alp.security.types import SecurityEvent, SecurityEventType

        delivered = 0
        for row in self.undelivered_audit():
            event_type = (
                SecurityEventType.ACTION_OUTCOME
                if row["event"] in ("finished", "recovered")
                else SecurityEventType.APPROVAL
            )
            preview = (
                f"approval={row['action_id']} kind={row['kind']} "
                f"action={row['action_type']} target={row['target']} "
                f"run={row['run_id']} actor={row['actor_id']} "
                f"event={row['event']}"
            )
            created = datetime.fromisoformat(row["created_at"]).timestamp()
            audit_logger.log(
                SecurityEvent(
                    event_type=event_type,
                    timestamp=created,
                    content_preview=preview,
                    action_taken=row["status"],
                )
            )
            with self._lock:
                self._conn.execute(
                    "UPDATE audit_outbox SET delivered_at = ? WHERE id = ?",
                    (_iso(_now()), row["id"]),
                )
            delivered += 1
        return delivered

    # -- Permission memory -----------------------------------------------------

    def get_permission(self, permission_key: str) -> PermissionRule | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT permission_key, decision, times_approved, times_denied, "
                "last_updated, notes FROM permission_memory WHERE permission_key = ?",
                (permission_key,),
            ).fetchone()
        return PermissionRule(*row) if row else None

    def set_permission(
        self,
        permission_key: str,
        decision: str,
        *,
        approved: bool = False,
        notes: str = "",
    ) -> None:
        """Upsert a permission rule, incrementing the relevant counter."""
        now = _iso(_now())
        with self._tx() as conn:
            row = conn.execute(
                "SELECT times_approved, times_denied, notes FROM permission_memory "
                "WHERE permission_key = ?",
                (permission_key,),
            ).fetchone()
            if row:
                conn.execute(
                    "UPDATE permission_memory SET decision = ?, times_approved = ?, "
                    "times_denied = ?, last_updated = ?, notes = ? "
                    "WHERE permission_key = ?",
                    (
                        decision,
                        row[0] + (1 if approved else 0),
                        row[1] + (0 if approved else 1),
                        now,
                        notes or row[2],
                        permission_key,
                    ),
                )
            else:
                conn.execute(
                    "INSERT INTO permission_memory (permission_key, decision, "
                    "times_approved, times_denied, last_updated, notes) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        permission_key,
                        decision,
                        1 if approved else 0,
                        0 if approved else 1,
                        now,
                        notes,
                    ),
                )

    def clear_permission(self, permission_key: str) -> None:
        with self._lock:
            self._conn.execute(
                "DELETE FROM permission_memory WHERE permission_key = ?",
                (permission_key,),
            )

    def list_permissions(self) -> list[PermissionRule]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT permission_key, decision, times_approved, times_denied, "
                "last_updated, notes FROM permission_memory ORDER BY last_updated DESC"
            ).fetchall()
        return [PermissionRule(*row) for row in rows]

    def get_seen_ids(self) -> set[str]:
        """Return doc_ids and message_ids of every queued proactive action.

        Used by ``ProactiveAgent`` to skip items it has already proposed so
        they don't resurface on every run while still unread/unanswered.
        """
        seen: set[str] = set()
        with self._lock:
            rows = self._conn.execute(
                "SELECT payload FROM pending_actions WHERE kind = ?",
                (KIND_PROACTIVE,),
            ).fetchall()
        for (payload_json,) in rows:
            try:
                payload = json.loads(payload_json) if payload_json else {}
            except json.JSONDecodeError:
                continue
            doc_id = payload.get("doc_id", "")
            if doc_id:
                seen.add(doc_id)
            msg_id = payload.get("message_id", "")
            if msg_id:
                seen.add(f"gmail:{msg_id}")
        return seen

    def close(self) -> None:
        with self._lock:
            self._conn.close()


__all__ = [
    "ApprovalStore",
    "DECISION_ALWAYS_APPROVE",
    "DECISION_ALWAYS_DENY",
    "DECISION_ASK",
    "FINAL_STATUSES",
    "KIND_INTERACTIVE",
    "KIND_PROACTIVE",
    "MIGRATIONS",
    "OUTCOME_STATUSES",
    "PendingAction",
    "PermissionRule",
    "STATUS_APPROVED",
    "STATUS_CANCELLED",
    "STATUS_CLAIMED",
    "STATUS_CONFLICT",
    "STATUS_DENIED",
    "STATUS_EXECUTED",
    "STATUS_EXPIRED",
    "STATUS_FAILED",
    "STATUS_PENDING",
    "STATUS_UNKNOWN",
    "TIER_HIGH",
    "TIER_LOW",
    "TIER_MEDIUM",
    "TIER_TRIVIAL",
    "Transition",
]

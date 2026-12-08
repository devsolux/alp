"""The approval store: schema history, one-way transitions and the audit outbox."""

from __future__ import annotations

import sqlite3
import threading
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from alp.core.sqlite_migrations import migrate
from alp.tools.approval_store import (
    KIND_INTERACTIVE,
    KIND_PROACTIVE,
    MIGRATIONS,
    STATUS_APPROVED,
    STATUS_CANCELLED,
    STATUS_CLAIMED,
    STATUS_CONFLICT,
    STATUS_DENIED,
    STATUS_EXECUTED,
    STATUS_EXPIRED,
    STATUS_PENDING,
    STATUS_UNKNOWN,
    TIER_LOW,
    ApprovalStore,
)
from tests.core.sqlite_migration_checks import (
    assert_fresh_schema,
    assert_newer_version_is_refused,
    assert_second_run_is_a_no_op,
    version_of,
)

_PENDING_V1 = [
    "id",
    "action_type",
    "description",
    "payload",
    "permission_key",
    "tier",
    "status",
    "created_at",
    "expires_at",
    "notification_sent",
    "decision_at",
]
_PERMISSIONS = [
    "permission_key",
    "decision",
    "times_approved",
    "times_denied",
    "last_updated",
    "notes",
]
_TABLES = {
    "audit_outbox": [
        "id",
        "created_at",
        "event",
        "action_id",
        "kind",
        "action_type",
        "target",
        "run_id",
        "actor_id",
        "status",
        "detail",
        "delivered_at",
    ],
    "pending_actions": [
        *_PENDING_V1,
        "kind",
        "run_id",
        "root_run_id",
        "actor_id",
        "operator_id",
        "target",
        "effect",
        "args_digest",
        "expected_revision",
        "preview",
        "decided_by",
        "claimed_at",
        "finished_at",
        "outcome_detail",
    ],
    "permission_memory": _PERMISSIONS,
}


def _open(db: Path) -> ApprovalStore:
    return ApprovalStore(str(db))


def _queue(store: ApprovalStore, **overrides):
    fields = {
        "action_type": "sms_send",
        "description": "Text Sam",
        "payload": {"contact": "+15551234567", "body": "Running late"},
        "permission_key": "sms_send:contact:+15551234567",
        "tier": TIER_LOW,
    }
    fields.update(overrides)
    return store.queue_action(**fields)


def _interactive(store: ApprovalStore, *, operator_id: str = "op_1"):
    return store.create_interactive(
        action_type="tool_call",
        description="shell_exec (privileged)",
        target="shell_exec",
        effect="privileged",
        run_id="run_a",
        root_run_id="run_a",
        actor_id=operator_id,
        operator_id=operator_id,
        args_digest="0" * 64,
        expected_revision="rev",
        preview={"command": "ls"},
        ttl_seconds=60.0,
    )


# ── Schema ───────────────────────────────────────────────────────


def test_fresh_database_has_the_latest_schema(tmp_path: Path) -> None:
    db = tmp_path / "approvals.db"
    assert_fresh_schema(db, _open, MIGRATIONS, _TABLES)
    assert version_of(db) == 2


def test_migrating_twice_is_a_no_op(tmp_path: Path) -> None:
    assert_second_run_is_a_no_op(
        tmp_path / "approvals.db", _open, MIGRATIONS, "approvals"
    )


def test_newer_schema_version_is_refused(tmp_path: Path) -> None:
    assert_newer_version_is_refused(tmp_path / "approvals.db", _open, MIGRATIONS)


def test_upgrade_from_version_1_keeps_queued_actions(tmp_path: Path) -> None:
    db = tmp_path / "approvals.db"
    now = datetime.now(UTC)
    with closing(sqlite3.connect(db)) as conn:
        migrate(conn, MIGRATIONS[:1], store="approvals")
        conn.execute(
            "INSERT INTO pending_actions (id, action_type, description, payload, "
            "permission_key, tier, status, created_at, expires_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "abcdef012345",
                "email_archive",
                "Archive the newsletter",
                '{"message_id": "m1"}',
                "email_archive:sender:news",
                TIER_LOW,
                STATUS_PENDING,
                now.isoformat(),
                (now + timedelta(hours=1)).isoformat(),
            ),
        )
        conn.execute(
            "INSERT INTO permission_memory (permission_key, decision, last_updated) "
            "VALUES (?, ?, ?)",
            ("email_archive:sender:news", "always_approve", now.isoformat()),
        )
        conn.commit()
    assert version_of(db) == 1

    store = _open(db)
    action = store.get_action("abcdef012345")
    rule = store.get_permission("email_archive:sender:news")
    store.close()

    assert version_of(db) == 2
    assert action is not None
    assert action.kind == KIND_PROACTIVE
    assert action.payload == {"message_id": "m1"}
    assert action.status == STATUS_PENDING
    assert rule is not None and rule.decision == "always_approve"


# ── Transitions ──────────────────────────────────────────────────


def test_a_decision_happens_once(tmp_path: Path) -> None:
    store = _open(tmp_path / "approvals.db")
    action = _queue(store)

    first = store.decide(action.id, approved=True, decided_by="api")
    second = store.decide(action.id, approved=False, decided_by="api")

    assert first.ok and first.status == STATUS_APPROVED
    assert not second.ok and second.status == STATUS_APPROVED
    assert store.get_action(action.id).decided_by == "api"
    store.close()


def test_concurrent_decisions_have_one_winner(tmp_path: Path) -> None:
    store = _open(tmp_path / "approvals.db")
    action = _queue(store)
    results = []
    barrier = threading.Barrier(8)

    def decide(approved: bool) -> None:
        barrier.wait()
        results.append(store.decide(action.id, approved=approved, decided_by="t"))

    threads = [threading.Thread(target=decide, args=(i % 2 == 0,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert sum(r.ok for r in results) == 1
    store.close()


def test_only_one_runner_claims_an_approved_action(tmp_path: Path) -> None:
    store = _open(tmp_path / "approvals.db")
    action = _queue(store)
    store.decide(action.id, approved=True, decided_by="api")

    claims = [store.claim(action.id) for _ in range(3)]

    assert [c.ok for c in claims] == [True, False, False]
    assert store.get_action(action.id).status == STATUS_CLAIMED
    assert store.finish(action.id, STATUS_EXECUTED, "sent").ok
    assert not store.finish(action.id, STATUS_EXECUTED).ok
    store.close()


def test_pending_and_denied_actions_cannot_be_claimed(tmp_path: Path) -> None:
    store = _open(tmp_path / "approvals.db")
    pending = _queue(store)
    denied = _queue(store)
    store.decide(denied.id, approved=False, decided_by="api")

    assert not store.claim(pending.id).ok
    assert not store.claim(denied.id).ok
    assert store.get_action(denied.id).status == STATUS_DENIED
    store.close()


def test_finish_accepts_only_outcomes(tmp_path: Path) -> None:
    store = _open(tmp_path / "approvals.db")
    action = _queue(store)
    with pytest.raises(ValueError):
        store.finish(action.id, STATUS_APPROVED)
    store.close()


def test_a_decision_after_expiry_is_refused(tmp_path: Path) -> None:
    db = tmp_path / "approvals.db"
    store = _open(db)
    action = _interactive(store)
    past = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
    with closing(sqlite3.connect(db)) as conn:
        conn.execute(
            "UPDATE pending_actions SET expires_at = ? WHERE id = ?", (past, action.id)
        )
        conn.commit()

    result = store.decide(action.id, approved=True, decided_by="op", operator_id="op_1")

    assert not result.ok
    assert store.get_action(action.id).status == STATUS_EXPIRED
    store.close()


def test_interactive_actions_need_their_own_operator(tmp_path: Path) -> None:
    store = _open(tmp_path / "approvals.db")
    action = _interactive(store)

    stranger = store.decide(action.id, approved=True, decided_by="api")
    other = store.decide(action.id, approved=True, decided_by="op", operator_id="op_2")
    owner = store.decide(action.id, approved=True, decided_by="op", operator_id="op_1")

    assert not stranger.ok and stranger.reason == "forbidden"
    assert not other.ok and other.reason == "forbidden"
    assert owner.ok
    store.close()


def test_interactive_actions_stay_out_of_the_proactive_queue(tmp_path: Path) -> None:
    store = _open(tmp_path / "approvals.db")
    _queue(store)
    interactive = _interactive(store)

    assert [a.kind for a in store.list_pending()] == [KIND_PROACTIVE]
    assert {a.id for a in store.list_pending(kind=None, operator_id="op_1")} >= {
        interactive.id
    }
    assert interactive.id not in {
        a.id for a in store.list_pending(kind=None, operator_id="op_2")
    }
    assert store.get_action(interactive.id).payload == {}
    store.close()


def test_cancel_and_expire(tmp_path: Path) -> None:
    store = _open(tmp_path / "approvals.db")
    a = _interactive(store)
    b = _interactive(store)

    assert store.cancel(a.id, "disconnected").ok
    assert store.expire(b.id).ok
    assert store.get_action(a.id).status == STATUS_CANCELLED
    assert store.get_action(b.id).status == STATUS_EXPIRED
    assert not store.cancel(a.id).ok
    store.close()


def test_recovery_after_a_restart(tmp_path: Path) -> None:
    store = _open(tmp_path / "approvals.db")
    waiting = _interactive(store)
    running = _interactive(store)
    store.decide(running.id, approved=True, decided_by="op", operator_id="op_1")
    store.claim(running.id)
    proactive = _queue(store)

    counts = store.recover_interactive()

    assert store.get_action(waiting.id).status == STATUS_CANCELLED
    # It may or may not have run before the restart.
    assert store.get_action(running.id).status == STATUS_UNKNOWN
    assert store.get_action(proactive.id).status == STATUS_PENDING
    assert counts == {"cancelled": 1, "unknown": 1}
    store.close()


def test_outcomes_besides_executed(tmp_path: Path) -> None:
    store = _open(tmp_path / "approvals.db")
    action = _interactive(store)
    store.decide(action.id, approved=True, decided_by="op", operator_id="op_1")
    store.claim(action.id)
    assert store.finish(action.id, STATUS_CONFLICT, "tool changed").ok
    assert store.get_action(action.id).outcome_detail == "tool changed"
    store.close()


# ── Audit outbox ─────────────────────────────────────────────────


class _RecordingAudit:
    def __init__(self) -> None:
        self.events: list[tuple[str, str]] = []

    def log(self, event) -> None:
        self.events.append((event.event_type.value, event.action_taken))


def test_every_transition_reaches_the_audit_log_once(tmp_path: Path) -> None:
    store = _open(tmp_path / "approvals.db")
    action = _interactive(store)
    store.decide(action.id, approved=True, decided_by="op", operator_id="op_1")
    store.claim(action.id)
    store.finish(action.id, STATUS_EXECUTED)
    audit = _RecordingAudit()

    delivered = store.deliver_audit(audit)
    again = store.deliver_audit(audit)

    assert delivered == len(audit.events) >= 4
    assert again == 0
    assert store.undelivered_audit() == []
    assert {kind for kind, _ in audit.events} == {"approval", "action_outcome"}
    store.close()


def test_kinds_are_recorded(tmp_path: Path) -> None:
    store = _open(tmp_path / "approvals.db")
    assert _interactive(store).kind == KIND_INTERACTIVE
    assert _queue(store).kind == KIND_PROACTIVE
    store.close()

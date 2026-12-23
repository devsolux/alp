"""Regression tests for proactive pending-action execution."""

from __future__ import annotations

import json

import pytest

from alp.tools.approval_store import (
    DECISION_ALWAYS_APPROVE,
    STATUS_EXECUTED,
    STATUS_FAILED,
    TIER_LOW,
    TIER_TRIVIAL,
    ApprovalStore,
)
from alp.tools.proactive_tools import (
    PROACTIVE_ACTIONS,
    ExecutePendingActionsTool,
    QueueActionTool,
    RecordDecisionTool,
    auto_approval,
    parse_approval_response,
)


def _approved_sms_draft(store: ApprovalStore, payload: dict[str, str]):
    action = store.queue_action(
        action_type="sms_draft_reply",
        description="Reply to the message",
        payload=payload,
        permission_key="sms_draft_reply:contact:+15551234567",
        tier=TIER_LOW,
    )
    assert store.decide(action.id, approved=True, decided_by="test").ok
    return action


def test_sms_draft_uses_documented_body_and_marks_success(tmp_path) -> None:
    store = ApprovalStore(str(tmp_path / "approvals.db"))
    action = _approved_sms_draft(
        store,
        {
            "contact": "+15551234567",
            "body": "Sounds good, see you tomorrow.",
        },
    )

    result = ExecutePendingActionsTool(store=store).execute()
    entry = json.loads(result.content)[0]

    assert entry["success"] is True
    assert entry["message"] == (
        "Draft for +15551234567: Sounds good, see you tomorrow."
    )
    persisted = store.get_action(action.id)
    assert persisted is not None
    assert persisted.status == STATUS_EXECUTED
    assert persisted.payload["body"] == "Sounds good, see you tomorrow."
    assert result.metadata == {"attempted": 1, "executed": 1, "failed": 0}
    store.close()


def test_invalid_sms_draft_does_not_report_or_mark_success(tmp_path) -> None:
    store = ApprovalStore(str(tmp_path / "approvals.db"))
    action = _approved_sms_draft(
        store,
        {"contact": "+15551234567", "body": " \n"},
    )

    result = ExecutePendingActionsTool(store=store).execute()
    entry = json.loads(result.content)[0]

    assert entry["success"] is False
    assert entry["message"] == "Missing body in payload"
    assert result.success is False
    assert result.metadata == {"attempted": 1, "executed": 0, "failed": 1}
    persisted = store.get_action(action.id)
    assert persisted is not None
    assert persisted.status == STATUS_FAILED
    store.close()


@pytest.mark.parametrize(
    ("payload", "expected_message"),
    [
        ({"contact": None, "body": "hello"}, "Missing contact in payload"),
        ({"contact": 15551234567, "body": "hello"}, "Missing contact in payload"),
        ({"contact": "+15551234567", "body": None}, "Missing body in payload"),
        ({"contact": "+15551234567", "body": ["hello"]}, "Missing body in payload"),
    ],
)
def test_non_string_sms_fields_are_not_executed(
    tmp_path, payload, expected_message
) -> None:
    store = ApprovalStore(str(tmp_path / "approvals.db"))
    action = _approved_sms_draft(store, payload)

    result = ExecutePendingActionsTool(store=store).execute()
    entry = json.loads(result.content)[0]

    assert result.success is False
    assert entry["success"] is False
    assert entry["message"] == expected_message
    assert result.metadata == {"attempted": 1, "executed": 0, "failed": 1}
    persisted = store.get_action(action.id)
    assert persisted is not None
    assert persisted.status == STATUS_FAILED
    store.close()


@pytest.mark.parametrize(
    "payload",
    [
        {"contact": None, "body": "hello"},
        {"contact": 15551234567, "body": "hello"},
        {"contact": " \n", "body": "hello"},
        {"contact": "+15551234567", "body": None},
        {"contact": "+15551234567", "body": ["hello"]},
        {"contact": "+15551234567", "body": " \n"},
    ],
)
def test_invalid_sms_draft_is_rejected_before_queueing(tmp_path, payload) -> None:
    store = ApprovalStore(str(tmp_path / "approvals.db"))

    result = QueueActionTool(store=store).execute(
        action_type="sms_draft_reply",
        description="Reply to the message",
        payload=payload,
        permission_key="sms_draft_reply:contact:+15551234567",
        tier=TIER_LOW,
    )

    assert result.success is False
    assert result.metadata == {"status": "rejected"}
    assert store.list_pending() == []
    assert store.list_approved() == []
    store.close()


def test_an_approved_action_runs_once(tmp_path) -> None:
    store = ApprovalStore(str(tmp_path / "approvals.db"))
    _approved_sms_draft(store, {"contact": "+15551234567", "body": "On my way."})
    runs: list[str] = []

    def executor_fn(action):
        runs.append(action.id)
        return True, "ok"

    first = ExecutePendingActionsTool(store=store, executor_fn=executor_fn).execute()
    second = ExecutePendingActionsTool(store=store, executor_fn=executor_fn).execute()

    assert first.metadata["executed"] == 1
    assert second.metadata["attempted"] == 0
    assert len(runs) == 1
    store.close()


def test_unsupported_action_types_are_rejected(tmp_path) -> None:
    store = ApprovalStore(str(tmp_path / "approvals.db"))

    result = QueueActionTool(store=store).execute(
        action_type="wire_money",
        description="Pay the invoice",
        payload={"amount": "100"},
        permission_key="wire_money:default",
        tier=TIER_TRIVIAL,
    )

    assert result.success is False
    assert "Unsupported action_type" in result.content
    assert store.list_pending() == []
    store.close()


def test_queued_actions_record_their_effect(tmp_path) -> None:
    store = ApprovalStore(str(tmp_path / "approvals.db"))
    result = QueueActionTool(store=store).execute(
        action_type="sms_send",
        description="Text Sam",
        payload={"contact": "+15551234567", "body": "Running late"},
        permission_key="sms_send:contact:+15551234567",
        tier=TIER_LOW,
    )
    action = store.get_action(result.content)
    assert action is not None
    assert action.effect == "send"
    store.close()


@pytest.mark.parametrize(
    ("action_type", "tier", "remembered", "expected"),
    [
        # A draft changes nothing, so a trivial one runs on its own.
        ("sms_draft_reply", TIER_TRIVIAL, False, "draft"),
        # The model's tier never approves a send or a change.
        ("sms_send", TIER_TRIVIAL, False, ""),
        ("email_delete", TIER_TRIVIAL, False, ""),
        ("calendar_accept", TIER_TRIVIAL, False, ""),
        # The user's saved "always yes" does.
        ("sms_send", TIER_LOW, True, "rule:sms_send:contact:x"),
        ("unknown_type", TIER_TRIVIAL, True, ""),
    ],
)
def test_auto_approval(action_type, tier, remembered, expected) -> None:
    from alp.tools.approval_store import PermissionRule

    rule = (
        PermissionRule(
            permission_key=f"{action_type}:contact:x",
            decision=DECISION_ALWAYS_APPROVE,
            times_approved=1,
            times_denied=0,
            last_updated="",
            notes="",
        )
        if remembered
        else None
    )
    assert auto_approval(action_type, tier, rule) == expected


def test_every_action_type_declares_an_effect() -> None:
    assert {spec.effect.value for spec in PROACTIVE_ACTIONS.values()} <= {
        "read",
        "write",
        "send",
    }


def test_channel_reply_decides_once(tmp_path) -> None:
    store = ApprovalStore(str(tmp_path / "approvals.db"))
    action = store.queue_action(
        action_type="sms_send",
        description="Text Sam",
        payload={"contact": "+15551234567", "body": "Running late"},
        permission_key="sms_send:contact:+15551234567",
        tier=TIER_LOW,
    )

    first = parse_approval_response(f"{action.id} yes", store)
    second = parse_approval_response(f"{action.id} no", store)

    assert first == [{"id": action.id, "approved": True, "remembered": False}]
    assert second == []
    assert store.get_action(action.id).status == "approved"
    store.close()


def _queued_sms(store: ApprovalStore):
    return store.queue_action(
        action_type="sms_send",
        description="Text Sam",
        payload={"contact": "+15551234567", "body": "Running late"},
        permission_key="sms_send:contact:+15551234567",
        tier=TIER_LOW,
    )


@pytest.mark.parametrize(
    ("sent", "success", "message", "status"),
    [
        (True, True, "Sent iMessage to +15551234567", STATUS_EXECUTED),
        (
            False,
            False,
            "The iMessage to +15551234567 was not sent; see the log",
            STATUS_FAILED,
        ),
    ],
)
def test_sms_send_reports_whether_the_message_went_out(
    tmp_path, monkeypatch, sent, success, message, status
) -> None:
    """Regression: a failed send was reported and stored as sent."""
    monkeypatch.setattr(
        "alp.channels.imessage_daemon.send_imessage", lambda contact, body: sent
    )
    store = ApprovalStore(str(tmp_path / "approvals.db"))
    action = _queued_sms(store)
    assert store.decide(action.id, approved=True, decided_by="test").ok

    result = ExecutePendingActionsTool(store=store).execute()

    entry = json.loads(result.content)[0]
    assert (entry["success"], entry["message"]) == (success, message)
    assert store.get_action(action.id).status == status
    store.close()


@pytest.mark.parametrize(
    ("approved", "remember", "decision"),
    [
        (True, True, "always_approve"),
        ("true", "True", "always_approve"),
        (False, True, "always_deny"),
        # bool("false") is True: this used to save "always approve".
        ("false", "true", "always_deny"),
        ("true", "false", None),
        ("true", None, None),
    ],
)
def test_record_decision_reads_true_and_false(
    tmp_path, approved, remember, decision
) -> None:
    store = ApprovalStore(str(tmp_path / "approvals.db"))
    action = _queued_sms(store)

    result = RecordDecisionTool(store=store).execute(
        action_id=action.id, approved=approved, remember=remember
    )

    assert result.success is True
    approving = str(approved).lower() == "true"
    assert store.get_action(action.id).status == ("approved" if approving else "denied")
    rule = store.get_permission(action.permission_key)
    assert (rule.decision if rule else None) == decision
    store.close()


@pytest.mark.parametrize(
    "params",
    [
        {},
        {"approved": None},
        {"approved": "yes"},
        {"approved": "false please"},
        {"approved": 1},
        {"approved": ["false"]},
        {"approved": True, "remember": "maybe"},
        {"approved": True, "remember": 1},
    ],
)
def test_record_decision_refuses_anything_else(tmp_path, params) -> None:
    store = ApprovalStore(str(tmp_path / "approvals.db"))
    action = _queued_sms(store)

    result = RecordDecisionTool(store=store).execute(action_id=action.id, **params)

    assert result.success is False
    assert "must be true or false" in result.content
    assert store.get_action(action.id).status == "pending"
    assert store.get_permission(action.permission_key) is None
    store.close()

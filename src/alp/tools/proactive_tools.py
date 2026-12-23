# ruff: noqa: E501
"""Proactive agent tools — check/record permissions, queue and execute actions.

These tools are used exclusively by ``ProactiveAgent`` to manage the
propose → approve → execute lifecycle for autonomous actions.

Only the action types in :data:`PROACTIVE_ACTIONS` can be queued. Each one
has a fixed effect, so the tier a model proposes never decides on its own
whether something runs: only a draft (an action that changes nothing) may run
without asking, and anything else needs the user's decision or a rule the
user saved with ``always yes``. Execution claims each approved action once,
so two runners can never execute it twice.

Permission key convention: ``"{action_type}:{context_key}"``

Approval response parsing
-------------------------
When the user replies to a pending-actions notification, their message is
expected to contain one or more tokens of the form:

    ``{action_id} yes``   or   ``{action_id} no``
    ``yes {action_id}``   or   ``no {action_id}``
    ``always yes {action_id}``  →  approve + remember
    ``always no {action_id}``   →  deny + remember
    ``yes all``  /  ``no all``  →  bulk approve/deny all pending

Call ``parse_approval_response(text, store)`` from any channel message handler
to process these replies without running the full agent.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from alp.core.registry import ToolRegistry
from alp.core.types import ToolResult
from alp.security.effects import Effect
from alp.tools._stubs import BaseTool, ToolSpec
from alp.tools.approval_store import (
    DECISION_ALWAYS_APPROVE,
    DECISION_ALWAYS_DENY,
    STATUS_EXECUTED,
    STATUS_FAILED,
    TIER_HIGH,
    TIER_LOW,
    TIER_MEDIUM,
    TIER_TRIVIAL,
    ApprovalStore,
    PendingAction,
    PermissionRule,
)

# ---------------------------------------------------------------------------
# Shared store (lazily initialised, one per process)
# ---------------------------------------------------------------------------

_store: ApprovalStore | None = None


def get_store() -> ApprovalStore:
    global _store
    if _store is None:
        _store = ApprovalStore()
    return _store


# ---------------------------------------------------------------------------
# check_permission
# ---------------------------------------------------------------------------


@ToolRegistry.register("check_permission")
class CheckPermissionTool(BaseTool):
    """Look up whether the user has a remembered decision for a permission key."""

    tool_id = "check_permission"

    def __init__(self, store: ApprovalStore | None = None) -> None:
        self._store = store

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="check_permission",
            description=(
                "Check whether the user has a remembered permission decision for "
                "an action pattern. Returns 'always_approve', 'always_deny', or 'unknown'."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "permission_key": {
                        "type": "string",
                        "description": (
                            "Permission pattern key, e.g. "
                            "'email_delete:domain:noreply.github.com'"
                        ),
                    },
                },
                "required": ["permission_key"],
            },
            category="proactive",
        )

    def execute(self, **params: Any) -> ToolResult:
        key = params.get("permission_key", "")
        store = self._store or get_store()
        rule = store.get_permission(key)
        decision = rule.decision if rule else "unknown"
        return ToolResult(
            tool_name=self.spec.name,
            success=True,
            content=decision,
            metadata={"permission_key": key, "decision": decision},
        )


# ---------------------------------------------------------------------------
# queue_action
# ---------------------------------------------------------------------------


@ToolRegistry.register("queue_action")
class QueueActionTool(BaseTool):
    """Queue a proposed action for user approval or immediate execution."""

    tool_id = "queue_action"

    def __init__(self, store: ApprovalStore | None = None) -> None:
        self._store = store

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="queue_action",
            description=(
                "Queue a proposed action for the user to approve. Tier says how "
                "the user may decide it:\n"
                f"  '{TIER_TRIVIAL}' — a draft (sms_draft_reply) runs without asking; "
                "anything else still asks\n"
                f"  '{TIER_LOW}'     — ask once per pattern, then remember\n"
                f"  '{TIER_MEDIUM}'  — ask each time unless user said 'always'\n"
                f"  '{TIER_HIGH}'    — always ask, never auto-remember\n"
                "Supported action_type values: "
                + ", ".join(sorted(PROACTIVE_ACTIONS))
                + ". Returns the action_id so you can reference it in notifications."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action_type": {
                        "type": "string",
                        "enum": sorted(PROACTIVE_ACTIONS),
                        "description": "The kind of action.",
                    },
                    "description": {
                        "type": "string",
                        "description": "Human-readable description of what will be done.",
                    },
                    "payload": {
                        "type": "object",
                        "description": "JSON payload the executor will use to carry out the action.",
                    },
                    "permission_key": {
                        "type": "string",
                        "description": "Pattern key for permission memory lookup.",
                    },
                    "tier": {
                        "type": "string",
                        "enum": [TIER_TRIVIAL, TIER_LOW, TIER_MEDIUM, TIER_HIGH],
                        "description": "Approval tier.",
                    },
                },
                "required": [
                    "action_type",
                    "description",
                    "payload",
                    "permission_key",
                    "tier",
                ],
            },
            category="proactive",
        )

    def execute(self, **params: Any) -> ToolResult:
        store = self._store or get_store()
        payload = params.get("payload", {})
        spec = PROACTIVE_ACTIONS.get(params["action_type"])
        error = (
            f"Unsupported action_type {params['action_type']!r}. Supported: "
            + ", ".join(sorted(PROACTIVE_ACTIONS))
            if spec is None
            else spec.validate(payload if isinstance(payload, dict) else {})
        )
        if error:
            return ToolResult(
                tool_name=self.spec.name,
                success=False,
                content=error,
                metadata={"status": "rejected"},
            )
        action = store.queue_action(
            action_type=params["action_type"],
            description=params["description"],
            payload=payload,
            permission_key=params["permission_key"],
            tier=params["tier"],
            effect=spec.effect.value,
        )
        return ToolResult(
            tool_name=self.spec.name,
            success=True,
            content=action.id,
            metadata={"action_id": action.id, "status": action.status},
        )


# ---------------------------------------------------------------------------
# get_pending_actions
# ---------------------------------------------------------------------------


@ToolRegistry.register("get_pending_actions")
class GetPendingActionsTool(BaseTool):
    """Return all pending (not yet decided) actions as a JSON list."""

    tool_id = "get_pending_actions"

    def __init__(self, store: ApprovalStore | None = None) -> None:
        self._store = store

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="get_pending_actions",
            description="Return all pending actions awaiting user approval as a JSON list.",
            parameters={"type": "object", "properties": {}},
            category="proactive",
        )

    def execute(self, **params: Any) -> ToolResult:
        store = self._store or get_store()
        store.expire_stale()
        actions = store.list_pending()
        data = [
            {
                "id": a.id,
                "action_type": a.action_type,
                "description": a.description,
                "tier": a.tier,
                "permission_key": a.permission_key,
                "created_at": a.created_at,
            }
            for a in actions
        ]
        return ToolResult(
            tool_name=self.spec.name,
            success=True,
            content=json.dumps(data, indent=2),
            metadata={"count": len(data)},
        )


# ---------------------------------------------------------------------------
# record_decision
# ---------------------------------------------------------------------------


def _boolean(value: Any) -> bool | None:
    """*value* as a boolean, or ``None`` when it is neither true nor false.

    Models also send the words ``"true"`` and ``"false"``, and
    ``bool("false")`` is ``True``.
    """
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return {"true": True, "false": False}.get(value.strip().lower())
    return None


@ToolRegistry.register("record_decision")
class RecordDecisionTool(BaseTool):
    """Record a user approval or denial for a queued action."""

    tool_id = "record_decision"

    def __init__(self, store: ApprovalStore | None = None) -> None:
        self._store = store

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="record_decision",
            description=(
                "Record the user's approval or denial for a pending action. "
                "Set remember=true to save the decision to permission memory so "
                "the same pattern is handled automatically in future."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action_id": {
                        "type": "string",
                        "description": "The action_id returned by queue_action.",
                    },
                    "approved": {
                        "type": "boolean",
                        "description": "True to approve, false to deny.",
                    },
                    "remember": {
                        "type": "boolean",
                        "description": "Save decision to permission memory for this pattern.",
                    },
                    "notes": {
                        "type": "string",
                        "description": "Optional note to store alongside the permission rule.",
                    },
                },
                "required": ["action_id", "approved"],
            },
            category="proactive",
        )

    def execute(self, **params: Any) -> ToolResult:
        store = self._store or get_store()
        action_id = params["action_id"]
        approved = _boolean(params.get("approved"))
        remember_param = params.get("remember")
        remember = False if remember_param is None else _boolean(remember_param)
        notes = params.get("notes", "")

        # Refused before anything is recorded: a guess could approve an action.
        for name, value in (("approved", approved), ("remember", remember)):
            if value is None:
                return ToolResult(
                    tool_name=self.spec.name,
                    success=False,
                    content=f"'{name}' must be true or false. Nothing was recorded.",
                    metadata={"action_id": action_id, "status": "rejected"},
                )

        action = store.get_action(action_id)
        if action is None:
            return ToolResult(
                tool_name=self.spec.name,
                success=False,
                content=f"Action not found: {action_id}",
            )

        decided = store.decide(
            action_id, approved=approved, decided_by="agent:record_decision"
        )
        if not decided.ok:
            return ToolResult(
                tool_name=self.spec.name,
                success=False,
                content=f"Action {action_id} is already {decided.status}.",
                metadata={"action_id": action_id, "status": decided.status},
            )

        if remember:
            decision = DECISION_ALWAYS_APPROVE if approved else DECISION_ALWAYS_DENY
            store.set_permission(
                action.permission_key,
                decision,
                approved=approved,
                notes=notes,
            )

        msg = f"Action {action_id} {'approved' if approved else 'denied'}."
        if remember:
            msg += f" Permission '{action.permission_key}' saved as {decision}."
        return ToolResult(
            tool_name=self.spec.name,
            success=True,
            content=msg,
            metadata={
                "action_id": action_id,
                "approved": approved,
                "remembered": remember,
            },
        )


# ---------------------------------------------------------------------------
# execute_pending_actions
# ---------------------------------------------------------------------------


@ToolRegistry.register("execute_pending_actions")
class ExecutePendingActionsTool(BaseTool):
    """Execute all approved (or trivial) actions and return a summary."""

    tool_id = "execute_pending_actions"

    def __init__(
        self,
        store: ApprovalStore | None = None,
        executor_fn: Any | None = None,
    ) -> None:
        self._store = store
        # executor_fn(action: PendingAction) -> (success: bool, message: str)
        self._executor_fn = executor_fn

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="execute_pending_actions",
            description=(
                "Execute all approved actions in the queue. "
                "Returns a JSON summary of what succeeded and what failed."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action_ids": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Optional list of specific action IDs to execute. "
                        "If omitted, executes all approved actions.",
                    },
                },
            },
            category="proactive",
        )

    def execute(self, **params: Any) -> ToolResult:
        store = self._store or get_store()
        action_ids: list[str] | None = params.get("action_ids")

        actions = store.list_approved()
        if action_ids:
            wanted = set(action_ids)
            actions = [a for a in actions if a.id in wanted]

        results: list[dict[str, Any]] = []
        for action in actions:
            # Claiming is the one step only a single runner can win, so an
            # action never runs twice, even with two runners at once.
            if not store.claim(action.id).ok:
                continue
            success, message = self._run_action(action)
            store.finish(
                action.id, STATUS_EXECUTED if success else STATUS_FAILED, message
            )
            results.append(
                {
                    "id": action.id,
                    "action_type": action.action_type,
                    "description": action.description,
                    "success": success,
                    "message": message,
                }
            )

        failed = sum(not entry["success"] for entry in results)
        return ToolResult(
            tool_name=self.spec.name,
            success=failed == 0,
            content=json.dumps(results, indent=2),
            metadata={
                "attempted": len(results),
                "executed": len(results) - failed,
                "failed": failed,
            },
        )

    def _run_action(self, action: PendingAction) -> tuple[bool, str]:
        if self._executor_fn is not None:
            try:
                return self._executor_fn(action)
            except Exception as exc:
                return False, str(exc)
        spec = PROACTIVE_ACTIONS.get(action.action_type)
        if spec is None:
            return False, f"Unsupported action_type '{action.action_type}'"
        error = spec.validate(action.payload)
        if error:
            return False, error
        try:
            return spec.run(action.payload)
        except Exception as exc:
            return False, str(exc)


# ---------------------------------------------------------------------------
# Built-in action executors (thin wrappers around connector/channel APIs)
# ---------------------------------------------------------------------------


def _validated_sms_draft_fields(
    payload: dict[str, Any],
) -> tuple[tuple[str, str] | None, str]:
    """Return normalized SMS draft fields or an actionable validation error."""
    raw_contact = payload.get("contact")
    raw_body = payload.get("body")
    if not isinstance(raw_contact, str) or not raw_contact.strip():
        return None, "Missing contact in payload"
    if not isinstance(raw_body, str) or not raw_body.strip():
        return None, "Missing body in payload"
    return (raw_contact.strip(), raw_body.strip()), ""


def _exec_sms_draft_reply(payload: dict[str, Any]) -> tuple[bool, str]:
    """Validate and surface a draft without sending it."""

    fields, error = _validated_sms_draft_fields(payload)
    if fields is None:
        return False, error
    contact, body = fields
    return True, f"Draft for {contact}: {body[:80]}"


def _exec_email_delete(payload: dict[str, Any]) -> tuple[bool, str]:
    msg_id = payload.get("message_id", "")
    if not msg_id:
        return False, "Missing message_id in payload"
    try:
        from alp.connectors.gmail import GmailConnector

        conn = GmailConnector()
        conn.delete_message(msg_id)
        return True, f"Deleted email {msg_id}"
    except Exception as exc:
        return False, str(exc)


def _exec_email_archive(payload: dict[str, Any]) -> tuple[bool, str]:
    msg_id = payload.get("message_id", "")
    if not msg_id:
        return False, "Missing message_id in payload"
    try:
        from alp.connectors.gmail import GmailConnector

        conn = GmailConnector()
        conn.archive_message(msg_id)
        return True, f"Archived email {msg_id}"
    except Exception as exc:
        return False, str(exc)


def _exec_sms_send(payload: dict[str, Any]) -> tuple[bool, str]:
    contact = payload.get("contact", "")
    body = payload.get("body", "")
    if not contact or not body:
        return False, "Missing contact or body in payload"
    try:
        from alp.channels.imessage_daemon import send_imessage

        if not send_imessage(contact, body):
            return False, f"The iMessage to {contact} was not sent; see the log"
        return True, f"Sent iMessage to {contact}"
    except Exception as exc:
        return False, str(exc)


def _exec_calendar_decline(payload: dict[str, Any]) -> tuple[bool, str]:
    event_id = payload.get("event_id", "")
    calendar_id = payload.get("calendar_id", "primary")
    if not event_id:
        return False, "Missing event_id in payload"
    try:
        from alp.connectors.gcalendar import GCalendarConnector

        conn = GCalendarConnector()
        conn.decline_event(event_id, calendar_id=calendar_id)
        return True, f"Declined calendar event {event_id}"
    except Exception as exc:
        return False, str(exc)


def _exec_calendar_accept(payload: dict[str, Any]) -> tuple[bool, str]:
    event_id = payload.get("event_id", "")
    calendar_id = payload.get("calendar_id", "primary")
    if not event_id:
        return False, "Missing event_id in payload"
    try:
        from alp.connectors.gcalendar import GCalendarConnector

        conn = GCalendarConnector()
        conn.accept_event(event_id, calendar_id=calendar_id)
        return True, f"Accepted calendar event {event_id}"
    except Exception as exc:
        return False, str(exc)


# ---------------------------------------------------------------------------
# Typed action registry
# ---------------------------------------------------------------------------


def _requires(*keys: str) -> Callable[[dict[str, Any]], str]:
    def validate(payload: dict[str, Any]) -> str:
        for key in keys:
            value = payload.get(key)
            if not isinstance(value, str) or not value.strip():
                return f"Missing {key} in payload"
        return ""

    return validate


def _validate_sms_draft(payload: dict[str, Any]) -> str:
    return _validated_sms_draft_fields(payload)[1]


@dataclass(frozen=True, slots=True)
class ProactiveActionType:
    """One kind of action the proactive agent may propose."""

    name: str
    effect: Effect
    validate: Callable[[dict[str, Any]], str]
    run: Callable[[dict[str, Any]], tuple[bool, str]]


PROACTIVE_ACTIONS: dict[str, ProactiveActionType] = {
    spec.name: spec
    for spec in (
        # A draft is shown to the user and changes nothing.
        ProactiveActionType(
            "sms_draft_reply", Effect.READ, _validate_sms_draft, _exec_sms_draft_reply
        ),
        ProactiveActionType(
            "sms_send", Effect.SEND, _requires("contact", "body"), _exec_sms_send
        ),
        ProactiveActionType(
            "email_archive", Effect.WRITE, _requires("message_id"), _exec_email_archive
        ),
        ProactiveActionType(
            "email_delete", Effect.WRITE, _requires("message_id"), _exec_email_delete
        ),
        # Answering an invitation notifies its organizer.
        ProactiveActionType(
            "calendar_accept",
            Effect.SEND,
            _requires("event_id"),
            _exec_calendar_accept,
        ),
        ProactiveActionType(
            "calendar_decline",
            Effect.SEND,
            _requires("event_id"),
            _exec_calendar_decline,
        ),
    )
}


def auto_approval(
    action_type: str,
    tier: str,
    rule: PermissionRule | None,
) -> str:
    """Why the agent may approve an action without asking, or ``""``.

    A remembered ``always yes`` from the user approves any supported action.
    Without one, only a draft proposed as trivial runs on its own: the tier
    is the model's guess, so it never approves a send or a change.
    """
    spec = PROACTIVE_ACTIONS.get(action_type)
    if spec is None:
        return ""
    if rule is not None and rule.decision == DECISION_ALWAYS_APPROVE:
        return f"rule:{rule.permission_key}"
    if tier == TIER_TRIVIAL and spec.effect is Effect.READ:
        return "draft"
    return ""


# ---------------------------------------------------------------------------
# Approval response parser (for channel message handlers)
# ---------------------------------------------------------------------------

# Matches: "abc123 yes", "yes abc123", "always yes abc123", "yes all", etc.
_APPROVAL_RE = re.compile(
    r"\b(?P<always>always\s+)?(?P<decision>yes|no|approve|deny)\s+(?P<target>[a-f0-9]{12}|all)\b"
    r"|"
    r"\b(?P<target2>[a-f0-9]{12}|all)\s+(?P<always2>always\s+)?(?P<decision2>yes|no|approve|deny)\b",
    re.IGNORECASE,
)


def parse_approval_response(
    text: str,
    store: ApprovalStore | None = None,
) -> list[dict[str, Any]]:
    """Parse a free-text message for approval tokens and update the store.

    Returns a list of dicts describing each decision that was processed,
    for use in an acknowledgement message back to the user.

    Call this from any channel message handler before routing the message
    to the main agent, e.g. inside the iMessage daemon or Telegram bot.
    """
    s = store or get_store()
    processed: list[dict[str, Any]] = []

    # Notification template displays ids as `[abc123]`; users naturally reply
    # with `{abc123} yes`, `(abc123) yes`, etc.  Strip those surrounding
    # brackets/braces/parens before regex matching so the word-boundary
    # check sees a clean id.
    text = re.sub(r"[\[\]\{\}\(\)]", " ", text)

    for m in _APPROVAL_RE.finditer(text):
        target = (m.group("target") or m.group("target2") or "").lower()
        raw_decision = (m.group("decision") or m.group("decision2") or "").lower()
        always = bool(m.group("always") or m.group("always2"))

        approved = raw_decision in ("yes", "approve")

        if target == "all":
            pending = s.list_pending()
            for action in pending:
                if not s.decide(
                    action.id, approved=approved, decided_by="channel_reply"
                ).ok:
                    continue
                if always and action.tier in (TIER_LOW, TIER_MEDIUM):
                    decision = (
                        DECISION_ALWAYS_APPROVE if approved else DECISION_ALWAYS_DENY
                    )
                    s.set_permission(action.permission_key, decision, approved=approved)
                processed.append(
                    {"id": action.id, "approved": approved, "remembered": always}
                )
        else:
            action = s.get_action(target)
            if action is None:
                continue
            if not s.decide(target, approved=approved, decided_by="channel_reply").ok:
                continue
            remember = always and action.tier in (TIER_LOW, TIER_MEDIUM)
            if remember:
                decision = DECISION_ALWAYS_APPROVE if approved else DECISION_ALWAYS_DENY
                s.set_permission(action.permission_key, decision, approved=approved)
            processed.append(
                {"id": target, "approved": approved, "remembered": remember}
            )

    return processed


__all__ = [
    "PROACTIVE_ACTIONS",
    "CheckPermissionTool",
    "ExecutePendingActionsTool",
    "GetPendingActionsTool",
    "ProactiveActionType",
    "QueueActionTool",
    "RecordDecisionTool",
    "auto_approval",
    "get_store",
    "parse_approval_response",
]

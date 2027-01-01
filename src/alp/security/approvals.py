"""Approvers: ask the operator before a guarded call runs.

The tool guard (``ToolExecutor``) hands an :class:`ApprovalRequest` to the run's
approver and dispatches the call only when the returned outcome is
``claimed``. Every approver records the request in the :class:`ApprovalStore`
and walks the same lifecycle, so a decision is taken once, claimed once, and
audited whatever the entry point:

* :class:`ApprovalBroker` serves the API server. It emits an
  ``approval_required`` event to the run's stream, then waits off the event
  loop until ``POST /v1/approvals/{id}/approve`` (or ``deny``) decides, the
  wait times out, or the run is cancelled.
* :class:`PromptApprover` serves a terminal: it shows the same preview and asks.

Raw arguments never leave the process. The store keeps a digest and a
redacted preview; the arguments stay in the guard's memory until dispatch.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from alp.core.run_context import RunContext
from alp.security.credential_stripper import CredentialStripper
from alp.security.effects import EffectInfo
from alp.tools.approval_store import (
    STATUS_APPROVED,
    STATUS_CANCELLED,
    STATUS_CLAIMED,
    STATUS_CONFLICT,
    STATUS_DENIED,
    STATUS_EXPIRED,
    STATUS_PENDING,
    ApprovalStore,
    PendingAction,
)

logger = logging.getLogger(__name__)

DEFAULT_APPROVAL_TIMEOUT = 300.0
DEFAULT_MAX_WAITERS = 8

OUTCOME_BUSY = "busy"
OUTCOME_UNAVAILABLE = "unavailable"

# The words of an argument name: ``api_key``, ``api-key`` and ``apiKey`` are
# all "api", "key".
_NAME_WORDS = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|[0-9]+")

# Names whose value is a secret, matched against whole words, so that
# ``env_passthrough`` and ``author`` stay visible. A compound written as one
# word counts by its ending: ``accesstoken``, ``dbpassword``.
_SECRET_NAME = re.compile(
    r"(?:^|_)(?:"
    r"pass|pwd|auth|authorization|creds?"
    r"|[a-z]*(?:password|passwd|passphrase|secret|token|cookie|credential|apikey)s?"
    r"|(?:api|private|access|signing|encryption)_keys?|privatekeys?"
    r")(?:_|$)"
)

# Long enough to show a whole ordinary command, script or message.
_MAX_PREVIEW_STRING = 4000
# How much of a tool's result the store keeps.
_MAX_DETAIL = 500
_MAX_PREVIEW_ITEMS = 20
_MAX_PREVIEW_DEPTH = 8


def _is_secret_name(name: str) -> bool:
    return bool(_SECRET_NAME.search("_".join(_NAME_WORDS.findall(name)).lower()))


def _more(count: int, unit: str) -> str:
    """What a shortened preview leaves out, so the operator can tell."""
    return f"({count} more {unit}{'' if count == 1 else 's'})"


def _redact_value(key: str, value: Any, depth: int = 0) -> Any:
    if _is_secret_name(key):
        return "[redacted]"
    if isinstance(value, (Mapping, list, tuple)):
        if depth > _MAX_PREVIEW_DEPTH:
            return f"… {_more(len(value), 'item')}"
        hidden = len(value) - _MAX_PREVIEW_ITEMS
        if isinstance(value, Mapping):
            items = list(value.items())[:_MAX_PREVIEW_ITEMS]
            shown = {str(k): _redact_value(str(k), v, depth + 1) for k, v in items}
            if hidden > 0:
                marker = "…"
                while marker in shown:
                    marker += "…"
                shown[marker] = _more(hidden, "item")
            return shown
        listed = [_redact_value(key, v, depth + 1) for v in value[:_MAX_PREVIEW_ITEMS]]
        if hidden > 0:
            listed.append(f"… {_more(hidden, 'item')}")
        return listed
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    text = CredentialStripper().strip(str(value))
    hidden = len(text) - _MAX_PREVIEW_STRING
    if hidden > 0:
        text = f"{text[:_MAX_PREVIEW_STRING]}… {_more(hidden, 'character')}"
    return text


def preview_arguments(params: Mapping[str, Any]) -> dict[str, Any]:
    """A redacted, bounded copy of *params* for approval cards and audit.

    Whatever is left out is counted in the preview: an operator must not
    approve a command whose end they cannot see is missing.
    """
    return {str(k): _redact_value(str(k), v) for k, v in params.items()}


def digest_arguments(params: Mapping[str, Any]) -> str:
    """A stable digest that binds an approval to the exact arguments."""
    canonical = json.dumps(params, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass
class ApprovalRequest:
    """One guarded call that needs the operator's decision."""

    tool_name: str
    effect: EffectInfo
    reason: str
    params: dict[str, Any] = field(repr=False)
    revision: str
    description: str = ""
    plan: dict[str, Any] | None = None

    @property
    def target(self) -> str:
        return self.effect.qualified_name or self.tool_name


@dataclass
class ApprovalOutcome:
    """How a request ended. ``claimed`` is the only status that may dispatch."""

    status: str
    approval_id: str = ""
    message: str = ""

    @property
    def approved(self) -> bool:
        return self.status == STATUS_CLAIMED


Recheck = Callable[[], str | None]


class ApprovalBroker:
    """Interactive approvals for runs of the API server."""

    def __init__(
        self,
        store: ApprovalStore,
        *,
        max_waiters: int = DEFAULT_MAX_WAITERS,
        default_timeout: float = DEFAULT_APPROVAL_TIMEOUT,
        audit_logger: Any = None,
    ) -> None:
        self._store = store
        self._default_timeout = float(default_timeout)
        self._slots = threading.BoundedSemaphore(max(1, int(max_waiters)))
        self._waiters: dict[str, threading.Event] = {}
        self._waiters_lock = threading.Lock()
        self._audit_logger = audit_logger

    @property
    def store(self) -> ApprovalStore:
        return self._store

    # ── Lifecycle ────────────────────────────────────────────────

    def recover(self) -> dict[str, int]:
        """Close interactive actions a previous process left behind."""
        counts = self._store.recover_interactive()
        self.deliver_audit()
        return counts

    def deliver_audit(self) -> None:
        try:
            self._store.deliver_audit(self._audit_logger)
        except Exception:
            logger.warning("Audit outbox delivery failed", exc_info=True)

    def notify(self, approval_id: str) -> None:
        """Wake the run waiting on *approval_id* after a decision."""
        with self._waiters_lock:
            waiter = self._waiters.get(approval_id)
        if waiter is not None:
            waiter.set()

    # ── Requests ─────────────────────────────────────────────────

    def request(
        self, run: RunContext, req: ApprovalRequest, recheck: Recheck
    ) -> ApprovalOutcome:
        if not self._slots.acquire(blocking=False):
            return ApprovalOutcome(
                OUTCOME_BUSY,
                message="Too many actions are waiting for approval. Try again "
                "after the pending ones are decided.",
            )
        try:
            return self._request(run, req, recheck)
        finally:
            self._slots.release()

    def _timeout(self, run: RunContext) -> float:
        timeout = self._default_timeout
        remaining = run.remaining()
        if remaining is not None:
            timeout = min(timeout, remaining)
        return timeout

    def _request(
        self, run: RunContext, req: ApprovalRequest, recheck: Recheck
    ) -> ApprovalOutcome:
        timeout = self._timeout(run)
        if timeout <= 0 or run.cancelled:
            return ApprovalOutcome(
                STATUS_CANCELLED, message="The run ended before it could ask."
            )
        preview = {
            "tool": req.tool_name,
            "arguments": preview_arguments(req.params),
            "effect": req.effect.to_json(),
            "reason": req.reason,
        }
        if req.plan is not None:
            preview["plan"] = req.plan
        action = self._store.create_interactive(
            action_type="tool_call",
            description=req.description or f"Run {req.tool_name}",
            target=req.target,
            effect=req.effect.effect.value,
            run_id=run.run_id,
            root_run_id=run.root_run_id,
            actor_id=run.actor.id or run.actor.kind,
            operator_id=run.actor.operator_id,
            args_digest=digest_arguments(req.params),
            expected_revision=req.revision,
            preview=preview,
            ttl_seconds=timeout,
        )
        waiter = threading.Event()
        with self._waiters_lock:
            self._waiters[action.id] = waiter
        try:
            run.emit(
                "approval_required",
                {
                    "approval_id": action.id,
                    "tool": req.tool_name,
                    "target": req.target,
                    "effect": req.effect.to_json(),
                    "reason": req.reason,
                    "description": action.description,
                    "preview": preview["arguments"],
                    "plan": req.plan,
                    "expires_at": action.expires_at,
                    "timeout_seconds": round(timeout),
                },
            )
            self._await_decision(action, run, waiter, timeout)
            outcome = self._resolve(action, run, recheck)
        finally:
            with self._waiters_lock:
                self._waiters.pop(action.id, None)
        run.emit(
            "approval_decision",
            {
                "approval_id": action.id,
                "tool": req.tool_name,
                "status": outcome.status,
            },
        )
        self.deliver_audit()
        return outcome

    def _await_decision(
        self,
        action: PendingAction,
        run: RunContext,
        waiter: threading.Event,
        timeout: float,
    ) -> None:
        """Block this worker thread until a decision, the timeout or cancellation."""
        end = time.monotonic() + timeout
        while not waiter.is_set():
            if run.cancelled:
                return
            left = end - time.monotonic()
            if left <= 0:
                return
            waiter.wait(min(left, 0.25))

    def _resolve(
        self, action: PendingAction, run: RunContext, recheck: Recheck
    ) -> ApprovalOutcome:
        """Turn the stored decision into a claim, or close the action."""
        current = self._store.get_action(action.id)
        status = current.status if current is not None else ""
        if status == STATUS_PENDING:
            closed = (
                self._store.cancel(action.id, run.cancel_reason or "cancelled")
                if run.cancelled
                else self._store.expire(action.id)
            )
            if closed.ok:
                return ApprovalOutcome(
                    closed.status, action.id, _MESSAGES[closed.status]
                )
            # A decision arrived at the same instant: honour it.
            current = self._store.get_action(action.id)
            status = current.status if current is not None else ""
        if status == STATUS_APPROVED:
            if run.cancelled:
                cancelled = self._store.cancel(action.id, run.cancel_reason)
                if cancelled.ok:
                    return ApprovalOutcome(
                        STATUS_CANCELLED, action.id, _MESSAGES[STATUS_CANCELLED]
                    )
            claim = self._store.claim(action.id)
            if not claim.ok:
                return ApprovalOutcome(
                    claim.status or STATUS_CANCELLED,
                    action.id,
                    "The approval was already used or closed.",
                )
            problem = recheck()
            if problem:
                self._store.finish(action.id, STATUS_CONFLICT, problem)
                return ApprovalOutcome(STATUS_CONFLICT, action.id, problem)
            return ApprovalOutcome(STATUS_CLAIMED, action.id)
        return ApprovalOutcome(
            status or STATUS_CANCELLED,
            action.id,
            _MESSAGES.get(status, "The action was not approved."),
        )

    def finish(self, outcome: ApprovalOutcome, status: str, detail: str = "") -> None:
        """Record what happened after a claimed action was dispatched.

        The start of *detail* is kept, without the credentials in it: a tool's
        output can hold them as well as its arguments.
        """
        if not outcome.approval_id:
            return
        try:
            detail = CredentialStripper().strip(detail)[:_MAX_DETAIL]
            self._store.finish(outcome.approval_id, status, detail)
        except Exception:
            logger.warning("Failed to record approval outcome", exc_info=True)
        self.deliver_audit()


_MESSAGES = {
    STATUS_DENIED: "The operator denied this action.",
    STATUS_EXPIRED: "Nobody approved this action in time.",
    STATUS_CANCELLED: "The run was cancelled before the action was approved.",
}


class PromptApprover(ApprovalBroker):
    """Ask on a terminal with the same preview and the same lifecycle.

    *prompt* receives the card text and returns ``True`` to approve.
    """

    def __init__(
        self,
        store: ApprovalStore,
        prompt: Callable[[str], bool],
        *,
        operator_id: str,
        default_timeout: float = DEFAULT_APPROVAL_TIMEOUT,
        audit_logger: Any = None,
    ) -> None:
        super().__init__(
            store,
            max_waiters=1,
            default_timeout=default_timeout,
            audit_logger=audit_logger,
        )
        self._prompt = prompt
        self._operator_id = operator_id

    @property
    def operator_id(self) -> str:
        return self._operator_id

    def _await_decision(
        self,
        action: PendingAction,
        run: RunContext,
        waiter: threading.Event,
        timeout: float,
    ) -> None:
        preview = action.preview or {}
        lines = [
            f"Allow {preview.get('tool', action.target)}? ({action.effect}: "
            f"{preview.get('reason', '')})",
        ]
        for key, value in (preview.get("arguments") or {}).items():
            lines.append(f"  {key}: {json.dumps(value, ensure_ascii=False)}")
        plan = preview.get("plan")
        if isinstance(plan, dict):
            lines.extend(f"  {line}" for line in plan_lines(plan))
        try:
            approved = bool(self._prompt("\n".join(lines)))
        except (EOFError, KeyboardInterrupt):
            approved = False
        self._store.decide(
            action.id,
            approved=approved,
            decided_by=f"tty:{self._operator_id}",
            operator_id=self._operator_id,
        )


def plan_lines(plan: Mapping[str, Any]) -> list[str]:
    """A prepared change as short lines: its summary, changes and warnings."""
    lines: list[str] = []
    summary = plan.get("summary")
    if summary:
        lines.append(str(summary))
    for change in plan.get("changes") or ():
        lines.append(f"- {change}")
    for warning in plan.get("warnings") or ():
        lines.append(f"! {warning}")
    return lines


def describe_outcome(outcome: ApprovalOutcome, tool_name: str) -> str:
    """The text a model sees when a guarded call did not run."""
    if outcome.status == OUTCOME_BUSY:
        return outcome.message
    if outcome.status == STATUS_CONFLICT:
        return (
            f"'{tool_name}' did not run: {outcome.message} The approval no longer "
            "matches the current state; ask again if it is still needed."
        )
    return (
        f"'{tool_name}' did not run. {outcome.message or 'It was not approved.'} "
        "Do not retry it unless the user asks."
    )


__all__ = [
    "plan_lines",
    "ApprovalBroker",
    "ApprovalOutcome",
    "ApprovalRequest",
    "DEFAULT_APPROVAL_TIMEOUT",
    "DEFAULT_MAX_WAITERS",
    "OUTCOME_BUSY",
    "OUTCOME_UNAVAILABLE",
    "PromptApprover",
    "describe_outcome",
    "digest_arguments",
    "preview_arguments",
]

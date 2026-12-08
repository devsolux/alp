"""REST endpoints for approvals: the proactive queue and live runs' guarded calls.

The Approval Bell and the inline approval card in chat use the same records
and the same endpoints. A decision is one conditional update in the
``ApprovalStore``: it succeeds once, and a second decision, a decision after
expiry, or a decision on an action that already ran answers ``409``.

An *interactive* action belongs to a live run started by the operator. Only
that operator, with an operator session (``X-ALP-Operator``), may see or
decide it; an API key alone cannot. Proactive actions keep their existing
access rules.
"""

from __future__ import annotations

import logging
from typing import Any

from alp.server.operator import request_operator, require_operator
from alp.tools.approval_store import (
    KIND_INTERACTIVE,
    STATUS_EXPIRED,
    ApprovalStore,
    PendingAction,
)

try:
    from fastapi import APIRouter, HTTPException, Request
except ImportError:
    raise ImportError("fastapi is required for approval routes")

logger = logging.getLogger(__name__)

router = APIRouter()

# Fallback for apps without an approval broker (shares the same DB file as
# ProactiveAgent; WAL mode and conditional updates make that safe).
_store: ApprovalStore | None = None


def _get_store(request: Request | None = None) -> ApprovalStore:
    global _store
    broker = (
        getattr(request.app.state, "approval_broker", None)
        if request is not None
        else None
    )
    if broker is not None:
        return broker.store
    if _store is None:
        _store = ApprovalStore()
    return _store


def _serialize(action: PendingAction) -> dict[str, Any]:
    return action.to_public_json()


@router.get("/v1/approvals/pending")
async def list_pending_approvals(request: Request) -> dict[str, Any]:
    store = _get_store(request)
    store.expire_stale()
    session = request_operator(request)
    actions = store.list_pending(
        kind=None, operator_id=session.operator_id if session else None
    )
    return {"actions": [_serialize(a) for a in actions], "count": len(actions)}


@router.get("/v1/approvals/runs/{run_id}")
async def list_run_approvals(run_id: str, request: Request) -> dict[str, Any]:
    """Every approval of one run (and its delegated children), oldest first."""
    session = require_operator(request)
    store = _get_store(request)
    actions = [
        action
        for action in store.list_for_run(run_id)
        if action.operator_id == session.operator_id
    ]
    return {"actions": [_serialize(a) for a in actions], "count": len(actions)}


@router.get("/v1/approvals/{action_id}")
async def get_approval(action_id: str, request: Request) -> dict[str, Any]:
    store = _get_store(request)
    action = store.get_action(action_id)
    if action is None:
        raise HTTPException(status_code=404, detail="Action not found")
    if action.kind == KIND_INTERACTIVE:
        session = request_operator(request)
        if session is None or session.operator_id != action.operator_id:
            raise HTTPException(status_code=404, detail="Action not found")
    return _serialize(action)


def _decide(request: Request, action_id: str, *, approved: bool) -> dict[str, Any]:
    """Record a decision once, for an action that is still pending.

    Expired, denied and executed actions are final. Flipping one to
    ``approved`` would let a stale, denied or already executed action run.
    """
    store = _get_store(request)
    action = store.get_action(action_id)
    if action is None:
        raise HTTPException(status_code=404, detail="Action not found")
    operator_id = ""
    decided_by = "api"
    if action.kind == KIND_INTERACTIVE:
        session = request_operator(request)
        if session is None:
            raise HTTPException(
                status_code=401,
                detail="Approving a run's action needs the operator session.",
            )
        if session.operator_id != action.operator_id:
            raise HTTPException(
                status_code=403,
                detail="Only the operator who started the run can decide it.",
            )
        operator_id = session.operator_id
        decided_by = f"operator:{operator_id}"
    else:
        session = request_operator(request)
        if session is not None:
            decided_by = f"operator:{session.operator_id}"

    result = store.decide(
        action_id, approved=approved, decided_by=decided_by, operator_id=operator_id
    )
    if not result.ok:
        if result.not_found:
            raise HTTPException(status_code=404, detail="Action not found")
        if result.reason == "forbidden":
            raise HTTPException(status_code=403, detail="Not allowed to decide this")
        status = STATUS_EXPIRED if result.reason == "expired" else result.status
        raise HTTPException(status_code=409, detail=f"Action is already {status}")

    broker = getattr(request.app.state, "approval_broker", None)
    if broker is not None:
        broker.notify(action_id)
        broker.deliver_audit()
    logger.info("Action %s %s", action_id, result.status)
    return {"status": result.status, "id": action_id}


@router.post("/v1/approvals/{action_id}/approve")
async def approve_action(action_id: str, request: Request) -> dict[str, Any]:
    return _decide(request, action_id, approved=True)


@router.post("/v1/approvals/{action_id}/deny")
async def deny_action(action_id: str, request: Request) -> dict[str, Any]:
    return _decide(request, action_id, approved=False)


__all__ = ["router"]

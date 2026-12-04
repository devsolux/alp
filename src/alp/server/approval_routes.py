"""REST endpoints for the proactive-agent approval queue."""

from __future__ import annotations

import logging
from typing import Any

from alp.tools.approval_store import (
    STATUS_APPROVED,
    STATUS_DENIED,
    STATUS_PENDING,
    ApprovalStore,
    PendingAction,
)

try:
    from fastapi import APIRouter, HTTPException
except ImportError:
    raise ImportError("fastapi is required for approval routes")

logger = logging.getLogger(__name__)

router = APIRouter()

# Singleton that shares the same DB file as ProactiveAgent (WAL mode is safe)
_store: ApprovalStore | None = None


def _get_store() -> ApprovalStore:
    global _store
    if _store is None:
        _store = ApprovalStore()
    return _store


def _serialize(action: PendingAction) -> dict[str, Any]:
    return {
        "id": action.id,
        "action_type": action.action_type,
        "description": action.description,
        "payload": action.payload,
        "permission_key": action.permission_key,
        "tier": action.tier,
        "status": action.status,
        "created_at": action.created_at,
        "expires_at": action.expires_at,
    }


@router.get("/v1/approvals/pending")
async def list_pending_approvals() -> dict[str, Any]:
    store = _get_store()
    store.expire_stale()
    actions = store.list_pending()
    return {"actions": [_serialize(a) for a in actions], "count": len(actions)}


def _decide(action_id: str, status: str) -> None:
    """Record a decision, but only for an action that is still pending.

    Expired, denied and executed actions are final. Flipping one to
    ``approved`` would let ``ExecutePendingActionsTool`` run a stale action after
    its TTL, run a denied one, or repeat an executed side effect.
    """
    store = _get_store()
    store.expire_stale()
    action = store.get_action(action_id)
    if action is None:
        raise HTTPException(status_code=404, detail="Action not found")
    if action.status != STATUS_PENDING:
        raise HTTPException(
            status_code=409,
            detail=f"Action is already {action.status}",
        )
    store.update_status(action_id, status)


@router.post("/v1/approvals/{action_id}/approve")
async def approve_action(action_id: str) -> dict[str, Any]:
    _decide(action_id, STATUS_APPROVED)
    logger.info("Action %s approved via UI", action_id)
    return {"status": "approved", "id": action_id}


@router.post("/v1/approvals/{action_id}/deny")
async def deny_action(action_id: str) -> dict[str, Any]:
    _decide(action_id, STATUS_DENIED)
    logger.info("Action %s denied via UI", action_id)
    return {"status": "denied", "id": action_id}


__all__ = ["router"]

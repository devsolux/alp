"""Operator session endpoints. See :mod:`alp.server.operator`."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from alp.server.operator import (
    OPERATOR_HEADER,
    OWNERSHIP_PROOF_PATH,
    get_operator_authority,
)

router = APIRouter()


class SessionRequest(BaseModel):
    token: str = Field(min_length=1, max_length=512)


def _status(request: Request) -> dict[str, Any]:
    authority = get_operator_authority(request.app.state)
    if authority is None:
        return {"available": False, "active": False, "control_tools": False}
    session = authority.session_from_request(request)
    data: dict[str, Any] = {
        "available": authority.available,
        "local": authority.local,
        "control_tools": authority.control_tools,
        "active": session is not None,
    }
    if session is not None:
        data.update(session.to_json())
    return data


@router.get("/v1/operator/session")
async def operator_session_status(request: Request) -> dict[str, Any]:
    """Whether operator sessions exist here and whether this request has one."""
    return _status(request)


@router.post("/v1/operator/session")
async def create_operator_session(
    body: SessionRequest, request: Request
) -> dict[str, Any]:
    """Exchange the operator's bootstrap credential for a session token."""
    authority = get_operator_authority(request.app.state)
    if authority is None or not authority.available:
        raise HTTPException(
            status_code=403,
            detail="Operator sessions are not available on this server.",
        )
    issued = authority.exchange(body.token)
    if issued is None:
        raise HTTPException(status_code=401, detail="Invalid operator token.")
    token, session = issued
    return {
        "session": token,
        "header": OPERATOR_HEADER,
        "control_tools": authority.control_tools,
        **session.to_json(),
    }


@router.get(OWNERSHIP_PROOF_PATH)
async def operator_ownership_proof(request: Request, nonce: str = "") -> dict[str, str]:
    """Answer the launcher's challenge: proof that this server holds its credential.

    See :meth:`OperatorAuthority.ownership_proof`. Like ``/health`` it needs no
    API key: the desktop app checks it before it trusts the server on its
    port, and it reveals only an HMAC over a value the caller chose.
    """
    authority = get_operator_authority(request.app.state)
    proof = authority.ownership_proof(nonce) if authority is not None else None
    if proof is None:
        raise HTTPException(status_code=404, detail="No ownership proof here.")
    return {"proof": proof}


@router.delete("/v1/operator/session")
async def delete_operator_session(request: Request) -> dict[str, Any]:
    authority = get_operator_authority(request.app.state)
    if authority is not None:
        authority.revoke(request.headers.get(OPERATOR_HEADER))
    return {"active": False}


__all__ = ["router"]

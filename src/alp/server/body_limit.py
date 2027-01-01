"""A size limit for the bodies of uploads."""

from __future__ import annotations

from fastapi import HTTPException, Request
from starlette.types import Message


def limit_body(request: Request, max_bytes: int, detail: str) -> Request:
    """*request*, with a body that ends in a 413 after *max_bytes*.

    Parsing a form writes its files to disk before a route can look at their
    size. So the limit applies while the body comes in, and also to a client
    that does not announce the length.
    """
    if int(request.headers.get("content-length") or 0) > max_bytes:
        raise HTTPException(status_code=413, detail=detail)
    received = 0

    async def receive() -> Message:
        nonlocal received
        message = await request.receive()
        received += len(message.get("body", b""))
        if received > max_bytes:
            raise HTTPException(status_code=413, detail=detail)
        return message

    return Request(request.scope, receive)


__all__ = ["limit_body"]

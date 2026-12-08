"""``GET /v1/mcp/directory/search``: the operator searches mcpservers.org.

Only an operator session may search, and only while
``[tools.mcp] directory_search`` is on; off, the answer is ``disabled`` and
nothing is sent. The answer always has HTTP 200 and names its outcome (see
:class:`alp.mcp.directory.DirectoryOutcome`). One :class:`McpDirectory`
lives on ``app.state.mcp_directory``, so its cache and request limit cover
every search this server makes, including the chat tool's when it is built
with :func:`get_mcp_directory`.
"""

from __future__ import annotations

import asyncio
import threading
from typing import Any

from fastapi import APIRouter, Query, Request

from alp.mcp.directory import McpDirectory
from alp.server.operator import require_operator

router = APIRouter(prefix="/v1/mcp/directory", tags=["mcp"])

_directory_lock = threading.Lock()


def get_mcp_directory(app_state: Any) -> McpDirectory:
    """The server's directory client, created on first use."""
    with _directory_lock:
        directory = getattr(app_state, "mcp_directory", None)
        if directory is None:
            directory = McpDirectory(
                audit_logger=getattr(app_state, "audit_logger", None)
            )
            app_state.mcp_directory = directory
        return directory


def directory_search_enabled(app_state: Any) -> bool:
    """``[tools.mcp] directory_search`` of the server's configuration."""
    config = getattr(app_state, "config", None)
    tools = getattr(config, "tools", None)
    mcp = getattr(tools, "mcp", None)
    return getattr(mcp, "directory_search", False) is True


@router.get("/search")
async def search_directory(
    request: Request,
    query: str = Query("", description="A short product or capability term."),
) -> dict[str, Any]:
    """Search the public MCP directory. Candidates are unverified listings."""
    require_operator(request)
    state = request.app.state
    directory = get_mcp_directory(state)
    result = await asyncio.to_thread(
        directory.search, query, enabled=directory_search_enabled(state)
    )
    return result.to_json()


__all__ = ["directory_search_enabled", "get_mcp_directory", "router"]

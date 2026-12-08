"""In-process fake MCP services for team tests: video, Instagram and n8n.

Each service is wrapped in the real :class:`MCPToolAdapter`, so the
execution policy treats its tools exactly like a connected MCP server's:
every call is a write in a connected service and needs the operator's
approval. Calls are recorded, so a test can check exactly what was written.
"""

from __future__ import annotations

import itertools
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from alp.core.run_context import ACTOR_OPERATOR, Actor, RunContext
from alp.security.approvals import ApprovalBroker
from alp.tools._stubs import ToolSpec
from alp.tools.approval_store import ApprovalStore
from alp.tools.mcp_adapter import MCPToolAdapter

Handler = Callable[[dict[str, Any]], str]


@dataclass
class FakeMcpServer:
    name: str
    handlers: dict[str, Handler]
    calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    # The MCPClient surface MCPToolAdapter uses.
    def call_tool(self, tool: str, params: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            self.calls.append((tool, dict(params)))
        text = self.handlers[tool](params)
        return {"content": [{"type": "text", "text": text}], "isError": False}

    def adapters(self) -> list[MCPToolAdapter]:
        return [
            MCPToolAdapter(
                self,  # type: ignore[arg-type]
                ToolSpec(
                    name=tool,
                    description=f"{self.name}: {tool}",
                    parameters={
                        "type": "object",
                        "properties": {
                            "text": {"type": "string"},
                            "id": {"type": "string"},
                        },
                    },
                    metadata={"mcp_server_id": self.name, "mcp_tool": tool},
                ),
            )
            for tool in self.handlers
        ]

    def written(self, tool: str) -> list[dict[str, Any]]:
        with self._lock:
            return [params for name, params in self.calls if name == tool]


def marketing_services() -> dict[str, FakeMcpServer]:
    counter = itertools.count(1)

    def draft(kind: str) -> Handler:
        return lambda params: f"{kind}-draft-{next(counter)}: {params.get('text', '')}"

    return {
        "video": FakeMcpServer(
            "video",
            {
                "video_create_draft": draft("video"),
                "video_get_draft": lambda p: f"draft {p.get('id', '')} ready",
            },
        ),
        "instagram": FakeMcpServer(
            "instagram",
            {
                "instagram_draft_post": draft("post"),
                "instagram_publish_post": lambda p: f"published {p.get('id', '')}",
            },
        ),
        "n8n": FakeMcpServer(
            "n8n",
            {
                "n8n_create_workflow": draft("workflow"),
                "n8n_activate_workflow": lambda p: f"activated {p.get('id', '')}",
            },
        ),
    }


class TeamSystem:
    """The executor's system: an engine, and MCP tools granted per agent name."""

    def __init__(
        self, engine: Any, grants: dict[str, list[FakeMcpServer]] | None = None
    ):
        self.engine = engine
        self.model = "fake-model"
        self.memory_backend = None
        self.channel_backend = None
        self.tools: list[Any] = []
        self.config = None
        self.session_store = None
        self.grants: dict[str, list[FakeMcpServer]] = dict(grants or {})

    def get_managed_agent_mcp_tools(self, agent: dict[str, Any]) -> list[Any]:
        servers = self.grants.get(str(agent.get("name")), [])
        return [tool for server in servers for tool in server.adapters()]


class Approver(ApprovalBroker):
    """An operator who decides at once: denies the tools in *deny* ("*" for
    every tool) and approves the rest. Records each preview it was shown;
    *during* runs while a request waits, to change state under it."""

    def __init__(self, store: ApprovalStore, *, deny: tuple[str, ...] = ()) -> None:
        super().__init__(store, max_waiters=1)
        self.deny = frozenset(deny)
        self.shown: list[dict[str, Any]] = []
        self.during: Callable[[], None] | None = None

    def _await_decision(
        self, action: Any, run: Any, waiter: Any, timeout: float
    ) -> None:
        preview = dict(action.preview or {})
        self.shown.append(preview)
        tool = str(preview.get("tool", ""))
        if self.during is not None:
            self.during()
        self._store.decide(
            action.id,
            approved=not ({"*", tool} & self.deny),
            decided_by="test",
            operator_id=run.actor.operator_id,
        )


def operator_run(approver: Any = None) -> RunContext:
    """An operator's request: interactive with *approver*, watched without."""
    return RunContext(
        actor=Actor(kind=ACTOR_OPERATOR, id="op_1", operator_id="op_1"),
        approver=approver,
    )

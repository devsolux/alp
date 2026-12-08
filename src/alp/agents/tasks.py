"""One-shot tasks for managed agents (team delegation).

:meth:`alp.agents.executor.AgentExecutor.run_task` runs a task with the same
execution path, per-agent lock and token accounting as a tick, but apart from
the agent's own work: it reads no pending messages, writes no summary memory
and adds nothing to the agent's conversation.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

# Bounded, local text: a task, its context and its result.
MAX_TASK_CHARS = 4_000
MAX_CONTEXT_CHARS = 8_000
MAX_RESULT_CHARS = 16_000

TASK_OK = "ok"
TASK_BUSY = "busy"
TASK_FAILED = "failed"
TASK_CANCELLED = "cancelled"
TASK_TIMEOUT = "timeout"
TASK_UNAVAILABLE = "unavailable"


def bounded(text: Any, limit: int) -> str:
    """*text* as a string of at most *limit* characters (marked when cut)."""
    value = "" if text is None else str(text)
    if len(value) <= limit:
        return value
    return value[: max(0, limit - 1)] + "…"


@dataclass(frozen=True, slots=True)
class AgentTask:
    """A task for one agent.

    *tool_scope* limits the agent's live toolkit to these tool names (and
    removes admin tools); ``None`` keeps the toolkit as it is. *extra_tools*
    are added after scoping (a team lead's ``delegate`` tool).
    *max_tokens* caps generation where the agent supports it.
    """

    task: str
    context: str = ""
    tool_scope: frozenset[str] | None = None
    extra_tools: Sequence[Any] = ()
    max_tokens: int | None = None
    instructions: str = ""

    def prompt(self) -> str:
        parts = []
        if self.instructions:
            parts.append(self.instructions)
        parts.append(f"Task:\n{bounded(self.task, MAX_TASK_CHARS)}")
        if self.context:
            parts.append(f"Context:\n{bounded(self.context, MAX_CONTEXT_CHARS)}")
        return "\n\n".join(parts)


@dataclass(slots=True)
class TaskResult:
    """How a task ended. ``status`` is one of the ``TASK_*`` values."""

    status: str
    content: str = ""
    reason: str = ""
    tokens: int | None = 0
    duration: float = 0.0
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    trace_id: str = ""

    @property
    def ok(self) -> bool:
        return self.status == TASK_OK

    def to_json(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "content": bounded(self.content, MAX_RESULT_CHARS),
            "reason": self.reason,
            "tokens": self.tokens,
            "duration": round(self.duration, 3),
            "trace_id": self.trace_id,
        }


__all__ = [
    "MAX_CONTEXT_CHARS",
    "MAX_RESULT_CHARS",
    "MAX_TASK_CHARS",
    "TASK_BUSY",
    "TASK_CANCELLED",
    "TASK_FAILED",
    "TASK_OK",
    "TASK_TIMEOUT",
    "TASK_UNAVAILABLE",
    "AgentTask",
    "TaskResult",
    "bounded",
]

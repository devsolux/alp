"""Request-local run context.

One :class:`RunContext` describes one run: a chat request, a managed-agent
turn, a scheduled tick or a delegated team task. It carries the state that
must never leak between concurrent runs of a shared agent or executor:

* the model chosen for this run, and the actor that started it;
* the operator, when an authenticated operator session started the run;
* the approver that answers this run's approval requests, if any;
* the run's taint (data detected as secret or personal in tool output);
* its deadline and cancellation;
* run-scoped event sinks, such as the SSE stream of the request.

The active context lives in a :class:`contextvars.ContextVar`, so code deep in
an agent loop or a tool reads it with :func:`current_run` instead of threading
it through every call. ``asyncio.to_thread`` and ``contextvars.copy_context``
carry it into worker threads; :func:`use_run` sets it for a block.
"""

from __future__ import annotations

import contextvars
import logging
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger(__name__)

EventSink = Callable[[str, dict[str, Any]], None]

ACTOR_OPERATOR = "operator"
ACTOR_API = "api"
ACTOR_CLI = "cli"
ACTOR_SCHEDULER = "scheduler"
ACTOR_AGENT = "agent"
ACTOR_SYSTEM = "system"


@dataclass(frozen=True, slots=True)
class Actor:
    """Who started a run.

    ``operator_id`` is set only when an authenticated operator session started
    the run. An API key, a loopback address or a forwarded header never sets
    it: those identify a client, not the operator.
    """

    kind: str
    id: str = ""
    operator_id: str = ""

    @property
    def is_operator(self) -> bool:
        return bool(self.operator_id)

    def to_json(self) -> dict[str, str]:
        return {"kind": self.kind, "id": self.id, "operator_id": self.operator_id}


SYSTEM_ACTOR = Actor(kind=ACTOR_SYSTEM, id="system")


def new_run_id() -> str:
    return f"run_{uuid.uuid4().hex}"


class RunCancelledError(RuntimeError):
    """The run was cancelled or ran past its deadline."""


@dataclass(eq=False)
class RunContext:
    """State of one run. See the module docstring."""

    actor: Actor = SYSTEM_ACTOR
    run_id: str = field(default_factory=new_run_id)
    model: str = ""
    agent_id: str = ""
    parent_run_id: str = ""
    root_run_id: str = ""
    # An approver can ask a person right now (an operator watching an SSE
    # stream, or a TTY). Without one, guarded calls return approval_required.
    approver: Any = None
    # Model-callable management tools are offered in this run.
    control_tools: bool = False
    deadline: float | None = None  # time.monotonic() value
    parent: RunContext | None = field(default=None, repr=False)
    _cancel: threading.Event = field(default_factory=threading.Event, repr=False)
    _cancel_reason: str = field(default="", repr=False)
    _taint: Any = field(default=None, repr=False)
    _taint_lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _sinks: list[EventSink] = field(default_factory=list, repr=False)
    _sink_lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def __post_init__(self) -> None:
        if not self.root_run_id:
            self.root_run_id = self.run_id

    # ── Interactivity ────────────────────────────────────────────

    @property
    def interactive(self) -> bool:
        return self.approver is not None

    # ── Deadline and cancellation ────────────────────────────────

    def remaining(self) -> float | None:
        """Seconds left before the deadline, or ``None`` without one."""
        deadlines = [
            run.deadline for run in self._lineage() if run.deadline is not None
        ]
        if not deadlines:
            return None
        return max(0.0, min(deadlines) - time.monotonic())

    @property
    def cancelled(self) -> bool:
        if any(run._cancel.is_set() for run in self._lineage()):
            return True
        remaining = self.remaining()
        return remaining is not None and remaining <= 0

    @property
    def cancel_reason(self) -> str:
        for run in self._lineage():
            if run._cancel.is_set():
                return run._cancel_reason or "cancelled"
        if self.cancelled:
            return "deadline"
        return ""

    def cancel(self, reason: str = "cancelled") -> None:
        if not self._cancel.is_set():
            self._cancel_reason = reason
            self._cancel.set()

    def wait_cancelled(self, timeout: float) -> bool:
        """Block up to *timeout* seconds; return ``True`` once cancelled."""
        end = time.monotonic() + max(0.0, timeout)
        while True:
            if self.cancelled:
                return True
            left = end - time.monotonic()
            if left <= 0:
                return False
            self._cancel.wait(min(left, 0.25))

    def raise_if_cancelled(self) -> None:
        if self.cancelled:
            raise RunCancelledError(self.cancel_reason)

    def _lineage(self) -> Iterator[RunContext]:
        run: RunContext | None = self
        while run is not None:
            yield run
            run = run.parent

    # ── Taint ────────────────────────────────────────────────────

    def begin_taint(self, texts: list[str] | None = None) -> None:
        """Reset this run's taint and seed it from conversation *texts*."""
        try:
            from alp.security.taint import TaintSet, auto_detect_taint
        except ImportError:
            return
        taint = TaintSet()
        for text in texts or []:
            if text:
                taint = taint.union(auto_detect_taint(str(text)))
        with self._taint_lock:
            self._taint = taint

    def taint(self) -> Any:
        """This run's taint, joined with every parent run's taint."""
        combined = None
        for run in self._lineage():
            with run._taint_lock:
                value = run._taint
            if value is None:
                continue
            combined = value if combined is None else combined.union(value)
        return combined

    def add_taint(self, detected: Any) -> None:
        if detected is None:
            return
        with self._taint_lock:
            self._taint = (
                detected if self._taint is None else self._taint.union(detected)
            )

    # ── Run-scoped events ────────────────────────────────────────

    def add_sink(self, sink: EventSink) -> None:
        with self._sink_lock:
            self._sinks.append(sink)

    def remove_sink(self, sink: EventSink) -> None:
        with self._sink_lock:
            try:
                self._sinks.remove(sink)
            except ValueError:
                pass

    def emit(self, name: str, data: dict[str, Any]) -> None:
        """Send a run event to this run's sinks and every parent's sinks.

        Events carry the run's ID, so a stream that shows a delegation tree
        can tell its own events from a child's.
        """
        payload = {**data, "run_id": self.run_id, "root_run_id": self.root_run_id}
        if self.parent_run_id:
            payload.setdefault("parent_run_id", self.parent_run_id)
        for run in self._lineage():
            with run._sink_lock:
                sinks = list(run._sinks)
            for sink in sinks:
                try:
                    sink(name, payload)
                except Exception:
                    logger.debug("Run event sink failed", exc_info=True)

    # ── Children ─────────────────────────────────────────────────

    def child(
        self,
        *,
        agent_id: str = "",
        model: str = "",
        deadline: float | None = None,
        control_tools: bool = False,
    ) -> RunContext:
        """A run started by this one: same actor, approver and root.

        Cancelling the parent cancels the child, and the child never outlives
        the parent's deadline. Management tools are never inherited.
        """
        return RunContext(
            actor=self.actor,
            model=model or self.model,
            agent_id=agent_id,
            parent_run_id=self.run_id,
            root_run_id=self.root_run_id,
            approver=self.approver,
            control_tools=control_tools and self.control_tools,
            deadline=deadline,
            parent=self,
        )

    def to_json(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "root_run_id": self.root_run_id,
            "parent_run_id": self.parent_run_id,
            "actor": self.actor.to_json(),
            "agent_id": self.agent_id,
            "model": self.model,
            "interactive": self.interactive,
        }


_current: contextvars.ContextVar[RunContext | None] = contextvars.ContextVar(
    "alp_current_run", default=None
)


def current_run() -> RunContext | None:
    """The run active in this thread or task, if any."""
    return _current.get()


@contextmanager
def use_run(run: RunContext | None) -> Iterator[RunContext | None]:
    """Make *run* the active run for the duration of the block."""
    token = _current.set(run)
    try:
        yield run
    finally:
        _current.reset(token)


__all__ = [
    "ACTOR_AGENT",
    "ACTOR_API",
    "ACTOR_CLI",
    "ACTOR_OPERATOR",
    "ACTOR_SCHEDULER",
    "ACTOR_SYSTEM",
    "Actor",
    "EventSink",
    "RunCancelledError",
    "RunContext",
    "SYSTEM_ACTOR",
    "current_run",
    "new_run_id",
    "use_run",
]

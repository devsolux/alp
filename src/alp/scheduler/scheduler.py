"""Task scheduler — cron/interval/once execution with background polling."""

from __future__ import annotations

import logging
import math
import threading
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from alp.core.run_context import ACTOR_SCHEDULER, Actor, RunContext, use_run
from alp.scheduler.store import SchedulerStore

logger = logging.getLogger(__name__)

# Event type strings (avoids editing core EventType enum)
SCHEDULER_TASK_START = "scheduler_task_start"
SCHEDULER_TASK_END = "scheduler_task_end"

# How long a claimed ``once`` task is kept from being due again. Only a run
# that never ended outlasts it: finishing a run clears the task's next_run.
_ONCE_HOLD = timedelta(minutes=15)

_INTERRUPTED = "The scheduler stopped during this run. The run was not repeated."


@dataclass(slots=True)
class ScheduledTask:
    """A task scheduled for future or recurring execution."""

    id: str
    prompt: str
    schedule_type: str  # "cron" | "interval" | "once"
    schedule_value: str  # cron expression, interval seconds, ISO datetime
    context_mode: str = "isolated"
    status: str = "active"  # active, paused, completed, cancelled or failed
    next_run: str | None = None
    last_run: str | None = None
    agent: str = "simple"
    tools: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Serialize to a plain dict for store persistence."""
        return {
            "id": self.id,
            "prompt": self.prompt,
            "schedule_type": self.schedule_type,
            "schedule_value": self.schedule_value,
            "context_mode": self.context_mode,
            "status": self.status,
            "next_run": self.next_run,
            "last_run": self.last_run,
            "agent": self.agent,
            "tools": self.tools,
            "metadata": self.metadata,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> ScheduledTask:
        """Deserialize from a plain dict."""
        return cls(
            id=d["id"],
            prompt=d["prompt"],
            schedule_type=d["schedule_type"],
            schedule_value=d["schedule_value"],
            context_mode=d.get("context_mode", "isolated"),
            status=d.get("status", "active"),
            next_run=d.get("next_run"),
            last_run=d.get("last_run"),
            agent=d.get("agent", "simple"),
            tools=d.get("tools", ""),
            metadata=d.get("metadata", {}),
        )


def _now_iso() -> str:
    """Return current UTC time as ISO 8601 string."""
    return datetime.now(UTC).isoformat()


def _once_run_time(value: str) -> str:
    """Return a ``once`` schedule's ISO 8601 datetime as a UTC timestamp.

    ``get_due_tasks`` compares ``next_run`` with the current UTC time as
    text, so every stored ``next_run`` must be UTC in ``isoformat()`` form.
    A value without an offset is UTC.
    """
    try:
        when = datetime.fromisoformat(value.strip())
    except ValueError as exc:
        raise ValueError(
            f"A 'once' schedule needs an ISO 8601 datetime, got {value!r}"
        ) from exc
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return when.astimezone(UTC).isoformat()


class TaskScheduler:
    """Scheduler that polls for due tasks and executes them.

    Parameters
    ----------
    store:
        The persistence backend.
    system:
        The ``ALPSystem`` that runs the prompts. Without one the scheduler
        only manages tasks: :meth:`start` refuses to run them.
    poll_interval:
        Seconds between poll cycles (default 60).
    bus:
        Optional event bus for publishing scheduler events.
    """

    def __init__(
        self,
        store: SchedulerStore,
        system: Any = None,
        *,
        poll_interval: int = 60,
        bus: Any = None,
    ) -> None:
        self._store = store
        self._system = system
        self._poll_interval = poll_interval
        self._bus = bus
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.RLock()
        # The task being run and the ID of its run log.
        self._current: tuple[ScheduledTask, int] | None = None

    # -- Public API ----------------------------------------------------------

    def set_system(self, system: Any) -> None:
        """Set the ``ALPSystem`` that runs the prompts."""
        self._system = system

    def start(self) -> None:
        """Start the background polling daemon thread.

        Raises ``RuntimeError`` without a system to run the tasks.
        """
        self._require_system()
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._poll_loop, daemon=True, name="alp-scheduler"
        )
        self._thread.start()
        logger.info("Scheduler started (poll_interval=%ds)", self._poll_interval)

    def stop(self, timeout: float = 10.0) -> bool:
        """Start no more tasks and wait for the running one.

        Returns ``False`` when it is still running after *timeout* seconds.
        Its run is then logged as interrupted; if it ends after all before
        the process does, its real result replaces that.
        """
        self._stop_event.set()
        thread = self._thread
        if thread is not None:
            thread.join(timeout=timeout)
            if thread.is_alive():
                with self._lock:
                    if self._current is not None:
                        self._finish_run(
                            *self._current, success=False, error=_INTERRUPTED
                        )
                logger.warning("Scheduler task still running after %.0fs", timeout)
                return False
            self._thread = None
        logger.info("Scheduler stopped")
        return True

    def create_task(
        self,
        prompt: str,
        schedule_type: str,
        schedule_value: str,
        **kwargs: Any,
    ) -> ScheduledTask:
        """Create and persist a new scheduled task.

        ``task_id`` sets its ID, and replaces the task that has it.
        """
        task = ScheduledTask(
            id=kwargs.get("task_id") or uuid.uuid4().hex[:16],
            prompt=prompt,
            schedule_type=schedule_type,
            schedule_value=schedule_value,
            agent=kwargs.get("agent", "simple"),
            tools=kwargs.get("tools", ""),
            context_mode=kwargs.get("context_mode", "isolated"),
            metadata=kwargs.get("metadata", {}),
        )
        task.next_run = self._compute_next_run(task)
        with self._lock:
            self._store.save_task(task.to_dict())
        return task

    def list_tasks(self, *, status: str | None = None) -> list[ScheduledTask]:
        """Return tasks, optionally filtered by *status*."""
        with self._lock:
            rows = self._store.list_tasks(status=status)
        return [ScheduledTask.from_dict(r) for r in rows]

    def pause_task(self, task_id: str) -> None:
        """Pause an active task."""
        with self._lock:
            d = self._store.get_task(task_id)
            if d is None:
                raise KeyError(f"Task not found: {task_id}")
            d["status"] = "paused"
            self._store.update_task(d)

    def resume_task(self, task_id: str) -> None:
        """Resume a paused task, or run a finished ``once`` task again."""
        with self._lock:
            d = self._store.get_task(task_id)
            if d is None:
                raise KeyError(f"Task not found: {task_id}")
            d["status"] = "active"
            # Recompute next_run from now
            task = ScheduledTask.from_dict(d)
            if task.schedule_type == "once":
                task.last_run = None
            task.next_run = self._compute_next_run(task)
            self._store.update_task(task.to_dict())

    def cancel_task(self, task_id: str) -> None:
        """Cancel a task (sets status to cancelled)."""
        with self._lock:
            d = self._store.get_task(task_id)
            if d is None:
                raise KeyError(f"Task not found: {task_id}")
            d["status"] = "cancelled"
            d["next_run"] = None
            self._store.update_task(d)

    def ask(self, task: ScheduledTask) -> str:
        """Run *task*'s prompt now and return the reply.

        The task's schedule and run log are left alone. Raises when the run
        fails. Nobody watches a scheduled run, so it has no approver: a call
        that needs the operator's approval is refused, not approved.
        """
        system = self._require_system()
        tools = task.tools if isinstance(task.tools, list) else task.tools.split(",")
        ask_kwargs: dict[str, Any] = {
            "agent": task.agent,
            "tools": [t.strip() for t in tools if t.strip()] or None,
        }
        meta = task.metadata or {}
        if meta.get("operator_id"):
            ask_kwargs["system_prompt"] = meta.get("system_prompt", "")
            ask_kwargs["operator_id"] = meta["operator_id"]
        run = RunContext(
            actor=Actor(kind=ACTOR_SCHEDULER, id=f"scheduler:{task.id}"),
            agent_id=task.agent,
        )
        with use_run(run):
            result = system.ask(task.prompt, **ask_kwargs)
        content = str(result.get("content") or "")
        if result.get("error"):
            raise RuntimeError(content or "The run returned an error.")
        return content

    # -- Background loop -----------------------------------------------------

    def _require_system(self) -> Any:
        if self._system is None:
            raise RuntimeError(
                "This scheduler has no ALPSystem, so it cannot run tasks"
            )
        return self._system

    def _poll_loop(self) -> None:
        """Poll for due tasks and execute them until stopped."""
        while not self._stop_event.is_set():
            due: list[dict[str, Any]] = []
            try:
                with self._lock:
                    due = self._store.get_due_tasks(_now_iso())
            except Exception:
                logger.exception("Scheduler poll error")
            for task_dict in due:
                if self._stop_event.is_set():
                    break
                try:
                    self._execute_task(ScheduledTask.from_dict(task_dict))
                except Exception:
                    # One broken task must not keep the others from running.
                    logger.exception("Scheduler error in task %s", task_dict["id"])
            self._stop_event.wait(timeout=self._poll_interval)

    def _execute_task(self, task: ScheduledTask) -> None:
        """Claim a due task, run it once and log the result."""
        self._require_system()
        run_id = self._claim(task)
        if run_id is None:
            return
        self._current = (task, run_id)

        # Publish start event
        if self._bus is not None:
            self._bus.publish(
                SCHEDULER_TASK_START,
                {"task_id": task.id, "prompt": task.prompt},
            )

        success = False
        result_text = ""
        error_text = ""

        try:
            result_text = self.ask(task)
            success = True
        except Exception as exc:
            error_text = str(exc) or type(exc).__name__
            logger.error("Task %s failed: %s", task.id, exc)

        self._finish_run(
            task, run_id, success=success, result=result_text, error=error_text
        )

        # Publish end event
        if self._bus is not None:
            self._bus.publish(
                SCHEDULER_TASK_END,
                {
                    "task_id": task.id,
                    "success": success,
                    "result": result_text,
                    "error": error_text,
                },
            )

    def _claim(self, task: ScheduledTask) -> int | None:
        """Take *task* for one run; return the ID of its run log.

        Returns ``None`` when there is nothing to run: another scheduler on
        this database took the task first, or its only run was interrupted.

        ``next_run`` moves on before the run starts, so a crash during the run
        never repeats it: a recurring task goes on at its next time, and a
        ``once`` task comes back after :data:`_ONCE_HOLD` to be ended here.
        """
        now = datetime.now(UTC)
        next_run = None
        if task.schedule_type != "once":
            next_run, _ = self._next_run_or_error(task)
        hold = (now + _ONCE_HOLD).isoformat()
        with self._lock:
            if not self._store.claim_task(task.id, task.next_run, next_run or hold):
                return None
            interrupted = self._store.interrupt_runs(
                task.id, now.isoformat(), _INTERRUPTED
            )
            if interrupted:
                logger.warning("A run of task %s was interrupted", task.id)
                if task.schedule_type == "once":
                    self._store.settle_task(task.id, now.isoformat(), None, "failed")
                    return None
            return self._store.start_run(task.id, now.isoformat())

    def _finish_run(
        self,
        task: ScheduledTask,
        run_id: int,
        *,
        success: bool,
        result: str = "",
        error: str = "",
    ) -> None:
        """Log how a run ended and set the task's next run or final status."""
        finished_at = _now_iso()
        with self._lock:
            stored = self._store.get_task(task.id)
            if stored is not None:
                stored["last_run"] = finished_at
                next_run, problem = self._next_run_or_error(
                    ScheduledTask.from_dict(stored)
                )
                status = None
                if problem:
                    logger.error("Task %s ends: %s", task.id, problem)
                    error = f"{error} {problem}".strip()
                    status = "failed"
                elif next_run is None:
                    status = "completed" if success else "failed"
                # The task first: if this process dies in between, a finished
                # ``once`` task does not become due again.
                self._store.settle_task(task.id, finished_at, next_run, status)
            self._store.finish_run(run_id, finished_at, success, result, error)
            self._current = None

    def _next_run_or_error(self, task: ScheduledTask) -> tuple[str | None, str]:
        """The task's next run, or why it cannot be computed."""
        try:
            return self._compute_next_run(task), ""
        except Exception as exc:
            return None, f"No further runs: the next one cannot be computed ({exc})."

    def _compute_next_run(self, task: ScheduledTask) -> str | None:
        """Compute the next run time for a task.

        Returns an ISO 8601 string, or ``None`` if the task should not run again.
        """
        now = datetime.now(UTC)

        if task.schedule_type == "once":
            # If already run, no more runs
            if task.last_run is not None:
                return None
            # Otherwise the schedule_value is the target ISO datetime
            return _once_run_time(task.schedule_value)

        if task.schedule_type == "interval":
            seconds = float(task.schedule_value)
            # A zero or negative interval would leave the task due on every
            # poll; nan and inf cannot be scheduled at all.
            if not (math.isfinite(seconds) and seconds > 0):
                raise ValueError(
                    "An 'interval' schedule needs a positive number of seconds, "
                    f"got {task.schedule_value!r}"
                )
            next_time = now + timedelta(seconds=seconds)
            return next_time.isoformat()

        if task.schedule_type == "cron":
            timezone_name = str((task.metadata or {}).get("timezone") or "") or None
            return self._compute_next_cron(task.schedule_value, now, timezone_name)

        return None

    @staticmethod
    def _compute_next_cron(
        cron_expr: str,
        now: datetime,
        timezone_name: str | None = None,
    ) -> str:
        """Compute the next run time from a cron expression.

        Evaluate in the configured IANA timezone (UTC without one) and persist
        the result in UTC.
        """
        from alp.agents.scheduler import _next_cron_fire

        if now.tzinfo is None:
            now = now.replace(tzinfo=UTC)
        fire = _next_cron_fire(cron_expr, now.timestamp(), timezone_name or "UTC")
        return datetime.fromtimestamp(fire, UTC).isoformat()


__all__ = [
    "SCHEDULER_TASK_END",
    "SCHEDULER_TASK_START",
    "ScheduledTask",
    "TaskScheduler",
]

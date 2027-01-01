"""AgentScheduler — cron/interval tick scheduling for managed agents."""

from __future__ import annotations

import logging
import threading
import time
from datetime import UTC, datetime, timedelta, tzinfo
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from alp.core.events import EventType

if TYPE_CHECKING:
    from alp.agents.executor import AgentExecutor
    from alp.agents.manager import AgentManager

logger = logging.getLogger(__name__)


class _HostZone(tzinfo):
    """The host's time zone with its DST changes.

    ``datetime.astimezone()`` gives only the offset in force at one moment.
    """

    def utcoffset(self, dt: datetime | None) -> timedelta | None:
        return dt.replace(tzinfo=None).astimezone().utcoffset() if dt else None

    def dst(self, dt: datetime | None) -> timedelta | None:
        return None

    def tzname(self, dt: datetime | None) -> str | None:
        return dt.replace(tzinfo=None).astimezone().tzname() if dt else None

    def fromutc(self, dt: datetime) -> datetime:
        local = datetime.fromtimestamp(dt.replace(tzinfo=UTC).timestamp())
        return local.replace(tzinfo=self)


def _next_cron_fire(
    cron_expr: str,
    now: float | None = None,
    timezone_name: str | None = None,
) -> float:
    """Calculate the next fire time for a cron expression.

    ``timezone_name`` is an optional IANA timezone. Without one, preserve the
    historical host-local interpretation. Missing cron support is fatal: an
    hourly approximation would silently change the schedule's meaning.

    When the clocks go back, an hour of local time happens twice. A schedule
    that runs every hour (``*`` as the hour) keeps running through both; any
    other one runs at its local time once, the first time.
    """
    try:
        from croniter import croniter
    except ImportError as exc:
        raise RuntimeError(
            "croniter is required for cron schedules; reinstall ALP"
        ) from exc

    base = time.time() if now is None else now
    tz = ZoneInfo(timezone_name) if timezone_name else _HostZone()
    cron = croniter(cron_expr, datetime.fromtimestamp(base, tz=tz))
    next_dt = cron.get_next(datetime)
    if cron.expanded[1] != ["*"]:
        # ``fold`` marks the second pass through a repeated hour.
        while next_dt.fold:
            next_dt = cron.get_next(datetime)
    return next_dt.timestamp()


class AgentScheduler:
    """Schedules managed agent ticks based on cron/interval configs.

    Runs a background thread that checks for due agents and dispatches
    ticks to the executor. Each tick has its own thread, so a slow one delays
    neither the other agents nor the stall check.
    """

    def __init__(
        self,
        manager: AgentManager,
        executor: AgentExecutor | Any,
        tick_interval: float = 1.0,
        event_bus: Any = None,
        max_concurrent_ticks: int = 4,
    ) -> None:
        self._manager = manager
        self._executor = executor
        self._tick_interval = tick_interval
        self._max_concurrent_ticks = max_concurrent_ticks
        self._bus = event_bus
        # agent_id -> {schedule_type, schedule_value, next_fire}
        self._agents: dict[str, dict] = {}
        self._tick_counts: dict[str, int] = {}
        # Every live tick thread, and the one that holds each agent. A stalled
        # tick loses its agent, so that the agent can be retried.
        self._tick_threads: set[threading.Thread] = set()
        self._in_flight: dict[str, threading.Thread] = {}
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._stop_event = threading.Event()

    @property
    def registered_agents(self) -> set[str]:
        with self._lock:
            return set(self._agents.keys())

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def register_agent(self, agent_id: str) -> None:
        """Register an agent for scheduling."""
        agent = self._manager.get_agent(agent_id)
        if agent is None:
            raise ValueError(f"Agent {agent_id} not found")

        config = agent.get("config", {})
        schedule_type = config.get("schedule_type", "manual")
        schedule_value = config.get("schedule_value", 0)
        timezone_name = config.get("timezone") or None

        now = time.time()
        if schedule_type == "cron":
            next_fire = _next_cron_fire(str(schedule_value), now, timezone_name)
        elif schedule_type == "interval":
            next_fire = now + float(schedule_value)
        else:
            next_fire = float("inf")  # Manual: never auto-fires

        with self._lock:
            self._agents[agent_id] = {
                "schedule_type": schedule_type,
                "schedule_value": schedule_value,
                "timezone": timezone_name,
                "next_fire": next_fire,
            }

        logger.info(
            "Registered agent %s (%s), next fire: %s",
            agent_id,
            schedule_type,
            next_fire,
        )

    def deregister_agent(self, agent_id: str) -> None:
        """Remove an agent from scheduling."""
        with self._lock:
            self._agents.pop(agent_id, None)
        logger.info("Deregistered agent %s", agent_id)

    def start(self) -> None:
        """Start the scheduler background thread."""
        if self.is_running:
            return
        if self._bus:
            self._bus.subscribe(EventType.AGENT_TICK_END, self._on_tick_event)
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._loop, daemon=True, name="agent-scheduler"
        )
        self._thread.start()
        logger.info("Agent scheduler started")

    def request_stop(self) -> None:
        """Prevent new scheduled ticks without waiting for the worker."""

        self._stop_event.set()
        if self._bus:
            self._bus.unsubscribe(EventType.AGENT_TICK_END, self._on_tick_event)

    def wait_stopped(self, timeout: float = 10.0) -> bool:
        """Wait for the active ticks to finish, retaining live thread state."""

        deadline = time.monotonic() + timeout
        thread = self._thread
        # The loop first: it can still be starting a tick.
        if thread is not None and not self._join(thread, deadline):
            return False
        with self._lock:
            ticks = list(self._tick_threads)
        if not all([self._join(tick, deadline) for tick in ticks]):
            return False
        if self._thread is thread:
            self._thread = None
        return True

    @staticmethod
    def _join(thread: threading.Thread, deadline: float) -> bool:
        """Wait for *thread* until *deadline*; whether it has ended."""
        if thread is threading.current_thread():
            return False
        thread.join(timeout=max(0.0, deadline - time.monotonic()))
        if thread.is_alive():
            logger.warning("%s did not stop in time", thread.name)
            return False
        return True

    def stop(self, timeout: float = 10.0) -> None:
        """Stop dispatching and wait for the scheduler and its ticks."""

        self.request_stop()
        if self.wait_stopped(timeout=timeout):
            logger.info("Agent scheduler stopped")

    def _loop(self) -> None:
        """Main scheduler loop."""
        last_reconcile = 0.0
        reconcile_interval = 30
        while not self._stop_event.is_set():
            try:
                self._check_due_agents()
                now = time.time()
                if now - last_reconcile >= reconcile_interval:
                    self._reconcile()
                    last_reconcile = now
            except Exception:
                logger.exception("Scheduler tick error")
            self._stop_event.wait(self._tick_interval)

    def _check_due_agents(self) -> None:
        """Check all registered agents and fire those that are due.

        The ticks run on their own threads, the longest due first. Agents
        beyond the limit stay due and get the next free place.
        """
        now = time.time()

        with self._lock:
            due = sorted(
                (
                    (aid, info)
                    for aid, info in self._agents.items()
                    if info["next_fire"] <= now
                ),
                key=lambda item: item[1]["next_fire"],
            )

        for agent_id, info in due:
            if self._stop_event.is_set():
                break
            with self._lock:
                if len(self._in_flight) >= self._max_concurrent_ticks:
                    break
                if agent_id in self._in_flight:
                    continue
            agent = self._manager.get_agent(agent_id)
            if agent is None or agent["status"] in (
                "paused",
                "archived",
                "running",
                "budget_exceeded",
                "stalled",
            ):
                continue

            # Update next fire time
            next_fire = float("inf")  # Manual
            if info["schedule_type"] == "cron":
                next_fire = _next_cron_fire(
                    str(info["schedule_value"]), now, info.get("timezone")
                )
            elif info["schedule_type"] == "interval":
                next_fire = now + float(info["schedule_value"])

            logger.info("Firing tick for agent %s", agent_id)
            # A daemon, so that a tick that hangs cannot keep the process alive.
            thread = threading.Thread(
                target=self._run_tick,
                args=(agent_id,),
                daemon=True,
                name=f"agent-tick-{agent_id}",
            )
            with self._lock:
                if agent_id in self._agents:
                    self._agents[agent_id]["next_fire"] = next_fire
                thread.start()
                self._tick_threads.add(thread)
                self._in_flight[agent_id] = thread

    def _run_tick(self, agent_id: str) -> None:
        """Run one tick on its own thread."""
        try:
            self._executor.execute_tick(agent_id)
        except Exception:
            logger.exception("Error executing tick for agent %s", agent_id)
        finally:
            with self._lock:
                self._tick_threads.discard(threading.current_thread())
                if self._in_flight.get(agent_id) is threading.current_thread():
                    del self._in_flight[agent_id]

    def _reconcile(self) -> None:
        """Check running agents for stalls and handle retries."""
        agents = self._manager.list_agents()
        now = time.time()

        for agent in agents:
            if agent["status"] != "running":
                continue

            config = agent.get("config", {})
            timeout = config.get("timeout_seconds", 0)
            if timeout <= 0:
                continue

            last_activity = agent.get("last_activity_at")
            if last_activity is None:
                continue

            if now - last_activity <= timeout:
                continue

            # Agent is stalled, unless its tick ended or went on since we read it
            if not self._manager.release_stalled_tick(agent["id"], last_activity):
                continue
            with self._lock:
                self._in_flight.pop(agent["id"], None)
            max_retries = config.get("max_stall_retries", 5)
            current_retries = agent.get("stall_retries", 0)

            if current_retries >= max_retries:
                self._manager.update_agent(agent["id"], status="error")
                logger.warning(
                    "Agent %s stall retries exhausted (%d/%d), setting error",
                    agent["id"],
                    current_retries,
                    max_retries,
                )
            else:
                self._manager.update_agent(
                    agent["id"],
                    stall_retries=current_retries + 1,
                )
                if self._bus:
                    self._bus.publish(
                        EventType.AGENT_STALL_DETECTED,
                        {
                            "agent_id": agent["id"],
                            "last_activity_at": last_activity,
                            "stall_retries": current_retries + 1,
                        },
                    )
                logger.warning(
                    "Agent %s stalled (retry %d/%d)",
                    agent["id"],
                    current_retries + 1,
                    max_retries,
                )

    # -- Learning tick counting ------------------------------------------------

    def _on_tick_completed(self, agent_id: str) -> None:
        """Track completed ticks and trigger learning if schedule is met."""
        self._tick_counts[agent_id] = self._tick_counts.get(agent_id, 0) + 1

        agent = self._manager.get_agent(agent_id)
        if agent is None:
            return

        config = agent.get("config", {})
        if not config.get("learning_enabled", False):
            return

        schedule = config.get("learning_schedule", "every_20_ticks")
        if schedule.startswith("every_"):
            try:
                threshold = int(schedule.split("_")[1].replace("ticks", ""))
            except (IndexError, ValueError):
                threshold = 20
        else:
            return

        if self._tick_counts[agent_id] >= threshold:
            self._tick_counts[agent_id] = 0
            if self._bus:
                self._bus.publish(
                    EventType.AGENT_LEARNING_STARTED,
                    {
                        "agent_id": agent_id,
                    },
                )
            logger.info(
                "Learning triggered for agent %s after %d ticks",
                agent_id,
                threshold,
            )

    def _on_tick_event(self, event: Any) -> None:
        """Handle AGENT_TICK_END to count ticks."""
        agent_id = event.data.get("agent_id")
        if agent_id and event.data.get("status") == "ok":
            self._on_tick_completed(agent_id)

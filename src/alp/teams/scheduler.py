"""Scheduled team runs.

A team with a ``cron`` or ``interval`` schedule runs its scheduled task on its
own, with the same bounds as any run. Nobody watches a scheduled run, so a
guarded action in it is not approved: the run ends ``review_needed`` and the
operator reruns it interactively.

An interval counts from the team's last scheduled run, also across restarts. A
run that came due while nobody could start it starts once, however many
intervals passed. A cron time that passed is skipped.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from typing import Any

logger = logging.getLogger(__name__)


def next_fire(
    kind: str, value: str, now: float, timezone_name: str | None = None
) -> float | None:
    """The next time a schedule fires after *now*, or ``None`` (manual)."""
    if kind == "interval":
        try:
            return now + max(1.0, float(value))
        except ValueError:
            return None
    if kind == "cron":
        from alp.agents.scheduler import _next_cron_fire

        try:
            return _next_cron_fire(value, now, timezone_name)
        except Exception:
            logger.warning("Invalid team cron schedule %r", value, exc_info=True)
            return None
    return None


class TeamScheduler:
    """Fires due team schedules on a background thread."""

    def __init__(
        self,
        runner: Any,
        *,
        poll_seconds: float = 5.0,
        timezone_name: str | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._runner = runner
        self._poll = max(0.05, float(poll_seconds))
        self._tz = timezone_name or None
        self._clock = clock
        # team_id -> (schedule type and value, next fire time)
        self._due: dict[str, tuple[tuple[str, str], float]] = {}
        self._running: dict[str, threading.Thread] = {}
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        if self.is_running:
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._loop, daemon=True, name="team-scheduler"
        )
        self._thread.start()

    def sync(self) -> None:
        """Re-read the schedules at the next poll (a team changed)."""
        self._wake.set()

    def request_stop(self) -> None:
        self._stop.set()
        self._wake.set()

    def wait_stopped(self, timeout: float = 10.0) -> bool:
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=timeout)
            if thread.is_alive():
                return False
        with self._lock:
            runs = list(self._running.values())
        end = time.monotonic() + timeout
        for run in runs:
            run.join(timeout=max(0.0, end - time.monotonic()))
        return not any(run.is_alive() for run in runs)

    def stop(self, timeout: float = 10.0) -> None:
        self.request_stop()
        self.wait_stopped(timeout)

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception:
                logger.exception("Team scheduler tick failed")
            self._wake.wait(self._poll)
            self._wake.clear()

    def tick(self, now: float | None = None) -> list[str]:
        """Start every due team; return the team IDs started."""
        now = self._clock() if now is None else now
        started: list[str] = []
        teams = self._runner.store.list()
        seen: set[str] = set()
        for team in teams:
            if team["status"] != "active":
                continue
            seen.add(team["id"])
            schedule = team["schedule"]
            key = (schedule["type"], schedule["value"])
            with self._lock:
                known = self._due.get(team["id"])
                if known is None or known[0] != key:
                    # A schedule changed while this runs counts from now.
                    since = now if known else self._last_run(team, now)
                    known = (key, self._fire_after(key, since, now))
                    self._due[team["id"]] = known
                if known[1] > now:
                    continue
                self._due[team["id"]] = (key, self._fire_after(key, now, now))
                busy = self._running.get(team["id"])
                if busy is not None and busy.is_alive():
                    logger.info(
                        "Team %s: the previous scheduled run is still running; "
                        "skipping this one",
                        team["id"],
                    )
                    continue
            if self._stop.is_set():
                break
            self._launch(team)
            started.append(team["id"])
        with self._lock:
            for team_id in list(self._due):
                if team_id not in seen:
                    del self._due[team_id]
        return started

    def _fire_after(self, key: tuple[str, str], since: float, now: float) -> float:
        """When the schedule *key* fires next; never for a manual one."""
        kind, value = key
        fire = next_fire(kind, value, since if kind == "interval" else now, self._tz)
        return float("inf") if fire is None else fire

    def _last_run(self, team: dict[str, Any], now: float) -> float:
        """When the team's last scheduled run started, or its creation time."""
        runs = self._runner.store.list_runs(team["id"], limit=500)
        started = (run["started_at"] for run in runs if run["trigger"] == "schedule")
        # A clock that was set back must not put off the next run.
        return min(now, next(started, team["created_at"]))

    def _launch(self, team: dict[str, Any]) -> None:
        from alp.teams.runner import TeamRunError

        team_id = team["id"]
        task = team["schedule"]["task"]

        def work() -> None:
            try:
                self._runner.run(team_id, task, trigger="schedule")
            except TeamRunError as exc:
                logger.warning("Scheduled run of team %s: %s", team_id, exc.message)
            except Exception:
                logger.exception("Scheduled run of team %s failed", team_id)

        thread = threading.Thread(target=work, daemon=True, name=f"team-run-{team_id}")
        with self._lock:
            self._running[team_id] = thread
        thread.start()


__all__ = ["TeamScheduler", "next_fire"]

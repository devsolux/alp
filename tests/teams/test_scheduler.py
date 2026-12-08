"""Scheduled team runs."""

from __future__ import annotations

import threading
from typing import Any

from alp.teams.scheduler import TeamScheduler, next_fire
from tests.teams.team_engine import say


def _scheduled(world, value: str = "60", kind: str = "interval") -> dict[str, Any]:
    lead = world.agent("Lead")
    return world.service.create(
        actor="test",
        name="Nightly",
        lead=lead["id"],
        schedule={"type": kind, "value": value, "task": "Write the report"},
    )


def _wait(scheduler: TeamScheduler) -> None:
    assert scheduler.wait_stopped(10)


def test_next_fire() -> None:
    assert next_fire("interval", "60", 1_000.0) == 1_060.0
    assert next_fire("manual", "", 1_000.0) is None
    assert next_fire("interval", "soon", 1_000.0) is None
    assert next_fire("cron", "not a cron", 1_000.0) is None
    fire = next_fire("cron", "0 * * * *", 0.0, "UTC")
    assert fire == 3_600.0


def test_a_due_schedule_starts_one_run(world) -> None:
    team = _scheduled(world)
    scheduler = TeamScheduler(world.runner)

    # The first pass only learns the schedule.
    assert scheduler.tick(1_000.0) == []
    assert scheduler.tick(1_059.0) == []
    assert scheduler.tick(1_060.0) == [team["id"]]
    _wait(scheduler)

    (run,) = world.runner.store.list_runs(team["id"])
    assert run["trigger"] == "schedule"
    assert run["task"] == "Write the report"
    assert run["status"] == "completed"
    assert run["actor"] == "scheduler:team-scheduler"
    # The next one is due an interval later.
    assert scheduler.tick(1_061.0) == []
    assert scheduler.tick(1_120.0) == [team["id"]]
    _wait(scheduler)


def test_a_run_still_running_is_not_started_again(world) -> None:
    team = _scheduled(world)
    release = threading.Event()

    def slow(_messages):
        release.wait(10)
        return say("Done")

    world.script(lead=[slow])
    scheduler = TeamScheduler(world.runner)
    scheduler.tick(0.0)
    assert scheduler.tick(60.0) == [team["id"]]
    assert scheduler.tick(120.0) == []
    release.set()
    _wait(scheduler)
    assert len(world.runner.store.list_runs(team["id"])) == 1


def test_paused_and_changed_schedules(world) -> None:
    team = _scheduled(world)
    scheduler = TeamScheduler(world.runner)
    scheduler.tick(0.0)
    world.service.set_status(team["id"], "paused", actor="test")
    assert scheduler.tick(60.0) == []
    world.service.set_status(team["id"], "active", actor="test")
    # A changed team (new revision) learns its schedule again.
    assert scheduler.tick(60.0) == []
    assert scheduler.tick(120.0) == [team["id"]]
    _wait(scheduler)


def test_the_background_loop_starts_and_stops(world) -> None:
    team = _scheduled(world)
    ticks = iter([0.0])

    def clock() -> float:
        # The first pass learns the schedule; every later one is past it.
        return next(ticks, 61.0)

    scheduler = TeamScheduler(world.runner, poll_seconds=0.05, clock=clock)
    scheduler.start()
    try:
        assert scheduler.is_running
        for _ in range(200):
            if world.runner.store.list_runs(team["id"]):
                break
            threading.Event().wait(0.05)
    finally:
        scheduler.stop(10)
    assert not scheduler.is_running
    assert len(world.runner.store.list_runs(team["id"])) == 1

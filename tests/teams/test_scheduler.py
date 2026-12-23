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
    assert scheduler.tick(60.0) == []
    assert scheduler.tick(120.0) == [team["id"]]
    _wait(scheduler)
    # A changed schedule counts from the change.
    world.service.update(
        team["id"],
        actor="test",
        expected_revision=world.service.get(team["id"])["revision"],
        schedule={"type": "interval", "value": "300", "task": "Write the report"},
    )
    assert scheduler.tick(130.0) == []
    assert scheduler.tick(429.0) == []
    assert scheduler.tick(430.0) == [team["id"]]
    _wait(scheduler)


def test_an_interval_counts_across_restarts(world) -> None:
    # Every process start counted the interval from zero, so a daily team
    # never ran on a machine that is off at night.
    team = _scheduled(world, value="86400")
    day, start = 86_400.0, team["created_at"]
    assert TeamScheduler(world.runner).tick(start + 10) == []

    # Due since the first day: one run after a week, not seven.
    scheduler = TeamScheduler(world.runner)
    assert scheduler.tick(start + 7 * day) == [team["id"]]
    _wait(scheduler)
    assert scheduler.tick(start + 7 * day + 1) == []
    assert scheduler.tick(start + 8 * day - 1) == []

    # The next process counts from the run on record.
    (run,) = world.runner.store.list_runs(team["id"])
    restarted = TeamScheduler(world.runner)
    assert restarted.tick(run["started_at"] + day - 1) == []
    assert restarted.tick(run["started_at"] + day) == [team["id"]]
    _wait(restarted)


def test_only_scheduled_runs_move_the_interval(world) -> None:
    team = _scheduled(world, value="3600")
    world.runner.run(team["id"], "By hand", trigger="cli")
    scheduler = TeamScheduler(world.runner)
    assert scheduler.tick(team["created_at"] + 3_599) == []
    assert scheduler.tick(team["created_at"] + 3_600) == [team["id"]]
    _wait(scheduler)


def test_an_edit_that_keeps_the_schedule_does_not_restart_it(world) -> None:
    team = _scheduled(world, value="3600")
    scheduler = TeamScheduler(world.runner)
    scheduler.tick(0.0)
    world.service.update(
        team["id"],
        actor="test",
        expected_revision=team["revision"],
        description="Reworded",
    )
    assert scheduler.tick(3_000.0) == []
    assert scheduler.tick(3_600.0) == [team["id"]]
    _wait(scheduler)


def test_a_schedule_added_to_an_old_team_counts_from_now(world) -> None:
    team = world.service.create(
        actor="test", name="Manual", lead=world.agent("Lead")["id"]
    )
    old = team["created_at"] + 30 * 86_400.0
    scheduler = TeamScheduler(world.runner)
    assert scheduler.tick(old) == []
    world.service.update(
        team["id"],
        actor="test",
        expected_revision=team["revision"],
        schedule={"type": "interval", "value": "3600", "task": "Write the report"},
    )
    assert scheduler.tick(old + 5) == []
    assert scheduler.tick(old + 3_604) == []
    assert scheduler.tick(old + 3_605) == [team["id"]]
    _wait(scheduler)


def test_a_cron_time_that_passed_is_skipped(world) -> None:
    team = _scheduled(world, value="0 * * * *", kind="cron")
    hour = (team["created_at"] // 3_600 + 48) * 3_600
    scheduler = TeamScheduler(world.runner, timezone_name="UTC")
    assert scheduler.tick(hour + 60) == []
    assert scheduler.tick(hour + 3_600) == [team["id"]]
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

"""Tests for AgentScheduler tick scheduling."""

from __future__ import annotations

import tempfile
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import pytest


@pytest.fixture
def manager():
    from alp.agents.manager import AgentManager

    with tempfile.TemporaryDirectory() as tmpdir:
        mgr = AgentManager(db_path=str(Path(tmpdir) / "agents.db"))
        yield mgr
        mgr.close()


class TestSchedulerBasic:
    def test_create_scheduler(self, manager):
        from alp.agents.scheduler import AgentScheduler

        executor = MagicMock()
        scheduler = AgentScheduler(manager=manager, executor=executor)
        assert scheduler is not None

    def test_register_agent_with_interval(self, manager):
        from alp.agents.scheduler import AgentScheduler

        executor = MagicMock()
        scheduler = AgentScheduler(manager=manager, executor=executor)

        agent = manager.create_agent(
            name="test",
            agent_type="monitor_operative",
            config={"schedule_type": "interval", "schedule_value": 60},
        )
        scheduler.register_agent(agent["id"])
        assert agent["id"] in scheduler.registered_agents

    def test_register_agent_with_cron(self, manager):
        from alp.agents.scheduler import AgentScheduler

        executor = MagicMock()
        scheduler = AgentScheduler(manager=manager, executor=executor)

        agent = manager.create_agent(
            name="test",
            agent_type="monitor_operative",
            config={"schedule_type": "cron", "schedule_value": "0 9 * * *"},
        )
        scheduler.register_agent(agent["id"])
        assert agent["id"] in scheduler.registered_agents

    def test_cron_uses_agent_timezone(self, manager, monkeypatch):
        from alp.agents import scheduler as scheduler_module
        from alp.agents.scheduler import AgentScheduler

        fixed_now = datetime(2026, 1, 15, 12, 0, tzinfo=UTC).timestamp()
        monkeypatch.setattr(scheduler_module.time, "time", lambda: fixed_now)
        scheduler = AgentScheduler(manager=manager, executor=MagicMock())
        agent = manager.create_agent(
            name="timezone-agent",
            config={
                "schedule_type": "cron",
                "schedule_value": "0 5 * * *",
                "timezone": "Europe/Berlin",
            },
        )

        scheduler.register_agent(agent["id"])

        # 12:00 UTC is 13:00 in Berlin (CET), so the next 05:00 there is tomorrow.
        expected = datetime(2026, 1, 16, 4, 0, tzinfo=UTC).timestamp()
        assert scheduler._agents[agent["id"]]["next_fire"] == expected
        assert scheduler._agents[agent["id"]]["timezone"] == "Europe/Berlin"

    def test_missing_croniter_fails_loudly(self, monkeypatch):
        import builtins

        from alp.agents.scheduler import _next_cron_fire

        real_import = builtins.__import__

        def without_croniter(name, *args, **kwargs):
            if name == "croniter":
                raise ImportError("blocked for test")
            return real_import(name, *args, **kwargs)

        monkeypatch.setattr(builtins, "__import__", without_croniter)
        with pytest.raises(RuntimeError, match="croniter is required"):
            _next_cron_fire("0 5 * * *", now=0)

    @pytest.mark.parametrize("host_local", [False, True])
    @pytest.mark.parametrize(
        ("cron", "start", "expected"),
        [
            # The clocks go back at 02:00 EDT on 2027-11-07, so 01:00-02:00
            # happens twice. A local time ran in both hours.
            (
                "30 1 * * *",
                datetime(2027, 11, 6, 12),
                ["07 01:30 EDT", "08 01:30 EST", "09 01:30 EST"],
            ),
            (
                "*/30 1 * * *",
                datetime(2027, 11, 7, 0, 30),
                ["07 01:00 EDT", "07 01:30 EDT", "08 01:00 EST"],
            ),
            # What runs every hour or more often goes on through both.
            (
                "0 * * * *",
                datetime(2027, 11, 7, 0, 30),
                ["07 01:00 EDT", "07 01:00 EST", "07 02:00 EST"],
            ),
            (
                "*/30 0-23 * * *",
                datetime(2027, 11, 7, 1, 0),
                ["07 01:30 EDT", "07 01:00 EST", "07 01:30 EST", "07 02:00 EST"],
            ),
            # In the host's zone, this ran at 08:00 and at 09:00 on that day.
            (
                "0 9 * * *",
                datetime(2027, 11, 6, 9),
                ["07 09:00 EST", "08 09:00 EST"],
            ),
            # The clocks skip 02:00-03:00 on 2027-03-14.
            (
                "30 2 * * *",
                datetime(2027, 3, 13, 12),
                ["14 03:00 EDT", "15 02:30 EDT"],
            ),
        ],
    )
    def test_cron_across_a_clock_change(
        self, monkeypatch, host_local, cron, start, expected
    ):
        from alp.agents.scheduler import _next_cron_fire

        zone = ZoneInfo("America/New_York")
        if host_local:
            if not hasattr(time, "tzset"):
                pytest.skip("the host time zone cannot be set here")
            monkeypatch.setenv("TZ", zone.key)
            time.tzset()
        try:
            fire = start.replace(tzinfo=zone).timestamp()
            fires = []
            for _ in expected:
                fire = _next_cron_fire(cron, fire, None if host_local else zone.key)
                local = datetime.fromtimestamp(fire, zone)
                fires.append(local.strftime("%d %H:%M %Z"))
        finally:
            if host_local:
                monkeypatch.undo()
                time.tzset()
        assert fires == expected

    def test_deregister_agent(self, manager):
        from alp.agents.scheduler import AgentScheduler

        executor = MagicMock()
        scheduler = AgentScheduler(manager=manager, executor=executor)

        agent = manager.create_agent(
            name="test",
            agent_type="monitor_operative",
            config={"schedule_type": "interval", "schedule_value": 60},
        )
        scheduler.register_agent(agent["id"])
        scheduler.deregister_agent(agent["id"])
        assert agent["id"] not in scheduler.registered_agents

    def test_manual_schedule_not_auto_registered(self, manager):
        from alp.agents.scheduler import AgentScheduler

        executor = MagicMock()
        scheduler = AgentScheduler(manager=manager, executor=executor)

        agent = manager.create_agent(
            name="test",
            agent_type="monitor_operative",
            config={"schedule_type": "manual"},
        )
        scheduler.register_agent(agent["id"])
        # Manual agents are registered but never auto-fired
        assert agent["id"] in scheduler.registered_agents

    def test_start_stop(self, manager):
        from alp.agents.scheduler import AgentScheduler

        executor = MagicMock()
        scheduler = AgentScheduler(manager=manager, executor=executor)
        scheduler.start()
        assert scheduler.is_running
        scheduler.stop()
        assert not scheduler.is_running

    def test_tick_fires_executor(self, manager):
        from alp.agents.scheduler import AgentScheduler

        executor = MagicMock()
        scheduler = AgentScheduler(
            manager=manager, executor=executor, tick_interval=0.1
        )

        agent = manager.create_agent(
            name="test",
            agent_type="monitor_operative",
            config={"schedule_type": "interval", "schedule_value": 0},
        )
        scheduler.register_agent(agent["id"])
        scheduler.start()
        time.sleep(0.5)
        scheduler.stop()

        assert executor.execute_tick.call_count >= 1
        executor.execute_tick.assert_called_with(agent["id"])

    def test_two_phase_stop_retains_and_drains_active_worker(self, manager):
        """Shutdown quiesces later ticks and can wait again after cancellation."""

        from alp.agents.scheduler import AgentScheduler

        started = threading.Event()
        release = threading.Event()
        calls: list[str] = []

        class _BlockingExecutor:
            def execute_tick(self, agent_id):
                calls.append(agent_id)
                started.set()
                release.wait(timeout=2)

        scheduler = AgentScheduler(
            manager=manager,
            executor=_BlockingExecutor(),
            tick_interval=0.01,
            max_concurrent_ticks=1,
        )
        agents = [
            manager.create_agent(
                name=f"test-{index}",
                agent_type="monitor_operative",
                config={"schedule_type": "interval", "schedule_value": 0},
            )
            for index in range(2)
        ]
        for agent in agents:
            scheduler.register_agent(agent["id"])

        scheduler.start()
        assert started.wait(timeout=1)
        scheduler.request_stop()
        assert scheduler.wait_stopped(timeout=0.01) is False
        assert scheduler._thread is not None

        release.set()
        assert scheduler.wait_stopped(timeout=1) is True
        assert scheduler._thread is None
        assert calls == [agents[0]["id"]]

    def test_skips_paused_agents(self, manager):
        from alp.agents.scheduler import AgentScheduler

        executor = MagicMock()
        scheduler = AgentScheduler(
            manager=manager, executor=executor, tick_interval=0.1
        )

        agent = manager.create_agent(
            name="test",
            agent_type="monitor_operative",
            config={"schedule_type": "interval", "schedule_value": 0},
        )
        manager.pause_agent(agent["id"])
        scheduler.register_agent(agent["id"])
        scheduler.start()
        time.sleep(0.3)
        scheduler.stop()

        executor.execute_tick.assert_not_called()


class _GatedExecutor:
    """Ticks that block until the test lets their agent go."""

    def __init__(self) -> None:
        self.started: list[str] = []
        self.gates: dict[str, threading.Event] = {}
        self._changed = threading.Condition()

    def gate(self, agent_id: str) -> threading.Event:
        return self.gates.setdefault(agent_id, threading.Event())

    def execute_tick(self, agent_id: str) -> None:
        with self._changed:
            self.started.append(agent_id)
            self._changed.notify_all()
        self.gate(agent_id).wait(timeout=30)

    def wait_started(self, count: int) -> bool:
        with self._changed:
            return self._changed.wait_for(lambda: len(self.started) >= count, 10)


class TestConcurrentTicks:
    """A slow tick holds back neither other agents nor the stall check."""

    @pytest.fixture
    def executor(self):
        return _GatedExecutor()

    def _scheduler(self, manager, executor, count, **kwargs):
        from alp.agents.scheduler import AgentScheduler

        scheduler = AgentScheduler(manager=manager, executor=executor, **kwargs)
        ids = [
            manager.create_agent(
                name=f"agent-{index}",
                agent_type="simple",
                config={
                    "schedule_type": "interval",
                    "schedule_value": 0,
                    "timeout_seconds": 10,
                },
            )["id"]
            for index in range(count)
        ]
        for index, agent_id in enumerate(ids):
            scheduler.register_agent(agent_id)
            scheduler._agents[agent_id]["next_fire"] = index
        return scheduler, ids

    def test_a_slow_tick_does_not_block_the_others(self, manager, executor):
        scheduler, (slow, fast) = self._scheduler(
            manager, executor, 2, tick_interval=0.01
        )
        executor.gate(fast).set()
        scheduler.start()
        try:
            assert executor.wait_started(4)
            assert executor.started.count(slow) == 1
        finally:
            executor.gate(slow).set()
            scheduler.stop()
        assert not scheduler._in_flight
        assert not scheduler._tick_threads

    def test_the_limit_holds_and_the_rest_stay_due(self, manager, executor):
        scheduler, ids = self._scheduler(manager, executor, 3, max_concurrent_ticks=2)
        scheduler._check_due_agents()
        assert executor.wait_started(2)
        scheduler._check_due_agents()
        assert sorted(executor.started) == sorted(ids[:2])

        # The longest due agent is next, before one that ran already.
        executor.gate(ids[0]).set()
        deadline = time.monotonic() + 10
        while ids[0] in scheduler._in_flight and time.monotonic() < deadline:
            time.sleep(0.01)
        scheduler._check_due_agents()
        assert executor.wait_started(3)
        assert executor.started[2] == ids[2]
        for agent_id in ids:
            executor.gate(agent_id).set()
        assert scheduler.wait_stopped()

    def test_a_stalled_tick_gives_its_place_back(self, manager, executor):
        scheduler, (agent_id,) = self._scheduler(
            manager, executor, 1, max_concurrent_ticks=1
        )
        scheduler._check_due_agents()
        assert executor.wait_started(1)
        manager.start_tick(agent_id)
        manager.update_agent(agent_id, last_activity_at=time.time() - 60)

        scheduler._reconcile()
        scheduler._check_due_agents()
        assert executor.wait_started(2)

        # Shutdown still waits for both.
        assert scheduler.wait_stopped(timeout=0.01) is False
        executor.gate(agent_id).set()
        assert scheduler.wait_stopped()

    def test_a_tick_that_moved_on_is_not_stalled(self, manager, executor, monkeypatch):
        """The tick works between the scheduler's read and its release."""
        scheduler, (agent_id,) = self._scheduler(manager, executor, 1)
        manager.start_tick(agent_id)
        manager.update_agent(agent_id, last_activity_at=time.time() - 60)
        read = manager.list_agents()
        manager.update_agent(agent_id, last_activity_at=time.time())
        monkeypatch.setattr(manager, "list_agents", lambda: read)

        scheduler._reconcile()

        agent = manager.get_agent(agent_id)
        assert (agent["status"], agent["stall_retries"]) == ("running", 0)

    def test_the_last_stall_ends_in_an_error(self, manager, executor):
        scheduler, (agent_id,) = self._scheduler(manager, executor, 1)
        manager.update_agent(agent_id, stall_retries=5)
        manager.start_tick(agent_id)
        manager.update_agent(agent_id, last_activity_at=time.time() - 60)

        scheduler._reconcile()

        assert manager.get_agent(agent_id)["status"] == "error"

    def test_a_failing_tick_frees_its_agent(self, manager):
        failing = MagicMock()
        failing.execute_tick.side_effect = RuntimeError("boom")
        scheduler, _ = self._scheduler(manager, failing, 1)
        for expected in (1, 2):
            scheduler._check_due_agents()
            assert scheduler.wait_stopped()
            assert failing.execute_tick.call_count == expected

"""Tests for TaskScheduler — scheduling logic, lifecycle, and execution."""

from __future__ import annotations

import logging
import threading
import time
from datetime import UTC, datetime
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import pytest

from alp.core.run_context import current_run
from alp.core.types import ToolCall, ToolResult
from alp.scheduler.scheduler import ScheduledTask, TaskScheduler
from alp.scheduler.store import SchedulerStore
from alp.tools._stubs import BaseTool, ToolExecutor, ToolSpec

_PAST = "2020-01-01T00:00:00+00:00"


class FakeSystem:
    """Answers every prompt; ``on_ask`` runs first."""

    def __init__(self, on_ask=None) -> None:
        self.prompts: list[str] = []
        self._on_ask = on_ask

    def ask(self, prompt, **kwargs):
        self.prompts.append(prompt)
        reply = self._on_ask(prompt) if self._on_ask else None
        return reply or {"content": f"Did {prompt}"}


def _make_due(store, task_id: str, **changes) -> None:
    store.update_task({**store.get_task(task_id), "next_run": _PAST, **changes})


def _wait_for(condition, timeout: float = 10.0) -> None:
    end = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < end, "timed out"
        time.sleep(0.01)


@pytest.fixture()
def store(tmp_path):
    s = SchedulerStore(tmp_path / "scheduler_test.db")
    yield s
    s.close()


@pytest.fixture()
def scheduler(store):
    sched = TaskScheduler(store, FakeSystem(), poll_interval=1)
    yield sched
    sched.stop()


# -- ScheduledTask dataclass -------------------------------------------------


class TestScheduledTask:
    def test_round_trip(self):
        task = ScheduledTask(
            id="abc123",
            prompt="hello",
            schedule_type="interval",
            schedule_value="60",
            agent="orchestrator",
            tools="calculator,think",
            metadata={"key": "value"},
        )
        d = task.to_dict()
        restored = ScheduledTask.from_dict(d)
        assert restored.id == "abc123"
        assert restored.prompt == "hello"
        assert restored.schedule_type == "interval"
        assert restored.agent == "orchestrator"
        assert restored.tools == "calculator,think"
        assert restored.metadata == {"key": "value"}

    def test_defaults(self):
        task = ScheduledTask(
            id="x",
            prompt="p",
            schedule_type="once",
            schedule_value="2026-01-01T00:00:00",
        )
        assert task.context_mode == "isolated"
        assert task.status == "active"
        assert task.agent == "simple"
        assert task.tools == ""
        assert task.metadata == {}


# -- TaskScheduler create/list -----------------------------------------------


class TestCreateAndList:
    def test_create_task(self, scheduler):
        task = scheduler.create_task(
            prompt="hello world",
            schedule_type="interval",
            schedule_value="3600",
        )
        assert task.id
        assert task.prompt == "hello world"
        assert task.schedule_type == "interval"
        assert task.next_run is not None
        assert task.status == "active"

    def test_create_task_with_agent_and_tools(self, scheduler):
        task = scheduler.create_task(
            prompt="hello",
            schedule_type="once",
            schedule_value="2099-01-01T00:00:00+00:00",
            agent="orchestrator",
            tools="calculator,think",
        )
        assert task.agent == "orchestrator"
        assert task.tools == "calculator,think"

    def test_list_tasks_empty(self, scheduler):
        assert scheduler.list_tasks() == []

    def test_list_tasks(self, scheduler):
        scheduler.create_task("a", "interval", "60")
        scheduler.create_task("b", "interval", "120")
        assert len(scheduler.list_tasks()) == 2

    def test_list_tasks_filter_status(self, scheduler):
        t1 = scheduler.create_task("a", "interval", "60")
        scheduler.create_task("b", "interval", "120")
        scheduler.pause_task(t1.id)
        active = scheduler.list_tasks(status="active")
        paused = scheduler.list_tasks(status="paused")
        assert len(active) == 1
        assert len(paused) == 1


# -- Pause / resume / cancel -------------------------------------------------


class TestPauseResumeCancel:
    def test_pause_task(self, scheduler):
        task = scheduler.create_task("test", "interval", "60")
        scheduler.pause_task(task.id)
        tasks = scheduler.list_tasks(status="paused")
        assert len(tasks) == 1
        assert tasks[0].status == "paused"

    def test_resume_task(self, scheduler):
        task = scheduler.create_task("test", "interval", "60")
        scheduler.pause_task(task.id)
        scheduler.resume_task(task.id)
        tasks = scheduler.list_tasks(status="active")
        assert len(tasks) == 1

    def test_cancel_task(self, scheduler):
        task = scheduler.create_task("test", "interval", "60")
        scheduler.cancel_task(task.id)
        tasks = scheduler.list_tasks(status="cancelled")
        assert len(tasks) == 1
        assert tasks[0].next_run is None

    def test_pause_nonexistent(self, scheduler):
        with pytest.raises(KeyError):
            scheduler.pause_task("nonexistent")

    def test_resume_nonexistent(self, scheduler):
        with pytest.raises(KeyError):
            scheduler.resume_task("nonexistent")

    def test_cancel_nonexistent(self, scheduler):
        with pytest.raises(KeyError):
            scheduler.cancel_task("nonexistent")

    def test_resuming_a_finished_once_task_runs_it_again(self, scheduler, store):
        task = scheduler.create_task("test", "once", _PAST)
        scheduler._execute_task(task)
        assert store.get_task(task.id)["next_run"] is None

        scheduler.resume_task(task.id)

        assert [d["id"] for d in store.get_due_tasks(_PAST)] == [task.id]


# -- _compute_next_run -------------------------------------------------------


class TestComputeNextRun:
    def test_interval(self, scheduler):
        task = ScheduledTask(
            id="t", prompt="p", schedule_type="interval", schedule_value="300"
        )
        next_run = scheduler._compute_next_run(task)
        assert next_run is not None
        # Should be roughly 300 seconds from now
        parsed = datetime.fromisoformat(next_run)
        diff = (parsed - datetime.now(UTC)).total_seconds()
        assert 295 <= diff <= 310

    @pytest.mark.parametrize("value", ["0", "-60", "nan", "inf"])
    def test_interval_must_be_positive_and_finite(self, scheduler, value):
        # A negative or zero interval put next_run at or before "now" after
        # every run, so the task re-ran on every poll forever; "inf" raised
        # OverflowError from timedelta instead of a clear error.
        with pytest.raises(ValueError, match="positive number of seconds"):
            scheduler.create_task("p", "interval", value)
        assert scheduler.list_tasks() == []

    def test_once_not_yet_run(self, scheduler):
        target = "2099-06-15T12:00:00+00:00"
        task = ScheduledTask(
            id="t",
            prompt="p",
            schedule_type="once",
            schedule_value=target,
            last_run=None,
        )
        next_run = scheduler._compute_next_run(task)
        assert next_run == target

    def test_once_with_utc_offset_is_stored_in_utc(self, scheduler):
        # 09:00 at UTC+03:00 is 06:00 UTC. get_due_tasks() compares next_run
        # with the current UTC time as text, so a non-UTC offset stored
        # verbatim fired three hours late.
        task = ScheduledTask(
            id="t",
            prompt="p",
            schedule_type="once",
            schedule_value="2099-06-15T09:00:00+03:00",
        )
        assert scheduler._compute_next_run(task) == "2099-06-15T06:00:00+00:00"

    def test_once_naive_and_z_suffix_mean_utc(self, scheduler):
        for value in ("2099-06-15 12:00", "2099-06-15T12:00:00Z"):
            task = ScheduledTask(
                id="t", prompt="p", schedule_type="once", schedule_value=value
            )
            assert scheduler._compute_next_run(task) == "2099-06-15T12:00:00+00:00"

    def test_once_rejects_non_iso_value(self, scheduler):
        # Stored verbatim, "tomorrow" sorts after every ISO timestamp, so
        # the task stayed active and never ran.
        with pytest.raises(ValueError, match="ISO 8601"):
            scheduler.create_task("p", "once", "tomorrow")
        assert scheduler.list_tasks() == []

    def test_once_offset_task_is_due_at_the_right_instant(self, store):
        sched = TaskScheduler(store, poll_interval=1)
        task = sched.create_task("p", "once", "2099-06-15T09:00:00-05:00")
        # 13:59 UTC is before 09:00 at UTC-05:00 (14:00 UTC).
        assert store.get_due_tasks("2099-06-15T13:59:00+00:00") == []
        due = store.get_due_tasks("2099-06-15T14:00:00+00:00")
        assert [d["id"] for d in due] == [task.id]

    def test_once_already_run(self, scheduler):
        task = ScheduledTask(
            id="t",
            prompt="p",
            schedule_type="once",
            schedule_value="2099-06-15T12:00:00+00:00",
            last_run="2099-06-15T12:01:00+00:00",
        )
        next_run = scheduler._compute_next_run(task)
        assert next_run is None

    def test_cron_fallback(self, scheduler):
        task = ScheduledTask(
            id="t",
            prompt="p",
            schedule_type="cron",
            schedule_value="30 2 * * *",
        )
        next_run = scheduler._compute_next_run(task)
        assert next_run is not None

    def test_cron_honors_metadata_timezone(self, scheduler, monkeypatch):
        fixed_now = datetime(2026, 1, 15, 12, 0, tzinfo=UTC)

        class FixedDatetime(datetime):
            @classmethod
            def now(cls, tz=None):
                return fixed_now if tz is not None else fixed_now.replace(tzinfo=None)

        task = ScheduledTask(
            id="t",
            prompt="p",
            schedule_type="cron",
            schedule_value="0 5 * * *",
            metadata={"timezone": "Europe/Berlin"},
        )
        monkeypatch.setattr("alp.scheduler.scheduler.datetime", FixedDatetime)

        next_run = scheduler._compute_next_run(task)

        # 12:00 UTC is 13:00 in Berlin (CET), so the next 05:00 there is tomorrow.
        assert next_run == "2026-01-16T04:00:00+00:00"

    def test_cron_without_dependency_fails_loudly(self, scheduler, monkeypatch):
        import builtins

        real_import = builtins.__import__

        def without_croniter(name, *args, **kwargs):
            if name == "croniter":
                raise ImportError("blocked for test")
            return real_import(name, *args, **kwargs)

        monkeypatch.setattr(builtins, "__import__", without_croniter)
        with pytest.raises(RuntimeError, match="croniter is required"):
            scheduler._compute_next_cron(
                "0 5 * * *",
                datetime(2026, 1, 15, tzinfo=UTC),
            )

    def test_daily_cron_runs_once_when_the_clocks_go_back(self, scheduler):
        # New York repeats 01:00-02:00 on 2027-11-07. The task ran at 01:30
        # EDT and again at 01:30 EST.
        zone = ZoneInfo("America/New_York")
        when = datetime(2027, 11, 6, 12, tzinfo=zone)
        days = []
        for _ in range(3):
            when = datetime.fromisoformat(
                scheduler._compute_next_cron("30 1 * * *", when, zone.key)
            )
            days.append(when.astimezone(zone).strftime("%m-%d %H:%M %Z"))
        assert days == ["11-07 01:30 EDT", "11-08 01:30 EST", "11-09 01:30 EST"]

    def test_unknown_type(self, scheduler):
        task = ScheduledTask(
            id="t", prompt="p", schedule_type="unknown", schedule_value="x"
        )
        assert scheduler._compute_next_run(task) is None


# -- _execute_task -----------------------------------------------------------


class TestExecuteTask:
    def test_execute_with_system(self, store):
        # ALPSystem.ask() returns a result dict, not a string. Logging the
        # dict raised sqlite3.ProgrammingError before next_run was updated,
        # so the poll loop re-ran the task on every cycle.
        mock_system = MagicMock()
        mock_system.ask.return_value = {"content": "result text", "usage": {}}
        sched = TaskScheduler(store, system=mock_system, poll_interval=1)

        task = sched.create_task("what is 2+2?", "once", "2026-01-01T00:00:00+00:00")
        sched._execute_task(task)

        mock_system.ask.assert_called_once()
        call_args = mock_system.ask.call_args
        assert call_args[0][0] == "what is 2+2?"

        # Check that a run log was recorded
        logs = store.get_run_logs(task.id)
        assert len(logs) == 1
        assert logs[0]["success"] == 1
        assert logs[0]["result"] == "result text"
        updated = store.get_task(task.id)
        assert updated["status"] == "completed"
        assert updated["next_run"] is None

    def test_without_a_system_nothing_runs(self, store):
        # It logged "[dry-run] Would execute" as a success and consumed the
        # task.
        sched = TaskScheduler(store, poll_interval=1)
        task = sched.create_task("report", "once", _PAST)

        with pytest.raises(RuntimeError, match="no ALPSystem"):
            sched.start()
        with pytest.raises(RuntimeError, match="no ALPSystem"):
            sched._execute_task(task)

        assert store.get_run_logs(task.id) == []
        assert store.get_task(task.id) == task.to_dict()

    def test_execute_with_error(self, store):
        mock_system = MagicMock()
        mock_system.ask.side_effect = RuntimeError("engine down")
        sched = TaskScheduler(store, system=mock_system, poll_interval=1)

        task = sched.create_task("fail", "once", "2026-01-01T00:00:00+00:00")
        sched._execute_task(task)

        logs = store.get_run_logs(task.id)
        assert len(logs) == 1
        assert logs[0]["success"] == 0
        assert "engine down" in logs[0]["error"]
        assert store.get_task(task.id)["status"] == "failed"

    def test_a_run_that_returns_an_error_is_a_failure(self, store):
        # ALPSystem.ask() reports an unknown agent in its result.
        system = FakeSystem(
            lambda _: {"content": "Unknown agent: typo_agent", "error": True}
        )
        sched = TaskScheduler(store, system)
        task = sched.create_task("hi", "interval", "3600", agent="typo_agent")
        sched._execute_task(task)

        (log,) = store.get_run_logs(task.id)
        assert log["success"] == 0
        assert log["error"] == "Unknown agent: typo_agent"
        assert log["result"] == ""
        assert store.get_task(task.id)["status"] == "active"

    def test_execute_publishes_events(self, store):
        mock_bus = MagicMock()
        sched = TaskScheduler(store, FakeSystem(), bus=mock_bus, poll_interval=1)
        task = sched.create_task("test", "once", "2026-01-01T00:00:00+00:00")
        sched._execute_task(task)

        assert mock_bus.publish.call_count == 2
        start_call = mock_bus.publish.call_args_list[0]
        end_call = mock_bus.publish.call_args_list[1]
        assert start_call[0][0] == "scheduler_task_start"
        assert end_call[0][0] == "scheduler_task_end"

    def test_execute_once_task_completed_after_run(self, store):
        sched = TaskScheduler(store, FakeSystem(), poll_interval=1)
        task = sched.create_task("one-shot", "once", "2026-01-01T00:00:00+00:00")
        sched._execute_task(task)

        updated = store.get_task(task.id)
        assert updated["status"] == "completed"
        assert updated["next_run"] is None

    def test_execute_with_tools(self, store):
        mock_system = MagicMock()
        mock_system.ask.return_value = {"content": "4"}
        sched = TaskScheduler(store, system=mock_system, poll_interval=1)

        task = sched.create_task(
            "what is 2+2?",
            "once",
            "2026-01-01T00:00:00+00:00",
            tools="calculator,think",
        )
        sched._execute_task(task)

        call_kwargs = mock_system.ask.call_args[1]
        assert call_kwargs["tools"] == ["calculator", "think"]

    def test_a_task_cancelled_during_its_run_stays_cancelled(self, store):
        sched = TaskScheduler(store)
        task = sched.create_task("p", "interval", "60")
        sched.set_system(FakeSystem(lambda _: sched.cancel_task(task.id)))
        sched._execute_task(task)

        stored = store.get_task(task.id)
        assert (stored["status"], stored["next_run"]) == ("cancelled", None)
        assert store.get_run_logs(task.id)[0]["success"] == 1

    def test_a_call_that_needs_approval_is_refused(self, store):
        """Nobody watches a scheduled run, so nothing in it is approved."""
        calls = []

        class GuardedTool(BaseTool):
            tool_id = "guarded"

            @property
            def spec(self) -> ToolSpec:
                return ToolSpec(
                    name="guarded",
                    description="Sends a message",
                    required_capabilities=["channel:send"],
                )

            def execute(self, **params) -> ToolResult:
                calls.append(params)
                return ToolResult(tool_name="guarded", content="sent", success=True)

        seen = []

        def on_ask(_prompt):
            run = current_run()
            seen.append((run.actor.kind, run.actor.id, run.interactive))
            result = ToolExecutor([GuardedTool()]).execute(
                ToolCall(id="1", name="guarded", arguments="{}")
            )
            return {"content": result.metadata["status"]}

        sched = TaskScheduler(store, FakeSystem(on_ask))
        task = sched.create_task("p", "interval", "60")
        sched._execute_task(task)

        assert calls == []
        assert store.get_run_logs(task.id)[0]["result"] == "approval_required"
        assert seen == [("scheduler", f"scheduler:{task.id}", False)]


# -- Tasks that cannot run again ---------------------------------------------


class TestBrokenSchedule:
    @pytest.mark.parametrize(
        ("schedule", "metadata", "reason"),
        [
            ("0 0 30 2 *", {}, "next date"),
            ("0 9 1 1 * 0 2025", {}, "next date"),
            ("0 9 * * *", {"timezone": "Mars/Base"}, "Mars/Base"),
        ],
    )
    def test_it_runs_once_ends_and_does_not_starve_other_tasks(
        self, store, schedule, metadata, reason
    ):
        # The task stayed due: it ran on every poll, and the error kept the
        # tasks after it from running at all.
        system = FakeSystem()
        sched = TaskScheduler(store, system, poll_interval=0.05)
        for name in ("bad", "good"):
            sched.create_task(name, "interval", "3600", task_id=name)
        _make_due(
            store,
            "bad",
            schedule_type="cron",
            schedule_value=schedule,
            metadata=metadata,
        )
        _make_due(store, "good")

        sched.start()
        _wait_for(lambda: store.get_run_logs("good"))
        time.sleep(0.3)
        sched.stop()

        assert system.prompts == ["bad", "good"]
        bad = store.get_task("bad")
        assert (bad["status"], bad["next_run"]) == ("failed", None)
        (log,) = store.get_run_logs("bad")
        assert log["success"] == 1
        assert "No further runs" in log["error"]
        assert reason in log["error"]
        assert store.get_task("good")["status"] == "active"

    def test_an_error_in_one_task_does_not_stop_the_poll(self, store, monkeypatch):
        system = FakeSystem()
        sched = TaskScheduler(store, system, poll_interval=0.05)
        for name in ("bad", "good"):
            sched.create_task(name, "interval", "3600", task_id=name)
            _make_due(store, name)
        claim = store.claim_task

        def broken_claim(task_id, *args):
            if task_id == "bad":
                raise RuntimeError("disk full")
            return claim(task_id, *args)

        monkeypatch.setattr(store, "claim_task", broken_claim)
        sched.start()
        _wait_for(lambda: system.prompts)
        sched.stop()
        assert system.prompts == ["good"]


# -- Claiming a task ---------------------------------------------------------


class TestClaim:
    def test_two_schedulers_run_a_due_task_once(self, tmp_path):
        # next_run moved only after the run, so a second scheduler on the
        # same database ran the task too.
        release = threading.Event()
        systems = [FakeSystem(lambda _: release.wait(10) and None) for _ in range(2)]
        stores = [SchedulerStore(tmp_path / "s.db") for _ in systems]
        first, second = (
            TaskScheduler(store, system, poll_interval=0.02)
            for store, system in zip(stores, systems, strict=True)
        )
        task = first.create_task("report", "once", _PAST)
        first.start()
        _wait_for(lambda: systems[0].prompts)
        second.start()
        # A scheduler that read the task before the first one took it.
        TaskScheduler(stores[1], systems[1])._execute_task(task)
        time.sleep(0.2)
        release.set()
        first.stop()
        second.stop()

        assert systems[0].prompts + systems[1].prompts == ["report"]
        assert len(stores[0].get_run_logs(task.id)) == 1
        assert stores[0].get_task(task.id)["status"] == "completed"
        for store in stores:
            store.close()

    @staticmethod
    def _crash(store, task) -> None:
        """Leave *task* as a process that died during its run does."""

        class Killed(BaseException):
            pass

        def die(_prompt):
            raise Killed

        with pytest.raises(Killed):
            TaskScheduler(store, FakeSystem(die))._execute_task(task)

    def test_a_crash_during_a_once_task_ends_it_as_failed(self, store):
        system = FakeSystem()
        sched = TaskScheduler(store, system)
        task = sched.create_task("report", "once", _PAST)
        self._crash(store, task)

        # Not due while another scheduler could still be running it.
        assert store.get_due_tasks(datetime.now(UTC).isoformat()) == []
        (log,) = store.get_run_logs(task.id)
        assert log["finished_at"] is None

        _make_due(store, task.id)
        (due,) = store.get_due_tasks(_PAST)
        sched._execute_task(ScheduledTask.from_dict(due))

        assert system.prompts == []
        stored = store.get_task(task.id)
        assert (stored["status"], stored["next_run"]) == ("failed", None)
        (log,) = store.get_run_logs(task.id)
        assert log["success"] == 0
        assert log["finished_at"] is not None
        assert "stopped during this run" in log["error"]

        # The user can run it again.
        sched.resume_task(task.id)
        (due,) = store.get_due_tasks(datetime.now(UTC).isoformat())
        sched._execute_task(ScheduledTask.from_dict(due))
        assert system.prompts == ["report"]
        assert store.get_task(task.id)["status"] == "completed"

    def test_a_crash_during_a_recurring_task_skips_only_that_run(self, store):
        system = FakeSystem()
        sched = TaskScheduler(store, system)
        task = sched.create_task("check", "interval", "3600")
        self._crash(store, task)

        stored = store.get_task(task.id)
        assert stored["status"] == "active"
        assert stored["next_run"] > datetime.now(UTC).isoformat()

        _make_due(store, task.id)
        (due,) = store.get_due_tasks(_PAST)
        sched._execute_task(ScheduledTask.from_dict(due))

        assert system.prompts == ["check"]
        done, crashed = store.get_run_logs(task.id)
        assert done["success"] == 1
        assert crashed["success"] == 0
        assert "stopped during this run" in crashed["error"]


# -- Start / stop lifecycle ---------------------------------------------------


class TestLifecycle:
    def test_start_stop(self, scheduler):
        scheduler.start()
        assert scheduler._thread is not None
        assert scheduler._thread.is_alive()
        scheduler.stop()
        assert not scheduler._thread

    def test_double_start(self, scheduler):
        scheduler.start()
        t1 = scheduler._thread
        scheduler.start()  # Should not create a second thread
        assert scheduler._thread is t1
        scheduler.stop()

    def test_stop_waits_for_the_running_task_and_starts_no_other(self, store):
        system = FakeSystem(lambda _: time.sleep(0.3))
        sched = TaskScheduler(store, system, poll_interval=60)
        first = sched.create_task("first", "once", _PAST)
        second = sched.create_task("second", "once", _PAST)
        sched.start()
        _wait_for(lambda: system.prompts)

        assert sched.stop() is True

        assert len(system.prompts) == 1
        statuses = {store.get_task(t.id)["status"] for t in (first, second)}
        assert statuses == {"completed", "active"}

    def test_stop_logs_a_run_that_does_not_end_as_interrupted(self, store, caplog):
        release = threading.Event()
        system = FakeSystem(lambda _: release.wait(10) and None)
        sched = TaskScheduler(store, system, poll_interval=60)
        task = sched.create_task("slow", "once", _PAST)
        sched.start()
        _wait_for(lambda: system.prompts)

        with caplog.at_level(logging.WARNING):
            assert sched.stop(timeout=0.05) is False

        assert store.get_task(task.id)["status"] == "failed"
        (log,) = store.get_run_logs(task.id)
        assert "stopped during this run" in log["error"]

        # The process lived on and the run ended: its real result counts.
        release.set()
        assert sched.stop() is True
        assert store.get_task(task.id)["status"] == "completed"
        (log,) = store.get_run_logs(task.id)
        assert (log["success"], log["error"]) == (1, "")

    def test_poll_loop_finds_due_tasks(self, store):
        sched = TaskScheduler(store, FakeSystem(), poll_interval=1)
        # Create a task that is already due
        task = sched.create_task("immediate", "once", "2020-01-01T00:00:00+00:00")
        # Manually set next_run to the past
        d = store.get_task(task.id)
        d["next_run"] = "2020-01-01T00:00:00+00:00"
        store.update_task(d)

        sched.start()
        # Give the poll loop time to execute
        time.sleep(2.5)
        sched.stop()

        logs = store.get_run_logs(task.id)
        assert len(logs) >= 1

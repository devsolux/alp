"""Tests for ``alp scheduler`` CLI commands."""

from __future__ import annotations

import os
import signal
import threading
from pathlib import Path
from unittest import mock

import pytest
from click.testing import CliRunner

from alp.cli.scheduler_cmd import scheduler
from alp.core.config import ALPConfig
from alp.scheduler.scheduler import TaskScheduler
from alp.scheduler.store import SchedulerStore

_PAST = "2020-01-01T00:00:00+00:00"


class FakeSystem:
    """What ``SystemBuilder`` returns, answering with *reply*."""

    def __init__(self, store: SchedulerStore, reply=None) -> None:
        self._reply = reply or (lambda: {"content": "the report"})
        self.scheduler = TaskScheduler(store, self, poll_interval=1)
        self.calls: list[dict] = []
        self.closed = False

    def ask(self, prompt, **kwargs):
        self.calls.append({"prompt": prompt, **kwargs})
        return self._reply()

    def close(self) -> None:
        self.closed = True

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> None:
        self.close()


def _patch_builder(**build):
    """Patch ``SystemBuilder`` so that its ``build()`` behaves as *build* says."""
    builder = mock.MagicMock()
    builder.scheduler.return_value = builder
    builder.sessions.return_value = builder
    builder.build.configure_mock(**build)
    return mock.patch("alp.system.SystemBuilder", return_value=builder)


@pytest.fixture
def store(tmp_path: Path):
    """The task store that the CLI opens too."""
    db = tmp_path / "scheduler.db"
    opened = SchedulerStore(db)
    with (
        mock.patch(
            "alp.cli.scheduler_cmd._get_store", side_effect=lambda: SchedulerStore(db)
        ),
        mock.patch("alp.core.config.load_config", return_value=ALPConfig()),
    ):
        yield opened
    opened.close()


@pytest.fixture
def signals():
    """Put back the handlers that ``alp scheduler start`` replaces."""
    kept = {num: signal.getsignal(num) for num in (signal.SIGINT, signal.SIGTERM)}
    yield
    for num, handler in kept.items():
        signal.signal(num, handler)


def test_create_rejects_invalid_once_value(tmp_path: Path) -> None:
    db = tmp_path / "scheduler.db"
    with mock.patch(
        "alp.cli.scheduler_cmd._get_store", side_effect=lambda: SchedulerStore(db)
    ):
        result = CliRunner().invoke(
            scheduler, ["create", "hi", "--type", "once", "--value", "tomorrow"]
        )

    assert result.exit_code == 2
    assert "ISO 8601" in result.output
    store = SchedulerStore(db)
    try:
        assert store.list_tasks() == []
    finally:
        store.close()


def test_create_stores_once_value_in_utc(tmp_path: Path) -> None:
    db = tmp_path / "scheduler.db"
    with mock.patch(
        "alp.cli.scheduler_cmd._get_store", side_effect=lambda: SchedulerStore(db)
    ):
        result = CliRunner().invoke(
            scheduler,
            ["create", "hi", "--type", "once", "--value", "2099-01-01T09:00+02:00"],
        )

    assert result.exit_code == 0, result.output
    store = SchedulerStore(db)
    try:
        [task] = store.list_tasks()
    finally:
        store.close()
    assert task["next_run"] == "2099-01-01T07:00:00+00:00"


@pytest.mark.parametrize("command", ["pause", "resume", "cancel"])
def test_an_unknown_task_exits_1(store, command: str) -> None:
    result = CliRunner().invoke(scheduler, [command, "nope"])
    assert result.exit_code == 1
    assert "Task not found: nope" in result.output


def test_start_without_an_engine_exits_1(store) -> None:
    TaskScheduler(store).create_task("report", "once", _PAST, task_id="t")
    with _patch_builder(side_effect=RuntimeError("No inference engine available.")):
        result = CliRunner().invoke(scheduler, ["start"])

    assert result.exit_code == 1
    assert "Cannot run scheduled tasks: No inference engine" in result.output
    assert store.get_task("t")["status"] == "active"
    assert store.get_run_logs("t") == []


@pytest.mark.parametrize("signum", [signal.SIGINT, signal.SIGTERM])
def test_start_runs_tasks_and_a_signal_lets_the_running_one_finish(
    store, signals, signum
) -> None:
    # It ran no task: each was logged as a successful "[dry-run]".
    def reply():
        # The signal arrives while the task runs.
        os.kill(os.getpid(), signum)
        threading.Event().wait(0.3)
        return {"content": "the report"}

    system = FakeSystem(store, reply)
    system.scheduler.create_task("report", "once", _PAST, task_id="t")
    with _patch_builder(return_value=system):
        result = CliRunner().invoke(scheduler, ["start"])

    assert result.exit_code == 0, result.output
    assert "Scheduler stopped" in result.output
    assert [call["prompt"] for call in system.calls] == ["report"]
    assert store.get_task("t")["status"] == "completed"
    (log,) = store.get_run_logs("t")
    assert (log["success"], log["result"]) == (1, "the report")
    assert system.closed


def test_start_reports_a_run_that_outlives_the_shutdown(store, signals) -> None:
    release = threading.Event()

    def reply():
        os.kill(os.getpid(), signal.SIGTERM)
        release.wait(30)
        return {"content": "late"}

    system = FakeSystem(store, reply)
    system.scheduler.create_task("report", "once", _PAST, task_id="t")
    stop = system.scheduler.stop
    system.scheduler.stop = lambda: stop(timeout=0.05)
    try:
        with _patch_builder(return_value=system):
            result = CliRunner().invoke(scheduler, ["start"])
        assert result.exit_code == 0, result.output
        assert "logged as interrupted" in " ".join(result.output.split())
        assert store.get_task("t")["status"] == "failed"
        # The task's thread still uses it.
        assert not system.closed
    finally:
        release.set()
        stop()


def test_run_task_uses_the_tools_of_the_task(store) -> None:
    system = FakeSystem(store)
    system.scheduler.create_task(
        "report", "interval", "60", task_id="t", agent="watcher", tools="think,web"
    )
    with _patch_builder(return_value=system):
        result = CliRunner().invoke(scheduler, ["run-task", "watcher"])

    assert result.exit_code == 0, result.output
    assert "the report" in result.output
    (call,) = system.calls
    assert (call["agent"], call["tools"]) == ("watcher", ["think", "web"])
    assert store.get_run_logs("t")[0]["success"] == 1
    assert system.closed


def test_run_task_exits_1_when_the_run_returns_an_error(store) -> None:
    error = {"content": "Unknown agent: watcher", "error": True}
    system = FakeSystem(store, lambda: error)
    system.scheduler.create_task(
        "report", "interval", "60", task_id="t", agent="watcher"
    )
    with _patch_builder(return_value=system):
        result = CliRunner().invoke(scheduler, ["run-task", "watcher"])

    assert result.exit_code == 1
    assert "Unknown agent: watcher" in result.output
    (log,) = store.get_run_logs("t")
    assert (log["success"], log["error"]) == (0, "Unknown agent: watcher")


def test_logs_show_a_run_that_has_not_finished(store) -> None:
    TaskScheduler(store).create_task("report", "once", _PAST, task_id="t")
    store.start_run("t", _PAST)
    result = CliRunner().invoke(scheduler, ["logs", "t"])
    assert result.exit_code == 0, result.output
    assert "unfinished" in result.output

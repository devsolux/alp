"""Tests for scheduler MCP tools."""

from __future__ import annotations

import json
from unittest.mock import MagicMock

import pytest

from alp.core.config import load_config
from alp.scheduler.scheduler import ScheduledTask
from alp.scheduler.store import SchedulerStore
from alp.scheduler.tools import (
    CancelScheduledTaskTool,
    ListScheduledTasksTool,
    PauseScheduledTaskTool,
    ResumeScheduledTaskTool,
    ScheduleTaskTool,
)

# -- Spec correctness --------------------------------------------------------


class TestToolSpecs:
    def test_schedule_task_spec(self):
        tool = ScheduleTaskTool()
        assert tool.spec.name == "schedule_task"
        assert "prompt" in tool.spec.parameters["properties"]
        assert "schedule_type" in tool.spec.parameters["properties"]

    def test_list_spec(self):
        tool = ListScheduledTasksTool()
        assert tool.spec.name == "list_scheduled_tasks"

    def test_pause_spec(self):
        tool = PauseScheduledTaskTool()
        assert tool.spec.name == "pause_scheduled_task"

    def test_resume_spec(self):
        tool = ResumeScheduledTaskTool()
        assert tool.spec.name == "resume_scheduled_task"

    def test_cancel_spec(self):
        tool = CancelScheduledTaskTool()
        assert tool.spec.name == "cancel_scheduled_task"

    def test_all_tools_have_scheduler_category(self):
        for cls in [
            ScheduleTaskTool,
            ListScheduledTasksTool,
            PauseScheduledTaskTool,
            ResumeScheduledTaskTool,
            CancelScheduledTaskTool,
        ]:
            assert cls().spec.category == "scheduler"


# -- The configured task database --------------------------------------------


@pytest.fixture
def task_db(tmp_path, monkeypatch):
    """A config file whose task database is in *tmp_path*."""
    db = tmp_path / "state" / "scheduler.db"
    config = tmp_path / "config.toml"
    config.write_text(f'[scheduler]\ndb_path = "{db}"\n', encoding="utf-8")
    monkeypatch.setenv("ALP_CONFIG", str(config))
    load_config.cache_clear()
    yield db
    load_config.cache_clear()


class TestConfiguredDatabase:
    """Without an injected scheduler, the tools use the one ``alp`` shows."""

    def test_an_agent_can_manage_its_tasks(self, task_db):
        created = ScheduleTaskTool().execute(
            prompt="hello", schedule_type="interval", schedule_value="3600"
        )
        assert created.success, created.content
        task_id = json.loads(created.content)["task_id"]

        assert PauseScheduledTaskTool().execute(task_id=task_id).success
        assert _status(task_db, task_id) == "paused"
        assert ResumeScheduledTaskTool().execute(task_id=task_id).success
        assert _status(task_db, task_id) == "active"
        listed = ListScheduledTasksTool().execute(status="active")
        assert [task["id"] for task in json.loads(listed.content)] == [task_id]
        assert CancelScheduledTaskTool().execute(task_id=task_id).success
        assert _status(task_db, task_id) == "cancelled"

    def test_a_schedule_that_cannot_run_is_an_error(self, task_db):
        result = ScheduleTaskTool().execute(
            prompt="hello", schedule_type="cron", schedule_value="every day"
        )
        assert not result.success
        assert json.loads(ListScheduledTasksTool().execute().content) == []

    def test_an_unknown_task_is_an_error(self, task_db):
        for cls in (
            PauseScheduledTaskTool,
            ResumeScheduledTaskTool,
            CancelScheduledTaskTool,
        ):
            result = cls().execute(task_id="abc")
            assert not result.success
            assert "Task not found" in result.content


def _status(db, task_id: str) -> str:
    store = SchedulerStore(db)
    try:
        return store.get_task(task_id)["status"]
    finally:
        store.close()


# -- With injected scheduler --------------------------------------------------


class TestWithScheduler:
    def test_schedule_task(self):
        mock_sched = MagicMock()
        mock_sched.create_task.return_value = ScheduledTask(
            id="t123",
            prompt="hello",
            schedule_type="once",
            schedule_value="2026-01-01T00:00:00",
            next_run="2026-01-01T00:00:00",
        )
        tool = ScheduleTaskTool()
        tool._scheduler = mock_sched
        result = tool.execute(
            prompt="hello", schedule_type="once", schedule_value="2026-01-01T00:00:00"
        )
        assert result.success
        assert "t123" in result.content
        mock_sched.create_task.assert_called_once()

    def test_list_scheduled_tasks(self):
        mock_sched = MagicMock()
        mock_sched.list_tasks.return_value = [
            ScheduledTask(
                id="t1", prompt="a", schedule_type="interval", schedule_value="60"
            ),
        ]
        tool = ListScheduledTasksTool()
        tool._scheduler = mock_sched
        result = tool.execute()
        assert result.success
        assert "t1" in result.content

    def test_schedule_task_missing_params(self):
        tool = ScheduleTaskTool()
        tool._scheduler = MagicMock()
        result = tool.execute(prompt="hello")  # missing schedule_type, schedule_value
        assert not result.success
        assert "Missing" in result.content

    def test_pause_missing_task_id(self):
        tool = PauseScheduledTaskTool()
        tool._scheduler = MagicMock()
        result = tool.execute()  # missing task_id
        assert not result.success
        assert "Missing" in result.content

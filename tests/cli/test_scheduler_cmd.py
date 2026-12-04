"""Tests for ``alp scheduler`` CLI commands."""

from __future__ import annotations

from pathlib import Path
from unittest import mock

from click.testing import CliRunner

from alp.cli.scheduler_cmd import scheduler
from alp.scheduler.store import SchedulerStore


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

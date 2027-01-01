"""Tests for ``alp operators`` CLI commands."""

from __future__ import annotations

from pathlib import Path
from unittest import mock

import pytest
from click.testing import CliRunner

from alp.cli.operators_cmd import operators
from alp.core.config import ALPConfig
from alp.scheduler.store import SchedulerStore


@pytest.fixture
def config(tmp_path: Path):
    config = ALPConfig()
    config.scheduler.db_path = str(tmp_path / "scheduler.db")
    with mock.patch("alp.core.config.load_config", return_value=config):
        yield config


def test_logs_show_the_runs_of_the_operator(config) -> None:
    # It called a store method that does not exist and exited 0.
    store = SchedulerStore(config.scheduler.db_path)
    start, end = "2026-01-01T00:00:00+00:00", "2026-01-01T00:01:00+00:00"
    store.log_run("operator:watch", start, end, True, result="all quiet")
    store.log_run("operator:watch", start, end, False, error="engine down")
    store.log_run("operator:other", start, end, True, result="not mine")
    store.start_run("operator:watch", start)
    store.close()

    result = CliRunner().invoke(operators, ["logs", "watch"], env={"COLUMNS": "200"})

    assert result.exit_code == 0, result.output
    for text in ("all quiet", "engine down", "unfinished"):
        assert text in result.output
    assert "not mine" not in result.output


def test_logs_of_an_operator_that_never_ran(config) -> None:
    result = CliRunner().invoke(operators, ["logs", "watch"])
    assert result.exit_code == 0
    assert "No logs found for operator watch" in result.output


def test_logs_exit_1_when_the_store_cannot_be_read(config, tmp_path: Path) -> None:
    config.scheduler.db_path = str(tmp_path)  # a folder, not a database
    result = CliRunner().invoke(operators, ["logs", "watch"])
    assert result.exit_code == 1
    assert "Error" in result.output


@pytest.mark.parametrize(
    "command", ["activate", "deactivate", "pause", "resume", "run"]
)
def test_without_an_engine_the_command_exits_1(command: str) -> None:
    with mock.patch(
        "alp.system.SystemBuilder.build",
        side_effect=RuntimeError("No inference engine available."),
    ):
        result = CliRunner().invoke(operators, [command, "researcher"])
    assert result.exit_code == 1
    assert "No inference engine available." in result.output


def test_an_unknown_operator_or_file_exits_1(tmp_path: Path) -> None:
    result = CliRunner().invoke(operators, ["info", "no-such-operator"])
    assert result.exit_code == 1
    assert "Operator not found: no-such-operator" in result.output

    result = CliRunner().invoke(operators, ["install", str(tmp_path / "no.toml")])
    assert result.exit_code == 1
    assert "File not found" in result.output


def test_every_command_uses_the_configured_manifests_folder(
    config, tmp_path: Path
) -> None:
    # `list` read [operators] manifests_dir; install, info and run did not.
    config.operators.manifests_dir = str(tmp_path / "ops")
    manifest = tmp_path / "mine.toml"
    manifest.write_text('[operator]\nid = "mine"\nname = "Mine"\n')

    result = CliRunner().invoke(operators, ["install", str(manifest)])
    assert result.exit_code == 0, result.output
    assert (tmp_path / "ops" / "mine.toml").exists()

    for command in (["list"], ["info", "mine"]):
        result = CliRunner().invoke(operators, command, env={"COLUMNS": "200"})
        assert result.exit_code == 0, result.output
        assert "Mine" in result.output

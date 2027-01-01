"""Recording traces is off by default; commands that need traces say so."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest
from click.testing import CliRunner

from alp.agents.manager import AgentManager
from alp.cli import cli
from alp.core.config import ALPConfig, load_config
from alp.core.types import Trace
from alp.traces.store import TraceStore

_HINT = "alp config set traces.enabled true"


@pytest.fixture
def config_file(tmp_path: Path, monkeypatch):
    path = tmp_path / "config.toml"
    monkeypatch.setenv("ALP_CONFIG", str(path))

    def write(enabled: bool) -> None:
        path.write_text(
            f"[traces]\nenabled = {str(enabled).lower()}\n"
            f'db_path = "{tmp_path.as_posix()}/mine.db"\n'
            f'[agent_manager]\ndb_path = "{tmp_path.as_posix()}/agents.db"\n'
        )
        load_config.cache_clear()

    write(False)
    yield write
    load_config.cache_clear()


def _run(*args: str) -> str:
    result = CliRunner().invoke(cli, list(args), env={"COLUMNS": "200"})
    return " ".join(result.output.split())


def test_recording_is_off_unless_the_person_turns_it_on() -> None:
    assert ALPConfig().traces.enabled is False


@pytest.mark.parametrize(
    "command",
    [
        ("optimize", "skills", "--dry-run"),
        ("optimize", "skills"),
        ("skill", "discover"),
        ("agents", "search", "AGENT", "anything"),
        ("agents", "trace", "AGENT"),
        ("feedback", "stats"),
        ("feedback", "score", "t1", "-s", "1.0"),
    ],
)
def test_commands_that_find_no_traces_say_how_to_record_them(
    config_file, tmp_path: Path, command: tuple[str, ...]
) -> None:
    manager = AgentManager(tmp_path / "agents.db")
    agent_id = manager.create_agent(name="mine")["id"]
    manager.close()
    command = tuple(agent_id if part == "AGENT" else part for part in command)

    assert _HINT in _run(*command)

    config_file(True)
    assert _HINT not in _run(*command)


def test_feedback_uses_the_configured_database(config_file, tmp_path: Path) -> None:
    config_file(True)
    store = TraceStore(tmp_path / "mine.db")
    store.save(Trace(trace_id="t1", query="q", model="m"))

    _run("feedback", "score", "t1", "-s", "1.0")

    assert store.get("t1").feedback == 1.0
    store.close()


def test_training_without_traces_warns(caplog) -> None:
    from alp.system.builder import SystemBuilder

    config = ALPConfig()
    config.learning.training_enabled = True
    with caplog.at_level(logging.WARNING, logger="alp.system.builder"):
        SystemBuilder._setup_learning_orchestrator(config)
    assert "[traces] enabled = true" in caplog.text

"""A second ``alp serve`` leaves the running server alone."""

from __future__ import annotations

import importlib
import os

import pytest
from click.testing import CliRunner

from alp.cli import cli, daemon_cmd
from alp.core.config import ALPConfig
from alp.core.paths import get_config_dir

pytest.importorskip("fastapi")
pytest.importorskip("uvicorn")

serve_mod = importlib.import_module("alp.cli.serve")


@pytest.fixture
def config(tmp_path, monkeypatch) -> ALPConfig:
    monkeypatch.setattr(daemon_cmd, "_PID_FILE", tmp_path / "server.pid")
    monkeypatch.setattr(daemon_cmd, "_STATE_FILE", tmp_path / "server.json")
    monkeypatch.setenv("ALP_HOME", str(tmp_path))
    config = ALPConfig()
    config.server.host = "127.0.0.1"
    config.server.port = 8123
    config.agent_manager.db_path = str(tmp_path / "agents.db")
    config.telemetry.enabled = False
    monkeypatch.setattr(serve_mod, "load_config", lambda *a, **k: config)
    monkeypatch.setattr(serve_mod, "inject_credentials", lambda: None)
    return config


def test_it_stops_before_it_touches_shared_state(config, monkeypatch):
    from alp.agents.manager import AgentManager

    monkeypatch.setattr(daemon_cmd, "_pid_alive", lambda pid: True)
    running_pid = os.getpid() + 1
    daemon_cmd.record_server_state(running_pid, "127.0.0.1", 8123)
    token_file = get_config_dir() / "operator-token"
    token_file.write_text("the running server's credential")
    manager = AgentManager(db_path=config.agent_manager.db_path)
    agent_id = manager.create_agent(name="busy", agent_type="simple")["id"]
    manager.start_tick(agent_id)

    # Another port does not help: both servers would share the ALP directory.
    result = CliRunner().invoke(cli, ["serve", "--port", "9123"])

    assert result.exit_code == 1
    assert f"already registered (PID {running_pid})" in result.output
    assert token_file.read_text() == "the running server's credential"
    assert manager.get_agent(agent_id)["status"] == "running"
    assert daemon_cmd._read_state()["pid"] == running_pid
    manager.close()


def test_a_failed_start_releases_its_claim(config, monkeypatch):
    seen: list[dict] = []

    def no_engine(*args, **kwargs):
        seen.append(daemon_cmd._read_state())
        return None

    monkeypatch.setattr(serve_mod, "get_engine", no_engine)

    result = CliRunner().invoke(cli, ["serve", "--engine", "ollama", "--model", "m"])

    assert result.exit_code == 1
    assert seen[0]["pid"] == os.getpid()
    assert seen[0]["ready"] is False
    # `alp restart` repeats these.
    assert seen[0]["options"] == {"engine": "ollama", "model": "m"}
    assert daemon_cmd._read_state() == {}
    assert daemon_cmd._read_pid_file() is None

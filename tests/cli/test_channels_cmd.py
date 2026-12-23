"""Tests for ``alp channels``: starting the iMessage daemon."""

from __future__ import annotations

import subprocess
import sys

import pytest
from click.testing import CliRunner

from alp.channels import imessage_daemon
from alp.cli import channels_cmd

CHAT = "+15551234567"


@pytest.fixture
def spawned(monkeypatch, tmp_path):
    """Run a stand-in for the daemon process; the test sets its Python code."""
    monkeypatch.setenv("ALP_HOME", str(tmp_path / "alp-home"))
    pid_file = tmp_path / "imessage-agent.pid"
    monkeypatch.setattr(imessage_daemon, "_PID_FILE", str(pid_file))
    popen = subprocess.Popen
    state = {"code": "", "commands": [], "processes": []}

    def spawn(command, **kwargs):
        state["commands"].append(command)
        process = popen([sys.executable, "-c", state["code"], str(pid_file)], **kwargs)
        state["processes"].append(process)
        return process

    monkeypatch.setattr(channels_cmd.subprocess, "Popen", spawn)
    yield state
    for process in state["processes"]:
        process.kill()
        process.wait(timeout=10)


def test_background_start_runs_the_foreground_command(spawned):
    """Regression: it ran a module without a __main__ and printed success."""
    spawned["code"] = (
        "import os, pathlib, sys, time\n"
        "pathlib.Path(sys.argv[1]).write_text(str(os.getpid()))\n"
        "time.sleep(60)\n"
    )

    result = CliRunner().invoke(channels_cmd.imessage_start, [CHAT])

    assert result.exit_code == 0, result.output
    assert f"PID {spawned['processes'][0].pid}" in result.output
    assert spawned["commands"] == [
        [
            sys.executable,
            "-m",
            "alp.cli",
            "channels",
            "imessage-start",
            CHAT,
            "--foreground",
        ]
    ]


def test_background_start_fails_when_the_daemon_exits(spawned, tmp_path):
    spawned["code"] = "import sys; print('no access'); sys.exit(3)"

    result = CliRunner().invoke(channels_cmd.imessage_start, [CHAT])

    assert result.exit_code == 1
    assert "exit code 3" in result.output
    assert "started" not in result.output
    log = tmp_path / "alp-home" / "imessage-agent.log"
    assert log.read_text().strip() == "no access"


def test_background_start_fails_when_the_daemon_never_polls(spawned, monkeypatch):
    monkeypatch.setattr(channels_cmd, "_START_TIMEOUT_SECONDS", 0.5)
    spawned["code"] = "import time; time.sleep(60)"

    result = CliRunner().invoke(channels_cmd.imessage_start, [CHAT])

    assert result.exit_code == 1
    assert "did not start" in result.output
    assert spawned["processes"][0].wait(timeout=10) != 0


@pytest.mark.parametrize("chat", ["chat831234567890", "Mom"])
def test_a_chat_that_cannot_be_answered_is_refused(spawned, chat):
    result = CliRunner().invoke(channels_cmd.imessage_start, [chat])
    assert result.exit_code == 2
    assert "phone number or an email address" in result.output
    assert spawned["commands"] == []

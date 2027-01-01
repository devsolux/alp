"""Daemon address bookkeeping.

`status` and `restart` read the address the daemon actually bound to, not
`config.server.{host,port}`, so `alp start --port N` is reported (and
restarted) on N rather than on the config default.
"""

from __future__ import annotations

import json
import threading
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from click.testing import CliRunner

from alp.cli import daemon_cmd


@pytest.fixture
def state_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(daemon_cmd, "_PID_FILE", tmp_path / "server.pid")
    monkeypatch.setattr(daemon_cmd, "_STATE_FILE", tmp_path / "server.json")
    monkeypatch.setattr(daemon_cmd, "DEFAULT_CONFIG_DIR", tmp_path)
    return tmp_path


def test_write_pid_records_bound_address(state_dir):
    daemon_cmd._write_pid(4321, "127.0.0.1", 8899)
    assert daemon_cmd._read_state() == {
        "pid": 4321,
        "host": "127.0.0.1",
        "port": 8899,
    }


def test_bound_address_prefers_recorded_over_config(state_dir):
    daemon_cmd._write_pid(4321, "127.0.0.1", 8899)
    host, port = daemon_cmd._bound_address()
    assert (host, port) == ("127.0.0.1", 8899)


def test_bound_address_falls_back_to_config(state_dir):
    from alp.core.config import load_config

    config = load_config()
    host, port = daemon_cmd._bound_address()
    assert (host, port) == (config.server.host, int(config.server.port))


def test_read_state_tolerates_corrupt_file(state_dir):
    (state_dir / "server.json").write_text("{not json")
    assert daemon_cmd._read_state() == {}


def test_read_state_rejects_non_mapping(state_dir):
    (state_dir / "server.json").write_text(json.dumps([1, 2, 3]))
    assert daemon_cmd._read_state() == {}


def test_record_server_state_makes_status_findable(state_dir):
    """A launchd-supervised `serve` never calls `start`; it must still register."""
    daemon_cmd.record_server_state(999, "127.0.0.1", 8899)
    assert daemon_cmd._read_state()["port"] == 8899


def test_clear_server_state_only_removes_own_entry(state_dir):
    daemon_cmd.record_server_state(999, "127.0.0.1", 8899)
    daemon_cmd.clear_server_state(1234)  # a different process
    assert daemon_cmd._read_state()["pid"] == 999
    daemon_cmd.clear_server_state(999)
    assert daemon_cmd._read_state() == {}


def test_old_cleanup_preserves_new_pid_when_files_disagree(state_dir):
    daemon_cmd.record_server_state(999, "127.0.0.1", 8899)
    (state_dir / "server.pid").write_text("1234")

    daemon_cmd.clear_server_state(999)

    assert (state_dir / "server.pid").read_text() == "1234"
    assert not (state_dir / "server.json").exists()


def test_old_cleanup_preserves_new_address_when_files_disagree(state_dir):
    daemon_cmd.record_server_state(1234, "127.0.0.1", 8899)
    (state_dir / "server.pid").write_text("999")

    daemon_cmd.clear_server_state(999)

    assert daemon_cmd._read_state()["pid"] == 1234
    assert not (state_dir / "server.pid").exists()


def test_stale_address_is_not_used_for_another_pid(state_dir, monkeypatch):
    daemon_cmd.record_server_state(999, "127.0.0.1", 8899)
    (state_dir / "server.pid").write_text("1234")
    config = daemon_cmd.load_config()
    monkeypatch.setattr(daemon_cmd, "load_config", lambda: config)

    assert daemon_cmd._bound_address(1234) == (
        config.server.host,
        int(config.server.port),
    )


@pytest.mark.parametrize("port", ["broken", True, -1, 65536, None])
def test_invalid_address_fields_are_ignored(state_dir, port):
    (state_dir / "server.json").write_text(
        json.dumps({"pid": 999, "host": "127.0.0.1", "port": port})
    )
    assert daemon_cmd._read_state() == {}


def test_parent_cannot_replace_child_bound_port_with_requested_zero(state_dir):
    daemon_cmd.record_server_state(999, "127.0.0.1", 8899)

    daemon_cmd._write_pid(999, "127.0.0.1", 0, ready=False)

    assert daemon_cmd._read_state()["port"] == 8899
    assert daemon_cmd._read_state().get("ready", True)


def test_direct_python_promotes_pending_pid(state_dir, monkeypatch):
    """A direct Python executable has no child process to discover."""
    monkeypatch.setenv(daemon_cmd._LAUNCH_TOKEN_ENV, "launch-a")
    daemon_cmd._write_pid(4321, "127.0.0.1", 0, ready=False, launch_token="launch-a")

    daemon_cmd.record_server_state(4321, "127.0.0.1", 8899)

    assert daemon_cmd._read_pid_file() == 4321
    assert daemon_cmd._read_state() == {
        "pid": 4321,
        "host": "127.0.0.1",
        "port": 8899,
        "launch_token": "launch-a",
    }


def test_launcher_child_promotes_pending_pid_even_after_delay(state_dir, monkeypatch):
    """The child can register whenever it binds; no discovery deadline applies."""
    monkeypatch.setenv(daemon_cmd._LAUNCH_TOKEN_ENV, "launch-a")
    monkeypatch.setattr(daemon_cmd, "_pid_alive", lambda pid: True)
    daemon_cmd._write_pid(4321, "127.0.0.1", 0, ready=False, launch_token="launch-a")

    daemon_cmd.record_server_state(9876, "127.0.0.1", 8899)

    assert daemon_cmd._read_pid_file() == 9876
    assert daemon_cmd._read_state() == {
        "pid": 9876,
        "host": "127.0.0.1",
        "port": 8899,
        "launch_token": "launch-a",
    }


def test_child_ready_before_launcher_pending_write(state_dir, monkeypatch):
    """The parent cannot overwrite the child's real PID or bound port."""
    monkeypatch.setenv(daemon_cmd._LAUNCH_TOKEN_ENV, "launch-a")
    monkeypatch.setattr(daemon_cmd, "_pid_alive", lambda pid: True)
    daemon_cmd.record_server_state(9876, "127.0.0.1", 8899)

    daemon_cmd._write_pid(4321, "127.0.0.1", 0, ready=False, launch_token="launch-a")

    assert daemon_cmd._read_pid_file() == 9876
    assert daemon_cmd._read_state()["port"] == 8899
    assert daemon_cmd._read_state().get("ready", True)


def test_other_launch_cannot_claim_live_pending_pid(state_dir, monkeypatch):
    monkeypatch.setattr(daemon_cmd, "_pid_alive", lambda pid: True)
    daemon_cmd._write_pid(4321, "127.0.0.1", 0, ready=False, launch_token="launch-a")

    with pytest.raises(RuntimeError, match="Another server is already registered"):
        daemon_cmd._write_pid(9876, "127.0.0.1", 8899, launch_token="launch-b")

    assert daemon_cmd._read_pid_file() == 4321
    assert daemon_cmd._read_state()["ready"] is False


def test_same_launch_cannot_replace_ready_server(state_dir, monkeypatch):
    monkeypatch.setattr(daemon_cmd, "_pid_alive", lambda pid: True)
    daemon_cmd._write_pid(4321, "127.0.0.1", 8899, launch_token="launch-a")

    with pytest.raises(RuntimeError, match="Another server is already registered"):
        daemon_cmd._write_pid(9876, "127.0.0.1", 8899, launch_token="launch-a")

    assert daemon_cmd._read_pid_file() == 4321


def test_other_launcher_cannot_replace_ready_server(state_dir, monkeypatch):
    monkeypatch.setattr(daemon_cmd, "_pid_alive", lambda pid: True)
    daemon_cmd._write_pid(9876, "127.0.0.1", 8899, launch_token="launch-a")

    with pytest.raises(RuntimeError, match="Another server is already registered"):
        daemon_cmd._write_pid(
            4321, "127.0.0.1", 0, ready=False, launch_token="launch-b"
        )

    assert daemon_cmd._read_pid_file() == 9876
    assert daemon_cmd._read_state()["port"] == 8899


def test_a_starting_server_claims_the_registration(state_dir, monkeypatch):
    daemon_cmd.claim_server_state(4321, "127.0.0.1", 8899)
    monkeypatch.setattr(daemon_cmd, "_pid_alive", lambda pid: True)

    assert daemon_cmd._read_pid_file() == 4321
    assert daemon_cmd._read_state()["ready"] is False
    with pytest.raises(RuntimeError, match="already registered \\(PID 4321\\)"):
        daemon_cmd.claim_server_state(9876, "127.0.0.1", 9000)

    daemon_cmd.record_server_state(4321, "127.0.0.1", 8899)
    assert daemon_cmd._read_state().get("ready", True)
    with pytest.raises(RuntimeError, match="already registered"):
        daemon_cmd.claim_server_state(9876, "127.0.0.1", 9000)
    assert daemon_cmd._read_pid_file() == 4321


def test_a_claim_takes_over_the_launchers_pending_entry(state_dir, monkeypatch):
    """On Windows the launcher records its stub's PID, not the server's."""
    monkeypatch.setenv(daemon_cmd._LAUNCH_TOKEN_ENV, "launch-a")
    monkeypatch.setattr(daemon_cmd, "_pid_alive", lambda pid: True)
    daemon_cmd._write_pid(4321, "127.0.0.1", 0, ready=False, launch_token="launch-a")

    daemon_cmd.claim_server_state(9876, "127.0.0.1", 0)
    assert daemon_cmd._read_pid_file() == 9876
    assert daemon_cmd._read_state()["ready"] is False

    daemon_cmd.record_server_state(9876, "127.0.0.1", 8899)
    assert daemon_cmd._bound_address() == ("127.0.0.1", 8899)


def test_a_claim_replaces_a_leftover_entry_with_its_own_pid(state_dir):
    """A container's server gets the same PID on every start."""
    daemon_cmd.record_server_state(7, "0.0.0.0", 8000)

    daemon_cmd.claim_server_state(7, "127.0.0.1", 8899)

    assert daemon_cmd._read_state() == {
        "pid": 7,
        "host": "127.0.0.1",
        "port": 8899,
        "ready": False,
    }


def test_pending_start_does_not_claim_an_address_is_listening(state_dir, monkeypatch):
    daemon_cmd._write_pid(999, "127.0.0.1", 0, ready=False)
    monkeypatch.setattr(daemon_cmd, "_pid_alive", lambda pid: True)

    result = CliRunner().invoke(daemon_cmd.status)

    assert result.exit_code == 0
    assert "Server is starting" in result.output
    assert "URL:" not in result.output


def test_restart_passes_the_recorded_address_to_start(state_dir, monkeypatch):
    daemon_cmd.record_server_state(999, "127.0.0.1", 8899)
    monkeypatch.setattr(daemon_cmd, "_pid_alive", lambda pid: True)
    started = []
    monkeypatch.setattr(daemon_cmd.stop, "callback", lambda: None)
    monkeypatch.setattr(
        daemon_cmd.start, "callback", lambda **params: started.append(params)
    )

    result = CliRunner().invoke(daemon_cmd.restart)

    assert result.exit_code == 0
    assert started[0]["host"] == "127.0.0.1"
    assert started[0]["port"] == 8899


def test_cleanup_waits_for_in_progress_registration(state_dir, monkeypatch):
    daemon_cmd.record_server_state(999, "127.0.0.1", 8899)
    monkeypatch.setattr(daemon_cmd, "_pid_alive", lambda pid: False)
    write_started, release_write, cleared = (
        threading.Event(),
        threading.Event(),
        threading.Event(),
    )
    write_json = daemon_cmd.secure_write_json

    def blocked_write(path, value):
        write_started.set()
        assert release_write.wait(5)
        write_json(path, value)

    def clear_old():
        daemon_cmd.clear_server_state(999)
        cleared.set()

    monkeypatch.setattr(daemon_cmd, "secure_write_json", blocked_write)
    writer = threading.Thread(
        target=daemon_cmd.record_server_state, args=(1234, "127.0.0.1", 8900)
    )
    cleanup = threading.Thread(target=clear_old)
    writer.start()
    try:
        assert write_started.wait(5)
        cleanup.start()
        assert not cleared.wait(0.05)
    finally:
        release_write.set()
        writer.join(5)
        if cleanup.ident is not None:
            cleanup.join(5)

    assert not writer.is_alive()
    assert not cleanup.is_alive()
    assert daemon_cmd._read_state()["pid"] == 1234
    assert (state_dir / "server.pid").read_text() == "1234"


_OPTIONS = {"engine": "ollama", "model": "qwen3:8b", "agent": "orchestrator"}


def _claim_and_serve(options: dict[str, str]) -> None:
    daemon_cmd.claim_server_state(4321, "127.0.0.1", 0, **options)
    daemon_cmd.record_server_state(4321, "127.0.0.1", 8899)


def _restart_command(monkeypatch) -> list[str]:
    """Run ``alp restart`` and return the command line of the new server."""
    alive = {4321}
    commands: list[list[str]] = []

    def spawn(command, **kwargs):
        commands.append(command)
        alive.add(5555)
        return SimpleNamespace(pid=5555)

    monkeypatch.setattr(daemon_cmd, "_registered_pid_alive", alive.__contains__)
    monkeypatch.setattr(
        daemon_cmd, "terminate_process", lambda pid, **kwargs: alive.discard(pid)
    )
    monkeypatch.setattr(daemon_cmd, "_LOG_FILE", daemon_cmd._PID_FILE.parent / "log")
    monkeypatch.setattr(daemon_cmd, "subprocess", MagicMock(Popen=spawn))
    monkeypatch.setattr("alp.cli.gui_cmd.stop_frontend", lambda: None)
    result = CliRunner().invoke(daemon_cmd.restart, [])
    assert result.exit_code == 0, result.output
    return commands[0]


def test_restart_repeats_the_options_of_the_running_server(state_dir, monkeypatch):
    """Regression: it kept the address but dropped engine, model and agent."""
    _claim_and_serve(_OPTIONS)

    command = _restart_command(monkeypatch)

    assert command[command.index("serve") + 1 :] == [
        *("--host", "127.0.0.1", "--port", "8899"),
        *("--engine", "ollama", "--model", "qwen3:8b", "--agent", "orchestrator"),
    ]
    # The next restart, even before the new server registers, knows them too.
    assert daemon_cmd._read_state()["options"] == _OPTIONS


def test_restart_adds_no_option_that_was_not_given(state_dir, monkeypatch):
    _claim_and_serve({})
    assert "options" not in daemon_cmd._read_state()
    assert "--model" not in _restart_command(monkeypatch)


@pytest.mark.parametrize(
    "options", [["--model", "x"], {"model": 1}, {"model": ""}, {"config": "x"}]
)
def test_invalid_options_are_ignored(state_dir, options):
    (state_dir / "server.json").write_text(
        json.dumps({"pid": 999, "host": "h", "port": 1, "options": options})
    )
    assert daemon_cmd._read_state() == {}

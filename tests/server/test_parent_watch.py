"""The server the desktop app starts ends with the app, even after a crash."""

from __future__ import annotations

import importlib
import os
import subprocess
import sys
from collections.abc import Callable, Iterator

import pytest
from click.testing import CliRunner

from alp.server import parent_watch

# Stands in for `alp serve`: it shuts down cleanly on SIGTERM, as uvicorn does.
SERVER = """
import signal, sys, threading
from alp.server.parent_watch import exit_with_parent

stop = threading.Event()
signal.signal(signal.SIGTERM, lambda *_: stop.set())
exit_with_parent()
print("up", flush=True)
while not stop.wait(0.05):
    pass
print("clean shutdown", flush=True)
"""

# A shutdown that hangs: SIGTERM has no effect.
STUCK_SERVER = """
import signal, time
from alp.server import parent_watch

parent_watch.SHUTDOWN_GRACE = 0.2
signal.signal(signal.SIGTERM, lambda *_: None)
parent_watch.exit_with_parent()
print("up", flush=True)
while True:
    time.sleep(0.05)
"""

# What a program started by the server finds: no request, and an empty input.
SERVER_WITH_A_TOOL = """
import subprocess, sys
from alp.server.parent_watch import exit_with_parent

exit_with_parent()
tool = "import os, sys; print(os.environ.get('ALP_EXIT_WITH_PARENT'), sys.stdin.read())"
subprocess.run([sys.executable, "-c", tool], timeout=20, check=True)
print("up", flush=True)
"""

Start = Callable[..., subprocess.Popen[str]]


@pytest.fixture
def start() -> Iterator[Start]:
    """Start a child the way the desktop app does: its input is a pipe we hold."""
    children: list[subprocess.Popen[str]] = []

    def start_child(code: str, flag: str | None = "1") -> subprocess.Popen[str]:
        env = {k: v for k, v in os.environ.items() if k != "ALP_EXIT_WITH_PARENT"}
        if flag is not None:
            env["ALP_EXIT_WITH_PARENT"] = flag
        child = subprocess.Popen(
            [sys.executable, "-c", code],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            env=env,
            text=True,
        )
        children.append(child)
        return child

    yield start_child
    for child in children:
        child.kill()
        child.communicate()


def test_the_server_shuts_down_cleanly_when_the_pipe_closes(start: Start) -> None:
    server = start(SERVER)
    assert server.stdout.readline() == "up\n"
    with pytest.raises(subprocess.TimeoutExpired):
        server.wait(timeout=0.5)  # It runs for as long as the pipe is open.

    server.stdin.close()
    assert server.wait(timeout=20) == 0
    assert server.stdout.read() == "clean shutdown\n"


def test_a_shutdown_that_hangs_still_ends_the_server(start: Start) -> None:
    server = start(STUCK_SERVER)
    assert server.stdout.readline() == "up\n"
    server.stdin.close()
    assert server.wait(timeout=20) == 1


@pytest.mark.parametrize("flag", [None, "", "0"])
def test_a_server_nobody_asked_ignores_its_input(
    start: Start, flag: str | None
) -> None:
    server = start(SERVER, flag)
    assert server.stdout.readline() == "up\n"
    server.stdin.close()
    with pytest.raises(subprocess.TimeoutExpired):
        server.wait(timeout=0.5)


def test_programs_the_server_starts_get_neither_pipe_nor_request(start: Start) -> None:
    server = start(SERVER_WITH_A_TOOL)
    assert server.stdout.readline() == "None \n"
    assert server.stdout.readline() == "up\n"


def test_alp_serve_watches_before_it_loads_anything(monkeypatch, tmp_path) -> None:
    pytest.importorskip("fastapi")
    pytest.importorskip("uvicorn")
    # `alp.cli` exports the command under the same name as its module.
    serve = importlib.import_module("alp.cli.serve")
    monkeypatch.setenv("ALP_HOME", str(tmp_path))
    steps: list[str] = []
    monkeypatch.setattr(parent_watch, "exit_with_parent", lambda: steps.append("watch"))

    def stop_here() -> None:
        steps.append("credentials")
        raise SystemExit(0)

    monkeypatch.setattr(serve, "inject_credentials", stop_here)
    CliRunner().invoke(serve.serve, [])
    assert steps == ["watch", "credentials"]

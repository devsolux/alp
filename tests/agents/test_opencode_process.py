"""The lifetime of the ``opencode serve`` process that OpenCodeAgent starts.

A fake ``opencode`` stands in for the binary. Like the npm package, it is a
small script that starts the real server as its child.
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from alp.agents import opencode
from alp.core.run_context import RunContext, use_run

pytestmark = pytest.mark.skipif(os.name != "posix", reason="runs a shell script")

_SERVER = """
import json, os, sys, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

here = Path(__file__).parent
mode = (here / "mode").read_text()
(here / "config").write_text(os.environ["OPENCODE_CONFIG"])
with (here / "pids").open("a") as pids:
    pids.write(f"{os.getpid()} {os.getppid()} ")
if mode == "exits":
    sys.exit("no such option")
if mode == "silent":
    time.sleep(600)


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length", "0")))
        if self.path.endswith("/message"):
            (here / "asked").touch()
            if mode == "hangs":
                time.sleep(600)
            if mode == "noisy":
                print("x" * 1_000_000, flush=True)
        self.answer({"id": "ses_1", "parts": [{"type": "text", "text": "Done."}]})

    def do_GET(self):
        self.answer([])

    def answer(self, data):
        body = json.dumps(data).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
print(f"server listening on http://127.0.0.1:{server.server_port}", flush=True)
server.serve_forever()
"""


class _Opencode:
    """A fake installation, and what became of the processes it started."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        (folder / "server.py").write_text(_SERVER)
        self.binary = folder / "opencode"
        self.binary.write_text(
            f'#!/bin/sh\n"{sys.executable}" "{folder}/server.py" "$@" &\nwait\n'
        )
        self.binary.chmod(0o755)

    def agent(self, mode: str) -> opencode.OpenCodeAgent:
        (self.folder / "mode").write_text(mode)
        return opencode.OpenCodeAgent(
            SimpleNamespace(_host="http://engine.invalid"),
            "local-model",
            workspace=str(self.folder),
            opencode_bin=str(self.binary),
        )

    def pids(self) -> list[int]:
        return [int(pid) for pid in (self.folder / "pids").read_text().split()]

    def start(self, *args, **kwargs) -> subprocess.Popen:
        """Start the process and return once the server in it runs."""
        process = subprocess.Popen(*args, **kwargs)
        deadline = time.monotonic() + 60
        while not (self.folder / "pids").exists() or not self.pids():
            assert time.monotonic() < deadline
            time.sleep(0.01)
        return process

    def assert_nothing_is_left(self) -> None:
        pids = self.pids()
        assert len(pids) == 2
        deadline = time.monotonic() + 5
        while alive := [pid for pid in pids if _is_alive(pid)]:
            assert time.monotonic() < deadline, f"still running: {alive}"
            time.sleep(0.02)
        assert not Path((self.folder / "config").read_text()).parent.exists()


def _is_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


@pytest.fixture
def installed(tmp_path):
    fake = _Opencode(tmp_path)
    yield fake
    if (tmp_path / "pids").exists():
        for pid in fake.pids():
            if _is_alive(pid):
                os.kill(pid, 9)


@pytest.mark.parametrize("mode", ["answers", "noisy"])
def test_a_finished_run_leaves_no_process(installed, mode):
    """``noisy`` prints more than a pipe holds before it answers."""
    agent = installed.agent(mode)
    agent._timeout = 20

    result = agent.run("Task")

    assert result.content == "Done."
    installed.assert_nothing_is_left()


def test_every_run_starts_its_own_server(installed):
    agent = installed.agent("answers")
    assert [agent.run("One").content, agent.run("Two").content] == ["Done."] * 2
    assert len(set(installed.pids())) == 4


def test_an_exception_leaves_no_process(installed, monkeypatch):
    def interrupt(parts):
        raise KeyboardInterrupt

    monkeypatch.setattr(opencode, "_extract_text", interrupt)

    with pytest.raises(KeyboardInterrupt):
        installed.agent("answers").run("Task")

    installed.assert_nothing_is_left()


def test_a_cancelled_run_ends_the_server_at_once(installed):
    run = RunContext()

    def cancel_once_asked() -> None:
        while not (installed.folder / "asked").exists():
            time.sleep(0.01)
        run.cancel("disconnected")

    canceller = threading.Thread(target=cancel_once_asked, daemon=True)
    canceller.start()
    started = time.monotonic()
    with use_run(run):
        result = installed.agent("hangs").run("Task")

    assert time.monotonic() - started < 30
    assert result.metadata["cancelled"] is True
    installed.assert_nothing_is_left()


def test_a_silent_server_does_not_hold_up_the_run(installed, monkeypatch):
    # The short limit counts from here, however slowly the process starts.
    monkeypatch.setattr(opencode, "_STARTUP_TIMEOUT", 0.5)
    monkeypatch.setattr(
        opencode,
        "subprocess",
        SimpleNamespace(**{**vars(subprocess), "Popen": installed.start}),
    )

    result = installed.agent("silent").run("Task")

    assert result.metadata["error"] is True
    assert "did not report a listening URL" in result.content
    installed.assert_nothing_is_left()


def test_a_server_that_does_not_start_leaves_no_config(installed):
    result = installed.agent("exits").run("Task")

    assert result.metadata["error"] is True
    assert "exited during startup" in result.content
    installed.assert_nothing_is_left()

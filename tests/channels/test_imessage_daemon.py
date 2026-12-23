"""Tests for iMessage AppleScript daemon."""

from __future__ import annotations

import os
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from alp.channels import imessage_daemon

CHAT = "+15551234567"


def _create_fake_chat_db(db_path: Path) -> None:
    conn = sqlite3.connect(str(db_path))
    conn.executescript("""
        CREATE TABLE handle (ROWID INTEGER PRIMARY KEY, id TEXT);
        CREATE TABLE chat (
            ROWID INTEGER PRIMARY KEY,
            chat_identifier TEXT, display_name TEXT
        );
        CREATE TABLE chat_message_join (
            chat_id INTEGER, message_id INTEGER
        );
        CREATE TABLE message (
            ROWID INTEGER PRIMARY KEY, text TEXT,
            handle_id INTEGER, date INTEGER, is_from_me INTEGER
        );
    """)
    conn.execute("INSERT INTO handle VALUES (1, '+15551234567')")
    conn.execute("INSERT INTO chat VALUES (1, '+15551234567', 'Test Chat')")
    conn.execute("INSERT INTO chat_message_join VALUES (1, 1)")
    conn.execute(
        "INSERT INTO message VALUES (1, 'Hello agent', 1, 700000000000000000, 0)"
    )
    conn.commit()
    conn.close()


def test_poll_new_messages(tmp_path: Path) -> None:
    from alp.channels.imessage_daemon import poll_new_messages

    db_path = tmp_path / "chat.db"
    _create_fake_chat_db(db_path)
    messages = poll_new_messages(
        db_path=str(db_path),
        last_rowid=0,
        chat_identifier="+15551234567",
    )
    assert len(messages) == 1
    assert messages[0]["text"] == "Hello agent"
    assert messages[0]["rowid"] == 1


def test_poll_skips_old_messages(tmp_path: Path) -> None:
    from alp.channels.imessage_daemon import poll_new_messages

    db_path = tmp_path / "chat.db"
    _create_fake_chat_db(db_path)
    messages = poll_new_messages(
        db_path=str(db_path),
        last_rowid=1,
        chat_identifier="+15551234567",
    )
    assert len(messages) == 0


def test_poll_filters_by_chat(tmp_path: Path) -> None:
    from alp.channels.imessage_daemon import poll_new_messages

    db_path = tmp_path / "chat.db"
    _create_fake_chat_db(db_path)
    messages = poll_new_messages(
        db_path=str(db_path),
        last_rowid=0,
        chat_identifier="+15559999999",
    )
    assert len(messages) == 0


def test_poll_skips_own_messages(tmp_path: Path) -> None:
    from alp.channels.imessage_daemon import poll_new_messages

    db_path = tmp_path / "chat.db"
    conn = sqlite3.connect(str(db_path))
    conn.executescript("""
        CREATE TABLE handle (ROWID INTEGER PRIMARY KEY, id TEXT);
        CREATE TABLE chat (
            ROWID INTEGER PRIMARY KEY,
            chat_identifier TEXT, display_name TEXT
        );
        CREATE TABLE chat_message_join (
            chat_id INTEGER, message_id INTEGER
        );
        CREATE TABLE message (
            ROWID INTEGER PRIMARY KEY, text TEXT,
            handle_id INTEGER, date INTEGER, is_from_me INTEGER
        );
    """)
    conn.execute("INSERT INTO handle VALUES (1, '+15551234567')")
    conn.execute("INSERT INTO chat VALUES (1, '+15551234567', 'Test')")
    conn.execute("INSERT INTO chat_message_join VALUES (1, 1)")
    conn.execute(
        "INSERT INTO message VALUES (1, 'My own msg', 1, 700000000000000000, 1)"
    )
    conn.commit()
    conn.close()
    messages = poll_new_messages(
        db_path=str(db_path),
        last_rowid=0,
        chat_identifier="+15551234567",
    )
    assert len(messages) == 0


# ---------------------------------------------------------------------------
# send_imessage
# ---------------------------------------------------------------------------


@pytest.fixture
def osascript(monkeypatch):
    """Record the osascript command line instead of running it."""
    calls: list[list[str]] = []
    result = SimpleNamespace(returncode=0, stderr="")

    def run(args, **_kwargs):
        calls.append(args)
        return result

    monkeypatch.setattr(imessage_daemon.subprocess, "run", run)
    return SimpleNamespace(calls=calls, result=result)


def test_recipient_and_text_are_arguments_not_script(osascript) -> None:
    text = 'Say "hi" \\ \nend tell\ndo shell script "touch /tmp/pwned"'

    assert imessage_daemon.send_imessage(CHAT, text) is True

    ((program, flag, script, *arguments),) = osascript.calls
    assert (program, flag) == ("osascript", "-e")
    assert arguments == [CHAT, text]
    assert CHAT not in script
    assert "do shell script" not in script


@pytest.mark.parametrize(
    "recipient",
    [
        'x" of targetService\nend tell\ndo shell script "touch /tmp/pwned"',
        "-e",
        "-i@example.com",
        "chat831234567890",
        "Mom",
        "",
    ],
)
def test_only_a_phone_number_or_email_address_is_a_recipient(
    osascript, recipient
) -> None:
    assert imessage_daemon.send_imessage(recipient, "hello") is False
    assert osascript.calls == []


@pytest.mark.parametrize(
    ("chat_identifier", "recipient"),
    [
        (CHAT, CHAT),
        ("+1 (555) 123-4567", CHAT),
        ("262966", "262966"),
        ("first.last+tag@example.co.uk", "first.last+tag@example.co.uk"),
    ],
)
def test_chat_identifiers_of_one_person_are_recipients(
    osascript, chat_identifier, recipient
) -> None:
    assert imessage_daemon.send_imessage(chat_identifier, "hello") is True
    assert osascript.calls[0][3] == recipient


def test_a_failed_send_is_reported(osascript) -> None:
    osascript.result.returncode = 1
    assert imessage_daemon.send_imessage(CHAT, "hello") is False


@pytest.mark.skipif(sys.platform != "darwin", reason="needs osascript")
def test_osascript_hands_the_arguments_over_unchanged() -> None:
    """The argument passing send_imessage relies on, without Messages."""
    text = '-e "quoted" \\ back\nsecond line'
    result = subprocess.run(
        [
            "osascript",
            "-e",
            "on run argv\n"
            "return (item 1 of argv) & linefeed & (item 2 of argv)\n"
            "end run",
            CHAT,
            text,
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    assert result.stdout == f"{CHAT}\n{text}\n"


# ---------------------------------------------------------------------------
# Running and stopping
# ---------------------------------------------------------------------------


@pytest.fixture
def daemon_env(tmp_path, monkeypatch):
    """A fake chat.db, a private PID file and no real signals or sends."""
    db_path = tmp_path / "chat.db"
    _create_fake_chat_db(db_path)
    pid_file = tmp_path / "imessage-agent.pid"
    signals: list[tuple[int, int]] = []
    sent: list[tuple[str, str]] = []

    def kill(pid: int, signum: int) -> None:
        # 4242 plays a daemon process that is alive.
        if signum != 0:
            signals.append((pid, signum))
        elif pid not in (4242, os.getpid()):
            raise ProcessLookupError

    monkeypatch.setattr(imessage_daemon, "_PID_FILE", str(pid_file))
    monkeypatch.setattr(imessage_daemon, "_DEFAULT_DB_PATH", str(db_path))
    monkeypatch.setattr(imessage_daemon, "_POLL_INTERVAL", 0.01)
    monkeypatch.setattr(imessage_daemon, "_in_process", None)
    monkeypatch.setattr(imessage_daemon.os, "kill", kill)
    monkeypatch.setattr(
        imessage_daemon,
        "send_imessage",
        lambda chat, text: sent.append((chat, text)) or True,
    )
    yield SimpleNamespace(db=db_path, pid_file=pid_file, signals=signals, sent=sent)
    daemon = imessage_daemon._in_process
    if daemon is not None:
        daemon.stop.set()
        daemon.thread.join(timeout=5)


def _receive(db_path: Path, rowid: int, text: str) -> None:
    conn = sqlite3.connect(str(db_path))
    conn.execute("INSERT INTO chat_message_join VALUES (1, ?)", (rowid,))
    conn.execute("INSERT INTO message VALUES (?, ?, 1, 0, 0)", (rowid, text))
    conn.commit()
    conn.close()


def _wait_until(condition, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.01)
    return condition()


def test_in_process_daemon_answers_and_stops_without_signals(daemon_env) -> None:
    """Regression: the thread crashed on signal.signal, and stopping it sent
    SIGTERM to the server, whose own PID it had recorded."""
    assert imessage_daemon.start_in_process(
        chat_identifier=CHAT, handler=lambda text: f"answer to {text}"
    )
    assert imessage_daemon.is_running()
    assert not daemon_env.pid_file.exists()

    _receive(daemon_env.db, 2, "ping")
    assert _wait_until(lambda: daemon_env.sent == [(CHAT, "answer to ping")])

    daemon = imessage_daemon._in_process
    assert imessage_daemon.stop_daemon(CHAT) is True
    daemon.thread.join(timeout=5)
    assert not daemon.thread.is_alive()
    assert not imessage_daemon.is_running()
    assert daemon_env.signals == []


def test_stopping_another_chat_keeps_the_in_process_daemon(daemon_env) -> None:
    imessage_daemon.start_in_process(chat_identifier=CHAT, handler=str)
    assert imessage_daemon.start_in_process(chat_identifier="b@c.d", handler=str) is (
        False
    )
    assert imessage_daemon.stop_daemon("b@c.d") is False
    assert imessage_daemon.is_running()


def test_an_answer_finished_after_the_stop_is_not_sent(daemon_env) -> None:
    started, finish = threading.Event(), threading.Event()

    def handler(_text: str) -> str:
        started.set()
        finish.wait(5)
        return "too late"

    imessage_daemon.start_in_process(chat_identifier=CHAT, handler=handler)
    _receive(daemon_env.db, 2, "ping")
    assert started.wait(5)
    daemon = imessage_daemon._in_process
    imessage_daemon.stop_daemon()
    finish.set()
    daemon.thread.join(timeout=5)
    assert daemon_env.sent == []


def test_a_pid_file_naming_this_process_is_stale(daemon_env) -> None:
    daemon_env.pid_file.write_text(str(os.getpid()))
    assert imessage_daemon.is_running() is False
    daemon_env.pid_file.write_text(str(os.getpid()))
    assert imessage_daemon.stop_daemon() is False
    assert daemon_env.signals == []
    assert not daemon_env.pid_file.exists()


def test_a_daemon_process_is_stopped_with_sigterm(daemon_env) -> None:
    daemon_env.pid_file.write_text("4242")
    assert imessage_daemon.is_running() is True
    assert imessage_daemon.stop_daemon() is True
    assert daemon_env.signals == [(4242, signal.SIGTERM)]
    assert not daemon_env.pid_file.exists()


def test_run_daemon_records_its_pid_and_restores_the_signal_handlers(
    daemon_env,
) -> None:
    before = signal.getsignal(signal.SIGTERM)
    seen: list[str] = []

    def handler(_text: str) -> str:
        seen.append(daemon_env.pid_file.read_text())
        assert signal.getsignal(signal.SIGTERM) is not before
        signal.raise_signal(signal.SIGTERM)
        return "answer"

    timer = threading.Timer(0.05, _receive, (daemon_env.db, 2, "ping"))
    timer.start()
    imessage_daemon.run_daemon(
        chat_identifier=CHAT,
        db_path=str(daemon_env.db),
        handler=handler,
        poll_interval=0.01,
    )

    assert seen == [str(os.getpid())]
    assert signal.getsignal(signal.SIGTERM) is before
    assert not daemon_env.pid_file.exists()


def test_an_unreadable_database_is_an_error(daemon_env, tmp_path) -> None:
    """Regression: the daemon ran on from ROWID 0 and answered nothing."""
    missing = str(tmp_path / "missing.db")
    with pytest.raises(RuntimeError, match="Full Disk Access"):
        imessage_daemon.run_daemon(chat_identifier=CHAT, db_path=missing)
    assert not daemon_env.pid_file.exists()


def test_a_locked_database_does_not_end_the_daemon(daemon_env, monkeypatch) -> None:
    poll = imessage_daemon.poll_new_messages
    failures = iter([sqlite3.OperationalError("database is locked")])

    def flaky(**kwargs):
        for error in failures:
            raise error
        return poll(**kwargs)

    monkeypatch.setattr(imessage_daemon, "poll_new_messages", flaky)
    imessage_daemon.start_in_process(chat_identifier=CHAT, handler=str.upper)
    _receive(daemon_env.db, 2, "ping")
    assert _wait_until(lambda: daemon_env.sent == [(CHAT, "PING")])

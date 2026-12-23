"""iMessage daemon — polls chat.db and routes to DeepResearchAgent.

Monitors a designated iMessage conversation for new messages, routes
them to the agent, and sends responses back via AppleScript.

The daemon runs in one of two ways: as its own process
(``alp channels imessage-start``), recorded in a PID file and stopped with
SIGTERM, or as a thread of the API server (an iMessage binding made in the web
UI), stopped with an event. The PID file only ever names a daemon process,
never the server.

Requires macOS with Full Disk Access for chat.db reading and
Accessibility permission for AppleScript Messages control.
"""

from __future__ import annotations

import logging
import os
import re
import signal
import sqlite3
import subprocess
import threading
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from alp.core.paths import get_config_dir

logger = logging.getLogger(__name__)

_DEFAULT_DB_PATH = str(Path.home() / "Library" / "Messages" / "chat.db")
_POLL_INTERVAL = 5
_PID_FILE = str(get_config_dir() / "imessage-agent.pid")

# The recipient and the text are arguments, never part of the script source:
# quoted into it, a crafted recipient ran its own AppleScript.
_SEND_SCRIPT = """\
on run argv
  set recipient to item 1 of argv
  set messageText to item 2 of argv
  tell application "Messages"
    set targetService to 1st account whose service type = iMessage
    set targetBuddy to participant recipient of targetService
    send messageText to targetBuddy
  end tell
end run"""

_PHONE_FORMATTING = re.compile(r"[\s().-]")
_PHONE_NUMBER = re.compile(r"\+?[0-9]{3,15}")
_EMAIL_ADDRESS = re.compile(r"[A-Za-z0-9_+][A-Za-z0-9._%+'-]*@[A-Za-z0-9.-]+")


def poll_new_messages(
    *,
    db_path: str = _DEFAULT_DB_PATH,
    last_rowid: int = 0,
    chat_identifier: str = "",
) -> list[dict[str, Any]]:
    """Return new incoming messages since last_rowid."""
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
    except sqlite3.OperationalError:
        return []

    try:
        rows = conn.execute(
            "SELECT m.ROWID as rowid, m.text, m.date, "
            "c.chat_identifier "
            "FROM message m "
            "JOIN chat_message_join cmj "
            "ON cmj.message_id = m.ROWID "
            "JOIN chat c ON c.ROWID = cmj.chat_id "
            "WHERE m.ROWID > ? AND m.is_from_me = 0 "
            "AND m.text IS NOT NULL "
            "AND c.chat_identifier = ? "
            "ORDER BY m.ROWID ASC",
            (last_rowid, chat_identifier),
        ).fetchall()
        return [dict(row) for row in rows]
    finally:
        conn.close()


def imessage_recipient(value: str) -> str:
    """*value* as a phone number or an email address, or ``""`` when it is neither.

    Formatting is dropped from a phone number. Group chats (``chat123...``)
    are refused: Messages looks the recipient up as one participant.
    """
    handle = value.strip()
    if _EMAIL_ADDRESS.fullmatch(handle):
        return handle
    number = _PHONE_FORMATTING.sub("", handle)
    return number if _PHONE_NUMBER.fullmatch(number) else ""


def send_imessage(chat_identifier: str, message: str) -> bool:
    """Send an iMessage via AppleScript. Returns True when Messages took it.

    ``chat_identifier`` is the recipient handle:
      - phone number in E.164 format (e.g. ``+15551234567``)
      - or email address registered with iMessage

    Internally addresses the recipient via the iMessage service's
    ``participant`` lookup — the previous ``chat id "..."`` form
    expected an internal chat handle (e.g. ``iMessage;-;+1555...``)
    and silently failed on raw phone numbers, returning success while
    no message was actually sent.
    """
    recipient = imessage_recipient(chat_identifier)
    if not recipient:
        logger.error(
            "iMessage not sent: the recipient is not a phone number or email address"
        )
        return False
    try:
        result = subprocess.run(
            ["osascript", "-e", _SEND_SCRIPT, recipient, message],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (subprocess.TimeoutExpired, OSError, ValueError):
        # ValueError: the text contains a NUL, which no argument can carry.
        logger.error("Failed to invoke osascript for iMessage send")
        return False

    if result.returncode != 0:
        logger.error(
            "AppleScript iMessage send failed (rc=%s): %s",
            result.returncode,
            (result.stderr or "").strip(),
        )
        return False
    return True


def _poll_loop(
    *,
    chat_identifier: str,
    db_path: str,
    last_rowid: int,
    handler: Any,
    poll_interval: float,
    max_iterations: int,
    stop: threading.Event,
) -> None:
    """Answer messages after *last_rowid* until *stop* is set.

    A *max_iterations* above 0 ends it after that many polls.
    """
    logger.info(
        "iMessage daemon started — monitoring %s from ROWID %d",
        chat_identifier,
        last_rowid,
    )

    iterations = 0
    while not stop.is_set():
        try:
            messages = poll_new_messages(
                db_path=db_path,
                last_rowid=last_rowid,
                chat_identifier=chat_identifier,
            )
        except sqlite3.Error as exc:
            # Messages writes to this database: it can be locked for a moment.
            logger.warning("Could not read new iMessages: %s", exc)
            messages = []

        for msg in messages:
            if stop.is_set():
                break
            last_rowid = msg["rowid"]
            text = msg["text"]
            logger.info("iMessage received (%d chars)", len(text))

            if handler is not None:
                try:
                    response = handler(text)
                    # An answer that was still being written when the daemon
                    # was stopped is not sent.
                    if response and not stop.is_set():
                        send_imessage(chat_identifier, response)
                except Exception:
                    logger.exception(
                        "Handler failed for message %d",
                        msg["rowid"],
                    )

        iterations += 1
        if max_iterations and iterations >= max_iterations:
            break
        stop.wait(poll_interval)

    logger.info("iMessage daemon stopped")


def run_daemon(
    *,
    chat_identifier: str,
    db_path: str = _DEFAULT_DB_PATH,
    handler: Any = None,
    poll_interval: float = _POLL_INTERVAL,
    max_iterations: int = 0,
) -> None:
    """Run the iMessage polling daemon as this process (blocking).

    Records this process in the PID file, so call it only from a process that
    :func:`stop_daemon` may end. The API server uses :func:`start_in_process`.
    Raises RuntimeError when the Messages database cannot be read.
    """
    last_rowid = _get_max_rowid(db_path)
    stop = threading.Event()
    pid_path = Path(_PID_FILE)
    pid_path.parent.mkdir(parents=True, exist_ok=True)
    pid_path.write_text(str(os.getpid()))

    previous: dict[int, Any] = {}
    # Python allows signal handlers only on the main thread.
    if threading.current_thread() is threading.main_thread():
        for signum in (signal.SIGTERM, signal.SIGINT):
            previous[signum] = signal.signal(signum, lambda *_: stop.set())
    try:
        _poll_loop(
            chat_identifier=chat_identifier,
            db_path=db_path,
            last_rowid=last_rowid,
            handler=handler,
            poll_interval=poll_interval,
            max_iterations=max_iterations,
            stop=stop,
        )
    finally:
        for signum, old in previous.items():
            signal.signal(signum, old)
        # A daemon started since this one was stopped owns the file by now.
        if _read_pid() == os.getpid():
            pid_path.unlink(missing_ok=True)


@dataclass(frozen=True, slots=True)
class _InProcessDaemon:
    chat_identifier: str
    thread: threading.Thread
    stop: threading.Event


_in_process: _InProcessDaemon | None = None
_in_process_lock = threading.Lock()


def _in_process_running() -> bool:
    daemon = _in_process
    return daemon is not None and daemon.thread.is_alive() and not daemon.stop.is_set()


def start_in_process(*, chat_identifier: str, handler: Callable[[str], str]) -> bool:
    """Run the daemon in a thread of this process (the API server).

    Returns False when a daemon is already running. Stop it with
    :func:`stop_daemon`; no PID file is written and no signal is involved.
    Raises RuntimeError when the Messages database cannot be read.
    """
    global _in_process
    with _in_process_lock:
        if is_running():
            return False
        stop = threading.Event()
        thread = threading.Thread(
            target=_poll_loop,
            kwargs={
                "chat_identifier": chat_identifier,
                "db_path": _DEFAULT_DB_PATH,
                "last_rowid": _get_max_rowid(_DEFAULT_DB_PATH),
                "handler": handler,
                "poll_interval": _POLL_INTERVAL,
                "max_iterations": 0,
                "stop": stop,
            },
            name="imessage-daemon",
            daemon=True,
        )
        thread.start()
        _in_process = _InProcessDaemon(chat_identifier, thread, stop)
        return True


def _get_max_rowid(db_path: str) -> int:
    """Get the current max ROWID from chat.db.

    Raises RuntimeError when the database cannot be read: polling on from 0
    would answer the whole history as soon as access is granted.
    """
    try:
        with closing(sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)) as conn:
            row = conn.execute("SELECT MAX(ROWID) FROM message").fetchone()
    except sqlite3.Error as exc:
        raise RuntimeError(
            f"Cannot read the Messages database {db_path} ({exc}). Give the app "
            "that runs ALP Full Disk Access in System Settings, then try again."
        ) from exc
    return row[0] or 0


def _read_pid() -> int | None:
    """The process ID in the PID file, or None without a usable one."""
    try:
        return int(Path(_PID_FILE).read_text().strip())
    except (OSError, ValueError):
        return None


def _daemon_pid() -> int | None:
    """The daemon process in the PID file, or None (a stale file is removed).

    This process is never the daemon to signal: the server would stop itself.
    """
    pid = _read_pid()
    if pid is not None and pid > 0 and pid != os.getpid():
        try:
            os.kill(pid, 0)
            return pid
        except OSError:
            pass
    Path(_PID_FILE).unlink(missing_ok=True)
    return None


def is_running() -> bool:
    """Check if a daemon is running, as a process or in this one."""
    return _in_process_running() or _daemon_pid() is not None


def stop_daemon(chat_identifier: str = "") -> bool:
    """Stop the running daemon. Returns True if one was stopped.

    With *chat_identifier*, a daemon in this process that monitors another
    chat keeps running.
    """
    daemon = _in_process
    if daemon is not None and _in_process_running():
        if chat_identifier and daemon.chat_identifier != chat_identifier:
            return False
        daemon.stop.set()
        return True
    pid = _daemon_pid()
    if pid is None:
        return False
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        return False
    finally:
        Path(_PID_FILE).unlink(missing_ok=True)
    return True

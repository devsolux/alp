"""Tests for the shared Apple connector plumbing (``alp.connectors._apple``)."""

from __future__ import annotations

import json
import sqlite3
import subprocess
from datetime import UTC, date, datetime
from types import SimpleNamespace

import pytest

from alp.connectors import (
    _apple,
    apple_calendar,
    apple_mail,
    apple_music,
    apple_notes,
    apple_reminders,
)
from tests.connectors.apple_fakes import (
    compile_errors,
    needs_osacompile,
    new_york_zone,
)


@pytest.fixture
def new_york_time(monkeypatch):
    yield from new_york_zone(monkeypatch)


_SCRIPT_MODULES = [
    apple_reminders,
    apple_mail,
    apple_calendar,
    apple_notes,
    apple_music,
]


@pytest.fixture
def mac(monkeypatch):
    monkeypatch.setattr(_apple, "is_macos", lambda: True)


def _completed(returncode=0, stdout="", stderr=""):
    return SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)


def test_run_jxa_passes_values_as_one_json_argument(mac, monkeypatch):
    seen = {}

    def fake_run(args, **kwargs):
        seen["args"] = args
        seen["kwargs"] = kwargs
        return _completed(stdout='{"ok": true}\n')

    monkeypatch.setattr(_apple.subprocess, "run", fake_run)
    script = "function run(argv) { return argv[0]; }"
    payload = {"title": '"); doShellScript("rm -rf ~'}

    assert _apple.run_jxa(script, payload, app="Reminders", timeout=7) == {"ok": True}
    args = seen["args"]
    assert args[:5] == [_apple.OSASCRIPT, "-l", "JavaScript", "-e", script]
    # The value is data in argv, never part of the script source.
    assert json.loads(args[5]) == payload
    assert args[5].startswith("{")
    assert len(args) == 6
    assert seen["kwargs"]["timeout"] == 7
    assert "shell" not in seen["kwargs"]


@pytest.mark.parametrize(
    "stderr, expected",
    [
        # Localized text (German): only the number decides.
        (
            "execution error: Error: Error: Ein Fehler ist aufgetreten. (-1743)",
            "not allowed to control Mail",
        ),
        ("execution error: Error: AppleEvent timed out. (-1712)", "did not answer"),
        ("execution error: Error: Mail got an error. (-600)", "not running"),
        ("execution error: Error: weird (-10000)", "error -10000"),
        (
            'execution error: Error: ALP:No mailbox is named "X". (-2700)',
            'No mailbox is named "X".',
        ),
    ],
)
def test_run_jxa_maps_osascript_errors(mac, monkeypatch, stderr, expected):
    monkeypatch.setattr(
        _apple.subprocess, "run", lambda *a, **k: _completed(1, "", stderr)
    )
    with pytest.raises(_apple.AppleError) as caught:
        _apple.run_jxa("function run(argv) {}", app="Mail")
    assert expected in str(caught.value)


def test_run_jxa_timeout_and_missing_binary(mac, monkeypatch):
    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired(cmd="osascript", timeout=3)

    monkeypatch.setattr(_apple.subprocess, "run", timeout)
    with pytest.raises(_apple.AppleError, match="did not answer within 3 seconds"):
        _apple.run_jxa("x", app="Notes", timeout=3)

    def missing(*args, **kwargs):
        raise FileNotFoundError(2, "No such file or directory")

    monkeypatch.setattr(_apple.subprocess, "run", missing)
    with pytest.raises(_apple.AppleError, match="Could not run osascript"):
        _apple.run_jxa("x", app="Notes")


def test_run_jxa_rejects_unreadable_output_and_non_macos(mac, monkeypatch):
    monkeypatch.setattr(
        _apple.subprocess, "run", lambda *a, **k: _completed(0, "{oops")
    )
    with pytest.raises(_apple.AppleError, match="could not read"):
        _apple.run_jxa("x", app="Music")
    monkeypatch.setattr(_apple, "is_macos", lambda: False)
    with pytest.raises(_apple.AppleError, match="only available on macOS"):
        _apple.run_jxa("x", app="Music")


def test_open_readonly_missing_and_refused(tmp_path, monkeypatch):
    with pytest.raises(_apple.AppleError, match="was not found"):
        _apple.open_readonly(tmp_path / "missing.db", app="Notes")

    store = tmp_path / "store.db"
    sqlite3.connect(store).close()

    def refuse(*args, **kwargs):
        raise sqlite3.OperationalError("unable to open database file")

    monkeypatch.setattr(_apple.sqlite3, "connect", refuse)
    with pytest.raises(_apple.AppleError, match="Full Disk Access"):
        _apple.open_readonly(store, app="Notes")


def test_open_readonly_is_read_only(tmp_path):
    store = tmp_path / "with space ? and #.db"
    conn = sqlite3.connect(store)
    conn.execute("CREATE TABLE t (x)")
    conn.commit()
    conn.close()
    reader = _apple.open_readonly(store, app="Notes")
    try:
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            reader.execute("INSERT INTO t VALUES (1)")
    finally:
        reader.close()


def test_parse_when_dates_and_times(new_york_time):
    assert _apple.parse_when({"d": "2026-12-10"}, "d") == date(2026, 12, 10)
    # A time without an offset is the computer's local time.
    assert _apple.parse_when({"d": "2026-12-10T09:00"}, "d") == datetime(
        2026, 12, 10, 14, 0, tzinfo=UTC
    )
    assert _apple.parse_when({"d": "2026-12-10T09:00+00:00"}, "d") == datetime(
        2026, 12, 10, 9, 0, tzinfo=UTC
    )
    assert _apple.parse_when({}, "d") is None
    assert _apple.day_start(date(2026, 12, 10)) == datetime(
        2026, 12, 10, 5, 0, tzinfo=UTC
    )
    with pytest.raises(Exception, match="must be a date"):
        _apple.parse_when({"d": "next tuesday"}, "d")


def test_connector_tool_reports_apple_errors_to_the_model():
    owner = SimpleNamespace(connector_id="apple_x", display_name="Apple X")

    def boom():
        raise _apple.AppleError("ALP is not allowed to control X.")

    def broken_store():
        raise sqlite3.DatabaseError("file is not a database")

    failing = _apple.connector_tool(owner, "apple_x_read", "Read.", boom)
    result = failing.execute()
    assert not result.success
    assert result.content == "ALP is not allowed to control X."
    store = _apple.connector_tool(owner, "apple_x_store", "Read.", broken_store)
    assert "could not read its data" in store.execute().content


def test_js_dates_are_utc():
    assert _apple.parse_js_date("2026-12-08T10:00:00.000Z") == datetime(
        2026, 12, 8, 10, 0, tzinfo=UTC
    )
    assert _apple.parse_js_date(None) is None
    assert _apple.parse_js_date("garbage") is None


@pytest.mark.parametrize("module", _SCRIPT_MODULES, ids=lambda m: m.__name__)
def test_scripts_read_values_from_argv_only(module):
    for name, script in module.ALL_SCRIPTS.items():
        assert "function run(argv)" in script, name
        # A script either takes no input or parses the one JSON argument.
        assert script.count("argv") == 1 or "JSON.parse(argv[0])" in script, name


@needs_osacompile
@pytest.mark.parametrize("module", _SCRIPT_MODULES, ids=lambda m: m.__name__)
def test_scripts_compile(module, tmp_path):
    assert compile_errors(module.ALL_SCRIPTS, tmp_path) == {}

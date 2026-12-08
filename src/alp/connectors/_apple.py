"""Shared plumbing for the Apple connectors (macOS only).

* :func:`run_jxa` runs a JavaScript for Automation (JXA) script through
  ``osascript``. Values never become script source: the script reads one JSON
  object from ``run(argv)``, so a reminder titled ``"); doShellScript(...``
  stays data. The JSON object always starts with ``{``, so osascript never
  reads it as an option.
* :func:`open_readonly` opens an Apple app's SQLite store read-only and turns
  a refused open into a message that names the permission to grant.
* :func:`present`, :func:`store_problem` and :func:`app_problem` are the cheap
  local checks behind ``is_connected()`` and ``local_setup_problem()``.
* :func:`connector_tool` builds a :class:`~alp.connectors.agent_tools.ConnectorTool`
  whose handler reports :class:`AppleError` to the model as a tool error.

``alp.connectors.agent_tools`` is imported lazily: the connector modules load
while ``alp.connectors`` is initializing, and that module pulls in
``alp.tools``.
"""

from __future__ import annotations

import functools
import json
import logging
import re
import sqlite3
import subprocess
import sys
from collections.abc import Callable, Mapping
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

OSASCRIPT = "/usr/bin/osascript"
# Agent tools get a 60 s budget (ConnectorTool's default); answer before it.
TOOL_TIMEOUT = 45.0
SYNC_TIMEOUT = 300.0

APPLE_EPOCH = datetime(2001, 1, 1, tzinfo=UTC)

_APP_DIRS = (Path("/System/Applications"), Path("/Applications"))

# osascript ends an error with "(<number>)"; the text before it is localized
# (a German Mac says "Ein Fehler ist aufgetreten."), so only the number counts.
_ERROR_NUMBER = re.compile(r"\((-?\d+)\)\s*$")
# A script reports a message for the model with ``throw new Error("ALP:...")``.
_SCRIPT_MESSAGE = re.compile(r"ALP:(.*?)(?:\s*\(-?\d+\))?\s*$", re.S)

_NOT_AUTHORIZED = -1743
_EVENT_TIMED_OUT = -1712
_NOT_RUNNING = -600
_NO_SUCH_OBJECT = -1728


class AppleError(RuntimeError):
    """An Apple app or store could not be read or changed.

    The message is written for the user and the model; it carries no script
    output beyond what a script reported on purpose.
    """


def is_macos() -> bool:
    return sys.platform == "darwin"


def present(path: Path) -> bool:
    """Return ``path.exists()``, or False where checking raises (one ``stat``).

    Python 3.13 raises :class:`PermissionError` for a folder the user may not
    enter; ``is_connected()`` must answer instead of raising.
    """
    try:
        return path.exists()
    except OSError:
        return False


def app_installed(name: str) -> bool:
    """Return True when ``<name>.app`` is installed (two ``stat`` calls)."""
    return any(present(folder / f"{name}.app") for folder in _APP_DIRS)


def macos_only(display_name: str) -> str:
    return f"{display_name} works only on a Mac."


def app_problem(display_name: str, app: str) -> str | None:
    """Why ALP can't script *app* here (not a Mac, app missing), or None.

    Automation permission can't be checked without running a script: macOS
    asks for it the first time ALP controls the app.
    """
    if not is_macos():
        return macos_only(display_name)
    if not app_installed(app):
        return f"The {app} app is not installed on this Mac."
    return None


# ---------------------------------------------------------------------------
# osascript
# ---------------------------------------------------------------------------


def _error_message(app: str, stderr: str) -> str:
    text = stderr.strip()
    reported = _SCRIPT_MESSAGE.search(text)
    if reported and reported.group(1).strip():
        return reported.group(1).strip()
    match = _ERROR_NUMBER.search(text)
    code = int(match.group(1)) if match else None
    if code == _NOT_AUTHORIZED:
        return (
            f"ALP is not allowed to control {app}. Allow it in System Settings > "
            f"Privacy & Security > Automation (the app that runs ALP > {app}), "
            "then try again."
        )
    if code == _EVENT_TIMED_OUT:
        return f"{app} did not answer in time. Try again when it is idle."
    if code == _NOT_RUNNING:
        return f"{app} is not running."
    if code == _NO_SUCH_OBJECT:
        return f"{app} has no such item."
    if code is not None:
        return f"{app} scripting failed (error {code})."
    return f"{app} scripting failed."


def run_jxa(
    script: str,
    payload: Mapping[str, Any] | None = None,
    *,
    app: str,
    timeout: float = TOOL_TIMEOUT,
) -> Any:
    """Run a JXA *script* with *payload* as ``argv[0]`` and return its JSON.

    The script must define ``function run(argv)``, read its input with
    ``JSON.parse(argv[0])`` and return ``JSON.stringify(...)``. Raises
    :class:`AppleError` when osascript fails, times out or is missing.
    """
    if not is_macos():
        raise AppleError(f"{app} is only available on macOS.")
    argument = json.dumps(dict(payload or {}), ensure_ascii=False)
    try:
        result = subprocess.run(  # noqa: S603 - fixed binary, no shell
            [OSASCRIPT, "-l", "JavaScript", "-e", script, argument],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise AppleError(
            f"{app} did not answer within {int(timeout)} seconds."
        ) from None
    except OSError as exc:
        raise AppleError(f"Could not run osascript for {app}: {exc.strerror}") from None
    if result.returncode != 0:
        message = _error_message(app, result.stderr or "")
        logger.debug("osascript for %s failed: rc=%s", app, result.returncode)
        raise AppleError(message)
    output = (result.stdout or "").strip()
    if not output:
        return None
    try:
        return json.loads(output)
    except ValueError:
        raise AppleError(f"{app} returned an answer ALP could not read.") from None


# ---------------------------------------------------------------------------
# SQLite stores
# ---------------------------------------------------------------------------


def open_readonly(path: Path, *, app: str) -> sqlite3.Connection:
    """Open the SQLite store at *path* read-only.

    Raises :class:`AppleError` when the file is missing or macOS refuses the
    read (``stat`` works without Full Disk Access, opening does not).
    """
    try:
        found = path.exists()
    except OSError:
        raise AppleError(full_disk_access_message(app)) from None
    if not found:
        raise AppleError(
            f"The {app} data was not found ({path.name}). Open {app} on this "
            "Mac once, then try again."
        )
    try:
        return sqlite3.connect(f"{path.absolute().as_uri()}?mode=ro", uri=True)
    except sqlite3.Error:
        raise AppleError(full_disk_access_message(app)) from None


def full_disk_access_message(app: str) -> str:
    return (
        f"ALP cannot read the {app} data. Give the app that runs ALP Full "
        "Disk Access in System Settings > Privacy & Security > Full Disk "
        "Access, then try again."
    )


def store_problem(display_name: str, path: Path, *, app: str) -> str | None:
    """Why ALP can't read the SQLite store at *path*, or None.

    Opens the file read-only and closes it again, without a query: a missing
    file and a refused open (no Full Disk Access) are reported like
    :func:`open_readonly` reports them.
    """
    if not is_macos():
        return macos_only(display_name)
    try:
        open_readonly(path, app=app).close()
    except AppleError as exc:
        return str(exc)
    return None


def apple_seconds(value: float) -> datetime:
    """Return the aware UTC time *value* seconds after 2001-01-01 UTC."""
    return APPLE_EPOCH + timedelta(seconds=value)


def to_apple_seconds(value: datetime) -> float:
    """Return seconds since 2001-01-01 UTC; a naive *value* is local time."""
    return (value.astimezone(UTC) - APPLE_EPOCH).total_seconds()


def parse_js_date(value: Any) -> datetime | None:
    """Parse a date JXA serialized (``JSON.stringify`` writes ISO 8601 UTC)."""
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed.astimezone(UTC) if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def local_iso(value: datetime | None) -> str | None:
    """Return *value* as local ISO 8601 with offset, minutes precision."""
    if value is None:
        return None
    return value.astimezone().isoformat(timespec="minutes")


# ---------------------------------------------------------------------------
# Agent tools
# ---------------------------------------------------------------------------


def agent_tools_module() -> Any:
    from alp.connectors import agent_tools

    return agent_tools


def tool_error(message: str) -> Exception:
    """Return a ConnectorToolError (the model sees *message*)."""
    return agent_tools_module().ConnectorToolError(message)


def parse_when(params: Mapping[str, Any], key: str) -> datetime | date | None:
    """Return the date or time argument *key* of a tool call.

    ``YYYY-MM-DD`` gives a :class:`date`; an ISO 8601 time gives an aware
    datetime (a time without an offset is the computer's local time).
    """
    raw = agent_tools_module().optional_str(params, key, max_len=64)
    if raw is None:
        return None
    if len(raw) == 10:
        try:
            return date.fromisoformat(raw)
        except ValueError:
            pass
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        raise tool_error(
            f"'{key}' must be a date (YYYY-MM-DD) or an ISO 8601 time."
        ) from None
    return parsed.astimezone(UTC)


def day_start(value: datetime | date) -> datetime:
    """Return the aware start of *value*'s local day (a datetime stays as is)."""
    if isinstance(value, datetime):
        return value
    return datetime(value.year, value.month, value.day).astimezone(UTC)


def connector_tool(
    connector: Any,
    name: str,
    description: str,
    handler: Callable[..., Any],
    parameters: Mapping[str, Any] | None = None,
    *,
    writes: bool = False,
) -> Any:
    """Build a ConnectorTool for *connector* whose handler maps AppleError."""
    module = agent_tools_module()

    @functools.wraps(handler)
    def run(**params: Any) -> Any:
        try:
            return handler(**params)
        except AppleError as exc:
            raise module.ConnectorToolError(str(exc)) from None
        except sqlite3.Error as exc:
            logger.debug("%s: SQLite error", name, exc_info=True)
            raise module.ConnectorToolError(
                f"{connector.display_name} could not read its data "
                f"({type(exc).__name__})."
            ) from None

    return module.ConnectorTool(
        connector_id=connector.connector_id,
        connector_name=connector.display_name,
        name=name,
        description=description,
        handler=run,
        parameters=parameters,
        writes=writes,
    )


def schema(
    properties: Mapping[str, Any], required: tuple[str, ...] = ()
) -> dict[str, Any]:
    """Return a JSON-schema object for a tool's parameters."""
    result: dict[str, Any] = {"type": "object", "properties": dict(properties)}
    if required:
        result["required"] = list(required)
    return result


__all__ = [
    "APPLE_EPOCH",
    "SYNC_TIMEOUT",
    "TOOL_TIMEOUT",
    "AppleError",
    "agent_tools_module",
    "app_installed",
    "apple_seconds",
    "connector_tool",
    "day_start",
    "is_macos",
    "local_iso",
    "open_readonly",
    "parse_js_date",
    "parse_when",
    "run_jxa",
    "schema",
    "to_apple_seconds",
    "tool_error",
]

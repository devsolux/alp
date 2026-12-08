"""Shared fakes for the Apple connector tests.

The tests never touch the Mac's real data: SQLite stores are built in
``tmp_path``, and scripts go through a :class:`FakeScripts` that stands in for
a module's ``_<app>_api`` helper.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from typing import Any

import pytest


class FakeScripts:
    """Stand-in for ``_<app>_api(action, payload, *, timeout)``.

    *answers* maps an action to its result, or to a callable that takes the
    payload and returns the result (or raises).
    """

    def __init__(self, answers: Mapping[str, Any] | None = None) -> None:
        self.answers: dict[str, Any] = dict(answers or {})
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def __call__(
        self, action: str, payload: dict[str, Any] | None = None, *, timeout: float = 0
    ) -> Any:
        self.calls.append((action, dict(payload or {})))
        if action not in self.answers:
            raise AssertionError(f"unexpected script action {action!r}")
        answer = self.answers[action]
        return answer(dict(payload or {})) if callable(answer) else answer

    def payloads(self, action: str) -> list[dict[str, Any]]:
        return [payload for name, payload in self.calls if name == action]


def tool(connector: Any, name: str) -> Any:
    tools = {item.spec.name: item for item in connector.agent_tools()}
    assert name in tools, sorted(tools)
    return tools[name]


def run_tool(connector: Any, name: str, **params: Any) -> tuple[bool, Any]:
    """Execute a tool; return ``(success, parsed content)``."""
    result = tool(connector, name).execute(**params)
    try:
        content: Any = json.loads(result.content)
    except ValueError:
        content = result.content
    return result.success, content


def tool_flags(connector: Any) -> dict[str, bool]:
    return {item.spec.name: item.writes for item in connector.agent_tools()}


def refuse_subprocess(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make starting a process (osascript) fail the test."""

    def refuse(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("a subprocess was started")

    monkeypatch.setattr("alp.connectors._apple.subprocess.run", refuse)


def new_york_zone(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Body of a fixture that sets the computer's zone to America/New_York.

    New York is UTC-5 (UTC-4 in summer), so a naive time read as UTC instead
    of local time lands five hours off and the tests notice.
    """
    monkeypatch.setenv("TZ", "America/New_York")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def compile_errors(scripts: Mapping[str, str], tmp_path: Path) -> dict[str, str]:
    """Compile every JXA script with ``osacompile`` (syntax only, nothing runs)."""
    errors: dict[str, str] = {}
    for name, script in scripts.items():
        result = subprocess.run(
            [
                "osacompile",
                "-l",
                "JavaScript",
                "-o",
                str(tmp_path / f"{name}.scpt"),
                "-e",
                script,
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode != 0:
            errors[name] = result.stderr.strip()
    return errors


needs_osacompile = pytest.mark.skipif(
    sys.platform != "darwin" or shutil.which("osacompile") is None,
    reason="osacompile ships with macOS only",
)


def raises_apple_error(message: str) -> Callable[[dict[str, Any]], Any]:
    from alp.connectors._apple import AppleError

    def answer(payload: dict[str, Any]) -> Any:
        raise AppleError(message)

    return answer


def fresh_opt_in(*connector_ids: str) -> Iterator[None]:
    """Body of a fixture: start and end the test with the connectors not connected.

    ``ALP_HOME`` is one temp folder for the whole session, so an opt-in a test
    stores would otherwise connect the connector in later tests.
    """
    from alp.connectors import _local_access

    for connector_id in connector_ids:
        _local_access.revoke(connector_id)
    yield
    for connector_id in connector_ids:
        _local_access.revoke(connector_id)

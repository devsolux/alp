"""`make outdated` reports old versions and fails only for an unsafe or wrong action."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def outdated(monkeypatch):
    spec = importlib.util.spec_from_file_location(
        "outdated", ROOT / "scripts/ci/outdated.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _answer(monkeypatch, module, stdout: str) -> None:
    monkeypatch.setattr(
        module, "_run", lambda *_, **__: SimpleNamespace(stdout=stdout, stderr="noise")
    )


def test_npm_packages_need_not_be_installed(outdated, monkeypatch):
    """Without node_modules npm leaves `current` out."""
    _answer(monkeypatch, outdated, json.dumps({"react": {"latest": "99.0.0"}}))
    lock = json.loads((ROOT / "frontend/package-lock.json").read_text())
    current = lock["packages"]["node_modules/react"]["version"]
    assert outdated.npm() == [f"react {current} (latest: 99.0.0)"]


def test_nothing_outdated_is_an_empty_report(outdated, monkeypatch):
    _answer(monkeypatch, outdated, "")
    assert outdated.npm() == []


def test_a_failed_npm_is_not_an_empty_report(outdated, monkeypatch):
    _answer(monkeypatch, outdated, json.dumps({"error": {"summary": "no network"}}))
    with pytest.raises(SystemExit, match="no network"):
        outdated.npm()


@pytest.mark.parametrize(
    ("commit", "advisories", "newer", "wrong"),
    [
        ("a" * 40, [], ["owner/action v1.0.0 (latest: v1.10.0)"], []),
        (
            "a" * 40,
            ["GHSA-1 leak"],
            ["owner/action v1.0.0 (latest: v1.10.0)"],
            ["owner/action v1.0.0: GHSA-1 leak"],
        ),
        ("c" * 40, [], [], [f"owner/action: v1.0.0 is not {'c' * 40}"]),
    ],
)
def test_an_action_is_reported_or_refused(
    outdated, monkeypatch, commit, advisories, newer, wrong
):
    # An annotated tag is listed twice; only the second line names the commit.
    tags = [
        ("0" * 40, "v1.0.0"),
        ("a" * 40, "v1.0.0^{}"),
        ("b" * 40, "v1.10.0"),
        ("d" * 40, "v1.9.0"),
        ("e" * 40, "v2.0.0-rc.1"),
    ]
    listed = "".join(f"{sha}\trefs/tags/{name}\n" for sha, name in tags)
    _answer(monkeypatch, outdated, listed)
    monkeypatch.setattr(outdated, "_advisories", lambda *_: advisories)
    assert outdated.action("owner/action", commit, "v1.0.0") == (newer, wrong)


def test_a_wrong_action_fails_the_command(outdated, monkeypatch, capsys):
    monkeypatch.setattr(outdated, "action", lambda *_: ([], ["it is wrong"]))
    for part in ("python", "npm"):
        monkeypatch.setattr(outdated, part, lambda: [])
    monkeypatch.setattr(outdated, "rust", lambda _: ["old v1.0.0 -> v2.0.0"])
    assert outdated.main() == 1
    assert "it is wrong" in capsys.readouterr().err
    monkeypatch.setattr(outdated, "action", lambda *_: (["old"], []))
    assert outdated.main() == 0

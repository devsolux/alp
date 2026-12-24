"""``release-secrets.yml`` checks the Apple secrets without building anything.

Repository secrets cannot be read back, so this manual workflow is how a changed
secret is confirmed before a release tag: it finds half a set, which would stop the
release, and it logs in to Apple's notary service.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github/workflows/release-secrets.yml"
LOGIN = {"A_ID": "test-id", "A_PASS": "test-password", "A_TEAM": "test-team"}
CERTIFICATE = {
    "HAS_APPLE_CERTIFICATE": "true",
    "HAS_APPLE_CERTIFICATE_PASSWORD": "true",
}


def _workflow() -> dict:
    return yaml.safe_load(WORKFLOW.read_text())


def _executable(path: Path, body: str) -> None:
    path.write_text("#!/bin/bash\n" + body)
    path.chmod(0o755)


def test_the_check_runs_by_hand_from_main_with_read_access_only():
    workflow = _workflow()
    # YAML 1.1 reads a bare `on:` key as True.
    assert workflow[True] == {"workflow_dispatch": None}
    assert workflow["permissions"] == {"contents": "read"}
    for job in workflow["jobs"].values():
        assert job["if"] == "github.ref == 'refs/heads/main'"
        assert job["permissions"] == {"contents": "read"}
        checkout = job["steps"][0]
        assert checkout["with"]["persist-credentials"] is False


def _check(tmp_path: Path, **env: str) -> subprocess.CompletedProcess:
    _executable(tmp_path / "xcrun", 'echo "$RESPONSE"\nexit "$EXIT_CODE"\n')
    _executable(tmp_path / "sleep", "exit 0\n")
    (step,) = (s for s in _workflow()["jobs"]["apple-signing"]["steps"] if "run" in s)
    base = {
        "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
        "HAS_APPLE_CERTIFICATE": "false",
        "HAS_APPLE_CERTIFICATE_PASSWORD": "false",
        **dict.fromkeys(LOGIN, ""),
    }
    assert set(step["env"]) == set(base) - {"PATH"}
    return subprocess.run(
        ["bash", "--noprofile", "--norc", "-e", "-o", "pipefail", "-c", step["run"]],
        cwd=ROOT,
        env={**os.environ, **base, "RESPONSE": "OK", "EXIT_CODE": "0", **env},
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.parametrize(
    ("secrets", "login_checked", "messages"),
    [
        ({**LOGIN, **CERTIFICATE}, True, []),
        (CERTIFICATE, False, ["::notice::APPLE_ID"]),
        (LOGIN, True, ["::warning::APPLE_CERTIFICATE is not set"]),
        ({}, False, ["::notice::APPLE_ID", "::warning::APPLE_CERTIFICATE is not set"]),
    ],
    ids=["both", "certificate alone", "Apple ID alone", "none"],
)
def test_whole_sets_pass(tmp_path, secrets, login_checked, messages):
    result = _check(tmp_path, **secrets)
    assert result.returncode == 0, result.stdout + result.stderr
    assert ("Apple notarization preflight OK" in result.stdout) is login_checked
    assert result.stdout.count("::") == 2 * len(messages)
    for message in messages:
        assert message in result.stdout


@pytest.mark.parametrize(
    ("env", "message"),
    [
        (
            {**LOGIN, "RESPONSE": "Invalid credentials (401)", "EXIT_CODE": "1"},
            "invalid credentials (HTTP 401)",
        ),
        ({"A_ID": "test-id"}, "missing: APPLE_PASSWORD APPLE_TEAM_ID"),
        (
            {"HAS_APPLE_CERTIFICATE": "true"},
            "Set both APPLE_CERTIFICATE and APPLE_CERTIFICATE_PASSWORD",
        ),
        (
            {"HAS_APPLE_CERTIFICATE_PASSWORD": "true"},
            "Set both APPLE_CERTIFICATE and APPLE_CERTIFICATE_PASSWORD",
        ),
    ],
    ids=["wrong login", "half a login", "no password", "no certificate"],
)
def test_a_wrong_or_partial_set_fails(tmp_path, env, message):
    result = _check(tmp_path, **env)
    assert result.returncode == 1
    assert message in result.stdout

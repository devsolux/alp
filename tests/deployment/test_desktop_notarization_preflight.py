"""Apple failures must reach the release workflow's actionable diagnostics.

``scripts/ci/apple-notary-preflight.sh`` holds the check; ``desktop.yml`` runs it
before a notarized build and ``release-secrets.yml`` runs it on demand.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts/ci/apple-notary-preflight.sh"
LOGIN = {"A_ID": "test-id", "A_PASS": "test-password", "A_TEAM": "test-team"}


def _fake_tools(tmp_path: Path) -> dict[str, str]:
    """An ``xcrun`` that answers with $RESPONSE and $EXIT_CODE, and an instant sleep."""
    xcrun = tmp_path / "xcrun"
    xcrun.write_text('#!/bin/bash\nprintf "%s\\n" "$RESPONSE"\nexit "$EXIT_CODE"\n')
    xcrun.chmod(0o755)
    sleep = tmp_path / "sleep"
    sleep.write_text("#!/bin/bash\nexit 0\n")
    sleep.chmod(0o755)
    return {"PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}"}


def _run(command: list[str], env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        command,
        cwd=ROOT,
        env={**os.environ, **env},
        capture_output=True,
        text=True,
        check=False,
    )


def _desktop_step() -> str:
    workflow = yaml.safe_load((ROOT / ".github/workflows/desktop.yml").read_text())
    return next(
        step["run"]
        for step in workflow["jobs"]["build-and-release"]["steps"]
        if step.get("name") == "Preflight Apple notarization credentials"
    )


@pytest.mark.parametrize(
    ("response", "exit_code", "diagnostic"),
    [
        ("OK", 0, "Apple notarization preflight OK"),
        ("Invalid credentials (401)", 1, "invalid credentials (HTTP 401)"),
        (
            "Invalid or inaccessible developer team ID",
            1,
            "APPLE_ID is not a member of team APPLE_TEAM_ID",
        ),
        ("required agreement", 1, "the team has no in-effect agreement"),
        ("temporary network failure", 1, "failed after 3 attempts"),
    ],
)
def test_preflight_handles_notarytool_exit_status(
    tmp_path: Path, response: str, exit_code: int, diagnostic: str
) -> None:
    env = {**_fake_tools(tmp_path), **LOGIN}
    result = _run(
        ["bash", str(SCRIPT)],
        {**env, "RESPONSE": response, "EXIT_CODE": str(exit_code)},
    )

    assert result.returncode == exit_code, result.stderr
    assert diagnostic in result.stdout
    if response == "temporary network failure":
        assert result.stdout.count("failed with a non-credential error") == 3


def test_preflight_names_each_missing_secret(tmp_path: Path) -> None:
    env = {**_fake_tools(tmp_path), "RESPONSE": "OK", "EXIT_CODE": "0"}
    result = _run(["bash", str(SCRIPT)], {**env, **LOGIN, "A_PASS": "", "A_TEAM": ""})
    assert result.returncode == 1
    assert "missing: APPLE_PASSWORD APPLE_TEAM_ID" in result.stdout
    assert "preflight OK" not in result.stdout


def test_release_preflights_only_a_notarized_build(tmp_path: Path) -> None:
    script = _desktop_step()
    assert "bash scripts/ci/apple-notary-preflight.sh" in script
    bash = ["bash", "--noprofile", "--norc", "-e", "-o", "pipefail", "-c", script]
    env = {**_fake_tools(tmp_path), **LOGIN, "RESPONSE": "OK", "EXIT_CODE": "0"}

    skipped = _run(bash, {**env, "CERT": ""})
    assert skipped.returncode == 0, skipped.stderr
    assert "skipping notarization preflight" in skipped.stdout
    assert "preflight OK" not in skipped.stdout

    checked = _run(bash, {**env, "CERT": "test-certificate"})
    assert checked.returncode == 0, checked.stderr
    assert "Apple notarization preflight OK" in checked.stdout

    refused = _run(bash, {**env, "CERT": "test-certificate", "EXIT_CODE": "1"})
    assert refused.returncode == 1

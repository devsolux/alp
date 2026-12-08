"""``release-secrets.yml`` checks the release secrets without building anything.

Repository secrets cannot be read back, so this manual workflow is how a changed
secret is confirmed before a release tag: it signs a sample with the updater key
and verifies it against the app's public key, and it logs in to Apple's notary
service.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github/workflows/release-secrets.yml"
VERIFY_SCRIPT = ROOT / "frontend/src-tauri/scripts/verify-updater-signature.mjs"
FIXTURES = Path(__file__).parent / "fixtures/updater"
BUNDLE = "ALP_1.0.0_amd64.AppImage"
UPDATER_SECRETS = ("TAURI_SIGNING_PRIVATE_KEY", "TAURI_SIGNING_PRIVATE_KEY_PASSWORD")
APPLE_SECRETS = ("APPLE_ID", "APPLE_PASSWORD", "APPLE_TEAM_ID", "APPLE_CERTIFICATE")

needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="needs node")


def _workflow() -> dict:
    return yaml.safe_load(WORKFLOW.read_text())


def _step(job: str, name: str) -> dict:
    return next(s for s in _workflow()["jobs"][job]["steps"] if s.get("name") == name)


def _executable(path: Path, body: str) -> None:
    path.write_text("#!/bin/bash\n" + body)
    path.chmod(0o755)


def _bash(script: str, env: dict[str, str], cwd: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["bash", "--noprofile", "--norc", "-e", "-o", "pipefail", "-c", script],
        cwd=cwd,
        env={**os.environ, **env},
        capture_output=True,
        text=True,
        check=False,
    )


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


def test_each_secret_reaches_only_the_step_that_checks_it():
    owner = {
        **dict.fromkeys(UPDATER_SECRETS, ("updater-key", "Sign and verify a sample")),
        **dict.fromkeys(APPLE_SECRETS, ("apple-notary", "Check the Apple ID login")),
    }
    seen = set()
    for job_name, job in _workflow()["jobs"].items():
        for step in job["steps"]:
            env = json.dumps(step.get("env", {}))
            for secret, place in owner.items():
                if f"secrets.{secret} " in env:
                    assert (job_name, step.get("name")) == place, secret
                    seen.add(secret)
    assert seen == set(owner)


# ------------------------------------------------------------ updater key ----


def _updater_checkout(tmp_path: Path, pubkey: str) -> tuple[Path, dict[str, str]]:
    """A frontend/ directory whose tauri.conf.json trusts ``pubkey``, plus tools
    that stand in for the random sample and ``tauri signer`` with the fixture's
    bundle and signature."""
    frontend = tmp_path / "frontend"
    scripts = frontend / "src-tauri/scripts"
    scripts.mkdir(parents=True, exist_ok=True)
    shutil.copy2(VERIFY_SCRIPT, scripts)
    config = {"plugins": {"updater": {"pubkey": (FIXTURES / pubkey).read_text()}}}
    (frontend / "src-tauri/tauri.conf.json").write_text(json.dumps(config))
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    _executable(bin_dir / "head", f'cat "{FIXTURES / BUNDLE}"\n')
    _executable(
        bin_dir / "npx",
        '[ "$NPX_FAILS" = 1 ] && exit 1\n'
        f'cp "{FIXTURES / BUNDLE}.sig" "${{@: -1}}.sig"\n',
    )
    runner_temp = tmp_path / "runner-temp"
    runner_temp.mkdir(exist_ok=True)
    env = {
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "RUNNER_TEMP": str(runner_temp),
        "TAURI_SIGNING_PRIVATE_KEY": "test-key",
        "TAURI_SIGNING_PRIVATE_KEY_PASSWORD": "test-password",
        "NPX_FAILS": "0",
    }
    return frontend, env


def _updater_check(tmp_path: Path, pubkey: str = "app.pub", **env: str):
    frontend, base = _updater_checkout(tmp_path, pubkey)
    step = _step("updater-key", "Sign and verify a sample")
    assert step["working-directory"] == "frontend"
    return _bash(step["run"], {**base, **env}, frontend)


@needs_node
def test_a_key_that_matches_the_app_passes(tmp_path):
    result = _updater_check(tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "updater-key-check.bin: verified with updater key" in result.stdout


@needs_node
def test_a_key_from_another_pair_fails(tmp_path):
    result = _updater_check(tmp_path, pubkey="other.pub")
    assert result.returncode == 1
    assert "but the app trusts key" in result.stderr


def test_a_missing_or_unusable_key_fails(tmp_path):
    result = _updater_check(tmp_path, TAURI_SIGNING_PRIVATE_KEY="")
    assert result.returncode == 1
    assert "TAURI_SIGNING_PRIVATE_KEY is not set" in result.stdout

    result = _updater_check(tmp_path, NPX_FAILS="1")
    assert result.returncode == 1
    assert "TAURI_SIGNING_PRIVATE_KEY could not sign" in result.stdout


# --------------------------------------------------------------- Apple ID ----


def _apple_check(tmp_path: Path, **env: str):
    _executable(tmp_path / "xcrun", 'echo "$RESPONSE"\nexit "$EXIT_CODE"\n')
    _executable(tmp_path / "sleep", "exit 0\n")
    step = _step("apple-notary", "Check the Apple ID login")
    base = {
        "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
        "HAS_APPLE_CERTIFICATE": "false",
        "A_ID": "",
        "A_PASS": "",
        "A_TEAM": "",
        "RESPONSE": "OK",
        "EXIT_CODE": "0",
    }
    return _bash(step["run"], {**base, **env}, ROOT)


LOGIN = {"A_ID": "test-id", "A_PASS": "test-password", "A_TEAM": "test-team"}


def test_no_apple_id_is_reported_not_failed(tmp_path):
    result = _apple_check(tmp_path)
    assert result.returncode == 0, result.stderr
    assert "::notice::APPLE_ID, APPLE_PASSWORD and APPLE_TEAM_ID are not set" in (
        result.stdout
    )
    assert "preflight OK" not in result.stdout


def test_a_working_apple_id_without_a_certificate_warns(tmp_path):
    result = _apple_check(tmp_path, **LOGIN)
    assert result.returncode == 0, result.stderr
    assert "Apple notarization preflight OK" in result.stdout
    assert "::warning::The Apple ID works, but releases still skip notarization" in (
        result.stdout
    )

    result = _apple_check(tmp_path, **LOGIN, HAS_APPLE_CERTIFICATE="true")
    assert result.returncode == 0, result.stderr
    assert "::warning::" not in result.stdout


def test_a_wrong_or_partial_apple_id_fails(tmp_path):
    result = _apple_check(
        tmp_path, **LOGIN, RESPONSE="Invalid credentials (401)", EXIT_CODE="1"
    )
    assert result.returncode == 1
    assert "invalid credentials (HTTP 401)" in result.stdout

    result = _apple_check(tmp_path, A_ID="test-id")
    assert result.returncode == 1
    assert "missing: APPLE_PASSWORD APPLE_TEAM_ID" in result.stdout

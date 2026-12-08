"""Update bundles are checked against the updater public key the app is built with.

An installed app accepts an update only when its signature verifies against
``plugins.updater.pubkey``. The release workflow runs
``verify-updater-signature.mjs`` on every stable build, so a
``TAURI_SIGNING_PRIVATE_KEY`` from another key pair fails the build instead of
publishing updates no app can install.

The fixtures were signed by ``tauri signer`` with throwaway keys made for these
tests; their private keys were discarded.
"""

from __future__ import annotations

import base64
import json
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "frontend/src-tauri/scripts/verify-updater-signature.mjs"
TAURI_CONFIG = ROOT / "frontend/src-tauri/tauri.conf.json"
WORKFLOW = ROOT / ".github/workflows/desktop.yml"
FIXTURES = Path(__file__).parent / "fixtures/updater"
BUNDLE = "ALP_1.0.0_amd64.AppImage"
APP_KEY_ID = "87CCD216D2E6D7BF"
OTHER_KEY_ID = "6E5816FFAEF2EACB"

needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="needs node")


def _config(tmp_path: Path, pubkey: str | None) -> Path:
    updater = {} if pubkey is None else {"pubkey": pubkey}
    path = tmp_path / "tauri.conf.json"
    path.write_text(json.dumps({"plugins": {"updater": updater}}))
    return path


def _signed_bundle(tmp_path: Path) -> Path:
    for name in (BUNDLE, f"{BUNDLE}.sig"):
        shutil.copy2(FIXTURES / name, tmp_path / name)
    return tmp_path / f"{BUNDLE}.sig"


def _verify(config: Path, *signatures: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["node", str(SCRIPT), str(config), *map(str, signatures)],
        capture_output=True,
        text=True,
        check=False,
    )


def _key(name: str) -> str:
    return (FIXTURES / name).read_text().strip()


@needs_node
def test_a_bundle_signed_with_the_app_key_verifies(tmp_path):
    result = _verify(_config(tmp_path, _key("app.pub")), _signed_bundle(tmp_path))
    assert result.returncode == 0, result.stderr
    assert f"{BUNDLE}: verified with updater key {APP_KEY_ID}" in result.stdout


@needs_node
def test_a_bundle_signed_with_another_key_is_refused(tmp_path):
    result = _verify(_config(tmp_path, _key("other.pub")), _signed_bundle(tmp_path))
    assert result.returncode == 1
    assert (
        f"{BUNDLE}: signed with key {APP_KEY_ID}, but the app trusts key {OTHER_KEY_ID}"
        in result.stderr
    )


@needs_node
def test_a_changed_bundle_is_refused(tmp_path):
    signature = _signed_bundle(tmp_path)
    bundle = tmp_path / BUNDLE
    bundle.write_bytes(bundle.read_bytes() + b"tampered")
    result = _verify(_config(tmp_path, _key("app.pub")), signature)
    assert result.returncode == 1
    assert "the signature does not match the bundle" in result.stderr


@needs_node
def test_a_changed_trusted_comment_is_refused(tmp_path):
    signature = _signed_bundle(tmp_path)
    text = base64.b64decode(signature.read_text()).decode()
    forged = text.replace("trusted comment: timestamp:", "trusted comment: timestamp:9")
    assert forged != text
    signature.write_text(base64.b64encode(forged.encode()).decode())
    result = _verify(_config(tmp_path, _key("app.pub")), signature)
    assert result.returncode == 1
    assert "the signature of the trusted comment is invalid" in result.stderr


@needs_node
def test_a_missing_bundle_or_public_key_is_an_error(tmp_path):
    signature = _signed_bundle(tmp_path)
    result = _verify(_config(tmp_path, None), signature)
    assert result.returncode == 1
    assert "has no plugins.updater.pubkey" in result.stderr

    (tmp_path / BUNDLE).unlink()
    result = _verify(_config(tmp_path, _key("app.pub")), signature)
    assert result.returncode == 1
    assert f"{BUNDLE}:" in result.stderr


def test_the_app_ships_an_ed25519_minisign_public_key():
    pubkey = json.loads(TAURI_CONFIG.read_text())["plugins"]["updater"]["pubkey"]
    comment, key, *_ = base64.b64decode(pubkey).decode().splitlines()
    prefix = "untrusted comment: minisign public key: "
    assert comment.startswith(prefix)
    raw = base64.b64decode(key)
    assert len(raw) == 42
    assert raw[:2] == b"Ed"
    # minisign names a key by its ID, a little-endian 64-bit number.
    assert raw[2:10][::-1].hex().upper() == comment.removeprefix(prefix)


def test_stable_builds_are_checked_against_the_app_key_before_publishing():
    jobs = yaml.safe_load(WORKFLOW.read_text())["jobs"]
    steps = jobs["build-and-release"]["steps"]
    verify = next(
        step
        for step in steps
        if step.get("name") == "Verify release metadata and updater signature"
    )
    script = verify["run"]
    edge_exit = script.index("process.exit(0)")
    check = script.index("verify-updater-signature.mjs")
    assert edge_exit < check, "only stable builds carry updater signatures"
    assert "'frontend/src-tauri/tauri.conf.json'" in script
    assert "...signatures" in script
    # Publishing waits for every build, so a failed check publishes nothing.
    assert "build-and-release" in jobs["verify-release"]["needs"]

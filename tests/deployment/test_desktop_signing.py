"""Desktop downloads are signed natively when the secrets exist, else with cosign.

Each platform signs with its own tooling when its secrets are set (Apple Developer ID
and notarization, Windows Authenticode). Linux, and any platform without them, gets a
keyless Sigstore cosign bundle per download instead.
"""

from __future__ import annotations

import fnmatch
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github/workflows/desktop.yml"
STABLE_ONLY = "startsWith(github.ref, 'refs/tags/desktop-v')"
needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="needs node")


def _jobs() -> dict:
    return yaml.safe_load(WORKFLOW.read_text())["jobs"]


def _step(job: str, name: str) -> dict:
    return next(step for step in _jobs()[job]["steps"] if step.get("name") == name)


def _bash(script: str, env: dict[str, str], cwd: Path | None = None):
    return subprocess.run(
        ["bash", "--noprofile", "--norc", "-e", "-o", "pipefail", "-c", script],
        cwd=cwd,
        env={**os.environ, **env},
        capture_output=True,
        text=True,
        check=False,
    )


def _github_env(text: str) -> dict[str, str]:
    """Parse a GITHUB_ENV file the way the runner does, heredoc values included."""
    values: dict[str, str] = {}
    lines = iter(text.splitlines())
    for line in lines:
        if "<<" in line:
            name, delimiter = line.split("<<", 1)
            body = []
            for value_line in lines:
                if value_line == delimiter:
                    break
                body.append(value_line)
            else:
                raise AssertionError(f"{name}: unterminated value")
            values[name] = "\n".join(body)
        else:
            name, value = line.split("=", 1)
            values[name] = value
    return values


# --------------------------------------------------------- choosing a method ----


def _choose(tmp_path: Path, **env: str):
    script = _step("validate", "Choose the signing method")["run"]
    output = tmp_path / "output"
    summary = tmp_path / "summary"
    result = _bash(
        script,
        {
            "STABLE": "false",
            "HAS_UPDATER_KEY": "false",
            "HAS_APPLE_CERTIFICATE": "false",
            "HAS_APPLE_NOTARY_LOGIN": "false",
            "HAS_WINDOWS_CERTIFICATE": "false",
            "GITHUB_OUTPUT": str(output),
            "GITHUB_STEP_SUMMARY": str(summary),
            **env,
        },
    )
    outputs = _github_env(output.read_text()) if output.exists() else {}
    return result, outputs


def test_signing_method_reads_only_whether_secrets_exist():
    step = _step("validate", "Choose the signing method")
    assert step["env"] == {
        "STABLE": "${{ " + STABLE_ONLY + " }}",
        "HAS_UPDATER_KEY": "${{ secrets.TAURI_SIGNING_PRIVATE_KEY != '' }}",
        "HAS_APPLE_CERTIFICATE": "${{ secrets.APPLE_CERTIFICATE != '' }}",
        "HAS_APPLE_NOTARY_LOGIN": (
            "${{ secrets.APPLE_ID != '' || secrets.APPLE_PASSWORD != '' "
            "|| secrets.APPLE_TEAM_ID != '' }}"
        ),
        "HAS_WINDOWS_CERTIFICATE": "${{ secrets.WINDOWS_CERTIFICATE != '' }}",
    }
    assert _jobs()["validate"]["outputs"] == {
        "macos_signing": "${{ steps.signing.outputs.macos }}",
        "windows_signing": "${{ steps.signing.outputs.windows }}",
    }


def test_platforms_without_secrets_fall_back_to_cosign(tmp_path):
    result, outputs = _choose(tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert outputs == {"macos": "cosign", "windows": "cosign"}
    assert "APPLE_CERTIFICATE is not set" in result.stdout
    assert "WINDOWS_CERTIFICATE is not set" in result.stdout
    assert "go unused" not in result.stdout


def test_an_apple_id_without_a_certificate_is_reported_unused(tmp_path):
    """Apple notarizes only Developer ID-signed apps; an Apple ID signs nothing."""
    result, outputs = _choose(tmp_path, HAS_APPLE_NOTARY_LOGIN="true")
    assert result.returncode == 0, result.stdout + result.stderr
    assert outputs["macos"] == "cosign"
    assert "APPLE_ID, APPLE_PASSWORD and APPLE_TEAM_ID go unused" in result.stdout

    result, outputs = _choose(
        tmp_path, HAS_APPLE_NOTARY_LOGIN="true", HAS_APPLE_CERTIFICATE="true"
    )
    assert outputs["macos"] == "notarized"
    assert "go unused" not in result.stdout


def test_platforms_with_secrets_sign_natively(tmp_path):
    result, outputs = _choose(
        tmp_path, HAS_APPLE_CERTIFICATE="true", HAS_WINDOWS_CERTIFICATE="true"
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert outputs == {"macos": "notarized", "windows": "authenticode"}
    assert "::warning::" not in result.stdout


def test_stable_release_requires_the_updater_key(tmp_path):
    """cosign cannot stand in for the minisign key installed apps verify with."""
    result, outputs = _choose(tmp_path, STABLE="true")
    assert result.returncode != 0
    assert "TAURI_SIGNING_PRIVATE_KEY is required" in result.stdout
    assert outputs == {}

    result, outputs = _choose(tmp_path, STABLE="true", HAS_UPDATER_KEY="true")
    assert result.returncode == 0, result.stdout + result.stderr


# ------------------------------------------------------------------ Apple ----


def test_apple_signing_is_skipped_without_a_certificate(tmp_path):
    script = _step("build-and-release", "Configure Apple signing")["run"]
    github_env = tmp_path / "github_env"
    result = _bash(
        script,
        {
            "CERT": "",
            "CERT_PASS": "",
            "SIGN_ID": "",
            "A_ID": "",
            "A_PASS": "",
            "A_TEAM": "",
            "GITHUB_REF": "refs/tags/desktop-v1.0.0",
            "GITHUB_ENV": str(github_env),
        },
    )
    # A release build without Apple secrets is not an error: cosign signs it.
    assert result.returncode == 0, result.stdout + result.stderr
    assert "cosign" in result.stdout
    assert not github_env.exists() or github_env.read_text() == ""


@pytest.mark.skipif(shutil.which("uuidgen") is None, reason="needs uuidgen")
def test_apple_credentials_survive_multiline_values(tmp_path):
    script = _step("build-and-release", "Configure Apple signing")["run"]
    github_env = tmp_path / "github_env"
    secrets = {
        # base64 wrapped at 76 columns, as `base64` prints it on Linux.
        "CERT": "MIIKcAIBAzCCCjYGCSqGSIb3DQEHAaCCCicEggojMIIKHzCCBNcGCSqGSIb3DQEHBqCC\n"
        "BMgwggTEAgEAMIIEvQYJKoZIhvcNAQcBMBwGCiqGSIb3DQEMAQYwDgQI",
        "CERT_PASS": "p@ss=word with spaces",
        "SIGN_ID": "Developer ID Application: Example Corp (ABCDE12345)",
        "A_ID": "release@example.com",
        "A_PASS": "abcd-efgh-ijkl-mnop",
        "A_TEAM": "ABCDE12345",
    }
    result = _bash(script, {**secrets, "GITHUB_ENV": str(github_env)})
    assert result.returncode == 0, result.stdout + result.stderr
    assert _github_env(github_env.read_text()) == {
        "APPLE_CERTIFICATE": secrets["CERT"],
        "APPLE_CERTIFICATE_PASSWORD": secrets["CERT_PASS"],
        "APPLE_SIGNING_IDENTITY": secrets["SIGN_ID"],
        "APPLE_ID": secrets["A_ID"],
        "APPLE_PASSWORD": secrets["A_PASS"],
        "APPLE_TEAM_ID": secrets["A_TEAM"],
    }
    for value in secrets.values():
        assert value not in result.stdout


# ---------------------------------------------------------------- Windows ----


def test_windows_certificate_is_imported_only_on_windows():
    step = _step("build-and-release", "Import Windows signing certificate")
    assert step["if"] == "runner.os == 'Windows'"
    assert step["shell"] == "pwsh"
    assert step["env"] == {
        "WINDOWS_CERTIFICATE": "${{ secrets.WINDOWS_CERTIFICATE }}",
        "WINDOWS_CERTIFICATE_PASSWORD": "${{ secrets.WINDOWS_CERTIFICATE_PASSWORD }}",
    }
    config = _step("build-and-release", "Write Tauri release config")
    assert config["env"]["WINDOWS_CERTIFICATE_THUMBPRINT"] == (
        "${{ steps.windows-signing.outputs.thumbprint }}"
    )


def _release_config(tmp_path: Path, thumbprint: str):
    script = _step("build-and-release", "Write Tauri release config")["run"]
    (tmp_path / "frontend/src-tauri").mkdir(parents=True)
    result = _bash(
        script,
        {
            "TAURI_VERSION": "1.0.0",
            "OLLAMA_TARGET": "x86_64-pc-windows-msvc",
            "STABLE": "true",
            "WINDOWS_CERTIFICATE_THUMBPRINT": thumbprint,
        },
        cwd=tmp_path,
    )
    path = tmp_path / "frontend/src-tauri/tauri.release.conf.json"
    return result, json.loads(path.read_text()) if path.exists() else None


@needs_node
def test_release_config_signs_windows_with_the_imported_certificate(tmp_path):
    thumbprint = "A1B1A2B2A3B3A4B4A5B5A6B6A7B7A8B8A9B9A0B0"
    result, config = _release_config(tmp_path, thumbprint)
    assert result.returncode == 0, result.stderr
    assert config["bundle"]["windows"] == {"certificateThumbprint": thumbprint}
    assert config["bundle"]["createUpdaterArtifacts"] is True


@needs_node
def test_release_config_without_a_certificate_leaves_windows_unsigned(tmp_path):
    result, config = _release_config(tmp_path, "")
    assert result.returncode == 0, result.stderr
    assert "windows" not in config["bundle"]


@needs_node
def test_release_config_rejects_a_malformed_thumbprint(tmp_path):
    result, config = _release_config(tmp_path, "not-a-thumbprint")
    assert result.returncode != 0
    assert config is None


def test_native_signatures_are_verified_after_the_build():
    macos = _step("build-and-release", "Verify the macOS signature and notarization")
    assert macos["if"] == (
        "runner.os == 'macOS' && needs.validate.outputs.macos_signing == 'notarized'"
    )
    for command in ("codesign --verify", "xcrun stapler validate", "spctl --assess"):
        assert command in macos["run"]
    windows = _step("build-and-release", "Verify the Authenticode signatures")
    assert windows["if"] == (
        "runner.os == 'Windows' && "
        "needs.validate.outputs.windows_signing == 'authenticode'"
    )
    assert "Get-AuthenticodeSignature" in windows["run"]
    assert "TimeStamperCertificate" in windows["run"]


# ----------------------------------------------------------------- cosign ----

EDGE_ASSETS = [
    "ALP_1.0.1-5_universal.dmg",
    "ALP_1.0.1-5_x64-setup.exe",
    "ALP_1.0.1-5_x64_en-US.msi",
    "ALP_1.0.1-5_arm64-setup.exe",
    "ALP_1.0.1-5_amd64.deb",
    "ALP-1.0.1-5-1.x86_64.rpm",
    "ALP_1.0.1-5_amd64.AppImage",
]
WORKFLOW_REF = "devsolux/alp/.github/workflows/desktop.yml@refs/tags/v1.0.1.dev5"


def test_cosign_job_signs_keylessly_with_a_pinned_cosign():
    job = _jobs()["cosign-fallback"]
    assert job["needs"] == ["validate", "build-and-release"]
    assert job["permissions"] == {"contents": "write", "id-token": "write"}
    install = job["steps"][0]
    owner_repo, ref = install["uses"].split("@")
    assert owner_repo == "sigstore/cosign-installer"
    assert len(ref) == 40, "pin the action to a full commit SHA"
    assert install["with"]["cosign-release"].startswith("v3.")


def _cosign_fallback(
    tmp_path: Path, macos: str, windows: str, assets: list[str] = EDGE_ASSETS
):
    name = "Sign the downloads that have no native signature"
    script = _step("cosign-fallback", name)["run"]
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "log.jsonl"
    gh = bin_dir / "gh"
    gh.write_text(
        "#!/usr/bin/env python3\n"
        "import fnmatch, json, os, sys\n"
        "from pathlib import Path\n"
        "args = sys.argv[1:]\n"
        "def log(*entry):\n"
        "    with open(os.environ['LOG'], 'a') as f:\n"
        "        f.write(json.dumps(entry) + '\\n')\n"
        "if args[:2] == ['release', 'download']:\n"
        "    patterns = [args[i + 1] for i, a in enumerate(args) if a == '--pattern']\n"
        "    folder = Path(args[args.index('--dir') + 1])\n"
        "    names = [n for n in json.loads(os.environ['ASSETS'])\n"
        "             if any(fnmatch.fnmatchcase(n, p) for p in patterns)]\n"
        "    if not names:\n"
        "        sys.exit('no assets match the file pattern')\n"
        "    for name in names:\n"
        "        (folder / name).write_text(name)\n"
        "    log('download', args[2], patterns)\n"
        "elif args[:2] == ['release', 'upload']:\n"
        "    files = args[3:args.index('--repo')]\n"
        "    log('upload', args[2], sorted(Path(f).name for f in files))\n"
        "else:\n"
        "    sys.exit(2)\n"
    )
    cosign = bin_dir / "cosign"
    cosign.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, sys\n"
        "from pathlib import Path\n"
        "args = sys.argv[1:]\n"
        "bundle = Path(args[args.index('--bundle') + 1])\n"
        "def log(*entry):\n"
        "    with open(os.environ['LOG'], 'a') as f:\n"
        "        f.write(json.dumps(entry) + '\\n')\n"
        "if args[0] == 'sign-blob':\n"
        "    assert '--yes' in args\n"
        "    bundle.write_text(json.dumps({'signed': Path(args[-1]).read_text()}))\n"
        "    log('sign', Path(args[-1]).name)\n"
        "elif args[0] == 'verify-blob':\n"
        "    signed = json.loads(bundle.read_text())['signed']\n"
        "    assert signed == Path(args[-1]).read_text(), 'bundle of another file'\n"
        "    identity = args[args.index('--certificate-identity') + 1]\n"
        "    issuer = args[args.index('--certificate-oidc-issuer') + 1]\n"
        "    log('verify', Path(args[-1]).name, identity, issuer)\n"
        "else:\n"
        "    sys.exit(2)\n"
    )
    for tool in (gh, cosign):
        tool.chmod(0o755)
    runner_temp = tmp_path / "runner temp"
    runner_temp.mkdir()
    result = _bash(
        script,
        {
            "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
            "RELEASE_TAG": "desktop-edge",
            "MACOS_SIGNING": macos,
            "WINDOWS_SIGNING": windows,
            "ASSETS": json.dumps(assets),
            "LOG": str(log),
            "RUNNER_TEMP": str(runner_temp),
            "GITHUB_REPOSITORY": "devsolux/alp",
            "GITHUB_SERVER_URL": "https://github.com",
            "GITHUB_WORKFLOW_REF": WORKFLOW_REF,
            "GITHUB_STEP_SUMMARY": str(tmp_path / "summary.md"),
        },
    )
    entries = (
        [json.loads(line) for line in log.read_text().splitlines()]
        if log.exists()
        else []
    )
    return result, entries


def _signed(entries: list) -> set[str]:
    return {entry[1] for entry in entries if entry[0] == "sign"}


def test_cosign_signs_every_platform_without_native_signing(tmp_path):
    result, entries = _cosign_fallback(tmp_path, macos="cosign", windows="cosign")
    assert result.returncode == 0, result.stdout + result.stderr
    assert _signed(entries) == set(EDGE_ASSETS)
    verified = [entry for entry in entries if entry[0] == "verify"]
    assert {entry[1] for entry in verified} == set(EDGE_ASSETS)
    assert all(
        entry[2] == f"https://github.com/{WORKFLOW_REF}"
        and entry[3] == "https://token.actions.githubusercontent.com"
        for entry in verified
    )
    upload = next(entry for entry in entries if entry[0] == "upload")
    assert upload[1] == "desktop-edge"
    assert upload[2] == sorted(f"{name}.sigstore.json" for name in EDGE_ASSETS)


def test_cosign_signs_only_linux_when_macos_and_windows_sign_natively(tmp_path):
    result, entries = _cosign_fallback(
        tmp_path, macos="notarized", windows="authenticode"
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert _signed(entries) == {
        "ALP_1.0.1-5_amd64.deb",
        "ALP-1.0.1-5-1.x86_64.rpm",
        "ALP_1.0.1-5_amd64.AppImage",
    }
    download = next(entry for entry in entries if entry[0] == "download")
    assert not any(
        fnmatch.fnmatchcase(name, pattern)
        for pattern in download[2]
        for name in ("ALP_universal.dmg", "ALP_x64-setup.exe", "ALP_x64_en-US.msi")
    )


def test_cosign_signs_one_platform_that_lacks_native_signing(tmp_path):
    result, entries = _cosign_fallback(tmp_path, macos="cosign", windows="authenticode")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "ALP_1.0.1-5_universal.dmg" in _signed(entries)
    assert not any(name.endswith((".exe", ".msi")) for name in _signed(entries))


def test_cosign_refuses_a_release_missing_an_installer(tmp_path):
    assets = [name for name in EDGE_ASSETS if not name.endswith(".rpm")]
    result, entries = _cosign_fallback(
        tmp_path, macos="cosign", windows="cosign", assets=assets
    )
    assert result.returncode != 0
    assert "has no *.rpm asset to sign" in result.stdout
    assert _signed(entries) == set()

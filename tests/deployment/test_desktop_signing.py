"""How the desktop release signs: Apple first, then the certificate alone, then no name.

The secrets decide once, before anything is built. An Apple ID with a certificate gives
a notarized app, the certificate alone a Developer ID app, and without a certificate the
app is signed without a name. Half a set of secrets stops the run. Sigstore signs every
published file in all of these cases (test_desktop_release_publish.py).
"""

from __future__ import annotations

import itertools
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github/workflows/desktop.yml"
APPLE_LOGIN = ("APPLE_ID", "APPLE_PASSWORD", "APPLE_TEAM_ID")
APPLE_CERTIFICATE = ("APPLE_CERTIFICATE", "APPLE_CERTIFICATE_PASSWORD")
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


def _executable(path: Path, body: str) -> None:
    path.write_text(body)
    path.chmod(0o755)


# --------------------------------------------------------- choosing a method ----


def _choose(tmp_path: Path, secrets: set[str]):
    output = tmp_path / "output"
    output.unlink(missing_ok=True)
    names = (*APPLE_LOGIN, *APPLE_CERTIFICATE, "WINDOWS_CERTIFICATE")
    result = _bash(
        _step("validate", "Choose the signing method")["run"],
        {
            **{f"HAS_{name}": str(int(name in secrets)) for name in names},
            "GITHUB_OUTPUT": str(output),
            "GITHUB_STEP_SUMMARY": str(tmp_path / "summary"),
        },
    )
    lines = output.read_text().splitlines() if output.exists() else []
    return result, dict(line.split("=", 1) for line in lines)


def test_signing_method_reads_only_whether_secrets_exist():
    names = (*APPLE_LOGIN, *APPLE_CERTIFICATE, "WINDOWS_CERTIFICATE")
    assert _step("validate", "Choose the signing method")["env"] == {
        f"HAS_{name}": "${{ secrets." + name + " != '' && 1 || 0 }}" for name in names
    }


@pytest.mark.parametrize(
    "secrets",
    [
        set(chosen)
        for size in range(6)
        for chosen in itertools.combinations((*APPLE_LOGIN, *APPLE_CERTIFICATE), size)
    ],
    ids=lambda secrets: "+".join(sorted(secrets)) or "none",
)
def test_every_set_of_apple_secrets_has_one_answer(tmp_path, secrets):
    login = secrets & set(APPLE_LOGIN)
    certificate = secrets & set(APPLE_CERTIFICATE)
    result, outputs = _choose(tmp_path, secrets)

    if len(login) in (1, 2):
        assert result.returncode == 1
        missing = " ".join(name for name in APPLE_LOGIN if name not in secrets)
        assert f"missing: {missing}\n" in result.stdout
        assert outputs == {}
        return
    if len(certificate) == 1:
        assert result.returncode == 1
        (missing,) = set(APPLE_CERTIFICATE) - secrets
        assert f"missing: {missing}\n" in result.stdout
        assert outputs == {}
        return

    assert result.returncode == 0, result.stdout + result.stderr
    if login and certificate:
        assert outputs["macos"] == "notarized"
        assert "Apple" not in result.stdout.replace("::warning::WINDOWS", "")
    elif certificate:
        assert outputs["macos"] == "certificate"
        assert "but not notarized" in result.stdout
    else:
        assert outputs["macos"] == "cosign"
        assert "APPLE_CERTIFICATE is not set" in result.stdout
        # An Apple ID alone signs nothing, so the run says that it goes unused.
        assert ("go unused" in result.stdout) is bool(login)


def test_windows_is_signed_when_its_certificate_is_set(tmp_path):
    result, outputs = _choose(tmp_path, {"WINDOWS_CERTIFICATE"})
    assert result.returncode == 0, result.stdout + result.stderr
    assert outputs["windows"] == "authenticode"
    assert "WINDOWS_CERTIFICATE is not set" not in result.stdout

    result, outputs = _choose(tmp_path, set())
    assert outputs["windows"] == "cosign"
    assert "WINDOWS_CERTIFICATE is not set" in result.stdout


# ------------------------------------------------------------------ Apple ----


def test_only_the_steps_that_use_the_apple_secrets_get_them():
    seen: dict[str, set[str]] = {}
    for job in _jobs().values():
        for step in job["steps"]:
            env = json.dumps(step.get("env", {}))
            for name in (*APPLE_LOGIN, *APPLE_CERTIFICATE):
                if f"secrets.{name} }}}}" in env:
                    seen.setdefault(step["name"], set()).add(name)
    assert seen == {
        "Check the Apple notary login": set(APPLE_LOGIN),
        "Bundle and sign the Mac app": {*APPLE_LOGIN, *APPLE_CERTIFICATE},
    }


@pytest.mark.parametrize(
    ("signing", "exported"),
    [
        ("notarized", {*APPLE_LOGIN, *APPLE_CERTIFICATE}),
        ("certificate", set(APPLE_CERTIFICATE)),
        ("cosign", set()),
    ],
)
def test_tauri_sees_only_the_secrets_of_the_chosen_method(tmp_path, signing, exported):
    """Tauri imports a certificate and notarizes as soon as a variable exists, even
    when it is empty."""
    seen = tmp_path / "seen.json"
    _executable(
        tmp_path / "npx",
        "#!/usr/bin/env python3\n"
        "import json, os, sys\n"
        "names = {k: v for k, v in os.environ.items() if k.startswith('APPLE_')}\n"
        "json.dump([sys.argv[1:], names], open(os.environ['SEEN'], 'w'))\n",
    )
    values = {
        # base64 over several lines, as `base64` prints it on Linux.
        "APPLE_CERTIFICATE": "MIIKcAIBAzCCCjYGCSqGSIb3DQEHAaCC\nBMgwggTEAgEAMII=",
        "APPLE_CERTIFICATE_PASSWORD": "p@ss=word with $paces",
        "APPLE_ID": "release@example.com",
        "APPLE_PASSWORD": "abcd-efgh-ijkl-mnop",
        "APPLE_TEAM_ID": "ABCDE12345",
    }
    script = _step("build", "Bundle and sign the Mac app")["run"]
    result = _bash(
        script.replace("${{ matrix.args }}", "--target universal-apple-darwin"),
        {
            "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
            "SEEN": str(seen),
            "MACOS_SIGNING": signing,
            "CERT": values["APPLE_CERTIFICATE"],
            "CERT_PASS": values["APPLE_CERTIFICATE_PASSWORD"],
            "A_ID": values["APPLE_ID"],
            "A_PASS": values["APPLE_PASSWORD"],
            "A_TEAM": values["APPLE_TEAM_ID"],
        },
    )
    assert result.returncode == 0, result.stdout + result.stderr
    command, names = json.loads(seen.read_text())
    assert command[:2] == ["tauri", "bundle"]
    assert names == {name: values[name] for name in exported}


CASES = {
    "notarized": "Developer ID Application",
    "certificate": "Developer ID Application",
    "cosign": None,
}


def _release_config(tmp_path: Path, *, macos: str = "cosign", thumbprint: str = ""):
    (tmp_path / "frontend/src-tauri").mkdir(parents=True)
    result = _bash(
        _step("build", "Write Tauri release config")["run"],
        {
            "VERSION": "1.0.0",
            "MACOS_SIGNING": macos,
            "OLLAMA_TARGET": "x86_64-pc-windows-msvc",
            "WINDOWS_CERTIFICATE_THUMBPRINT": thumbprint,
        },
        cwd=tmp_path,
    )
    path = tmp_path / "frontend/src-tauri/tauri.release.conf.json"
    return result, json.loads(path.read_text()) if path.exists() else None


@needs_node
@pytest.mark.parametrize(("macos", "identity"), CASES.items())
def test_the_certificate_wins_over_the_nameless_identity(tmp_path, macos, identity):
    """Tauri refuses a certificate whose name does not contain the configured identity,
    and tauri.conf.json configures "-" for builds without one."""
    config = json.loads((ROOT / "frontend/src-tauri/tauri.conf.json").read_text())
    assert config["bundle"]["macOS"]["signingIdentity"] == "-"
    result, release = _release_config(tmp_path, macos=macos)
    assert result.returncode == 0, result.stderr
    assert release["bundle"].get("macOS", {}).get("signingIdentity") == identity


ADHOC = """\
Executable=/tmp/ALP.app/Contents/MacOS/alp-desktop
Identifier=com.devsolux.alp
CodeDirectory v=20500 size=1 flags=0x10002(adhoc,runtime) hashes=1+7 location=embedded
Signature=adhoc
TeamIdentifier=not set
"""
DEVELOPER_ID = """\
Executable=/tmp/ALP.app/Contents/MacOS/alp-desktop
Identifier=com.devsolux.alp
CodeDirectory v=20500 size=1 flags=0x10000(runtime) hashes=1+7 location=embedded
Authority=Developer ID Application: Example (BJN7MCFNM8)
Authority=Developer ID Certification Authority
Authority=Apple Root CA
Timestamp=24 Dec 2026 at 15:00:00
TeamIdentifier=BJN7MCFNM8
"""


def _verify_app(tmp_path: Path, signing: str, details: str, **env: str):
    log = tmp_path / "log"
    for tool in ("codesign", "xcrun", "spctl"):
        _executable(
            tmp_path / tool,
            f'#!/bin/bash\necho "{tool} $*" >> "$LOG"\n'
            f'[ "$FAILS" = {tool} ] && exit 1\n'
            '[ "$1" = --display ] && printf "%s" "$DETAILS" >&2\nexit 0\n',
        )
    _executable(tmp_path / "plutil", '#!/bin/bash\necho "$BUILT"\n')
    result = _bash(
        _step("build", "Verify the Mac app")["run"],
        {
            "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
            "LOG": str(log),
            "APP": "bundle/macos/ALP.app",
            "VERSION": "1.0.0",
            "BUILT": "1.0.0",
            "TEAM": _step("build", "Verify the Mac app")["env"]["TEAM"],
            "MACOS_SIGNING": signing,
            "DETAILS": details,
            "FAILS": "",
            **env,
        },
    )
    return result, log.read_text()


@pytest.mark.parametrize(
    ("signing", "details"),
    [
        ("notarized", DEVELOPER_ID),
        ("certificate", DEVELOPER_ID),
        ("cosign", ADHOC),
    ],
)
def test_the_finished_mac_app_is_verified(tmp_path, signing, details):
    result, log = _verify_app(tmp_path, signing, details)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "codesign --verify --deep --strict" in log
    notarized = signing == "notarized"
    assert ("xcrun stapler validate" in log) is notarized
    assert ("spctl --assess --type execute" in log) is notarized


@pytest.mark.parametrize(
    ("signing", "details", "env", "message"),
    [
        # A certificate that did not take effect must never pass as "no name".
        ("certificate", ADHOC, {}, "not from a Developer ID certificate"),
        ("notarized", ADHOC, {}, "not from a Developer ID certificate"),
        ("cosign", DEVELOPER_ID, {}, "it must have no name"),
        (
            "certificate",
            DEVELOPER_ID.replace("TeamIdentifier=BJN7MCFNM8", "TeamIdentifier=OTHER"),
            {},
            "not from team BJN7MCFNM8",
        ),
        (
            "certificate",
            DEVELOPER_ID.replace("0x10000(runtime)", "0x0(none)"),
            {},
            "the hardened runtime is off",
        ),
        (
            "certificate",
            DEVELOPER_ID.replace("Timestamp=", "Signed Time="),
            {},
            "no timestamp",
        ),
        (
            "cosign",
            ADHOC.replace("com.devsolux.alp", "com.example.alp"),
            {},
            "the bundle ID is not com.devsolux.alp",
        ),
        ("cosign", ADHOC, {"BUILT": "1.0.1"}, "version 1.0.1 instead of 1.0.0"),
        ("cosign", ADHOC, {"FAILS": "codesign"}, ""),
        ("notarized", DEVELOPER_ID, {"FAILS": "xcrun"}, ""),
        ("notarized", DEVELOPER_ID, {"FAILS": "spctl"}, ""),
    ],
)
def test_a_wrong_mac_signature_stops_the_release(
    tmp_path, signing, details, env, message
):
    result, _ = _verify_app(tmp_path, signing, details, **env)
    assert result.returncode != 0
    assert message in result.stdout


# ---------------------------------------------------------------- Windows ----


def test_windows_certificate_is_imported_only_on_windows():
    step = _step("build", "Import Windows signing certificate")
    assert step["if"] == "runner.os == 'Windows'"
    assert step["shell"] == "pwsh"
    assert step["env"] == {
        "WINDOWS_CERTIFICATE": "${{ secrets.WINDOWS_CERTIFICATE }}",
        "WINDOWS_CERTIFICATE_PASSWORD": "${{ secrets.WINDOWS_CERTIFICATE_PASSWORD }}",
    }
    config = _step("build", "Write Tauri release config")
    assert config["env"]["WINDOWS_CERTIFICATE_THUMBPRINT"] == (
        "${{ steps.windows-signing.outputs.thumbprint }}"
    )


@needs_node
def test_release_config_signs_windows_with_the_imported_certificate(tmp_path):
    thumbprint = "A1B1A2B2A3B3A4B4A5B5A6B6A7B7A8B8A9B9A0B0"
    result, config = _release_config(tmp_path, thumbprint=thumbprint)
    assert result.returncode == 0, result.stderr
    assert config["bundle"]["windows"] == {"certificateThumbprint": thumbprint}


@needs_node
def test_release_config_without_a_certificate_leaves_windows_unsigned(tmp_path):
    result, config = _release_config(tmp_path)
    assert result.returncode == 0, result.stderr
    assert "windows" not in config["bundle"]


@needs_node
def test_release_config_rejects_a_malformed_thumbprint(tmp_path):
    result, config = _release_config(tmp_path, thumbprint="not-a-thumbprint")
    assert result.returncode != 0
    assert config is None


def test_authenticode_signatures_are_verified_after_the_build():
    step = _step("build", "Verify the Authenticode signatures")
    assert step["if"] == (
        "runner.os == 'Windows' && "
        "needs.validate.outputs.windows_signing == 'authenticode'"
    )
    assert "Get-AuthenticodeSignature" in step["run"]
    assert "TimeStamperCertificate" in step["run"]

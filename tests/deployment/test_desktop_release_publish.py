"""Stable releases must stay private until every updater artifact is checked,
and installed apps are only ever offered stable releases."""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]


def test_stable_publication_waits_for_every_build_and_manifest():
    jobs = yaml.safe_load((ROOT / ".github/workflows/desktop.yml").read_text())["jobs"]
    build = jobs["build-and-release"]
    platforms = {item["platform"] for item in build["strategy"]["matrix"]["include"]}
    assert platforms == {"ubuntu-24.04", "macos-26", "windows-latest", "windows-11-arm"}
    action = next(step for step in build["steps"] if step.get("id") == "tauri-build")
    stable_only = "startsWith(github.ref, 'refs/tags/desktop-v')"
    assert action["with"]["releaseDraft"] == "${{ " + stable_only + " }}"
    # Nothing is published before the cosign bundles are in the draft.
    assert jobs["verify-release"]["needs"] == ["build-and-release", "cosign-fallback"]
    publish = jobs["publish-stable-release"]
    assert publish["needs"] == ["verify-release"]
    assert publish["if"] == stable_only
    assert "always()" not in publish["if"]
    assert jobs["refresh-stable-channel"]["needs"] == ["publish-stable-release"]


@pytest.mark.parametrize(
    "bundles",
    [
        [],  # every platform signed natively: no cosign bundles
        ["ALP_1.0.0_amd64.deb.sigstore.json", "ALP_1.0.0_universal.dmg.sigstore.json"],
    ],
)
def test_download_aliases_copy_the_verified_versioned_files(tmp_path, bundles):
    jobs = yaml.safe_load((ROOT / ".github/workflows/desktop.yml").read_text())["jobs"]
    script = next(
        step["run"]
        for step in jobs["publish-stable-release"]["steps"]
        if step["name"] == "Add stable download aliases"
    )
    gh = tmp_path / "gh"
    gh.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, sys\n"
        "from pathlib import Path\n"
        "args = sys.argv[1:]\n"
        "if args[:2] == ['release', 'view'] and '--json' in args:\n"
        "    print(os.environ['BUNDLES'])\n"
        "elif args[:2] == ['release', 'download']:\n"
        "    source = args[args.index('--pattern') + 1]\n"
        "    folder = Path(args[args.index('--dir') + 1])\n"
        "    (folder / source).write_text(source)\n"
        "elif args[:2] == ['release', 'upload']:\n"
        "    artifact = Path(args[3])\n"
        "    with open(os.environ['UPLOAD_LOG'], 'a') as log:\n"
        "        log.write(json.dumps([artifact.name, artifact.read_text()]) + '\\n')\n"
        "else:\n"
        "    sys.exit(2)\n"
    )
    gh.chmod(0o755)
    log = tmp_path / "uploads.jsonl"
    result = subprocess.run(
        ["bash", "-e", "-o", "pipefail", "-c", script],
        env={
            **os.environ,
            "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
            "STABLE_TAG": "desktop-v1.0.0",
            "GITHUB_REPOSITORY": "devsolux/alp",
            "RUNNER_TEMP": str(tmp_path / "runner temp"),
            "UPLOAD_LOG": str(log),
            "BUNDLES": "\n".join(bundles),
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    uploads = dict(json.loads(line) for line in log.read_text().splitlines())
    expected = {
        "ALP_universal.dmg": "ALP_1.0.0_universal.dmg",
        "ALP_x64-setup.exe": "ALP_1.0.0_x64-setup.exe",
        "ALP_arm64-setup.exe": "ALP_1.0.0_arm64-setup.exe",
        "ALP_amd64.deb": "ALP_1.0.0_amd64.deb",
        "ALP_x86_64.rpm": "ALP-1.0.0-1.x86_64.rpm",
        "ALP_amd64.AppImage": "ALP_1.0.0_amd64.AppImage",
    }
    # An alias carries the cosign bundle of the file it copies, when there is one.
    if bundles:
        expected["ALP_amd64.deb.sigstore.json"] = "ALP_1.0.0_amd64.deb.sigstore.json"
        expected["ALP_universal.dmg.sigstore.json"] = (
            "ALP_1.0.0_universal.dmg.sigstore.json"
        )
    assert uploads == expected


STABLE_ONLY = "startsWith(github.ref, 'refs/tags/desktop-v')"
needs_jq = pytest.mark.skipif(shutil.which("jq") is None, reason="needs jq")


def _jobs() -> dict:
    return yaml.safe_load((ROOT / ".github/workflows/desktop.yml").read_text())["jobs"]


def _step(job: str, name: str) -> dict:
    return next(step for step in _jobs()[job]["steps"] if step.get("name") == name)


def test_only_stable_builds_are_signed_for_update():
    """Edge builds get no updater signature and no manifest, so no app can take one."""
    build = _jobs()["build-and-release"]
    action = next(step for step in build["steps"] if step.get("id") == "tauri-build")
    assert action["with"]["uploadUpdaterJson"] == "${{ " + STABLE_ONLY + " }}"
    for name in ("TAURI_SIGNING_PRIVATE_KEY", "TAURI_SIGNING_PRIVATE_KEY_PASSWORD"):
        assert action["env"][name] == (
            "${{ " + STABLE_ONLY + " && secrets." + name + " || '' }}"
        )
    release_config = _step("build-and-release", "Write Tauri release config")
    assert release_config["env"]["STABLE"] == "${{ " + STABLE_ONLY + " }}"
    assert (
        "createUpdaterArtifacts: process.env.STABLE === 'true'" in release_config["run"]
    )
    verify = _step("build-and-release", "Verify release metadata and updater signature")
    assert "Edge build has updater signatures" in verify["run"]
    assert _jobs()["verify-release"]["if"] == STABLE_ONLY


def test_channel_updates_are_serialized():
    job = _jobs()["refresh-stable-channel"]
    assert job["if"] == STABLE_ONLY
    assert job["concurrency"] == {
        "group": "desktop-latest-channel",
        "cancel-in-progress": False,
    }


@pytest.mark.parametrize(
    ("tag", "manifest_version", "ok"),
    [
        ("desktop-v1.0.0", "1.0.0", True),
        ("desktop-v1.0.0-rc1", "1.0.0", False),
        ("desktop-v1.0", "1.0.0", False),
        ("desktop-v1.0.1", "1.0.0", False),
    ],
)
@needs_jq
def test_stable_tag_must_be_a_release_version_matching_the_manifest(
    tmp_path, tag, manifest_version, ok
):
    script = _step("validate", "Check the stable release version")["run"]
    conf = tmp_path / "frontend/src-tauri/tauri.conf.json"
    conf.parent.mkdir(parents=True)
    conf.write_text(json.dumps({"version": manifest_version}))
    result = subprocess.run(
        ["bash", "-e", "-o", "pipefail", "-c", script],
        cwd=tmp_path,
        env={**os.environ, "STABLE_TAG": tag},
        capture_output=True,
        text=True,
        check=False,
    )
    assert (result.returncode == 0) is ok, result.stdout + result.stderr


def _manifest(version: str, tag: str) -> dict:
    url = f"https://github.com/devsolux/alp/releases/download/{tag}/ALP.app.tar.gz"
    return {
        "version": version,
        "platforms": {"darwin-aarch64": {"signature": "sig", "url": url}},
    }


def _refresh_channel(tmp_path: Path, tag: str, releases: dict[str, dict | None]):
    """Run the refresh-stable-channel script against a stub gh.

    ``releases`` maps a release tag to its latest.json, or to ``None`` for a release
    without one.
    """
    script = _step(
        "refresh-stable-channel", "Point desktop-latest at this stable release"
    )["run"]
    state = tmp_path / "releases.json"
    state.write_text(json.dumps(releases))
    log = tmp_path / "gh.log"
    gh = tmp_path / "bin" / "gh"
    gh.parent.mkdir()
    gh.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, sys\n"
        "from pathlib import Path\n"
        "args = sys.argv[1:]\n"
        "releases = json.loads(Path(os.environ['RELEASES']).read_text())\n"
        "def log(*entry):\n"
        "    with open(os.environ['GH_LOG'], 'a') as f:\n"
        "        f.write(json.dumps(entry) + '\\n')\n"
        "if args[:2] == ['release', 'view']:\n"
        "    sys.exit(0 if args[2] in releases else 1)\n"
        "if args[:2] == ['release', 'download']:\n"
        "    manifest = releases.get(args[2])\n"
        "    if manifest is None:\n"
        "        sys.exit(1)\n"
        "    folder = Path(args[args.index('--dir') + 1])\n"
        "    (folder / 'latest.json').write_text(json.dumps(manifest))\n"
        "    sys.exit(0)\n"
        "if args[:2] == ['release', 'create']:\n"
        "    log('create', args[2], '--prerelease' in args)\n"
        "    sys.exit(0)\n"
        "if args[:2] == ['release', 'upload']:\n"
        "    log('upload', args[2], json.loads(Path(args[3]).read_text())['version'])\n"
        "    sys.exit(0)\n"
        "sys.exit(2)\n"
    )
    gh.chmod(0o755)
    result = subprocess.run(
        ["bash", "-e", "-o", "pipefail", "-c", script],
        env={
            **os.environ,
            "PATH": f"{gh.parent}{os.pathsep}{os.environ['PATH']}",
            "STABLE_TAG": tag,
            "GITHUB_REPOSITORY": "devsolux/alp",
            "RUNNER_TEMP": str(tmp_path / "runner temp"),
            "RELEASES": str(state),
            "GH_LOG": str(log),
        },
        capture_output=True,
        text=True,
        check=False,
    )
    entries = (
        [json.loads(line) for line in log.read_text().splitlines()]
        if log.exists()
        else []
    )
    return result, entries


@needs_jq
def test_first_stable_release_creates_the_channel(tmp_path):
    tag = "desktop-v1.0.0"
    result, log = _refresh_channel(tmp_path, tag, {tag: _manifest("1.0.0", tag)})
    assert result.returncode == 0, result.stdout + result.stderr
    assert log == [
        ["create", "desktop-latest", True],
        ["upload", "desktop-latest", "1.0.0"],
    ]


@needs_jq
def test_newer_stable_release_moves_the_channel(tmp_path):
    tag = "desktop-v1.0.1"
    releases = {
        tag: _manifest("1.0.1", tag),
        "desktop-latest": _manifest("1.0.0", "desktop-v1.0.0"),
    }
    result, log = _refresh_channel(tmp_path, tag, releases)
    assert result.returncode == 0, result.stdout + result.stderr
    assert log == [["upload", "desktop-latest", "1.0.1"]]


@needs_jq
def test_channel_never_moves_back(tmp_path):
    tag = "desktop-v1.0.9"
    releases = {
        tag: _manifest("1.0.9", tag),
        "desktop-latest": _manifest("1.0.10", "desktop-v1.0.10"),
    }
    result, log = _refresh_channel(tmp_path, tag, releases)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "never moves back" in result.stdout
    assert log == []


@pytest.mark.parametrize(
    "manifest",
    [
        _manifest("1.0.2", "desktop-v1.0.1"),  # announces another version
        _manifest("1.0.1-500", "desktop-v1.0.1"),  # a pre-release
        _manifest("1.0.1", "desktop-edge"),  # points at edge assets
        {"version": "1.0.1", "platforms": {}},  # nothing to install
    ],
)
@needs_jq
def test_channel_refuses_a_manifest_that_is_not_this_stable_release(tmp_path, manifest):
    tag = "desktop-v1.0.1"
    releases = {tag: manifest, "desktop-latest": _manifest("1.0.0", "desktop-v1.0.0")}
    result, log = _refresh_channel(tmp_path, tag, releases)
    assert result.returncode != 0
    assert log == []

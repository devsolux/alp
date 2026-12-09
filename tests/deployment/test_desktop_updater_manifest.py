"""The update manifest of a stable release names its public downloads.

tauri-action writes ``latest.json`` while the stable release is a draft, so every
platform's ``url`` is the API address of an asset. ``refresh-stable-channel``
offers installed apps only a manifest whose links sit under
``/releases/download/<tag>/``, so after publishing, ``publish-stable-release``
runs ``point-updater-manifest.mjs`` to switch to those links. Without it, the
first stable release (desktop-v1.0.0) published but never reached the channel.

The edge build had a race of its own: each platform build created
``desktop-edge`` when it was missing, and the losers failed with "Published
releases must have a valid tag". ``clean-release`` now creates it once.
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
SCRIPT = ROOT / "frontend/src-tauri/scripts/point-updater-manifest.mjs"
WORKFLOW = ROOT / ".github/workflows/desktop.yml"
REPO = "devsolux/alp"
TAG = "desktop-v1.0.0"
API = f"https://api.github.com/repos/{REPO}/releases/assets"
DOWNLOADS = f"https://github.com/{REPO}/releases/download/{TAG}/"
FILES = {
    "linux-x86_64": (101, "ALP_1.0.0_amd64.AppImage"),
    "windows-x86_64": (102, "ALP_1.0.0_x64_en-US.msi"),
    "darwin-universal": (103, "ALP_1.0.0_universal.app.tar.gz"),
    "windows-aarch64": (104, "ALP_1.0.0_arm64-setup.exe"),
}

needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="needs node")


def _jobs():
    return yaml.safe_load(WORKFLOW.read_text())["jobs"]


def _step(job: str, name: str) -> dict:
    return next(step for step in _jobs()[job]["steps"] if step.get("name") == name)


def _draft_manifest() -> dict:
    """latest.json as tauri-action writes it into the draft."""
    return {
        "version": "1.0.0",
        "pub_date": "2026-12-09T00:40:00Z",
        "platforms": {
            platform: {"signature": f"sig-{asset_id}", "url": f"{API}/{asset_id}"}
            for platform, (asset_id, _) in FILES.items()
        },
    }


def _assets(published: bool = True) -> list[list[dict]]:
    """The asset list in pages, as ``gh api --paginate --slurp`` prints it."""
    base = (
        DOWNLOADS
        if published
        else f"https://github.com/{REPO}/releases/download/untagged-1a2b/"
    )
    assets = [
        {
            "id": asset_id,
            "name": name,
            "url": f"{API}/{asset_id}",
            "browser_download_url": base + name,
        }
        for asset_id, name in FILES.values()
    ]
    return [assets[:2], assets[2:]]


def _point(tmp_path: Path, manifest: dict, assets, *, tag: str = TAG):
    latest = tmp_path / "latest.json"
    latest.write_text(json.dumps(manifest))
    listing = tmp_path / "assets.json"
    listing.write_text(json.dumps(assets))
    result = subprocess.run(
        ["node", str(SCRIPT), str(latest), str(listing), REPO, tag],
        capture_output=True,
        text=True,
        check=False,
    )
    return result, json.loads(latest.read_text())


@needs_node
def test_each_platform_gets_its_public_download_link(tmp_path):
    result, manifest = _point(tmp_path, _draft_manifest(), _assets())
    assert result.returncode == 0, result.stderr
    for platform, (asset_id, name) in FILES.items():
        entry = manifest["platforms"][platform]
        assert entry["url"] == DOWNLOADS + name
        assert entry["signature"] == f"sig-{asset_id}"
    assert manifest["version"] == "1.0.0"
    assert manifest["pub_date"] == "2026-12-09T00:40:00Z"


@needs_node
def test_running_it_again_changes_nothing(tmp_path):
    _, once = _point(tmp_path, _draft_manifest(), _assets())
    result, twice = _point(tmp_path, once, _assets())
    assert result.returncode == 0, result.stderr
    assert twice == once


@needs_node
def test_a_draft_has_no_public_links_yet(tmp_path):
    result, manifest = _point(tmp_path, _draft_manifest(), _assets(published=False))
    assert result.returncode != 0
    assert "publish the release first" in result.stderr
    assert manifest == _draft_manifest(), "a failed run leaves the manifest alone"


@needs_node
def test_a_link_outside_the_release_is_refused(tmp_path):
    manifest = _draft_manifest()
    manifest["platforms"]["linux-x86_64"]["url"] = f"{API}/999"
    result, _ = _point(tmp_path, manifest, _assets())
    assert result.returncode != 0
    assert "is not an asset of desktop-v1.0.0" in result.stderr


@needs_node
@pytest.mark.parametrize(
    "tag", ["desktop-edge", "v1.0.0", "desktop-v1.0.0-rc1", "../x"]
)
def test_only_a_stable_desktop_tag_is_accepted(tmp_path, tag):
    result, _ = _point(tmp_path, _draft_manifest(), _assets(), tag=tag)
    assert result.returncode != 0
    assert "not a stable desktop tag" in result.stderr


@needs_node
def test_a_manifest_without_platforms_is_refused(tmp_path):
    result, _ = _point(tmp_path, {"version": "1.0.0", "platforms": {}}, _assets())
    assert result.returncode != 0
    assert "lists no platforms" in result.stderr


def _gh_stub(tmp_path: Path, script: str) -> Path:
    gh = tmp_path / "bin" / "gh"
    gh.parent.mkdir(exist_ok=True)
    gh.write_text("#!/usr/bin/env python3\n" + script)
    gh.chmod(0o755)
    return gh


@needs_node
def test_publishing_points_the_manifest_before_the_channel_reads_it(tmp_path):
    steps = [step.get("name") for step in _jobs()["publish-stable-release"]["steps"]]
    assert steps.index(
        "Point the update manifest at the published downloads"
    ) > steps.index("Publish verified stable release")

    run = _step(
        "publish-stable-release", "Point the update manifest at the published downloads"
    )["run"]
    state = tmp_path / "state"
    state.mkdir()
    (state / "draft.json").write_text(json.dumps(_draft_manifest()))
    (state / "assets.json").write_text(json.dumps(_assets()))
    gh = _gh_stub(
        tmp_path,
        "import os, shutil, sys\n"
        "from pathlib import Path\n"
        "state = Path(os.environ['STATE'])\n"
        "args = sys.argv[1:]\n"
        "if args[:2] == ['release', 'download']:\n"
        "    folder = Path(args[args.index('--dir') + 1])\n"
        "    shutil.copy(state / 'draft.json', folder / 'latest.json')\n"
        "elif args[:2] == ['release', 'view']:\n"
        "    print(4242)\n"
        "elif args[0] == 'api' and '/releases/4242/assets' in args[1]:\n"
        "    print((state / 'assets.json').read_text())\n"
        "elif args[:2] == ['release', 'upload']:\n"
        "    shutil.copy(args[3], state / 'uploaded.json')\n"
        "else:\n"
        "    sys.exit(2)\n",
    )
    result = subprocess.run(
        ["bash", "-e", "-o", "pipefail", "-c", run],
        cwd=ROOT,
        env={
            **os.environ,
            "PATH": f"{gh.parent}{os.pathsep}{os.environ['PATH']}",
            "STABLE_TAG": TAG,
            "GITHUB_REPOSITORY": REPO,
            "RUNNER_TEMP": str(tmp_path / "runner temp"),
            "STATE": str(state),
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    uploaded = json.loads((state / "uploaded.json").read_text())
    # The rule refresh-stable-channel applies before it offers a manifest.
    refresh = _step(
        "refresh-stable-channel", "Point desktop-latest at this stable release"
    )["run"]
    assert 'contains("/releases/download/" + $tag + "/")' in refresh
    assert all(
        entry["url"].startswith(DOWNLOADS) for entry in uploaded["platforms"].values()
    )


def test_every_build_uploads_to_one_edge_release():
    jobs = _jobs()
    clean = jobs["clean-release"]
    assert clean["outputs"]["edge_release_id"] == "${{ steps.edge-release.outputs.id }}"
    edge = next(step for step in clean["steps"] if step.get("id") == "edge-release")
    assert edge["if"] == "!startsWith(github.ref, 'refs/tags/desktop-v')"
    action = next(
        step
        for step in jobs["build-and-release"]["steps"]
        if step.get("id") == "tauri-build"
    )
    assert action["with"]["releaseId"] == (
        "${{ needs.clean-release.outputs.stable_release_id"
        " || needs.clean-release.outputs.edge_release_id }}"
    )


@pytest.mark.parametrize("exists", [False, True])
def test_the_edge_release_is_created_once(tmp_path, exists):
    run = next(
        step
        for step in _jobs()["clean-release"]["steps"]
        if step.get("id") == "edge-release"
    )["run"]
    log = tmp_path / "gh.log"
    marker = tmp_path / "created"
    if exists:
        marker.write_text("")
    gh = _gh_stub(
        tmp_path,
        "import os, sys\n"
        "from pathlib import Path\n"
        "args = sys.argv[1:]\n"
        "marker = Path(os.environ['MARKER'])\n"
        "with open(os.environ['GH_LOG'], 'a') as f:\n"
        "    f.write(' '.join(args) + '\\n')\n"
        "if args[:2] == ['release', 'view']:\n"
        "    if not marker.exists():\n"
        "        sys.exit(1)\n"
        "    if '--json' in args:\n"
        "        print(777)\n"
        "elif args[:2] == ['release', 'create']:\n"
        "    marker.write_text('')\n"
        "else:\n"
        "    sys.exit(2)\n",
    )
    output = tmp_path / "github_output"
    result = subprocess.run(
        ["bash", "-e", "-o", "pipefail", "-c", run],
        env={
            **os.environ,
            "PATH": f"{gh.parent}{os.pathsep}{os.environ['PATH']}",
            "GITHUB_REPOSITORY": REPO,
            "GITHUB_SHA": "e5c98add290c4d3f0d1458a397faf4d8e274e043",
            "GITHUB_OUTPUT": str(output),
            "GH_LOG": str(log),
            "MARKER": str(marker),
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert output.read_text() == "id=777\n"
    creates = [
        line
        for line in log.read_text().splitlines()
        if line.startswith("release create")
    ]
    if exists:
        assert creates == []
    else:
        assert len(creates) == 1
        assert "desktop-edge" in creates[0]
        assert "--prerelease" in creates[0]
        assert "--target e5c98add290c4d3f0d1458a397faf4d8e274e043" in creates[0]

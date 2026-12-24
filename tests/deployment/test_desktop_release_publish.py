"""What a tag publishes: ``vX.Y.Z`` a stable release, ``vX.Y.Z.devN`` an edge build.

SoluxHub installs the Mac app from the release of a plain version tag, so an edge build
must never look like one, and nothing is published before every file has its Sigstore
bundle.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github/workflows/desktop.yml"
WORKFLOW_REF = "devsolux/alp/.github/workflows/desktop.yml@refs/tags/v1.0.1"


def _workflow() -> dict:
    return yaml.safe_load(WORKFLOW.read_text())


def _step(job: str, name: str) -> dict:
    steps = _workflow()["jobs"][job]["steps"]
    return next(step for step in steps if step.get("name") == name)


def _bash(script: str, env: dict[str, str], cwd: Path):
    return subprocess.run(
        ["bash", "--noprofile", "--norc", "-e", "-o", "pipefail", "-c", script],
        cwd=cwd,
        env={**os.environ, **env},
        capture_output=True,
        text=True,
        check=False,
    )


def _tools(tmp_path: Path, **scripts: str) -> dict[str, str]:
    """Stand-ins for programs that reach the network, and the environment to use."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    for name, body in scripts.items():
        (bin_dir / name).write_text(body)
        (bin_dir / name).chmod(0o755)
    runner_temp = tmp_path / "runner temp"
    runner_temp.mkdir(exist_ok=True)
    return {
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "LOG": str(tmp_path / "log.jsonl"),
        "RUNNER_TEMP": str(runner_temp),
        "GITHUB_REPOSITORY": "devsolux/alp",
        "GITHUB_SERVER_URL": "https://github.com",
        "GITHUB_SHA": "0123456789abcdef0123456789abcdef01234567",
        "GITHUB_STEP_SUMMARY": str(tmp_path / "summary.md"),
    }


def _log(env: dict[str, str]) -> list[list]:
    path = Path(env["LOG"])
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines()]


# ------------------------------------------------------- the shape of a run ----


def test_only_version_tags_and_manual_runs_start_it():
    workflow = _workflow()
    # YAML 1.1 reads a bare `on:` key as True.
    assert workflow[True] == {"push": {"tags": ["v*"]}, "workflow_dispatch": None}
    assert workflow["permissions"] == {"contents": "read"}


def test_nothing_is_published_before_every_file_is_built_and_signed():
    jobs = _workflow()["jobs"]
    platforms = {
        item["platform"] for item in jobs["build"]["strategy"]["matrix"]["include"]
    }
    assert platforms == {"ubuntu-24.04", "macos-26", "windows-2025", "windows-11-arm"}
    assert jobs["build"]["needs"] == ["validate"]
    assert jobs["sign"]["needs"] == ["validate", "build"]
    assert jobs["publish"]["needs"] == ["validate", "sign"]
    assert not any("if" in job for job in jobs.values())


def test_each_job_gets_only_the_permission_it_uses():
    jobs = _workflow()["jobs"]
    assert {name: job["permissions"] for name, job in jobs.items()} == {
        "validate": {"contents": "read"},
        "build": {"contents": "read"},
        "sign": {"id-token": "write"},
        "publish": {"contents": "write"},
    }
    # The jobs that can sign or publish run no code of the repository.
    for name in ("sign", "publish"):
        uses = [step.get("uses", "") for step in jobs[name]["steps"]]
        assert not any(action.startswith("actions/checkout") for action in uses)


# ------------------------------------------------------ choosing the version ----

GH_VIEW = """#!/bin/bash
[ "$1 $2" = "release view" ] || exit 2
[ -n "$DRAFT" ] || { echo "release not found" >&2; exit 1; }
echo "$DRAFT"
"""


def _choose(tmp_path: Path, ref: str, event: str, *, manifest="1.0.1", draft=""):
    """Runs the step in a repository of three commits, tagged v1.0.0 at the first."""
    repo = tmp_path / "repo"
    (repo / "scripts/ci").mkdir(parents=True)
    (repo / "scripts/ci/check-versions.py").write_text(f"print('{manifest}')\n")

    def git(*args: str) -> None:
        subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
            cwd=repo,
            env={**os.environ, "GIT_CONFIG_GLOBAL": os.devnull},
            check=True,
            capture_output=True,
        )

    git("init", "--quiet")
    for number in range(3):
        git("commit", "--quiet", "--allow-empty", "--message", f"commit {number}")
        if number == 0:
            for tag in ("v1.0.0", "v1.0.0.dev9", "v2.0.0-rc1", "desktop-v3.0.0"):
                git("tag", tag)
    env = _tools(tmp_path, gh=GH_VIEW)
    output = tmp_path / "output"
    result = _bash(
        _step("validate", "Choose the release and its version")["run"],
        {
            **env,
            "DRAFT": draft,
            "GITHUB_REF": ref,
            "GITHUB_REF_NAME": ref.split("/", 2)[2],
            "GITHUB_EVENT_NAME": event,
            "GITHUB_OUTPUT": str(output),
        },
        repo,
    )
    lines = output.read_text().splitlines() if output.exists() else []
    return result, dict(line.split("=", 1) for line in lines)


@pytest.mark.parametrize(
    ("ref", "event", "stable", "version"),
    [
        ("refs/tags/v1.0.1", "push", "true", "1.0.1"),
        ("refs/tags/v1.0.1.dev45", "push", "false", "1.0.1-45"),
        # autotag.yml starts the workflow on the tag it made.
        ("refs/tags/v1.0.1.dev45", "workflow_dispatch", "false", "1.0.1-45"),
        ("refs/tags/v1.0.1.dev65535", "push", "false", "1.0.1-65535"),
        # Three commits above v1.0.0, as `make dev-tag` counts them.
        ("refs/heads/main", "workflow_dispatch", "false", "1.0.1-3"),
    ],
)
def test_the_ref_decides_between_stable_and_edge(tmp_path, ref, event, stable, version):
    result, outputs = _choose(tmp_path, ref, event)
    assert result.returncode == 0, result.stdout + result.stderr
    assert outputs == {"stable": stable, "version": version}


@pytest.mark.parametrize(
    ("ref", "event", "options", "message"),
    [
        ("refs/tags/v1.0.2", "push", {}, "does not match the manifests (1.0.1)"),
        ("refs/tags/v1.0.1", "push", {"draft": "false"}, "is already published"),
        # Its Sigstore identity would be the one of the stable release.
        ("refs/tags/v1.0.1", "workflow_dispatch", {}, "gh run rerun"),
        ("refs/tags/v1.0.1.dev65536", "push", {}, "is neither vX.Y.Z nor"),
        ("refs/tags/v1.0.1.dev123456", "push", {}, "is neither vX.Y.Z nor"),
        ("refs/tags/v1.0.1-rc1", "push", {}, "is neither vX.Y.Z nor"),
        ("refs/tags/v1.0", "push", {}, "is neither vX.Y.Z nor"),
        ("refs/tags/desktop-v1.0.1", "workflow_dispatch", {}, "is neither vX.Y.Z nor"),
    ],
)
def test_any_other_run_is_refused(tmp_path, ref, event, options, message):
    result, outputs = _choose(tmp_path, ref, event, **options)
    assert result.returncode == 1
    assert message in result.stdout
    assert outputs == {}


def test_a_draft_waits_for_its_files(tmp_path):
    result, outputs = _choose(tmp_path, "refs/tags/v1.0.1", "push", draft="true")
    assert result.returncode == 0, result.stdout + result.stderr
    assert outputs["stable"] == "true"


# -------------------------------------------------------- collecting files ----


@pytest.mark.parametrize(
    ("runner", "built", "collected"),
    [
        (
            "Linux",
            ["deb/a.deb", "rpm/a.rpm", "appimage/a.AppImage", "deb/a/control"],
            ["a.AppImage", "a.deb", "a.rpm"],
        ),
        (
            "Windows",
            ["nsis/a_x64-setup.exe", "msi/a_x64_en-US.msi"],
            ["a_x64-setup.exe", "a_x64_en-US.msi"],
        ),
        ("Windows", ["nsis/a_arm64-setup.exe"], ["a_arm64-setup.exe"]),
        (
            "macOS",
            ["dmg/a.dmg", "dmg/bundle_dmg.sh", "macos/ALP.app/Contents/Info.plist"],
            ["ALP-1.0.1-macos-universal.app.tar.gz", "a.dmg"],
        ),
    ],
)
def test_each_platform_hands_over_its_finished_files(
    tmp_path, runner, built, collected
):
    for name in built:
        path = tmp_path / "bundle" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(name)
    result = _bash(
        _step("build", "Collect the release files")["run"],
        {"RUNNER_OS": runner, "BUNDLES": "bundle", "VERSION": "1.0.1"},
        tmp_path,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert sorted(path.name for path in (tmp_path / "release").iterdir()) == collected
    if runner == "macOS":
        package = tmp_path / "release" / collected[0]
        listing = subprocess.run(
            ["tar", "-tzf", package], capture_output=True, text=True, check=True
        ).stdout.split()
        assert {name.split("/")[0] for name in listing} == {"ALP.app"}


# ------------------------------------------------------------------ signing ----


def _built(version: str) -> list[str]:
    return [
        f"ALP-{version}-1.x86_64.rpm",
        f"ALP-{version}-macos-universal.app.tar.gz",
        f"ALP_{version}_amd64.AppImage",
        f"ALP_{version}_amd64.deb",
        f"ALP_{version}_arm64-setup.exe",
        f"ALP_{version}_universal.dmg",
        f"ALP_{version}_x64-setup.exe",
        f"ALP_{version}_x64_en-US.msi",
    ]


ALIASES = {
    "ALP_universal.dmg": "ALP_1.0.1_universal.dmg",
    "ALP_x64-setup.exe": "ALP_1.0.1_x64-setup.exe",
    "ALP_arm64-setup.exe": "ALP_1.0.1_arm64-setup.exe",
    "ALP_amd64.deb": "ALP_1.0.1_amd64.deb",
    "ALP_x86_64.rpm": "ALP-1.0.1-1.x86_64.rpm",
    "ALP_amd64.AppImage": "ALP_1.0.1_amd64.AppImage",
}


def _complete(tmp_path: Path, names: list[str], *, stable: bool, version: str):
    release = tmp_path / "release"
    release.mkdir()
    for name in names:
        (release / name).write_text(name)
    result = _bash(
        _step("sign", "Complete the file list")["run"],
        {
            **_tools(tmp_path),
            "STABLE": str(stable).lower(),
            "VERSION": version,
        },
        release,
    )
    return result, release


needs_sha256sum = pytest.mark.skipif(
    shutil.which("sha256sum") is None, reason="needs sha256sum"
)


@needs_sha256sum
@pytest.mark.parametrize(
    ("stable", "version", "aliases"),
    [(True, "1.0.1", ALIASES), (False, "1.0.1-45", {})],
)
def test_the_checksums_cover_every_download(tmp_path, stable, version, aliases):
    result, release = _complete(
        tmp_path, _built(version), stable=stable, version=version
    )
    assert result.returncode == 0, result.stdout + result.stderr
    files = {path.name: path.read_bytes() for path in release.iterdir()}
    sums = files.pop("SHA256SUMS").decode()
    assert set(files) == {*_built(version), *aliases}
    for alias, source in aliases.items():
        assert files[alias] == source.encode()
    assert dict(reversed(line.split()) for line in sums.splitlines()) == {
        name: hashlib.sha256(content).hexdigest() for name, content in files.items()
    }


@needs_sha256sum
@pytest.mark.parametrize(
    "names",
    [
        _built("1.0.1")[1:],
        [*_built("1.0.1"), "ALP_1.0.0_universal.dmg"],
        _built("1.0.0"),
    ],
    ids=["missing", "unexpected", "wrong version"],
)
def test_a_missing_or_foreign_file_stops_the_release(tmp_path, names):
    result, release = _complete(tmp_path, names, stable=True, version="1.0.1")
    assert result.returncode == 1
    assert "exactly the expected files" in result.stdout
    assert not (release / "SHA256SUMS").exists()


COSIGN = """#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
bundle, file = Path(args[args.index('--bundle') + 1]), Path(args[-1])
with open(os.environ['LOG'], 'a') as log:
    log.write(json.dumps([args[0], file.name]) + '\\n')
if args[0] == 'sign-blob':
    assert '--yes' in args
    failures = Path(os.environ['RUNNER_TEMP'], 'failures')
    left = int(failures.read_text()) if failures.exists() else 0
    if left:
        failures.write_text(str(left - 1))
        sys.exit('Sigstore is away')
    bundle.write_text(json.dumps({'signed': file.read_text()}))
elif args[0] == 'verify-blob':
    assert json.loads(bundle.read_text())['signed'] == file.read_text()
    assert args[args.index('--certificate-identity') + 1] == os.environ['IDENTITY']
    assert args[args.index('--certificate-oidc-issuer') + 1] == (
        'https://token.actions.githubusercontent.com')
else:
    sys.exit(2)
"""


def _sign(tmp_path: Path, failures: int = 0):
    env = _tools(tmp_path, cosign=COSIGN, sleep='#!/bin/bash\necho "slept $1"\n')
    Path(env["RUNNER_TEMP"], "failures").write_text(str(failures))
    release = tmp_path / "release"
    release.mkdir()
    for name in ("ALP_1.0.1_universal.dmg", "ALP_1.0.1_amd64.deb", "SHA256SUMS"):
        (release / name).write_text(name)
    result = _bash(
        _step("sign", "Sign every file")["run"],
        {
            **env,
            "GITHUB_WORKFLOW_REF": WORKFLOW_REF,
            "IDENTITY": f"https://github.com/{WORKFLOW_REF}",
        },
        release,
    )
    return result, _log(env), sorted(path.name for path in release.iterdir())


def test_every_file_and_the_checksums_get_a_verified_bundle(tmp_path):
    result, log, files = _sign(tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    names = ["ALP_1.0.1_amd64.deb", "ALP_1.0.1_universal.dmg", "SHA256SUMS"]
    assert files == sorted([*names, *(f"{name}.sigstore.json" for name in names)])
    assert sorted(log) == sorted(
        [step, name] for name in names for step in ("sign-blob", "verify-blob")
    )
    # Every run signs, whatever Apple or Microsoft already signed.
    assert "if" not in _step("sign", "Sign every file")


def test_signing_waits_out_a_short_outage(tmp_path):
    result, log, _ = _sign(tmp_path, failures=3)
    assert result.returncode == 0, result.stdout + result.stderr
    assert [line for line in result.stdout.splitlines() if "slept" in line] == [
        "slept 15",
        "slept 30",
        "slept 60",
    ]
    assert [step for step, _ in log[:5]] == ["sign-blob"] * 4 + ["verify-blob"]


def test_signing_gives_up_after_four_tries(tmp_path):
    result, log, _ = _sign(tmp_path, failures=9)
    assert result.returncode == 1
    assert "could not sign ALP_1.0.1_amd64.deb" in result.stdout
    assert len(log) == 4


def test_cosign_is_pinned():
    install = _step("sign", "Install cosign")
    owner_repo, commit = install["uses"].split("@")
    assert owner_repo == "sigstore/cosign-installer"
    assert len(commit) == 40, "pin the action to a full commit SHA"
    assert install["with"]["cosign-release"].startswith("v3.")


# --------------------------------------------------------------- publishing ----

GH = """#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
state = Path(os.environ['RUNNER_TEMP'], 'release.json')
release = json.loads(state.read_text()) if state.exists() else None
with open(os.environ['LOG'], 'a') as log:
    log.write(json.dumps(args) + '\\n')
def flag(name):
    return args[args.index(name) + 1]
if args[:2] == ['release', 'view']:
    if release is None:
        sys.exit('release not found')
    if '--json' in args:
        print(json.dumps(release['draft']) if flag('--json') == 'isDraft' else 7)
elif args[:2] == ['release', 'create']:
    assert release is None
    release = {'tag': args[2], 'draft': '--draft' in args,
               'prerelease': '--prerelease' in args, 'latest': False, 'assets': []}
elif args[:2] == ['release', 'upload']:
    if os.environ.get('UPLOAD_FAILS'):
        sys.exit(1)
    assert release['tag'] == args[2]
    release['assets'] = sorted({*release['assets'], *args[args.index('--') + 1:]})
elif args[:2] == ['release', 'edit']:
    assert release['tag'] == args[2]
    release['draft'] = release['draft'] and '--draft=false' not in args
    release['prerelease'] = '--prerelease' in args
    release['latest'] = '--latest' in args
elif args[:3] == ['api', '-X', 'DELETE']:
    release['assets'].remove(args[3].rsplit('/', 1)[1])
elif args[0] == 'api':
    assert '/releases/7/assets' in args[1]
    print('\\n'.join(release['assets']))
else:
    sys.exit(2)
if release:
    state.write_text(json.dumps(release))
"""


def _publish(tmp_path: Path, step: str, release: dict | None = None, **extra: str):
    env = _tools(tmp_path, gh=GH)
    state = Path(env["RUNNER_TEMP"], "release.json")
    if release:
        state.write_text(json.dumps(release))
    folder = tmp_path / "release"
    folder.mkdir()
    for name in ("ALP.dmg", "ALP.dmg.sigstore.json", "SHA256SUMS"):
        (folder / name).write_text(name)
    result = _bash(
        _step("publish", step)["run"],
        {
            **env,
            "TAG": "v1.0.1",
            "VERSION": "1.0.1-45",
            "GITHUB_REF_NAME": "v1.0.1.dev45",
            **extra,
        },
        folder,
    )
    after = json.loads(state.read_text()) if state.exists() else None
    return result, _log(env), after


FILES = ["ALP.dmg", "ALP.dmg.sigstore.json", "SHA256SUMS"]


def test_the_ref_decides_what_is_published():
    stable = _step("publish", "Publish the stable release")
    edge = _step("publish", "Replace the edge build")
    assert stable["if"] == "needs.validate.outputs.stable == 'true'"
    assert edge["if"] == "needs.validate.outputs.stable != 'true'"
    assert stable["env"]["TAG"] == "${{ github.ref_name }}"


def test_a_stable_release_becomes_public_with_all_its_files(tmp_path):
    result, log, release = _publish(tmp_path, "Publish the stable release")
    assert result.returncode == 0, result.stdout + result.stderr
    assert release == {
        "tag": "v1.0.1",
        "draft": False,
        "prerelease": False,
        "latest": True,
        "assets": FILES,
    }
    assert [args[1] for args in log] == ["view", "create", "upload", "edit"]
    create = log[1]
    assert "--verify-tag" in create and "--draft" in create


def test_a_failed_upload_leaves_a_draft(tmp_path):
    result, _, release = _publish(
        tmp_path, "Publish the stable release", UPLOAD_FAILS="1"
    )
    assert result.returncode != 0
    assert release["draft"] is True


def _existing(tag: str, **state) -> dict:
    base = {"draft": False, "prerelease": False, "latest": False, "assets": []}
    return {"tag": tag, **base, **state}


def test_a_prepared_draft_keeps_its_notes(tmp_path):
    draft = _existing("v1.0.1", draft=True)
    result, log, release = _publish(tmp_path, "Publish the stable release", draft)
    assert result.returncode == 0, result.stdout + result.stderr
    assert release["draft"] is False
    assert release["assets"] == FILES
    assert [args[1] for args in log] == ["view", "upload", "edit"]


def test_a_published_release_is_never_changed(tmp_path):
    published = _existing("v1.0.1", latest=True, assets=["old"])
    result, log, release = _publish(tmp_path, "Publish the stable release", published)
    assert result.returncode == 1
    assert "is already published" in result.stdout
    assert release == published
    assert [args[1] for args in log] == ["view"]


@pytest.mark.parametrize(
    "existing",
    [
        None,
        _existing("desktop-edge", prerelease=True, assets=["ALP_1.0.1-44.dmg", "old"]),
    ],
    ids=["first", "next"],
)
def test_an_edge_build_stays_a_prerelease_of_its_own(tmp_path, existing):
    result, log, release = _publish(tmp_path, "Replace the edge build", existing)
    assert result.returncode == 0, result.stdout + result.stderr
    assert release == {
        "tag": "desktop-edge",
        "draft": False,
        "prerelease": True,
        "latest": False,
        "assets": FILES,
    }
    edit = next(args for args in log if args[:2] == ["release", "edit"])
    notes = edit[edit.index("--notes") + 1]
    assert "Edge build 1.0.1-45 of v1.0.1.dev45" in notes
    assert "It is not a release" in notes

"""The release workflow: what may start it, what each job may do, and its shell steps.

The steps run here the way GitHub runs them, with stand-ins for cosign and gh. Nothing
reaches GitHub or Sigstore.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
from pathlib import Path

import files
import pytest

ROOT = Path(__file__).resolve().parents[2]
VERSION = "1.2.3"
TAG = f"v{VERSION}"
IDENTITY = (
    "https://github.com/devsolux/alp/.github/workflows/release.yml@refs/tags/v1.2.3"
)
needs_jq = pytest.mark.skipif(shutil.which("jq") is None, reason="needs jq")


def _steps(workflows):
    for file, workflow in workflows.items():
        for name, job in workflow["jobs"].items():
            for step in job.get("steps", []):
                yield f"{file}: {name}: {step.get('name') or step.get('uses')}", step


def _holds(condition: str, **context: str) -> bool:
    """The value of an ``if:`` that uses only ``&&``, ``||``, ``==`` and startsWith."""
    text = condition.replace("&&", " and ").replace("||", " or ")
    text = text.replace("!cancelled()", "True")
    for name in sorted(context, key=len, reverse=True):
        text = text.replace(name.replace("__", "."), repr(context[name]))
    return eval(  # noqa: S307 - the text is our own workflow
        text, {"startsWith": lambda value, prefix: value.startswith(prefix)}
    )


# -------------------------------------------------------------- structure ----


def test_only_a_version_tag_or_a_person_starts_a_run(workflows):
    assert set(workflows) == {"release.yml", "docs.yml"}
    assert workflows["release.yml"][True] == {
        "push": {"tags": ["v*"]},
        "workflow_dispatch": None,
    }
    assert set(workflows["docs.yml"][True]) == {"workflow_call", "workflow_dispatch"}


def test_the_jobs_come_in_this_order(jobs):
    assert list(jobs) == [
        "prepare",
        "build",
        "linux-start",
        "windows-arm64",
        "collect",
        "sign",
        "publish",
        "docs",
    ]
    assert jobs["build"]["needs"] == "prepare"
    assert jobs["collect"]["needs"] == [
        "prepare",
        "build",
        "linux-start",
        "windows-arm64",
    ]
    assert jobs["sign"]["needs"] == ["prepare", "collect"]
    assert jobs["publish"]["needs"] == ["prepare", "sign"]


def test_every_target_has_a_native_runner(jobs):
    matrix = jobs["build"]["strategy"]["matrix"]["include"]
    assert {entry["target"]: entry["runner"] for entry in matrix} == {
        "linux-x86_64": "ubuntu-24.04",
        "linux-aarch64": "ubuntu-24.04-arm",
        "macos-aarch64": "macos-26",
        "macos-x86_64": "macos-26-intel",
        "windows-x64": "windows-2025",
        "windows-arm64": "windows-2025",
    }
    assert set(files.TARGETS) == {entry["target"] for entry in matrix}
    assert jobs["build"]["strategy"]["fail-fast"] is False
    assert jobs["windows-arm64"]["runs-on"] == "windows-11-arm"


def test_every_job_has_a_limit_and_only_the_permissions_it_needs(workflows):
    found = {}
    for file, workflow in workflows.items():
        assert workflow["permissions"] == {"contents": "read"}, file
        for name, job in workflow["jobs"].items():
            assert "timeout-minutes" in job or "uses" in job, f"{file}: {name}"
            if "permissions" in job:
                found[file, name] = job["permissions"]
    pages = {"pages": "write", "id-token": "write"}
    assert found == {
        ("release.yml", "sign"): {"id-token": "write", "attestations": "write"},
        ("release.yml", "publish"): {"contents": "write"},
        ("release.yml", "docs"): {"contents": "read", **pages},
        ("docs.yml", "deploy"): pages,
    }


def test_signing_and_publishing_run_no_code_of_the_repository(jobs):
    for name in ("sign", "publish"):
        for step in jobs[name]["steps"]:
            assert "actions/checkout" not in step.get("uses", "")
            assert "scripts/" not in step.get("run", "")
            assert "actions/cache" not in step.get("uses", "")


def test_every_action_is_pinned_and_no_checkout_keeps_the_token(workflows):
    for name, step in _steps(workflows):
        if "uses" in step:
            assert re.search(r"@[0-9a-f]{40}$", step["uses"]), name
        if "actions/checkout" in step.get("uses", ""):
            assert step["with"]["persist-credentials"] is False, name
        if "upload-artifact" in step.get("uses", ""):
            assert step["with"]["if-no-files-found"] == "error", name
            assert step["with"]["retention-days"] == 5, name
    for file in (ROOT / ".github/workflows").iterdir():
        for line in file.read_text(encoding="utf-8").splitlines():
            if re.search(r"uses: [^.]", line):
                assert re.search(r"@[0-9a-f]{40} # v\d+\.\d+\.\d+$", line), line


def test_no_expression_is_inside_a_script(workflows):
    for name, step in _steps(workflows):
        assert "${{" not in step.get("run", ""), name


def test_each_secret_reaches_only_the_step_that_uses_it(workflows):
    seen: dict[str, set[str]] = {}
    for workflow in workflows.values():
        for job in workflow["jobs"].values():
            assert "secrets." not in json.dumps(
                {key: value for key, value in job.items() if key != "steps"}
            )
            for step in job.get("steps", []):
                for value in step.get("env", {}).values():
                    # "!= ''" hands over only whether it is set.
                    for secret in re.findall(r"secrets\.(\w+) }}", str(value)):
                        seen.setdefault(step["name"], set()).add(secret)
    apple = {
        "APPLE_CERTIFICATE",
        "APPLE_CERTIFICATE_PASSWORD",
        "APPLE_ID",
        "APPLE_PASSWORD",
        "APPLE_TEAM_ID",
        "APPLE_API_KEY",
        "APPLE_API_ISSUER",
        "APPLE_API_PRIVATE_KEY",
    }
    assert seen == {
        "Check the Apple certificate and login": apple,
        "Sign the Mac app with the Developer ID": apple,
        "Build and sign the Windows installer": {
            "AZURE_TENANT_ID",
            "AZURE_CLIENT_ID",
            "AZURE_CLIENT_SECRET",
        },
        "Sign every file with a key (forks only)": {
            "COSIGN_PRIVATE_KEY",
            "COSIGN_PASSWORD",
        },
    }


def test_the_steps_follow_the_signing_plan(step):
    """An unused Apple variable is not even empty: the step that has it does not run."""
    for name in (
        "Check the Apple certificate and login",
        "Sign the Mac app with the Developer ID",
    ):
        assert "needs.prepare.outputs.macos != 'ad-hoc'" in step("build", name)["if"]
    nameless = step("build", "Sign the Mac app without a name")
    assert "needs.prepare.outputs.macos == 'ad-hoc'" in nameless["if"]
    assert "env" not in nameless
    azure = step("build", "Build and sign the Windows installer")["if"]
    plain = step("build", "Build the Windows installer")["if"]
    assert azure == plain.replace("!= 'azure'", "== 'azure'")


def test_dependencies_are_built_and_cached_before_a_secret_signs(jobs):
    names = [step.get("name") for step in jobs["build"]["steps"]]
    saved = names.index("Save the dependencies and the build output")
    assert names.index("Compile the app") < saved
    for name in (
        "Sign the Mac app with the Developer ID",
        "Sign the Mac app without a name",
        "Build and sign the Windows installer",
    ):
        assert saved < names.index(name)
    cleanup = jobs["build"]["steps"][names.index("Delete the signing keychain")]
    assert cleanup["if"].startswith("always()")


def test_only_a_dry_run_on_the_default_branch_writes_the_cache(step):
    condition = step("build", "Save the dependencies and the build output")["if"]
    condition = condition.replace(
        "format('refs/heads/{0}', github.event.repository.default_branch)",
        "'refs/heads/main'",
    )
    for event, ref, saves in (
        ("workflow_dispatch", "refs/heads/main", True),
        ("workflow_dispatch", "refs/heads/feature", False),
        ("workflow_dispatch", "refs/tags/v1.2.3", False),
        ("push", "refs/tags/v1.2.3", False),
    ):
        context = {"github__event_name": event, "github__ref": ref}
        hit = {"steps__cache__outputs__cache-hit": ""}
        assert _holds(condition, **context, **hit) is saves, (event, ref)


@pytest.mark.parametrize(
    ("event", "ref", "publishes"),
    [
        ("push", "refs/tags/v1.2.3", True),
        # A person can select a tag for a dry run.
        ("workflow_dispatch", "refs/tags/v1.2.3", False),
        ("workflow_dispatch", "refs/heads/main", False),
    ],
)
def test_only_a_pushed_tag_publishes(jobs, workflows, event, ref, publishes):
    context = {"github__event_name": event, "github__ref": ref}
    assert _holds(jobs["publish"]["if"], **context) is publishes
    mode = jobs["docs"]["with"]["mode"].strip("${} ")
    assert _holds(mode, **context) == ("deploy" if publishes else "build")
    deploy = workflows["docs.yml"]["jobs"]["deploy"]
    assert _holds(deploy["if"], inputs__mode="deploy")
    assert not _holds(deploy["if"], inputs__mode="build")
    assert deploy["environment"]["name"] == "github-pages"


@pytest.mark.parametrize(
    ("event", "published", "runs"),
    [
        ("push", "success", True),
        ("push", "failure", False),
        ("push", "skipped", False),
        ("workflow_dispatch", "skipped", True),
    ],
)
def test_the_website_follows_the_release(jobs, event, published, runs):
    context = {
        "github__event_name": event,
        "needs__sign__result": "success",
        "needs__publish__result": published,
    }
    assert _holds(jobs["docs"]["if"], **context) is runs


# ---------------------------------------------------------------- signing ----


COSIGN = """
import json, os, pathlib, sys
args = sys.argv[1:]
with open(os.environ["LOG"], "a") as log:
    log.write(" ".join(["cosign", *args]) + "\\n")
file, bundle = args[-1], args[args.index("--bundle") + 1]
if args[0] == "sign-blob":
    if "--key" in args:
        assert os.environ["COSIGN_PRIVATE_KEY"] and "--tlog-upload=false" in args
    else:
        count = pathlib.Path(os.environ["RUNNER_TEMP"], "count")
        done = int(count.read_text()) if count.exists() else 0
        count.write_text(str(done + 1))
        if done < int(os.environ.get("FAILURES", 0)):
            sys.exit("503 Service Unavailable")
    pathlib.Path(bundle).write_text(f"signed {file}")
else:
    assert pathlib.Path(bundle).read_text() == f"signed {file}"
"""


@pytest.fixture
def collected(sandbox) -> Path:
    folder = sandbox.folder / "release"
    folder.mkdir()
    for name in files.names(VERSION):
        (folder / name).write_bytes(name.encode())
    files.write_checksums(folder, VERSION)
    sandbox.tool("cosign", COSIGN, "#!/usr/bin/env python3")
    sandbox.env |= {
        "GITHUB_SERVER_URL": "https://github.com",
        "GITHUB_WORKFLOW_REF": IDENTITY.removeprefix("https://github.com/"),
        "FORK": "false",
    }
    return folder


def _compare(sandbox, step, folder):
    name = "Compare the files with SHA256SUMS"
    return sandbox.step(step("sign", name)["run"], folder)


def _sigstore(sandbox, step, folder, **env):
    name = "Sign every file with Sigstore"
    return sandbox.step(step("sign", name)["run"], folder, **env)


def test_the_files_are_compared_before_they_are_signed(sandbox, step, collected):
    assert _compare(sandbox, step, collected).returncode == 0
    changed = collected / f"ALP-{VERSION}-windows-x64.exe"
    changed.write_text("changed")
    assert _compare(sandbox, step, collected).returncode != 0


@pytest.mark.parametrize("name", ["extra.txt", ".hidden"])
def test_a_file_that_is_not_listed_is_not_signed(sandbox, step, collected, name):
    (collected / name).write_text("x")
    result = _compare(sandbox, step, collected)
    assert result.returncode != 0
    assert "does not name exactly the files" in result.stdout


def test_every_file_and_the_list_get_a_checked_bundle(sandbox, step, collected):
    result = _sigstore(sandbox, step, collected)
    assert result.returncode == 0, result.stdout + result.stderr
    assert sandbox.outputs == {"signed": "true"}
    assert files.main(["signed", str(collected), VERSION]) == 0
    checks = [call for call in sandbox.calls if call.startswith("cosign verify-blob")]
    assert len(checks) == len(files.names(VERSION)) + 1
    for call in checks:
        assert f"--certificate-identity {IDENTITY} " in call
        issuer = "https://token.actions.githubusercontent.com"
        assert f"--certificate-oidc-issuer {issuer} " in call
    assert "- `SHA256SUMS`" in sandbox.summary


def test_signing_waits_out_a_short_outage(sandbox, step, collected):
    result = _sigstore(sandbox, step, collected, FAILURES="3")
    assert result.returncode == 0, result.stdout + result.stderr
    assert sandbox.calls.count("sleep 15") == 1
    assert [c for c in sandbox.calls if c.startswith("sleep")] == [
        "sleep 15",
        "sleep 30",
        "sleep 60",
    ]


def test_without_sigstore_the_original_repository_publishes_nothing(
    sandbox, step, collected
):
    result = _sigstore(sandbox, step, collected, FAILURES="99")
    assert result.returncode == 1
    assert "::error::Sigstore did not sign" in result.stdout
    assert len([c for c in sandbox.calls if "sign-blob" in c]) == 4
    assert sandbox.outputs == {}


def test_a_fork_without_sigstore_signs_with_its_own_key(sandbox, step, collected):
    result = _sigstore(sandbox, step, collected, FAILURES="99", FORK="true")
    assert result.returncode == 0
    assert sandbox.outputs == {"signed": "false"}
    assert not list(collected.glob("*.sigstore.json"))

    script = step("sign", "Sign every file with a key (forks only)")
    assert script["if"] == "steps.sigstore.outputs.signed == 'false'"
    result = sandbox.step(
        script["run"], collected, COSIGN_PRIVATE_KEY="", COSIGN_PASSWORD=""
    )
    assert result.returncode == 0
    assert "::warning::" in result.stdout and "only SHA256SUMS" in result.stdout
    assert not list(collected.glob("*.cosign.bundle"))

    result = sandbox.step(
        script["run"], collected, COSIGN_PRIVATE_KEY="stand-in", COSIGN_PASSWORD="x"
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert len(list(collected.glob("*.cosign.bundle"))) == len(files.names(VERSION)) + 1
    assert "stand-in" not in result.stdout + result.stderr + "\n".join(sandbox.calls)


def test_a_missing_attestation_is_only_a_notice(step):
    attest = step("sign", "Create the GitHub attestation")
    assert attest["continue-on-error"] is True
    assert attest["if"] == "${{ !github.event.repository.private }}"
    report = step("sign", "Report a missing attestation")
    assert report["if"] == "steps.attestation.outcome != 'success'"
    assert report["run"].startswith('echo "::notice::')


# ------------------------------------------------------------- publishing ----


# Keeps the releases in a JSON file. The real jq answers --jq.
GH = """
import hashlib, json, os, pathlib, subprocess, sys
args = sys.argv[1:]
with open(os.environ["LOG"], "a") as log:
    log.write(" ".join(["gh", *args]) + "\\n")
assert os.environ["GH_TOKEN"] == "token"
file = pathlib.Path(os.environ["STATE"])
releases = json.loads(file.read_text())
def save():
    file.write_text(json.dumps(releases))
def option(name):
    return args[args.index(name) + 1]
if args[0] == "release":
    assert option("--repo") == "devsolux/alp"
if args[:2] == ["release", "create"]:
    assert {"--draft", "--verify-tag"} <= set(args)
    notes = pathlib.Path(option("--notes-file")).read_text()
    new = {"id": 100 + len(releases), "tag_name": args[2], "draft": True}
    releases.append(new | {"prerelease": False, "assets": [], "body": notes})
    save()
elif args[:2] == ["release", "upload"]:
    release = next(r for r in releases if r["tag_name"] == args[2])
    paths = [pathlib.Path(path) for path in args[args.index("--repo") + 2 :]]
    for number, path in enumerate(paths):
        if os.environ.get("BREAK") == "upload" and number == 3:
            save()
            sys.exit("HTTP 502")
        data = path.read_bytes()
        if os.environ.get("BREAK") == "content" and number == 3:
            data = data[::-1]
        if os.environ.get("BREAK") == "missing" and number == 3:
            continue
        digest = "sha256:" + hashlib.sha256(data).hexdigest()
        release["assets"].append(
            {"name": path.name, "size": len(data), "digest": digest}
        )
    if os.environ.get("MEANWHILE"):
        other = {"id": 999, "tag_name": os.environ["MEANWHILE"], "draft": False}
        releases.append(other | {"prerelease": False, "assets": []})
    save()
else:
    path = next(a for a in args if a.startswith("repos/")).split("?")[0]
    parts = path.removeprefix("repos/devsolux/alp/releases").strip("/").split("/")
    if "DELETE" in args:
        releases = [r for r in releases if str(r["id"]) != parts[0]]
        save()
    elif "PATCH" in args:
        release = next(r for r in releases if str(r["id"]) == parts[0])
        for flag, value in zip(args, args[1:]):
            if flag in ("-F", "-f"):
                key, text = value.split("=")
                release[key] = json.loads(text) if flag == "-F" else text
        save()
    else:
        answer = releases
        if parts[-1] == "assets":
            answer = next(r for r in releases if str(r["id"]) == parts[0])["assets"]
        jq = ["jq", "--raw-output", option("--jq")]
        sys.exit(subprocess.run(jq, input=json.dumps(answer), text=True).returncode)
"""


@pytest.fixture
def publish(sandbox, step, collected):
    for file in [*files.names(VERSION), "SHA256SUMS"]:
        (collected / f"{file}.sigstore.json").write_text("{}")
    (sandbox.folder / "notes").mkdir()
    (sandbox.folder / "notes/notes.md").write_text("## Changes")
    sandbox.tool("gh", GH, "#!/usr/bin/env python3")
    state = sandbox.folder / "releases.json"

    def run(*existing: dict, **env: str):
        first = {"id": 1, "tag_name": "desktop-v1.0.0", "draft": False}
        first |= {"prerelease": False, "assets": []}
        state.write_text(json.dumps([first, *existing]))
        result = sandbox.step(
            step("publish", "Upload a draft, compare it, publish it")["run"],
            GH_TOKEN="token",
            TAG=TAG,
            VERSION=VERSION,
            STATE=str(state),
            GITHUB_SERVER_URL="https://github.com",
            **env,
        )
        return result, json.loads(state.read_text())

    return run


def _ours(releases: list[dict]) -> list[dict]:
    return [release for release in releases if release["tag_name"] == TAG]


@needs_jq
def test_a_release_becomes_public_complete_and_in_one_step(publish, sandbox):
    result, releases = publish()
    assert result.returncode == 0, result.stdout + result.stderr
    (release,) = _ours(releases)
    assert (release["draft"], release["prerelease"]) == (False, False)
    assert release["make_latest"] == "true"
    assert release["body"] == "## Changes"
    names = {asset["name"] for asset in release["assets"]}
    assert names == set(files.signed_names(VERSION))
    # The release is a draft until everything else is done.
    assert "--method PATCH" in [c for c in sandbox.calls if c.startswith("gh")][-1]


@needs_jq
def test_a_draft_of_a_failed_run_is_replaced(publish):
    draft = {"id": 7, "tag_name": TAG, "draft": True, "prerelease": False}
    result, releases = publish(draft | {"assets": [{"name": "old"}]})
    assert result.returncode == 0, result.stdout + result.stderr
    (release,) = _ours(releases)
    assert release["id"] != 7 and release["draft"] is False


@needs_jq
@pytest.mark.parametrize("prerelease", [False, True])
def test_a_published_release_is_never_changed(publish, sandbox, prerelease):
    existing = {"id": 7, "tag_name": TAG, "draft": False, "assets": []}
    existing["prerelease"] = prerelease
    result, releases = publish(existing)
    assert result.returncode == 1
    assert "::error::The release v1.2.3 is already published" in result.stdout
    assert _ours(releases) == [existing]
    assert not [call for call in sandbox.calls if "gh release" in call]


@needs_jq
@pytest.mark.parametrize(
    ("broken", "message"),
    [
        ("upload", "An upload failed"),
        ("content", "GitHub does not have the same files"),
        ("missing", "GitHub does not have the same files"),
    ],
)
def test_a_wrong_upload_stays_a_draft(publish, broken, message):
    result, releases = publish(BREAK=broken)
    assert result.returncode == 1
    assert "::error::" in result.stdout and message in result.stdout
    (release,) = _ours(releases)
    assert release["draft"] is True


@needs_jq
@pytest.mark.parametrize("other", ["v1.2.4", "v1.10.0", "desktop-v2.0.0"])
def test_a_higher_version_in_the_meantime_stops(publish, other):
    result, releases = publish(MEANWHILE=other)
    assert result.returncode == 1
    assert "::error::Version" in result.stdout
    (release,) = _ours(releases)
    assert release["draft"] is True
    # Nothing is deleted; that is the owner's decision.
    assert {"desktop-v1.0.0", other} <= {r["tag_name"] for r in releases}


@needs_jq
def test_a_lower_version_in_the_meantime_does_not_matter(publish):
    result, releases = publish(MEANWHILE="v1.1.9")
    assert result.returncode == 0, result.stdout + result.stderr


# ---------------------------------------------------------- documentation ----


GH_RELEASE = """
[[ "$2" == "repos/devsolux/alp/releases/tags/v$VERSION" ]]
[[ "$KIND" != none ]] || { echo '{"message":"Not Found"}'; exit 1; }
echo "$KIND"
"""


@pytest.mark.parametrize(
    ("version", "kind", "accepted"),
    [
        ("1.2.3", "true", True),
        ("1.2.3", "false", False),
        ("1.2.3", "none", False),
        ("v1.2.3", "true", False),
        ("1.2.3-rc.1", "true", False),
        ("main", "true", False),
    ],
)
def test_by_hand_only_a_released_version_is_deployed(
    sandbox, workflows, version, kind, accepted
):
    steps = workflows["docs.yml"]["jobs"]["build"]["steps"]
    assert steps[0]["name"] == "Check that the version is released"
    assert steps[0]["if"] == "${{ !inputs.mode }}"
    assert "mode" not in workflows["docs.yml"][True]["workflow_dispatch"]["inputs"]
    sandbox.tool("gh", GH_RELEASE)
    result = sandbox.step(steps[0]["run"], VERSION=version, KIND=kind)
    assert (result.returncode == 0) is accepted, result.stdout


@pytest.mark.parametrize(
    ("curl", "before"), [("echo 1.2.2", "1.2.2"), ("exit 22", "unknown")]
)
def test_the_summary_names_the_version_that_was_live(sandbox, workflows, curl, before):
    script = workflows["docs.yml"]["jobs"]["deploy"]["steps"][0]["run"]
    sandbox.tool("curl", curl)
    result = sandbox.step(script, VERSION=VERSION, SITE="https://example.com")
    assert result.returncode == 0, result.stderr
    assert sandbox.summary == f"Deploying 1.2.3. Live before: {before}\n"


# ------------------------------------------------------- downloaded tools ----


def test_every_downloaded_tool_has_a_checksum():
    linux = (ROOT / "scripts/release/linux.sh").read_text(encoding="utf-8")
    # Four files for each of the two architectures.
    assert len(set(re.findall(r"=([0-9a-f]{64})$", linux, re.MULTILINE))) == 8
    signing = ROOT / "scripts/release/install-windows-signing.ps1"
    assert re.search(r"\$sha256 = '[0-9A-F]{64}'", signing.read_text(encoding="utf-8"))
    start = (ROOT / "scripts/release/start-linux.sh").read_text(encoding="utf-8")
    images = re.findall(r'^[A-Z]+="([a-z]+:\d+\S*)"$', start, re.MULTILINE)
    assert len(images) == 3
    assert all(re.search(r"@sha256:[0-9a-f]{64}$", image) for image in images)


def test_checksums_are_of_the_kind_the_step_reads(collected):
    line = (collected / "SHA256SUMS").read_text().splitlines()[0]
    assert len(line.split("  ")[0]) == len(hashlib.sha256().hexdigest())
    assert line[66:] == sorted(files.names(VERSION))[0]

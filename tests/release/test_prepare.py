"""What stops a release before anything is built, and how the signatures are chosen."""

from __future__ import annotations

import itertools
import json
import subprocess
from pathlib import Path

import prepare
import pytest
import releases
import version as versions

APPLE = (*prepare.APPLE_ID, *prepare.APPLE_API, *prepare.APPLE_CERTIFICATE)
CHANGELOG = """# Changelog

## [Unreleased]

- Something new

## [1.2.3] - 2026-12-24

### Added

- A feature

## [1.0.0] - 2026-01-01

[1.2.3]: https://example.com
"""


def _release(tag: str, *, draft=False, prerelease=False, assets=()) -> dict:
    return {
        "tag_name": tag,
        "draft": draft,
        "prerelease": prerelease,
        "assets": [{"name": name} for name in assets],
    }


@pytest.fixture
def run(tmp_path: Path, monkeypatch, capsys):
    """Runs ``prepare.py release`` for version 1.2.3; the options break one thing."""
    changelog = tmp_path / "CHANGELOG.md"
    monkeypatch.setattr(prepare, "CHANGELOG", changelog)
    monkeypatch.setenv("GITHUB_REPOSITORY", "devsolux/alp")
    monkeypatch.setenv("GITHUB_SHA", "a" * 40)
    monkeypatch.setenv("DEFAULT_BRANCH", "main")
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "output"))
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "summary"))

    def start(
        event="push",
        ref="refs/tags/v1.2.3",
        published=("v1.2.2",),
        listed=None,
        on_branch=True,
        text=CHANGELOG,
        version="1.2.3",
    ):
        changelog.write_text(text)
        monkeypatch.setenv("GITHUB_EVENT_NAME", event)
        monkeypatch.setenv("GITHUB_REF", ref)
        monkeypatch.setenv("GITHUB_REF_NAME", ref.split("/", 2)[2])
        monkeypatch.setattr(prepare, "_on_branch", lambda *_: on_branch)

        def common():
            if version is None:
                raise versions.VersionError("rust/Cargo.toml has 1.2.2")
            return version

        monkeypatch.setattr(versions, "common_version", common)
        pages = [listed or [_release(tag) for tag in published or ()]]

        def gh(command, **_):
            assert command[:3] == ["gh", "api", "--paginate"]
            code = 1 if published is None else 0
            answer = json.dumps(pages) if published is not None else ""
            return subprocess.CompletedProcess(command, code, answer, "HTTP 503")

        monkeypatch.setattr(releases.subprocess, "run", gh)
        output = tmp_path / "output"
        output.unlink(missing_ok=True)
        code = prepare.release()
        lines = output.read_text().splitlines() if output.exists() else []
        return code, capsys.readouterr().out, dict(x.split("=", 1) for x in lines)

    return start


def test_a_good_tag_is_released(run):
    code, out, outputs = run()
    assert (code, out) == (0, "")
    assert outputs["version"] == "1.2.3"
    assert outputs["rust"].count(".") == 2


BAD = {
    "a suffix": ({"ref": "refs/tags/v1.2.3-rc.1"}, "is not v followed by"),
    "two numbers": ({"ref": "refs/tags/v1.2"}, "is not v followed by"),
    "leading zero": ({"ref": "refs/tags/v1.02.3"}, "is not v followed by"),
    "another version": ({"ref": "refs/tags/v1.2.4"}, "does not match the version"),
    "not on main": ({"on_branch": False}, "is not on the branch main"),
    "already published": ({"published": ("v1.2.3",)}, "is not higher than"),
    "older than published": ({"published": ("v1.10.0",)}, "is not higher than"),
    "older than the old series": (
        {"published": ("desktop-v2.0.0",)},
        "is not higher than the published release desktop-v2.0.0",
    ),
    "GitHub does not answer": ({"published": None}, "cannot list the releases"),
    "no changelog section": (
        {"text": CHANGELOG.replace("## [1.2.3]", "## [1.2.4]")},
        "CHANGELOG.md has no section for 1.2.3",
    ),
    "empty changelog section": (
        {"text": "## [1.2.3] - 2026-12-24\n\n## [1.0.0]\n\n- Old\n"},
        "CHANGELOG.md has no section for 1.2.3",
    ),
}


@pytest.mark.parametrize(("broken", "message"), BAD.values(), ids=BAD)
def test_each_problem_stops_a_tag_and_is_a_notice_in_a_dry_run(run, broken, message):
    code, out, outputs = run(**broken)
    assert code == 1
    assert "::error::" in out and message in out
    assert outputs == {}

    # The same with a manual start, also when it selects the tag.
    code, out, outputs = run(event="workflow_dispatch", **broken)
    assert code == 0
    assert "::notice::" in out and message in out
    assert "::error::" not in out
    assert outputs["version"] == "1.2.3"


@pytest.mark.parametrize("event", ["push", "workflow_dispatch"])
def test_files_that_disagree_about_the_version_stop_every_run(run, event):
    code, out, outputs = run(event=event, version=None)
    assert code == 1
    assert out.startswith("::error::rust/Cargo.toml")
    assert outputs == {}


def test_drafts_and_prereleases_do_not_count(run):
    listed = [
        _release("v1.0.0"),
        _release("v2.0.0", draft=True),
        _release("v3.0.0", prerelease=True),
        _release("desktop-edge", prerelease=True),
    ]
    assert run(listed=listed)[0] == 0


def test_the_commit_must_be_on_the_default_branch(tmp_path: Path, monkeypatch):
    def git(*args: str) -> str:
        command = ["git", "-c", "user.name=T", "-c", "user.email=t@example.com", *args]
        result = subprocess.run(
            command, cwd=tmp_path, check=True, capture_output=True, text=True
        )
        return result.stdout.strip()

    git("init", "--quiet", "--initial-branch=main")
    git("commit", "--quiet", "--allow-empty", "-m", "one")
    on = git("rev-parse", "HEAD")
    git("update-ref", "refs/remotes/origin/main", on)
    git("commit", "--quiet", "--allow-empty", "-m", "two")
    monkeypatch.setattr(versions, "ROOT", tmp_path)
    assert prepare._on_branch(on, "main")
    assert not prepare._on_branch(git("rev-parse", "HEAD"), "main")


# ------------------------------------------------------------- signatures ----


@pytest.fixture
def choose(tmp_path: Path, monkeypatch, capsys):
    def start(present: set[str]):
        for name in (*APPLE, *prepare.AZURE):
            monkeypatch.setenv(f"HAS_{name}", str(name in present).lower())
        output, summary = tmp_path / "output", tmp_path / "summary"
        output.unlink(missing_ok=True)
        monkeypatch.setenv("GITHUB_OUTPUT", str(output))
        monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
        code = prepare.signing()
        lines = output.read_text().splitlines() if output.exists() else []
        return code, capsys.readouterr().out, dict(x.split("=", 1) for x in lines)

    return start


def test_every_combination_of_apple_secrets_has_one_answer(choose):
    """All 256 of them: a part of a set stops, everything else has one plan."""
    groups = (prepare.APPLE_ID, prepare.APPLE_API, prepare.APPLE_CERTIFICATE)
    for size in range(len(APPLE) + 1):
        for chosen in itertools.combinations(APPLE, size):
            present = set(chosen)
            code, out, outputs = choose(present)
            parts = [
                group for group in groups if 0 < len(present & {*group}) < len(group)
            ]
            if parts:
                assert code == 1, present
                assert outputs == {}
                for group in parts:
                    missing = ", ".join(name for name in group if name not in present)
                    assert f"missing: {missing}." in out
                continue
            assert code == 0, present
            assert "::error::" not in out
            identity = "APPLE_ID" in present
            key = "APPLE_API_KEY" in present
            if "APPLE_CERTIFICATE" not in present:
                assert (outputs["macos"], outputs["notary"]) == ("ad-hoc", "")
                assert "::warning::APPLE_CERTIFICATE is not set" in out
                assert ("The Apple login goes unused" in out) is (identity or key)
            elif identity or key:
                assert outputs["macos"] == "notarized"
                assert outputs["notary"] == ("apple-id" if identity else "api-key")
                assert "::warning::" not in out
            else:
                assert (outputs["macos"], outputs["notary"]) == ("developer-id", "")
                assert "::warning::No Apple ID and no API key is set" in out


def test_azure_signs_only_when_all_six_values_are_set(choose):
    for size in range(len(prepare.AZURE) + 1):
        for chosen in itertools.combinations(prepare.AZURE, size):
            code, out, outputs = choose(set(chosen))
            assert code == 0
            missing = [name for name in prepare.AZURE if name not in chosen]
            assert outputs["windows"] == ("none" if missing else "azure")
            assert ("::notice::The Windows files get no Authenticode" in out) is bool(
                missing
            )
            for name in missing:
                assert name in out.split("Not set: ")[1]


def test_the_plan_is_in_the_summary(choose, tmp_path: Path):
    choose({*prepare.APPLE_CERTIFICATE, *prepare.APPLE_ID})
    summary = (tmp_path / "summary").read_text()
    assert "| macOS | notarized (apple-id) |" in summary
    assert "| Windows | none |" in summary


def test_only_whether_a_secret_is_set_reaches_the_step(step):
    env = step("prepare", "Choose the signatures")["env"]
    assert set(env) == {f"HAS_{name}" for name in (*APPLE, *prepare.AZURE)}
    for name, value in env.items():
        assert value in (
            f"${{{{ secrets.{name[4:]} != '' }}}}",
            f"${{{{ vars.{name[4:]} != '' }}}}",
        )

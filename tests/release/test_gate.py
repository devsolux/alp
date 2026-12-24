"""`make release-tag` creates a tag only for the commit that passed every check."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
import version

ROOT = Path(__file__).resolve().parents[2]


class Repository:
    def __init__(self, folder: Path, sandbox) -> None:
        self.folder = folder
        self.sandbox = sandbox
        for path in (*version.COPIES, *version.LOCKFILES):
            (folder / path).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(ROOT / path, folder / path)
        shutil.copytree(
            ROOT / "scripts/release",
            folder / "scripts/release",
            ignore=shutil.ignore_patterns("__pycache__"),
        )
        (folder / ".gitignore").write_text("__pycache__/\n")
        self.version = version.common_version()
        self.changelog(self.version)
        # The gate uses uv only to find a Python; this one is already here.
        sandbox.tool(
            "uv", 'while [[ "$1" != python ]]; do shift; done; shift\nexec python3 "$@"'
        )
        self.git("init", "--quiet", "--initial-branch=main")
        self.commit("chore: release")

    def changelog(self, number: str) -> None:
        text = f"## [{number}] - 2026-12-24\n\n- A change\n"
        (self.folder / "CHANGELOG.md").write_text(text)

    def git(self, *args: str) -> str:
        result = self.sandbox.run(["git", *args], self.folder)
        assert result.returncode == 0, result.stderr
        return result.stdout.strip()

    def commit(self, message: str) -> None:
        self.git("add", "-A")
        self.git("commit", "--quiet", "--allow-empty", "-m", message)

    def gate(self, command: str) -> subprocess.CompletedProcess[str]:
        script = self.folder / "scripts/release/gate.sh"
        return self.sandbox.run(["bash", str(script), command], self.folder)

    def refused(self, command: str, message: str) -> None:
        result = self.gate(command)
        assert result.returncode != 0
        assert message in result.stderr
        assert self.git("tag", "--list", f"v{self.version}") == ""


@pytest.fixture
def repository(tmp_path: Path, sandbox) -> Repository:
    folder = tmp_path / "repository"
    folder.mkdir()
    return Repository(folder, sandbox)


def test_a_commit_that_passed_gets_its_tag(repository: Repository):
    assert repository.gate("begin").returncode == 0
    assert repository.gate("pass").returncode == 0
    result = repository.gate("tag")
    assert result.returncode == 0, result.stderr
    tag = f"v{repository.version}"
    assert repository.git("rev-list", "-1", tag) == repository.git("rev-parse", "HEAD")
    assert f"git push origin refs/tags/{tag}" in result.stdout
    assert "--tags" not in result.stdout
    # The result is inside the Git folder, so nothing is left to commit.
    assert repository.git("status", "--porcelain") == ""


def test_no_tag_without_a_check(repository: Repository):
    repository.refused("tag", "make release-check has not passed for this commit")


def test_no_tag_after_a_check_that_did_not_finish(repository: Repository):
    repository.gate("begin")
    repository.refused("tag", "make release-check has not passed for this commit")


def test_no_tag_with_uncommitted_files(repository: Repository):
    repository.gate("begin")
    repository.gate("pass")
    (repository.folder / "new.txt").write_text("x")
    repository.refused("tag", "there are uncommitted files")


def test_no_tag_on_a_later_commit(repository: Repository):
    repository.gate("begin")
    repository.gate("pass")
    repository.commit("fix: one more thing")
    repository.refused("tag", "make release-check has not passed for this commit")


def test_a_new_check_takes_the_old_result_back(repository: Repository):
    repository.gate("begin")
    repository.gate("pass")
    repository.gate("begin")
    repository.refused("tag", "make release-check has not passed for this commit")


def test_a_check_does_not_pass_for_a_commit_made_meanwhile(repository: Repository):
    repository.gate("begin")
    repository.commit("fix: while the checks ran")
    repository.refused("pass", "the commit changed during the check")


@pytest.mark.parametrize(
    "mark", ["[skip ci]", "[CI SKIP]", "[no ci]", "[skip actions]", "skip-checks: true"]
)
def test_a_commit_that_github_would_skip_is_refused(repository: Repository, mark: str):
    repository.commit(f"chore: release\n\n{mark}")
    repository.refused("begin", "tells GitHub to skip workflows")


def test_a_release_is_made_on_main(repository: Repository):
    repository.git("switch", "--quiet", "--create", "feature")
    repository.refused("begin", "a release is made on main, not on feature")


@pytest.mark.parametrize("tag", ["v99.0.0", "desktop-v99.0.0"])
def test_the_version_is_higher_than_every_tag(repository: Repository, tag: str):
    repository.git("tag", tag)
    repository.refused("begin", f"is not higher than the tag {tag}")


def test_the_changelog_has_a_section(repository: Repository):
    repository.changelog("0.0.1")
    repository.commit("docs: changelog")
    repository.refused("begin", "CHANGELOG.md has no section")


def test_every_file_has_the_version(repository: Repository):
    file = repository.folder / "server.json"
    old = f'"version": "{repository.version}"'
    file.write_text(file.read_text().replace(old, '"version": "9.9.9"'))
    repository.commit("chore: one version differs")
    repository.refused("begin", "server.json")

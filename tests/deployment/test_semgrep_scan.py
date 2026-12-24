"""``make semgrep`` scans what a commit would contain, not only what is committed.

Semgrep reads the changed files from the git index: it sees neither unstaged edits nor
untracked files, and ``make github-push`` runs it before the commit exists.
``scripts/ci/semgrep.sh`` therefore hands it a throwaway repository, not the checkout.
A fake ``docker`` keeps the bundle the script pipes to the container and the arguments.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ("semgrep.sh", "lib.sh", "tree-mark.sh")
FAKE_DOCKER = """#!/bin/bash
cat >"$FAKE_DOCKER_OUT/scan.bundle"
printf '%s\\n' "$@" >"$FAKE_DOCKER_OUT/args"
exit "${FAKE_DOCKER_EXIT:-0}"
"""
TRACKED = {
    ".gitignore": "src/alp/server/static/\n",
    ".semgrepignore": "vendored/\n",
    "docs/guide.md": "guide\n",
    "scripts/security/audit.py": "AUDIT = 1\n",
    "src/alp/edited.py": "EDITED = 1\n",
    "src/alp/kept.py": "KEPT = 1\n",
    "src/alp/removed.py": "REMOVED = 1\n",
}


class Scan:
    """One run of the script: its result and what the fake container received."""

    def __init__(self, result: subprocess.CompletedProcess[str], out: Path) -> None:
        self.result = result
        self.ran_docker = (out / "args").exists()
        self.bundle = out / "scan.bundle"
        self._args = out / "args"
        self._clone = out / "src"

    @property
    def args(self) -> list[str]:
        assert self.ran_docker, f"docker was not run: {self.result.stderr}"
        return self._args.read_text().splitlines()

    @property
    def clone(self) -> Path:
        """The repository the container would scan."""
        if not self._clone.exists():
            _git(self._clone.parent, "clone", "-q", str(self.bundle), str(self._clone))
        return self._clone

    @property
    def baseline(self) -> str:
        return self.args[self.args.index("--baseline-commit") + 1]

    def new_since_baseline(self) -> dict[str, str]:
        """Path to status, read as Semgrep does: the index against the baseline."""
        lines = _git(
            self.clone,
            "diff",
            "--cached",
            "--no-renames",
            "--name-status",
            self.baseline,
        ).splitlines()
        return {path: status for status, path in (line.split("\t") for line in lines)}

    def files(self) -> list[str]:
        return _git(self.clone, "ls-files").splitlines()


def _env(tmp_path: Path, **extra: str) -> dict[str, str]:
    """No user or system git config: the script cannot lean on a configured identity."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    return {
        **env,
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CEILING_DIRECTORIES": str(tmp_path),
        **extra,
    }


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=test", "-c", "user.email=test@localhost", *args],
        cwd=cwd,
        env=_env(cwd),
        capture_output=True,
        text=True,
        check=True,
    ).stdout


def _tree(tmp_path: Path) -> Path:
    """A directory with the CI scripts and a few source files."""
    root = tmp_path / "checkout"
    (root / "scripts/ci").mkdir(parents=True)
    for name in SCRIPTS:
        shutil.copy2(ROOT / "scripts/ci" / name, root / "scripts/ci" / name)
    for path, text in TRACKED.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(text)
    return root


@pytest.fixture
def checkout(tmp_path: Path) -> Path:
    """A git checkout whose ``origin/main`` is its only commit."""
    root = _tree(tmp_path)
    _git(root, "init", "-q", "-b", "main")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "first")
    _git(root, "update-ref", "refs/remotes/origin/main", "HEAD")
    return root


def _scan(root: Path, tmp_path: Path, **extra: str) -> Scan:
    out = tmp_path / f"out-{len(list(tmp_path.glob('out-*')))}"
    tools = out / "bin"
    tools.mkdir(parents=True)
    (tools / "docker").write_text(FAKE_DOCKER)
    (tools / "docker").chmod(0o755)
    env = _env(
        tmp_path,
        PATH=f"{tools}{os.pathsep}{os.environ['PATH']}",
        FAKE_DOCKER_OUT=str(out),
        **extra,
    )
    result = subprocess.run(
        [
            "bash",
            str(root / "scripts/ci/semgrep.sh"),
            str(root / "reports/semgrep.json"),
        ],
        cwd=tmp_path,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
    )
    return Scan(result, out)


def _uncommitted_work(root: Path) -> None:
    """An unstaged edit, a staged file, an untracked file and a deletion, plus noise."""
    (root / "src/alp/edited.py").write_text("EDITED = 2\n")
    (root / "src/alp/staged.py").write_text("STAGED = 1\n")
    _git(root, "add", "src/alp/staged.py")
    (root / "src/alp/untracked.py").write_text("UNTRACKED = 1\n")
    (root / "scripts/security/new_check.py").write_text("CHECK = 1\n")
    (root / "src/alp/removed.py").unlink()
    (root / "docs/guide.md").write_text("outside the scanned paths\n")
    (root / "src/alp/server/static").mkdir(parents=True)
    (root / "src/alp/server/static/app.js").write_text("ignored build output\n")


def _state(root: Path) -> tuple[str, ...]:
    return (
        _git(root, "status", "--porcelain", "--untracked-files=all", "--ignored"),
        _git(root, "for-each-ref"),
        _git(root, "worktree", "list"),
        _git(root, "stash", "list"),
        _git(root, "ls-files", "--stage"),
    )


def test_uncommitted_and_untracked_files_are_scanned(checkout, tmp_path):
    _uncommitted_work(checkout)

    scan = _scan(checkout, tmp_path)

    assert scan.result.returncode == 0, scan.result.stderr
    assert scan.new_since_baseline() == {
        "scripts/security/new_check.py": "A",
        "src/alp/edited.py": "M",
        "src/alp/removed.py": "D",
        "src/alp/staged.py": "A",
        "src/alp/untracked.py": "A",
    }
    assert (scan.clone / "src/alp/edited.py").read_text() == "EDITED = 2\n"
    assert (scan.clone / "src/alp/untracked.py").read_text() == "UNTRACKED = 1\n"
    assert _git(scan.clone, "status", "--porcelain") == ""


def test_only_the_scanned_paths_and_the_ignore_file_leave_the_checkout(
    checkout, tmp_path
):
    _uncommitted_work(checkout)

    scan = _scan(checkout, tmp_path)

    assert scan.files() == [
        ".semgrepignore",
        "scripts/security/audit.py",
        "scripts/security/new_check.py",
        "src/alp/edited.py",
        "src/alp/kept.py",
        "src/alp/staged.py",
        "src/alp/untracked.py",
    ]
    assert scan.args[-2:] == ["src/alp", "scripts/security"]
    assert f"{checkout / 'reports'}:/report" in scan.args
    assert "--json-output=/report/semgrep.json" in scan.args
    assert not any(arg.startswith(f"{checkout}:") for arg in scan.args)


def test_the_baseline_holds_the_files_of_origin_main(checkout, tmp_path):
    _uncommitted_work(checkout)

    scan = _scan(checkout, tmp_path)

    names = _git(scan.clone, "ls-tree", "-r", "--name-only", scan.baseline).splitlines()
    assert names == [
        ".semgrepignore",
        "scripts/security/audit.py",
        "src/alp/edited.py",
        "src/alp/kept.py",
        "src/alp/removed.py",
    ]
    assert (
        _git(scan.clone, "show", f"{scan.baseline}:src/alp/edited.py") == "EDITED = 1\n"
    )
    assert "reporting findings new since" in scan.result.stdout


def test_committed_work_that_is_not_pushed_is_scanned(checkout, tmp_path):
    (checkout / "src/alp/edited.py").write_text("EDITED = 2\n")
    _git(checkout, "commit", "-q", "-am", "second")

    scan = _scan(checkout, tmp_path)

    assert scan.new_since_baseline() == {"src/alp/edited.py": "M"}


def test_a_clean_pushed_tree_has_nothing_new(checkout, tmp_path):
    scan = _scan(checkout, tmp_path)

    assert scan.result.returncode == 0, scan.result.stderr
    assert scan.new_since_baseline() == {}


def test_the_checkout_is_left_as_it_was(checkout, tmp_path):
    _uncommitted_work(checkout)
    before = _state(checkout)

    _scan(checkout, tmp_path)

    assert _state(checkout) == before
    assert (checkout / "reports").is_dir()


@pytest.mark.parametrize("variable", ["SEMGREP_FULL", "SEMGREP_BASELINE"])
def test_full_scan_and_explicit_baseline(checkout, tmp_path, variable):
    first = _git(checkout, "rev-parse", "HEAD").strip()
    (checkout / "src/alp/edited.py").write_text("EDITED = 2\n")
    _git(checkout, "commit", "-q", "-am", "second")
    _git(checkout, "update-ref", "refs/remotes/origin/main", "HEAD")
    (checkout / "src/alp/untracked.py").write_text("UNTRACKED = 1\n")

    scan = _scan(checkout, tmp_path, **{variable: "1" if "FULL" in variable else first})

    assert "src/alp/untracked.py" in scan.files()
    if variable == "SEMGREP_FULL":
        assert "--baseline-commit" not in scan.args
        assert "full scan" in scan.result.stdout
        assert _git(scan.clone, "rev-list", "--count", "HEAD").strip() == "1"
    else:
        assert scan.new_since_baseline() == {
            "src/alp/edited.py": "M",
            "src/alp/untracked.py": "A",
        }


@pytest.mark.parametrize("exit_code", [1, 2, 7])
def test_a_failing_scanner_fails_the_gate(checkout, tmp_path, exit_code):
    scan = _scan(checkout, tmp_path, FAKE_DOCKER_EXIT=str(exit_code))

    assert scan.result.returncode == exit_code


def test_an_unreadable_baseline_stops_the_scan(checkout, tmp_path):
    _uncommitted_work(checkout)

    scan = _scan(checkout, tmp_path, SEMGREP_BASELINE="0" * 40)

    assert scan.result.returncode != 0
    assert not scan.ran_docker


def test_outside_git_the_directory_itself_is_scanned(tmp_path):
    root = _tree(tmp_path)

    scan = _scan(root, tmp_path)

    assert scan.result.returncode == 0, scan.result.stderr
    assert f"{root}:/src" in scan.args
    assert "--baseline-commit" not in scan.args
    assert scan.bundle.read_bytes() == b""
    assert "full scan" in scan.result.stdout

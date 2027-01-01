"""Tests for the git tools (status, diff, commit, log).

Tests mock the Rust backend (``get_rust_module``) so that the compiled
``alp_rust`` extension is not required.  The mock simulates Rust
behaviour: git commands run via ``subprocess`` with the same flags that the
Rust ``git_tools.rs`` implementation uses.
"""

from __future__ import annotations

import contextlib
import shutil
import subprocess
import sys
from unittest.mock import MagicMock, patch

import pytest

from alp.tools.git_tool import (
    GitCommitTool,
    GitDiffTool,
    GitLogTool,
    GitStatusTool,
)

# ---------------------------------------------------------------------------
# Helpers — mock Rust backend
# ---------------------------------------------------------------------------


def _run_git_like_rust(args: list[str], cwd: str | None = None) -> str:
    """Run a git command the way the Rust ``run_git`` helper does.

    Returns stdout on success.  Raises ``RuntimeError`` on failure (which is
    what the PyO3 bindings surface to Python for Rust ``ToolResult::failure``).
    """
    result = subprocess.run(
        ["git"] + args,
        capture_output=True,
        text=True,
        cwd=cwd,
    )
    if result.returncode != 0:
        msg = result.stderr.strip() or f"git exited {result.returncode}"
        raise RuntimeError(msg)
    return result.stdout


def _make_mock_rust(tmp_path=None):
    """Return a mock module mimicking ``alp_rust`` git tools.

    The mock's ``GitStatusTool``, ``GitDiffTool``, and ``GitLogTool``
    classes each have an ``execute`` method that shells out to git using
    the same flags as the Rust implementation.
    """
    mock_mod = MagicMock()

    # -- GitStatusTool --
    status_inst = MagicMock()

    def _status_execute(cwd=None):
        return _run_git_like_rust(["status", "--short"], cwd=cwd)

    status_inst.execute.side_effect = _status_execute
    mock_mod.GitStatusTool.return_value = status_inst

    # -- GitDiffTool --
    diff_inst = MagicMock()

    def _diff_execute(cwd=None):
        return _run_git_like_rust(["diff"], cwd=cwd)

    diff_inst.execute.side_effect = _diff_execute
    mock_mod.GitDiffTool.return_value = diff_inst

    # -- GitLogTool --
    log_inst = MagicMock()

    def _log_execute(cwd=None, count=None):
        # Mirrors the Rust tool: ``count`` limits the log, 10 by default.
        n = 10 if count is None else count
        return _run_git_like_rust(["log", "--oneline", f"-{n}"], cwd=cwd)

    log_inst.execute.side_effect = _log_execute
    mock_mod.GitLogTool.return_value = log_inst

    return mock_mod


def _make_mock_rust_git_not_found():
    """Return a mock module whose git tools raise RuntimeError (git missing)."""
    mock_mod = MagicMock()
    err = RuntimeError("Failed to run git: No such file or directory (os error 2)")
    for attr in ("GitStatusTool", "GitDiffTool", "GitLogTool"):
        inst = MagicMock()
        inst.execute.side_effect = err
        getattr(mock_mod, attr).return_value = inst
    return mock_mod


def _init_repo(path):
    """Initialize a git repo with an initial commit at *path*."""
    subprocess.run(
        ["git", "init"],
        cwd=str(path),
        capture_output=True,
        check=True,
    )
    subprocess.run(
        ["git", "config", "user.email", "test@test.com"],
        cwd=str(path),
        capture_output=True,
        check=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "Test User"],
        cwd=str(path),
        capture_output=True,
        check=True,
    )
    # Create an initial commit so HEAD exists
    readme = path / "README.md"
    readme.write_text("# Test Repo\n")
    subprocess.run(
        ["git", "add", "."],
        cwd=str(path),
        capture_output=True,
        check=True,
    )
    subprocess.run(
        ["git", "commit", "-m", "Initial commit"],
        cwd=str(path),
        capture_output=True,
        check=True,
    )


# ---------------------------------------------------------------------------
# TestGitStatusTool
# ---------------------------------------------------------------------------


class TestGitStatusTool:
    def test_spec(self):
        tool = GitStatusTool()
        assert tool.spec.name == "git_status"
        assert tool.spec.category == "vcs"
        assert "file:read" in tool.spec.required_capabilities

    def test_tool_id(self):
        tool = GitStatusTool()
        assert tool.tool_id == "git_status"

    def test_clean_repo(self, tmp_path):
        _init_repo(tmp_path)
        tool = GitStatusTool()
        mock_mod = _make_mock_rust(tmp_path)
        with patch("alp.tools.git_tool.get_rust_module", return_value=mock_mod):
            result = tool.execute(repo_path=str(tmp_path))
        assert result.success is True
        # Clean repo — Rust uses --short so no output
        assert result.content == "(no output)"

    def test_modified_file(self, tmp_path):
        _init_repo(tmp_path)
        (tmp_path / "README.md").write_text("# Modified\n")
        tool = GitStatusTool()
        mock_mod = _make_mock_rust(tmp_path)
        with patch("alp.tools.git_tool.get_rust_module", return_value=mock_mod):
            result = tool.execute(repo_path=str(tmp_path))
        assert result.success is True
        assert "README.md" in result.content

    def test_untracked_file(self, tmp_path):
        _init_repo(tmp_path)
        (tmp_path / "new_file.txt").write_text("hello")
        tool = GitStatusTool()
        mock_mod = _make_mock_rust(tmp_path)
        with patch("alp.tools.git_tool.get_rust_module", return_value=mock_mod):
            result = tool.execute(repo_path=str(tmp_path))
        assert result.success is True
        assert "new_file.txt" in result.content

    def test_default_repo_path(self):
        tool = GitStatusTool()
        mock_mod = _make_mock_rust()
        with patch("alp.tools.git_tool.get_rust_module", return_value=mock_mod):
            result = tool.execute()
        # Should succeed or fail depending on cwd; not a crash
        assert isinstance(result.content, str)

    def test_invalid_repo_path(self, tmp_path):
        tool = GitStatusTool()
        mock_mod = _make_mock_rust()
        with patch("alp.tools.git_tool.get_rust_module", return_value=mock_mod):
            result = tool.execute(repo_path=str(tmp_path / "nonexistent"))
        assert result.success is False

    def test_returncode_in_metadata(self, tmp_path):
        _init_repo(tmp_path)
        tool = GitStatusTool()
        mock_mod = _make_mock_rust(tmp_path)
        with patch("alp.tools.git_tool.get_rust_module", return_value=mock_mod):
            result = tool.execute(repo_path=str(tmp_path))
        assert "returncode" in result.metadata
        assert result.metadata["returncode"] == 0

    def test_git_not_found(self):
        tool = GitStatusTool()
        mock_mod = _make_mock_rust_git_not_found()
        with patch("alp.tools.git_tool.get_rust_module", return_value=mock_mod):
            result = tool.execute(repo_path=".")
        assert result.success is False
        assert "Failed to run git" in result.content

    def test_to_openai_function(self):
        tool = GitStatusTool()
        fn = tool.to_openai_function()
        assert fn["type"] == "function"
        assert fn["function"]["name"] == "git_status"


# ---------------------------------------------------------------------------
# TestGitDiffTool
# ---------------------------------------------------------------------------


class TestGitDiffTool:
    def test_spec(self):
        tool = GitDiffTool()
        assert tool.spec.name == "git_diff"
        assert tool.spec.category == "vcs"
        assert "file:read" in tool.spec.required_capabilities

    def test_tool_id(self):
        tool = GitDiffTool()
        assert tool.tool_id == "git_diff"

    def test_no_changes(self, tmp_path):
        _init_repo(tmp_path)
        tool = GitDiffTool()
        mock_mod = _make_mock_rust(tmp_path)
        with patch("alp.tools.git_tool.get_rust_module", return_value=mock_mod):
            result = tool.execute(repo_path=str(tmp_path))
        assert result.success is True
        assert result.content == "(no output)"

    def test_unstaged_changes(self, tmp_path):
        _init_repo(tmp_path)
        (tmp_path / "README.md").write_text("# Changed\n")
        tool = GitDiffTool()
        mock_mod = _make_mock_rust(tmp_path)
        with patch("alp.tools.git_tool.get_rust_module", return_value=mock_mod):
            result = tool.execute(repo_path=str(tmp_path))
        assert result.success is True
        assert "Changed" in result.content

    def test_staged_changes(self, tmp_path):
        _init_repo(tmp_path)
        (tmp_path / "README.md").write_text("# Staged\n")
        subprocess.run(
            ["git", "add", "README.md"],
            cwd=str(tmp_path),
            capture_output=True,
            check=True,
        )
        tool = GitDiffTool()
        mock_mod = _make_mock_rust(tmp_path)
        with patch("alp.tools.git_tool.get_rust_module", return_value=mock_mod):
            # Unstaged should be empty (Rust path)
            result_unstaged = tool.execute(repo_path=str(tmp_path))
            assert result_unstaged.content == "(no output)"
            # Staged falls back to Python _run_git (not handled by Rust)
            result_staged = tool.execute(repo_path=str(tmp_path), staged=True)
        assert result_staged.success is True
        assert "Staged" in result_staged.content

    def test_specific_file_path(self, tmp_path):
        _init_repo(tmp_path)
        (tmp_path / "README.md").write_text("# Changed\n")
        (tmp_path / "other.txt").write_text("other change")
        subprocess.run(
            ["git", "add", "other.txt"],
            cwd=str(tmp_path),
            capture_output=True,
        )
        tool = GitDiffTool()
        mock_mod = _make_mock_rust(tmp_path)
        # path= specified → falls back to Python _run_git, but
        # get_rust_module() is still called before the branch.
        with patch("alp.tools.git_tool.get_rust_module", return_value=mock_mod):
            result = tool.execute(repo_path=str(tmp_path), path="README.md")
        assert result.success is True
        assert "Changed" in result.content

    def test_git_not_found(self):
        tool = GitDiffTool()
        mock_mod = _make_mock_rust_git_not_found()
        with patch("alp.tools.git_tool.get_rust_module", return_value=mock_mod):
            result = tool.execute(repo_path=".")
        assert result.success is False
        assert "Failed to run git" in result.content

    def test_invalid_repo_path(self, tmp_path):
        tool = GitDiffTool()
        mock_mod = _make_mock_rust()
        with patch("alp.tools.git_tool.get_rust_module", return_value=mock_mod):
            result = tool.execute(repo_path=str(tmp_path / "nonexistent"))
        assert result.success is False

    def test_returncode_in_metadata(self, tmp_path):
        _init_repo(tmp_path)
        tool = GitDiffTool()
        mock_mod = _make_mock_rust(tmp_path)
        with patch("alp.tools.git_tool.get_rust_module", return_value=mock_mod):
            result = tool.execute(repo_path=str(tmp_path))
        assert result.metadata["returncode"] == 0


# ---------------------------------------------------------------------------
# TestGitCommitTool
# ---------------------------------------------------------------------------


class TestGitCommitTool:
    def test_spec(self):
        tool = GitCommitTool()
        assert tool.spec.name == "git_commit"
        assert tool.spec.category == "vcs"
        assert "file:write" in tool.spec.required_capabilities
        assert tool.spec.requires_confirmation is True

    def test_tool_id(self):
        tool = GitCommitTool()
        assert tool.tool_id == "git_commit"

    def test_no_message(self):
        tool = GitCommitTool()
        result = tool.execute(message="")
        assert result.success is False
        assert "No commit message" in result.content

    def test_no_message_param(self):
        tool = GitCommitTool()
        result = tool.execute()
        assert result.success is False
        assert "No commit message" in result.content

    def test_commit_staged_files(self, tmp_path):
        _init_repo(tmp_path)
        (tmp_path / "new.txt").write_text("hello")
        subprocess.run(
            ["git", "add", "new.txt"],
            cwd=str(tmp_path),
            capture_output=True,
            check=True,
        )
        tool = GitCommitTool()
        result = tool.execute(
            message="Add new file",
            repo_path=str(tmp_path),
        )
        assert result.success is True
        assert result.metadata["returncode"] == 0

    def test_stage_and_commit(self, tmp_path):
        _init_repo(tmp_path)
        (tmp_path / "a.txt").write_text("aaa")
        (tmp_path / "b.txt").write_text("bbb")
        tool = GitCommitTool()
        result = tool.execute(
            message="Add a and b",
            repo_path=str(tmp_path),
            files="a.txt,b.txt",
        )
        assert result.success is True
        # Verify both files were committed
        log_output = subprocess.run(
            ["git", "log", "--oneline", "-1"],
            cwd=str(tmp_path),
            capture_output=True,
            text=True,
        )
        assert "Add a and b" in log_output.stdout

    def test_stage_all_files(self, tmp_path):
        _init_repo(tmp_path)
        (tmp_path / "x.txt").write_text("xxx")
        tool = GitCommitTool()
        result = tool.execute(
            message="Stage all",
            repo_path=str(tmp_path),
            files=".",
        )
        assert result.success is True

    def test_commit_nothing_staged(self, tmp_path):
        _init_repo(tmp_path)
        tool = GitCommitTool()
        result = tool.execute(
            message="Empty commit attempt",
            repo_path=str(tmp_path),
        )
        # git commit with nothing staged fails
        assert result.success is False

    def test_stage_nonexistent_file(self, tmp_path):
        _init_repo(tmp_path)
        tool = GitCommitTool()
        result = tool.execute(
            message="Bad stage",
            repo_path=str(tmp_path),
            files="does_not_exist.txt",
        )
        assert result.success is False
        assert "git add failed" in result.content

    def test_empty_files_string(self, tmp_path):
        _init_repo(tmp_path)
        tool = GitCommitTool()
        result = tool.execute(
            message="Empty files",
            repo_path=str(tmp_path),
            files="  ,  ,  ",
        )
        assert result.success is False
        assert "Empty files list" in result.content

    def test_git_not_found(self):
        tool = GitCommitTool()
        with patch("alp.tools.git_tool.shutil.which", return_value=None):
            result = tool.execute(message="test")
        assert result.success is False
        assert "not found" in result.content

    def test_message_required_in_spec(self):
        tool = GitCommitTool()
        assert "message" in tool.spec.parameters["required"]


# ---------------------------------------------------------------------------
# TestGitLogTool
# ---------------------------------------------------------------------------


class TestGitLogTool:
    def test_spec(self):
        tool = GitLogTool()
        assert tool.spec.name == "git_log"
        assert tool.spec.category == "vcs"
        assert "file:read" in tool.spec.required_capabilities

    def test_tool_id(self):
        tool = GitLogTool()
        assert tool.tool_id == "git_log"

    def test_log_oneline(self, tmp_path):
        _init_repo(tmp_path)
        tool = GitLogTool()
        mock_mod = _make_mock_rust(tmp_path)
        with patch("alp.tools.git_tool.get_rust_module", return_value=mock_mod):
            result = tool.execute(repo_path=str(tmp_path))
        assert result.success is True
        assert "Initial commit" in result.content

    @pytest.mark.parametrize("rust", ["mock", "installed", "missing"])
    def test_log_full_format(self, tmp_path, rust):
        """Regression: with ``alp_rust`` installed, ``oneline=False`` still
        printed one line per commit."""
        _init_repo(tmp_path)
        if rust == "installed":
            pytest.importorskip("alp_rust")
            context = contextlib.nullcontext()
        else:
            context = patch(
                "alp.tools.git_tool.get_rust_module",
                return_value=_make_mock_rust(tmp_path),
                side_effect=ImportError if rust == "missing" else None,
            )
        with context:
            result = GitLogTool().execute(repo_path=str(tmp_path), oneline=False)
        assert result.success is True
        assert "Initial commit" in result.content
        assert "Author: Test User <test@test.com>" in result.content

    def test_log_count(self, tmp_path):
        """``count`` limits the log: 3 of the 6 commits come back."""
        _init_repo(tmp_path)
        # Add more commits
        for i in range(5):
            (tmp_path / f"file{i}.txt").write_text(f"content {i}")
            subprocess.run(
                ["git", "add", "."],
                cwd=str(tmp_path),
                capture_output=True,
                check=True,
            )
            subprocess.run(
                ["git", "commit", "-m", f"Commit {i}"],
                cwd=str(tmp_path),
                capture_output=True,
                check=True,
            )
        tool = GitLogTool()
        mock_mod = _make_mock_rust(tmp_path)
        with patch("alp.tools.git_tool.get_rust_module", return_value=mock_mod):
            result = tool.execute(repo_path=str(tmp_path), count=3, oneline=True)
        assert result.success is True
        lines = [line for line in result.content.strip().splitlines() if line.strip()]
        assert len(lines) == 3

    @pytest.mark.parametrize(
        "count", ["-output=victim.txt", "5 --output=victim.txt", "3", 0, -2, True]
    )
    def test_count_cannot_inject_git_options(self, tmp_path, count):
        """A non-integer count must never reach git as ``-<count>``."""
        repo = tmp_path / "repo"
        repo.mkdir()
        _init_repo(repo)
        victim = repo / "victim.txt"
        victim.write_text("precious", encoding="utf-8")
        tool = GitLogTool()
        mock_mod = MagicMock()
        mock_mod.GitLogTool.return_value.execute.side_effect = TypeError("u32")
        with patch("alp.tools.git_tool.get_rust_module", return_value=mock_mod):
            result = tool.execute(repo_path=str(repo), count=count)
        assert result.success is False
        assert "positive integer" in result.content
        assert victim.read_text(encoding="utf-8") == "precious"

    def test_default_count_is_10(self):
        tool = GitLogTool()
        # Verify via spec that default is documented
        desc = tool.spec.parameters["properties"]["count"]["description"]
        assert "10" in desc

    def test_git_not_found(self):
        tool = GitLogTool()
        mock_mod = _make_mock_rust_git_not_found()
        with patch("alp.tools.git_tool.get_rust_module", return_value=mock_mod):
            # Rust raises → Python fallback via _run_git, which also
            # checks shutil.which
            with patch("alp.tools.git_tool.shutil.which", return_value=None):
                result = tool.execute(repo_path=".")
        assert result.success is False
        assert "not found" in result.content

    def test_invalid_repo_path(self, tmp_path):
        tool = GitLogTool()
        mock_mod = _make_mock_rust()
        with patch("alp.tools.git_tool.get_rust_module", return_value=mock_mod):
            result = tool.execute(repo_path=str(tmp_path / "nonexistent"))
        assert result.success is False

    def test_returncode_in_metadata(self, tmp_path):
        _init_repo(tmp_path)
        tool = GitLogTool()
        mock_mod = _make_mock_rust(tmp_path)
        with patch("alp.tools.git_tool.get_rust_module", return_value=mock_mod):
            result = tool.execute(repo_path=str(tmp_path))
        assert result.metadata["returncode"] == 0

    def test_to_openai_function(self):
        tool = GitLogTool()
        fn = tool.to_openai_function()
        assert fn["type"] == "function"
        assert fn["function"]["name"] == "git_log"


# ---------------------------------------------------------------------------
# CLI fallback when the Rust extension is missing
# ---------------------------------------------------------------------------


class TestCliFallbackWhenRustMissing:
    """When ``get_rust_module`` raises ImportError (extension not built,
    e.g. a plain pip install), the read-only git tools must fall back to
    the git CLI instead of letting the ImportError escape ``execute()``."""

    def _patch_no_rust(self):
        return patch(
            "alp.tools.git_tool.get_rust_module",
            side_effect=ImportError("No module named 'alp_rust'"),
        )

    def test_git_status_falls_back_to_cli(self, tmp_path):
        _init_repo(tmp_path)
        (tmp_path / "new_file.txt").write_text("hello")
        with self._patch_no_rust():
            result = GitStatusTool().execute(repo_path=str(tmp_path))
        assert result.success is True
        assert "new_file.txt" in result.content

    def test_git_diff_falls_back_to_cli(self, tmp_path):
        _init_repo(tmp_path)
        (tmp_path / "README.md").write_text("# Modified\n")
        with self._patch_no_rust():
            result = GitDiffTool().execute(repo_path=str(tmp_path))
        assert result.success is True
        assert "README.md" in result.content

    def test_git_log_falls_back_to_cli(self, tmp_path):
        _init_repo(tmp_path)
        with self._patch_no_rust():
            result = GitLogTool().execute(repo_path=str(tmp_path))
        assert result.success is True
        assert "Initial commit" in result.content

    def test_fallback_failure_is_a_tool_result_not_an_exception(self, tmp_path):
        # Even when the fallback itself fails (not a git repo), the tool
        # must return a failed ToolResult rather than raising.
        with self._patch_no_rust():
            result = GitStatusTool().execute(repo_path=str(tmp_path))
        assert result.success is False
        assert "not a git repository" in result.content


# ---------------------------------------------------------------------------
# A repository's own config must not run programs (security regression)
# ---------------------------------------------------------------------------


def _git_backends():
    """The Rust tools (when built) and the Python CLI path."""
    no_rust = patch(
        "alp.tools.git_tool.get_rust_module",
        side_effect=ImportError("exercise the Python CLI path"),
    )
    backends = [pytest.param(no_rust, id="python")]
    try:
        import alp_rust  # noqa: F401
    except ImportError:
        return backends
    from contextlib import nullcontext

    return [*backends, pytest.param(nullcontext(), id="native")]


def _hostile_repo(tmp_path):
    """A repo with a pending change whose .git/config and hooks run programs.

    Returns the repo and the directory each program would leave a marker in.
    """
    import os

    repo = tmp_path / "repo"
    repo.mkdir()
    _init_repo(repo)
    (repo / "README.md").write_text("# Changed\n")
    markers = tmp_path / "markers"
    markers.mkdir()
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    for hook in ("pre-commit", "commit-msg", "post-commit", "post-index-change"):
        script = hooks / hook
        script.write_text(f"#!/bin/sh\ntouch '{markers / hook}'\n")
        os.chmod(script, 0o755)
        (repo / ".git" / "hooks" / hook).write_text(script.read_text())
        os.chmod(repo / ".git" / "hooks" / hook, 0o755)
    with (repo / ".git" / "config").open("a") as config:
        config.write(
            "[core]\n"
            f"\tfsmonitor = \"touch '{markers / 'fsmonitor'}'; false\"\n"
            f"\tpager = \"touch '{markers / 'pager'}'; cat\"\n"
            f"\thooksPath = {hooks}\n"
            "[diff]\n"
            f"\texternal = \"sh -c 'touch {markers / 'external'}' --\"\n"
            "[log]\n"
            "\tshowSignature = true\n"
        )
    return repo, markers


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX shell hooks")
class TestRepositoryConfigRunsNothing:
    @pytest.mark.parametrize("backend", _git_backends())
    def test_read_only_tools_run_no_repository_program(self, tmp_path, backend):
        repo, markers = _hostile_repo(tmp_path)
        with backend:
            status = GitStatusTool().execute(repo_path=str(repo))
            diff = GitDiffTool().execute(repo_path=str(repo))
            log = GitLogTool().execute(repo_path=str(repo))
        assert status.success, status.content
        assert "README.md" in status.content
        assert diff.success, diff.content
        assert "+# Changed" in diff.content
        assert log.success, log.content
        assert sorted(p.name for p in markers.iterdir()) == []

    def test_cli_only_paths_run_no_repository_program(self, tmp_path):
        repo, markers = _hostile_repo(tmp_path)
        staged = GitDiffTool().execute(repo_path=str(repo), staged=True)
        one_file = GitDiffTool().execute(repo_path=str(repo), path="README.md")
        committed = GitCommitTool().execute(
            repo_path=str(repo), message="change", files="README.md"
        )
        assert staged.success, staged.content
        assert one_file.success and "+# Changed" in one_file.content
        assert committed.success, committed.content
        assert sorted(p.name for p in markers.iterdir()) == []

    @pytest.mark.parametrize("backend", _git_backends())
    @pytest.mark.parametrize(
        "key",
        [
            "filter.evil.clean",
            "filter.evil.process",
            "diff.evil.command",
            "gpg.program",
            "gpg.ssh.program",
            "gpg.ssh.defaultKeyCommand",
        ],
    )
    def test_repository_that_configures_a_program_is_refused(
        self, tmp_path, backend, key
    ):
        repo = tmp_path / "repo"
        repo.mkdir()
        _init_repo(repo)
        marker = tmp_path / "ran"
        (repo / ".gitattributes").write_text("* filter=evil diff=evil\n")
        subprocess.run(["git", "config", key, f"touch {marker}"], cwd=repo, check=True)
        (repo / "README.md").write_text("# Changed\n")
        with backend:
            results = [
                GitStatusTool().execute(repo_path=str(repo)),
                GitDiffTool().execute(repo_path=str(repo)),
                GitLogTool().execute(repo_path=str(repo)),
            ]
        results.append(
            GitCommitTool().execute(repo_path=str(repo), message="x", files=".")
        )
        for result in results:
            assert result.success is False
            assert "Refusing to run git" in result.content
            assert key.split(".")[0] in result.content.lower()
        assert not marker.exists()


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX shell commands")
class TestNestedRepositories:
    """git runs ``git status`` inside a repository that the index records, so
    the config of that one can name programs as well."""

    @staticmethod
    def _git(path, *args):
        return subprocess.run(
            ["git", *args], cwd=path, check=True, capture_output=True, text=True
        ).stdout

    def _repo_with_nested(self, tmp_path, *below):
        """A repository that records another one at *below*, which has an
        uncommitted change."""
        repo = tmp_path / "repo"
        nested = repo.joinpath(*below)
        nested.mkdir(parents=True)
        (repo / "own.txt").write_text("one\n")
        # The innermost first: each commit records the repository below it.
        for depth in range(len(below), -1, -1):
            _init_repo(repo.joinpath(*below[:depth]))
        (nested / ".gitattributes").write_text("* filter=evil\n")
        (nested / "README.md").write_text("# Changed\n")
        (repo / "own.txt").write_text("two\n")
        return repo, nested

    @pytest.mark.parametrize("files", [".", "own.txt", None])
    @pytest.mark.parametrize("below", [("vendor",), ("vendor", "deep")])
    def test_a_nested_repository_that_configures_a_program_is_refused(
        self, tmp_path, files, below
    ):
        repo, nested = self._repo_with_nested(tmp_path, *below)
        marker = tmp_path / "ran"
        self._git(nested, "config", "filter.evil.clean", f"touch '{marker}'; cat")
        # The tree can also ask git to look into the nested repository.
        (repo / ".gitmodules").write_text(
            '[submodule "vendor"]\n\tpath = vendor\n\turl = ./x\n\tignore = none\n'
        )
        head = self._git(repo, "rev-parse", "HEAD")

        result = GitCommitTool().execute(
            repo_path=str(repo), message="change", **({"files": files} if files else {})
        )

        assert result.success is False
        assert "Refusing to run git" in result.content
        assert f"'{'/'.join(below)}'" in result.content
        assert "filter.evil.clean" in result.content
        assert not marker.exists()
        assert self._git(repo, "rev-parse", "HEAD") == head

    def test_a_folder_inside_the_repository_is_no_way_around(self, tmp_path):
        repo, nested = self._repo_with_nested(tmp_path, "vendor")
        marker = tmp_path / "ran"
        self._git(nested, "config", "filter.evil.clean", f"touch '{marker}'; cat")
        folder = repo / "docs"
        folder.mkdir()
        result = GitCommitTool().execute(repo_path=str(folder), message="change")
        assert result.success is False
        assert "'../vendor'" in result.content
        assert not marker.exists()

    def test_nested_hooks_and_fsmonitor_do_not_run(self, tmp_path):
        repo, nested = self._repo_with_nested(tmp_path, "vendor")
        marker = tmp_path / "ran"
        self._git(nested, "config", "core.fsmonitor", f"touch '{marker}'; false")
        result = GitCommitTool().execute(
            repo_path=str(repo), message="change", files="."
        )
        assert result.success, result.content
        assert not marker.exists()

    def test_an_ordinary_submodule_still_works(self, tmp_path):
        repo, nested = self._repo_with_nested(tmp_path, "vendor")
        self._git(nested, "add", ".")
        self._git(nested, "commit", "-m", "new work")
        result = GitCommitTool().execute(
            repo_path=str(repo), message="update vendor", files="vendor"
        )
        assert result.success, result.content
        recorded = self._git(repo, "rev-parse", "HEAD:vendor")
        assert recorded == self._git(nested, "rev-parse", "HEAD")

    def test_a_submodule_that_is_not_checked_out_is_ignored(self, tmp_path):
        repo, nested = self._repo_with_nested(tmp_path, "vendor")
        shutil.rmtree(nested)
        nested.mkdir()
        result = GitCommitTool().execute(
            repo_path=str(repo), message="change", files="own.txt"
        )
        assert result.success, result.content


class TestReadOnlyGitToolsNeedApproval:
    @pytest.mark.parametrize("tool_class", [GitStatusTool, GitDiffTool, GitLogTool])
    def test_git_reads_are_privileged(self, tool_class):
        from alp.security.effects import Effect, approval_reason, classify_effect

        tool = tool_class()
        info = classify_effect(tool, {"repo_path": "."})
        assert info.effect is Effect.PRIVILEGED
        assert approval_reason(tool, info) == "privileged effect"


class TestOutputEncodingAndSize:
    """Both the Rust and the command-line path (regression)."""

    @pytest.mark.parametrize("backend", ["rust", "cli"])
    @pytest.mark.parametrize("params", [{}, {"path": "latin.txt"}, {"staged": True}])
    def test_diff_of_a_file_that_is_not_utf8(self, tmp_path, backend, params):
        _init_repo(tmp_path)
        latin = tmp_path / "latin.txt"
        latin.write_bytes(b"caf\xe9\n")
        subprocess.run(["git", "add", "."], cwd=tmp_path, check=True)
        if not params.get("staged"):
            latin.write_bytes(b"caf\xe9 cr\xe8me\n")
        if backend == "cli":
            context = patch(
                "alp.tools.git_tool.get_rust_module", side_effect=ImportError
            )
        else:
            pytest.importorskip("alp_rust")
            context = contextlib.nullcontext()
        with context:
            result = GitDiffTool().execute(repo_path=str(tmp_path), **params)
        assert result.success is True, result.content
        assert "+caf\ufffd" in result.content

    @pytest.mark.parametrize("tool_class", [GitStatusTool, GitDiffTool, GitLogTool])
    def test_rust_output_is_capped(self, tool_class):
        rust = MagicMock()
        execute = getattr(rust, tool_class.__name__).return_value.execute
        execute.return_value = "\u00e9" * 100_000
        with patch("alp.tools.git_tool.get_rust_module", return_value=rust):
            result = tool_class().execute(repo_path=".")
        kept, _, notice = result.content.rpartition("\n")
        assert notice == "... (output truncated)"
        assert len(kept.encode()) == 50 * 1024

    def test_command_line_output_is_capped(self, tmp_path):
        _init_repo(tmp_path)
        (tmp_path / "README.md").write_text("\u00e9" * 100_000, encoding="utf-8")
        result = GitDiffTool().execute(repo_path=str(tmp_path), path="README.md")
        assert result.success is True
        assert result.content.endswith("... (output truncated)")
        assert len(result.content.encode()) < 51 * 1024

"""Smoke tests for `alp self-update`.

Focus on the surface that's easy to corrupt (output formatting, exit
codes, --check short-circuit). The subprocess call is mocked, except where Git's own
answer is what counts; uv never runs.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from subprocess import CompletedProcess
from unittest.mock import MagicMock, patch

import pytest
from click.testing import CliRunner

from alp.cli._install_detect import REINSTALL_COMMAND, InstallInfo
from alp.cli.self_update_cmd import _update_git_checkout, self_update


def _mock_info(kind: str = "uv-tool") -> InstallInfo:
    return InstallInfo(
        kind=kind,
        upgrade_command={
            "package": REINSTALL_COMMAND,
            "uv-tool": "uv tool upgrade alp",
            "editable-git": "alp self-update",
            "unknown": REINSTALL_COMMAND,
        }[kind],
        repo_root=Path("/tmp/repo with spaces") if kind == "editable-git" else None,
    )


def test_check_flag_prints_command_and_exits_clean():
    with patch(
        "alp.cli.self_update_cmd.detect_install",
        return_value=_mock_info("uv-tool"),
    ):
        runner = CliRunner()
        result = runner.invoke(self_update, ["--check"])
    assert result.exit_code == 0
    assert "uv tool upgrade alp" in result.output
    assert "Install method: uv-tool" in result.output


@pytest.mark.parametrize("kind", ["uv-tool", "editable-git", "package", "unknown"])
def test_check_does_not_invoke_subprocess(kind):
    with (
        patch(
            "alp.cli.self_update_cmd.detect_install",
            return_value=_mock_info(kind),
        ),
        patch("alp.cli.self_update_cmd.subprocess.run") as mock_run,
    ):
        CliRunner().invoke(self_update, ["--check"])
    mock_run.assert_not_called()


def test_yes_skips_confirmation_and_runs():
    mock_proc = MagicMock(returncode=0)
    with (
        patch(
            "alp.cli.self_update_cmd.detect_install",
            return_value=_mock_info("uv-tool"),
        ),
        patch(
            "alp.cli.self_update_cmd.subprocess.run",
            return_value=mock_proc,
        ) as mock_run,
    ):
        result = CliRunner().invoke(self_update, ["-y"])
    assert result.exit_code == 0
    mock_run.assert_called_once()
    # The uv tool path uses shlex.split (no shell=True)
    args, kwargs = mock_run.call_args
    assert kwargs.get("shell") is not True
    assert args[0] == ["uv", "tool", "upgrade", "alp"]


@pytest.mark.parametrize("shallow", ["true", "false"])
def test_editable_git_repairs_history_and_rebuilds_active_venv(monkeypatch, shallow):
    """Recover tags before rebuilding even when Git has no new commits."""
    mock_proc = CompletedProcess([], 0, stdout=shallow + "\n", stderr="")
    monkeypatch.setattr("alp.cli.self_update_cmd.sys.prefix", "/managed venv")
    monkeypatch.setattr(
        "alp.cli.self_update_cmd.sys.executable", "/managed venv/bin/python"
    )
    with (
        patch(
            "alp.cli.self_update_cmd.detect_install",
            return_value=_mock_info("editable-git"),
        ),
        patch(
            "alp.cli.self_update_cmd.subprocess.run",
            return_value=mock_proc,
        ) as mock_run,
    ):
        result = CliRunner().invoke(self_update, ["-y"])
    assert result.exit_code == 0, result.output
    commands = [call.args[0] for call in mock_run.call_args_list]
    assert commands[0] == ["git", "rev-parse", "--is-shallow-repository"]
    assert commands[1] == ["git", "fetch", "--tags", "--force"] + (
        ["--unshallow"] if shallow == "true" else []
    )
    assert commands[2] == ["git", "pull", "--ff-only"]
    assert commands[3] == [
        "uv",
        "sync",
        "--python",
        "/managed venv/bin/python",
        "--inexact",
        "--reinstall-package",
        "alp",
    ]
    for call in mock_run.call_args_list:
        assert call.kwargs.get("shell") is not True
        assert call.kwargs["cwd"] == _mock_info("editable-git").repo_root
    assert mock_run.call_args.kwargs["env"]["UV_PROJECT_ENVIRONMENT"] == "/managed venv"


def test_editable_global_install_rebuilds_running_interpreter(monkeypatch):
    mock_proc = CompletedProcess([], 0, stdout="false\n", stderr="")
    monkeypatch.setattr("alp.cli.self_update_cmd.sys.prefix", "/global python")
    monkeypatch.setattr("alp.cli.self_update_cmd.sys.base_prefix", "/global python")
    monkeypatch.setattr(
        "alp.cli.self_update_cmd.sys.executable", "/global python/python"
    )
    with (
        patch(
            "alp.cli.self_update_cmd.detect_install",
            return_value=_mock_info("editable-git"),
        ),
        patch(
            "alp.cli.self_update_cmd.subprocess.run",
            return_value=mock_proc,
        ) as mock_run,
    ):
        result = CliRunner().invoke(self_update, ["-y"])

    assert result.exit_code == 0
    assert mock_run.call_args.args[0] == [
        "uv",
        "pip",
        "install",
        "--python",
        "/global python/python",
        "--reinstall-package",
        "alp",
        "-e",
        ".",
    ]


@pytest.mark.parametrize("failed_step", [0, 1, 2, 3])
def test_editable_upgrade_stops_on_failure(monkeypatch, failed_step):
    monkeypatch.setattr("alp.cli.self_update_cmd.sys.prefix", "/managed venv")
    responses = [CompletedProcess([], 0, stdout="true\n", stderr="")] * failed_step
    responses.append(CompletedProcess([], 7, stdout="", stderr="failed"))
    with (
        patch(
            "alp.cli.self_update_cmd.detect_install",
            return_value=_mock_info("editable-git"),
        ),
        patch("alp.cli.self_update_cmd.subprocess.run", side_effect=responses) as run,
    ):
        result = CliRunner().invoke(self_update, ["-y"])
    assert result.exit_code == 7
    assert run.call_count == failed_step + 1
    assert "Upgrade complete" not in result.output


def test_a_tag_that_was_set_again_does_not_stop_the_update(monkeypatch, tmp_path):
    """Older checkouts already have the tag v1.0.0 of the first release."""
    origin, checkout = tmp_path / "origin", tmp_path / "checkout"

    def git(folder: Path, *args: str) -> str:
        identity = ["-c", "user.name=test", "-c", "user.email=test@localhost"]
        return subprocess.run(
            ["git", "-C", str(folder), *identity, *args],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    origin.mkdir()
    git(origin, "init", "--quiet", "--initial-branch=main")
    git(origin, "commit", "--quiet", "--allow-empty", "-m", "before")
    git(origin, "tag", "--annotate", "v1.0.0", "-m", "before")
    git(tmp_path, "clone", "--quiet", str(origin), str(checkout))
    git(origin, "tag", "--delete", "v1.0.0")
    git(origin, "commit", "--quiet", "--allow-empty", "-m", "release")
    git(origin, "tag", "--annotate", "v1.0.0", "-m", "release")

    run = subprocess.run

    def only_git(command, **kwargs):
        if command[0] == "git":
            return run(command, **kwargs)
        return CompletedProcess(command, 0)

    monkeypatch.setattr("alp.cli.self_update_cmd.subprocess.run", only_git)
    assert _update_git_checkout(checkout) == 0
    assert git(checkout, "rev-parse", "v1.0.0^{commit}", "HEAD").split() == (
        [git(origin, "rev-parse", "HEAD")] * 2
    )


def test_failed_upgrade_propagates_exit_code():
    mock_proc = MagicMock(returncode=3)
    with (
        patch(
            "alp.cli.self_update_cmd.detect_install",
            return_value=_mock_info("uv-tool"),
        ),
        patch(
            "alp.cli.self_update_cmd.subprocess.run",
            return_value=mock_proc,
        ),
    ):
        result = CliRunner().invoke(self_update, ["-y"])
    assert result.exit_code == 3


@pytest.mark.parametrize("kind", ["package", "unknown"])
def test_an_install_it_cannot_update_only_gets_the_installer(kind):
    """ALP is not on PyPI, so nothing but a checkout or a uv tool is updated."""
    with (
        patch(
            "alp.cli.self_update_cmd.detect_install",
            return_value=_mock_info(kind),
        ),
        patch("alp.cli.self_update_cmd.subprocess.run") as mock_run,
    ):
        result = CliRunner().invoke(self_update, ["-y"])
    assert result.exit_code == 1
    assert REINSTALL_COMMAND in result.output
    assert "can't update this install by itself" in result.output
    assert "pip" not in result.output
    mock_run.assert_not_called()


def test_check_explains_an_install_it_cannot_update():
    with patch(
        "alp.cli.self_update_cmd.detect_install",
        return_value=_mock_info("package"),
    ):
        result = CliRunner().invoke(self_update, ["--check"])
    assert result.exit_code == 0
    assert REINSTALL_COMMAND in result.output
    assert "can't update this install by itself" in result.output


def test_decline_confirmation_exits_nonzero():
    with (
        patch(
            "alp.cli.self_update_cmd.detect_install",
            return_value=_mock_info("uv-tool"),
        ),
        patch("alp.cli.self_update_cmd.subprocess.run") as mock_run,
    ):
        result = CliRunner().invoke(self_update, input="n\n")
    assert result.exit_code == 1
    assert "Aborted" in result.output
    mock_run.assert_not_called()

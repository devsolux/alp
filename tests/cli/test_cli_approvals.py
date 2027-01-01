"""The run a CLI command builds, and the approver it asks."""

from __future__ import annotations

import io
from unittest.mock import patch

from rich.console import Console
from rich.text import Text

import alp.cli._approvals as cli_approvals
from alp.cli._approvals import StandingApprover, cli_run
from alp.core.config import ALPConfig
from alp.security.approvals import PromptApprover
from alp.tools.approval_store import ApprovalStore


def _isolated_store(tmp_path):
    return patch.object(
        cli_approvals, "_store", return_value=ApprovalStore(str(tmp_path / "a.db"))
    )


def test_the_prompt_waits_as_long_as_the_config_says(tmp_path) -> None:
    """Regression: the terminal prompt always used 300 s."""
    config = ALPConfig()
    config.security.approval_timeout_seconds = 42
    with (
        _isolated_store(tmp_path),
        patch("alp.core.config.load_config", return_value=config),
    ):
        run = cli_run(interactive=True)
    assert isinstance(run.approver, PromptApprover)
    assert run.approver._timeout(run) == 42


def test_yes_approves_without_a_prompt_and_no_terminal_asks_nobody(tmp_path) -> None:
    with _isolated_store(tmp_path):
        assert isinstance(cli_run(auto_approve=True).approver, StandingApprover)
        assert cli_run(interactive=False).approver is None


def test_the_prompt_colors_its_heading_and_prints_the_call_as_it_is() -> None:
    """Regression: the heading showed its color tags, "[yellow]Approval needed"."""
    console = Console(file=io.StringIO(), force_terminal=True, color_system="standard")
    card = 'Allow shell_exec?\n  command: "echo [red]a[/red] [/] :bomb:"'
    with patch("click.confirm", return_value=True) as confirm:
        assert cli_approvals._tty_prompt(console)(card) is True
    confirm.assert_called_once()

    printed = console.file.getvalue()
    assert "\x1b[33mApproval needed\x1b[0m" in printed
    assert "yellow" not in printed
    # Tags and emoji codes of the call are text, not formatting.
    assert Text.from_ansi(printed).plain.strip() == f"Approval needed\n{card}"

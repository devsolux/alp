"""The run a CLI command builds, and the approver it asks."""

from __future__ import annotations

from unittest.mock import patch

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

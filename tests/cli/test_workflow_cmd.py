"""Tests for the ``alp workflow`` CLI commands."""

from __future__ import annotations

from unittest.mock import patch

from click.testing import CliRunner

from alp.cli import cli


class TestWorkflowCmd:
    def test_workflow_list_help(self) -> None:
        result = CliRunner().invoke(cli, ["workflow", "list", "--help"])
        assert result.exit_code == 0

    def test_workflow_run_help(self) -> None:
        result = CliRunner().invoke(cli, ["workflow", "run", "--help"])
        assert result.exit_code == 0

    def test_workflow_status_help(self) -> None:
        result = CliRunner().invoke(cli, ["workflow", "status", "--help"])
        assert result.exit_code == 0

    def test_workflow_group_help(self) -> None:
        result = CliRunner().invoke(cli, ["workflow", "--help"])
        assert result.exit_code == 0
        assert "list" in result.output
        assert "run" in result.output
        assert "status" in result.output

    def test_run_exits_1_when_nothing_ran(self) -> None:
        result = CliRunner().invoke(cli, ["workflow", "run", "nightly"])
        assert result.exit_code == 1
        assert "not available" in result.output

    def test_run_does_not_claim_to_start_a_found_workflow(self) -> None:
        with patch(
            "alp.workflow.loader.discover_workflows",
            return_value={"nightly": object()},
            create=True,
        ):
            result = CliRunner().invoke(cli, ["workflow", "run", "nightly"])
        assert result.exit_code == 1
        assert "was not run" in result.output

"""Tests for the ``alp eval`` CLI commands."""

from __future__ import annotations

from unittest.mock import patch

import pytest
from click.testing import CliRunner

from alp.cli import cli
from alp.evals.cli import main as evals_main
from alp.evals.core.types import RunSummary


class TestEvalCLI:
    """Tests for the eval command group."""

    def test_eval_group_exists(self):
        """``alp eval --help`` shows run/compare/report/list subcommands."""
        result = CliRunner().invoke(cli, ["eval", "--help"])
        assert result.exit_code == 0
        assert "run" in result.output
        assert "compare" in result.output
        assert "report" in result.output
        assert "list" in result.output

    def test_eval_list_benchmarks(self):
        """``alp eval list`` exits 0 and outputs benchmark names."""
        result = CliRunner().invoke(cli, ["eval", "list"])
        assert result.exit_code == 0
        assert "supergpqa" in result.output
        assert "gaia" in result.output
        assert "frames" in result.output
        assert "wildchat" in result.output
        # Should also show backends
        assert "alp-direct" in result.output
        assert "alp-agent" in result.output

    def test_eval_run_missing_args(self):
        """``alp eval run`` without required args fails gracefully."""
        result = CliRunner().invoke(cli, ["eval", "run"])
        # Should fail because neither --config nor --benchmark/--model given
        assert result.exit_code != 0
        assert "config" in result.output.lower() or "benchmark" in result.output.lower()


@pytest.mark.parametrize(
    ("command", "args"), [(cli, ["eval", "run"]), (evals_main, ["run"])]
)
@pytest.mark.parametrize(("failing", "exit_code"), [(2, 1), (1, 0)])
def test_suite_exits_1_when_every_run_failed(
    tmp_path, command, args, failing, exit_code
):
    suite = tmp_path / "suite.toml"
    suite.write_text(
        f"""
        [run]
        output_dir = "{(tmp_path / "out").as_posix()}"
        [[models]]
        name = "a"
        [[models]]
        name = "b"
        [[benchmarks]]
        name = "supergpqa"
        """
    )
    summary = RunSummary(
        benchmark="supergpqa",
        category="reasoning",
        backend="alp-direct",
        model="b",
        total_samples=1,
        scored_samples=1,
        correct=1,
        accuracy=1.0,
        errors=0,
        mean_latency_seconds=0.0,
    )
    runs = [RuntimeError("engine down")] * failing + [summary] * (2 - failing)

    with patch("alp.evals.cli._run_single", side_effect=runs):
        result = CliRunner().invoke(command, [*args, "-c", str(suite)])

    assert result.exit_code == exit_code, result.output
    assert "FAILED" in result.output

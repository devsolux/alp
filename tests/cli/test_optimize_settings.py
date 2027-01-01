"""``alp optimize`` uses the ``[optimize]`` settings."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from click.testing import CliRunner

from alp.cli import cli
from alp.core.config import load_config


@pytest.fixture
def db_path(tmp_path: Path, monkeypatch) -> Path:
    db_path = tmp_path / "data" / "mine.db"
    config = tmp_path / "config.toml"
    config.write_text(
        f"""\
[optimize]
benchmark = "supergpqa"
max_trials = 3
early_stop_patience = 2
optimizer_model = "my-model"
max_samples = 7
judge_model = "my-judge"
db_path = "{db_path.as_posix()}"
"""
    )
    monkeypatch.setenv("ALP_CONFIG", str(config))
    load_config.cache_clear()
    yield db_path
    load_config.cache_clear()


def _run(*args: str) -> tuple[dict, dict]:
    """The arguments of the engine and of the trial runner."""
    engine = MagicMock()
    engine.return_value.run.return_value = MagicMock(best_trial=None, trials=[])
    with (
        patch("alp.learning.optimize.optimizer.OptimizationEngine", engine),
        patch("alp.learning.optimize.trial_runner.TrialRunner") as runner,
        patch("alp.evals.cli._build_judge_backend", return_value=MagicMock()),
    ):
        result = CliRunner().invoke(cli, ["optimize", "run", *args])
    assert result.exit_code == 0, result.output
    return engine.call_args.kwargs, runner.call_args.kwargs


def test_run_takes_its_defaults_from_the_settings(db_path: Path) -> None:
    engine, runner = _run()
    assert engine["max_trials"] == 3
    assert engine["early_stop_patience"] == 2
    assert engine["llm_optimizer"].optimizer_model == "my-model"
    assert (runner["benchmark"], runner["max_samples"]) == ("supergpqa", 7)
    assert runner["judge_model"] == "my-judge"
    assert db_path.exists()


def test_an_option_wins_over_the_setting(db_path: Path) -> None:
    engine, runner = _run("--trials", "9", "--max-samples", "1", "-b", "mmlu-pro")
    assert engine["max_trials"] == 9
    assert (runner["benchmark"], runner["max_samples"]) == ("mmlu-pro", 1)


@pytest.mark.parametrize("command", [["status"], ["results", "r1"], ["best", "r1"]])
def test_the_other_commands_read_the_same_database(
    db_path: Path, command: list[str]
) -> None:
    from alp.learning.optimize.store import OptimizationStore

    db_path.parent.mkdir()
    with patch(
        "alp.learning.optimize.store.OptimizationStore", wraps=OptimizationStore
    ) as store:
        CliRunner().invoke(cli, ["optimize", *command])
        store.assert_not_called()
        OptimizationStore(db_path).close()
        CliRunner().invoke(cli, ["optimize", *command])
    store.assert_called_once_with(db_path)

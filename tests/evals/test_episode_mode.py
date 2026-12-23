"""Tests for EvalRunner episode mode."""

from unittest.mock import MagicMock

import pytest

from alp.evals.core.dataset import DatasetProvider
from alp.evals.core.runner import EvalRunner
from alp.evals.core.types import EvalRecord, RunConfig, RunSummary


class TestDatasetProviderEpisodes:
    def test_default_iter_episodes(self) -> None:
        """Default iter_episodes wraps each record in its own episode."""

        class SimpleDataset(DatasetProvider):
            dataset_id = "test"
            dataset_name = "Test"

            def __init__(self):
                self._records = [
                    EvalRecord("r1", "q1", "a1", "chat"),
                    EvalRecord("r2", "q2", "a2", "chat"),
                ]

            def load(self, **kw):
                pass

            def iter_records(self):
                return iter(self._records)

            def size(self):
                return len(self._records)

        ds = SimpleDataset()
        assert len(ds) == ds.size() == 2
        episodes = list(ds.iter_episodes())
        assert len(episodes) == 2
        assert len(episodes[0]) == 1
        assert episodes[0][0].record_id == "r1"


class TestRunConfigEpisodeMode:
    def test_episode_mode_field(self) -> None:
        cfg = RunConfig(
            benchmark="test",
            backend="test",
            model="test",
            episode_mode=True,
        )
        assert cfg.episode_mode is True

    def test_episode_mode_default_false(self) -> None:
        cfg = RunConfig(benchmark="test", backend="test", model="test")
        assert cfg.episode_mode is False


class _Environment:
    max_turns = 2

    def reset(self, record: EvalRecord) -> str:
        return ""

    def step(self, action: str) -> tuple[str, bool]:
        return "", True

    def evaluate(self) -> tuple[bool, dict]:
        return False, {}

    def close(self) -> None:
        pass


class _EpisodeDataset(DatasetProvider):
    dataset_id = "test"
    dataset_name = "Test"

    def __init__(self) -> None:
        self._records = [EvalRecord(f"r{i}", "q", "a", "chat") for i in range(4)]

    def load(self, **kwargs) -> None:
        pass

    def iter_records(self):
        return iter(self._records)

    def iter_episodes(self):
        return iter([self._records])

    def size(self) -> int:
        return len(self._records)


class _InteractiveDataset(_EpisodeDataset):
    def create_task_env(self, record: EvalRecord) -> _Environment:
        return _Environment()


@pytest.mark.parametrize("dataset", [_EpisodeDataset, _InteractiveDataset])
class TestEpisodeRun:
    @staticmethod
    def _run(tmp_path, dataset, reply: dict) -> tuple[EvalRunner, RunSummary]:
        backend = MagicMock(spec=["generate_full"])
        backend.generate_full.return_value = reply
        scorer = MagicMock(spec=["score"])
        scorer.score.return_value = (False, {})
        config = RunConfig(
            benchmark="test",
            backend="test",
            model="test",
            output_path=str(tmp_path / "out.jsonl"),
            record_ids=["r1", "r3"],
        )
        runner = EvalRunner(config, dataset(), backend, scorer)
        return runner, runner.run()

    def test_runs_only_the_selected_records(self, tmp_path, dataset) -> None:
        runner, summary = self._run(tmp_path, dataset, {"content": "x"})
        assert [r.record_id for r in runner.results] == ["r1", "r3"]
        assert (summary.scored_samples, summary.errors) == (2, 0)

    def test_backend_error_is_not_a_wrong_answer(self, tmp_path, dataset) -> None:
        reply = {"content": "", "error": "HTTP 500 from harness"}
        runner, summary = self._run(tmp_path, dataset, reply)
        assert (summary.scored_samples, summary.errors) == (0, 2)
        assert {r.error for r in runner.results} == {"HTTP 500 from harness"}

"""Schema of the optimization store (optimize.db)."""

from __future__ import annotations

from pathlib import Path

from alp.learning.optimize.store import MIGRATIONS, OptimizationStore
from tests.core.sqlite_migration_checks import (
    assert_fresh_schema,
    assert_newer_version_is_refused,
    assert_second_run_is_a_no_op,
    version_of,
)

_TABLES = {
    "optimization_runs": [
        "id",
        "run_id",
        "search_space",
        "status",
        "optimizer_model",
        "benchmark",
        "best_trial_id",
        "best_recipe_path",
        "created_at",
        "updated_at",
        "pareto_frontier_ids",
        "benchmarks",
    ],
    "trial_results": [
        "id",
        "trial_id",
        "run_id",
        "config",
        "reasoning",
        "accuracy",
        "mean_latency_seconds",
        "total_energy_joules",
        "total_tokens",
        "samples_evaluated",
        "analysis",
        "failure_modes",
        "created_at",
        "sample_scores",
        "structured_feedback",
        "per_benchmark",
    ],
}


def _open(db: Path) -> OptimizationStore:
    return OptimizationStore(db)


def test_fresh_database_has_the_version_1_schema(tmp_path: Path) -> None:
    db = tmp_path / "optimize.db"
    assert_fresh_schema(db, _open, MIGRATIONS, _TABLES)
    assert version_of(db) == 1


def test_migrating_twice_is_a_no_op(tmp_path: Path) -> None:
    assert_second_run_is_a_no_op(
        tmp_path / "optimize.db", _open, MIGRATIONS, "optimize"
    )


def test_newer_schema_version_is_refused(tmp_path: Path) -> None:
    assert_newer_version_is_refused(tmp_path / "optimize.db", _open, MIGRATIONS)

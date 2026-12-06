"""Schema of the telemetry store (telemetry.db)."""

from __future__ import annotations

from pathlib import Path

from alp.telemetry.store import MIGRATIONS, TelemetryStore
from tests.core.sqlite_migration_checks import (
    assert_fresh_schema,
    assert_newer_version_is_refused,
    assert_second_run_is_a_no_op,
    version_of,
)

_TABLES = {
    "mining_stats": [
        "id",
        "recorded_at",
        "provider_id",
        "shares_submitted",
        "shares_accepted",
        "blocks_found",
        "hashrate",
        "uptime_seconds",
        "last_share_at",
        "last_error",
    ],
    "telemetry": [
        "id",
        "timestamp",
        "model_id",
        "engine",
        "agent",
        "prompt_tokens",
        "prompt_tokens_evaluated",
        "completion_tokens",
        "total_tokens",
        "latency_seconds",
        "ttft",
        "energy_joules",
        "power_watts",
        "gpu_utilization_pct",
        "gpu_memory_used_gb",
        "gpu_temperature_c",
        "throughput_tok_per_sec",
        "prefill_latency_seconds",
        "decode_latency_seconds",
        "energy_method",
        "energy_vendor",
        "batch_id",
        "is_warmup",
        "cpu_energy_joules",
        "gpu_energy_joules",
        "dram_energy_joules",
        "ane_energy_joules",
        "soc_energy_joules",
        "energy_basis",
        "tokens_per_joule",
        "energy_per_output_token_joules",
        "throughput_per_watt",
        "prefill_energy_joules",
        "decode_energy_joules",
        "mean_itl_ms",
        "median_itl_ms",
        "p90_itl_ms",
        "p95_itl_ms",
        "p99_itl_ms",
        "std_itl_ms",
        "is_streaming",
        "mining_session_id",
        "metadata",
    ],
}


def _open(db: Path) -> TelemetryStore:
    return TelemetryStore(db, flush_interval_seconds=0)


def test_fresh_database_has_the_version_1_schema(tmp_path: Path) -> None:
    db = tmp_path / "telemetry.db"
    assert_fresh_schema(db, _open, MIGRATIONS, _TABLES)
    assert version_of(db) == 1


def test_migrating_twice_is_a_no_op(tmp_path: Path) -> None:
    assert_second_run_is_a_no_op(
        tmp_path / "telemetry.db", _open, MIGRATIONS, "telemetry"
    )


def test_newer_schema_version_is_refused(tmp_path: Path) -> None:
    assert_newer_version_is_refused(tmp_path / "telemetry.db", _open, MIGRATIONS)

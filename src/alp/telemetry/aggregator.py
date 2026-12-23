"""Read-only telemetry aggregation — query stored inference records."""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass(slots=True)
class ModelStats:
    """Aggregated statistics for a single model."""

    model_id: str = ""
    call_count: int = 0
    total_tokens: int = 0
    prompt_tokens: int = 0
    prompt_tokens_evaluated: int = 0
    completion_tokens: int = 0
    total_latency: float = 0.0
    avg_latency: float = 0.0
    avg_ttft: float = 0.0
    total_energy_joules: float = 0.0
    avg_gpu_utilization_pct: float = 0.0
    avg_throughput_tok_per_sec: float = 0.0
    avg_tokens_per_joule: float = 0.0
    avg_energy_per_output_token_joules: float = 0.0
    avg_throughput_per_watt: float = 0.0
    total_prefill_energy_joules: float = 0.0
    total_decode_energy_joules: float = 0.0
    # Per-rail totals. `total_ane_energy_joules` is what makes an ANE-resident
    # backend (Apple Foundation Models) legible here at all -- on the GPU rail
    # alone it looks like it did no work.
    total_ane_energy_joules: float = 0.0
    total_soc_energy_joules: float = 0.0
    avg_mean_itl_ms: float = 0.0
    avg_median_itl_ms: float = 0.0
    avg_p95_itl_ms: float = 0.0


@dataclass(slots=True)
class EngineStats:
    """Aggregated statistics for a single engine backend."""

    engine: str = ""
    call_count: int = 0
    total_tokens: int = 0
    total_latency: float = 0.0
    avg_latency: float = 0.0
    avg_ttft: float = 0.0
    total_energy_joules: float = 0.0
    avg_gpu_utilization_pct: float = 0.0
    avg_throughput_tok_per_sec: float = 0.0
    avg_tokens_per_joule: float = 0.0
    avg_energy_per_output_token_joules: float = 0.0
    avg_throughput_per_watt: float = 0.0
    total_prefill_energy_joules: float = 0.0
    total_decode_energy_joules: float = 0.0
    # Per-rail totals. `total_ane_energy_joules` is what makes an ANE-resident
    # backend (Apple Foundation Models) legible here at all -- on the GPU rail
    # alone it looks like it did no work.
    total_ane_energy_joules: float = 0.0
    total_soc_energy_joules: float = 0.0
    avg_mean_itl_ms: float = 0.0
    avg_median_itl_ms: float = 0.0
    avg_p95_itl_ms: float = 0.0


@dataclass(slots=True)
class AggregatedStats:
    """Top-level summary combining per-model and per-engine stats."""

    total_calls: int = 0
    total_tokens: int = 0
    total_prompt_tokens: int = 0
    total_completion_tokens: int = 0
    total_latency: float = 0.0
    total_energy_joules: float = 0.0
    avg_throughput_tok_per_sec: float = 0.0
    avg_gpu_utilization_pct: float = 0.0
    avg_energy_per_output_token_joules: float = 0.0
    avg_throughput_per_watt: float = 0.0
    total_prefill_energy_joules: float = 0.0
    total_decode_energy_joules: float = 0.0
    # Per-rail totals. `total_ane_energy_joules` is what makes an ANE-resident
    # backend (Apple Foundation Models) legible here at all -- on the GPU rail
    # alone it looks like it did no work.
    total_ane_energy_joules: float = 0.0
    total_soc_energy_joules: float = 0.0
    avg_mean_itl_ms: float = 0.0
    avg_median_itl_ms: float = 0.0
    avg_p95_itl_ms: float = 0.0
    per_model: list[ModelStats] = field(default_factory=list)
    per_engine: list[EngineStats] = field(default_factory=list)


# Aggregates every per-model and per-engine query shares. Each alias names a
# field of both ``ModelStats`` and ``EngineStats``.
_SHARED_AGGREGATES = (
    " SUM(latency_seconds) AS total_latency,"
    " AVG(latency_seconds) AS avg_latency,"
    " AVG(ttft) AS avg_ttft,"
    " SUM(energy_joules) AS total_energy_joules,"
    " AVG(gpu_utilization_pct) AS avg_gpu_utilization_pct,"
    " AVG(throughput_tok_per_sec) AS avg_throughput_tok_per_sec,"
    " AVG(tokens_per_joule) AS avg_tokens_per_joule,"
    " AVG(energy_per_output_token_joules) AS avg_energy_per_output_token_joules,"
    " AVG(throughput_per_watt) AS avg_throughput_per_watt,"
    " SUM(prefill_energy_joules) AS total_prefill_energy_joules,"
    " SUM(decode_energy_joules) AS total_decode_energy_joules,"
    " SUM(ane_energy_joules) AS total_ane_energy_joules,"
    " SUM(soc_energy_joules) AS total_soc_energy_joules,"
    " AVG(mean_itl_ms) AS avg_mean_itl_ms,"
    " AVG(median_itl_ms) AS avg_median_itl_ms,"
    " AVG(p95_itl_ms) AS avg_p95_itl_ms"
)

_SHARED_FIELDS = (
    "total_latency",
    "avg_latency",
    "avg_ttft",
    "total_energy_joules",
    "avg_gpu_utilization_pct",
    "avg_throughput_tok_per_sec",
    "avg_tokens_per_joule",
    "avg_energy_per_output_token_joules",
    "avg_throughput_per_watt",
    "total_prefill_energy_joules",
    "total_decode_energy_joules",
    "total_ane_energy_joules",
    "total_soc_energy_joules",
    "avg_mean_itl_ms",
    "avg_median_itl_ms",
    "avg_p95_itl_ms",
)


def _shared_fields(row: sqlite3.Row) -> dict[str, Any]:
    """Return the call count, token total and shared aggregates of *row*."""
    fields: dict[str, Any] = {
        "call_count": row["call_count"],
        "total_tokens": row["total_tokens"] or 0,
    }
    for name in _SHARED_FIELDS:
        fields[name] = row[name] or 0.0
    return fields


class TelemetryAggregator:
    """Read-only query layer over the telemetry SQLite database."""

    def __init__(self, db_path: str | Path) -> None:
        self._db_path = str(db_path)
        # Connecting to a missing file would create it, so read an empty
        # in-memory database instead until telemetry has been recorded.
        target = self._db_path if Path(self._db_path).exists() else ":memory:"
        self._conn = sqlite3.connect(target, check_same_thread=False)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.execute("PRAGMA busy_timeout=5000")
        self._conn.row_factory = sqlite3.Row

    def _fetch(self, sql: str, params: Sequence[Any] = ()) -> list[sqlite3.Row]:
        """Run *sql* on the telemetry table; no table yet means no rows."""
        if not self._has_table():
            return []
        return self._conn.execute(sql, params).fetchall()

    def _has_table(self) -> bool:
        return (
            self._conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table'"
                " AND name = 'telemetry'"
            ).fetchone()
            is not None
        )

    def _time_filter(
        self,
        since: float | None = None,
        until: float | None = None,
    ) -> tuple[str, list[Any]]:
        """Build a WHERE clause fragment for time filtering."""
        clauses: list[str] = []
        params: list[Any] = []
        if since is not None:
            clauses.append("timestamp >= ?")
            params.append(since)
        if until is not None:
            clauses.append("timestamp <= ?")
            params.append(until)
        if clauses:
            return " WHERE " + " AND ".join(clauses), params
        return "", params

    def per_model_stats(
        self,
        *,
        since: float | None = None,
        until: float | None = None,
    ) -> list[ModelStats]:
        where, params = self._time_filter(since, until)
        sql = (
            "SELECT model_id,"
            " COUNT(*) AS call_count,"
            " SUM(total_tokens) AS total_tokens,"
            " SUM(prompt_tokens) AS prompt_tokens,"
            " SUM(prompt_tokens_evaluated) AS prompt_tokens_evaluated,"
            " SUM(completion_tokens) AS completion_tokens,"
            f"{_SHARED_AGGREGATES}"
            f" FROM telemetry{where}"
            " GROUP BY model_id ORDER BY call_count DESC"
        )
        rows = self._fetch(sql, params)
        return [
            ModelStats(
                model_id=r["model_id"],
                prompt_tokens=r["prompt_tokens"] or 0,
                prompt_tokens_evaluated=r["prompt_tokens_evaluated"] or 0,
                completion_tokens=r["completion_tokens"] or 0,
                **_shared_fields(r),
            )
            for r in rows
        ]

    def per_engine_stats(
        self,
        *,
        since: float | None = None,
        until: float | None = None,
    ) -> list[EngineStats]:
        where, params = self._time_filter(since, until)
        sql = (
            "SELECT engine,"
            " COUNT(*) AS call_count,"
            " SUM(total_tokens) AS total_tokens,"
            f"{_SHARED_AGGREGATES}"
            f" FROM telemetry{where}"
            " GROUP BY engine ORDER BY call_count DESC"
        )
        rows = self._fetch(sql, params)
        return [EngineStats(engine=r["engine"], **_shared_fields(r)) for r in rows]

    def top_models(
        self,
        n: int = 5,
        *,
        since: float | None = None,
    ) -> list[ModelStats]:
        stats = self.per_model_stats(since=since)
        return stats[:n]

    def summary(
        self,
        *,
        since: float | None = None,
        until: float | None = None,
    ) -> AggregatedStats:
        model_stats = self.per_model_stats(since=since, until=until)
        engine_stats = self.per_engine_stats(since=since, until=until)
        total_calls = sum(m.call_count for m in model_stats)

        def _weighted_avg(attr: str) -> float:
            if total_calls == 0:
                return 0.0
            return (
                sum(getattr(m, attr) * m.call_count for m in model_stats) / total_calls
            )

        return AggregatedStats(
            total_calls=total_calls,
            total_tokens=sum(m.total_tokens for m in model_stats),
            total_prompt_tokens=sum(m.prompt_tokens for m in model_stats),
            total_completion_tokens=sum(m.completion_tokens for m in model_stats),
            total_latency=sum(m.total_latency for m in model_stats),
            total_energy_joules=sum(m.total_energy_joules for m in model_stats),
            avg_throughput_tok_per_sec=_weighted_avg("avg_throughput_tok_per_sec"),
            avg_gpu_utilization_pct=_weighted_avg("avg_gpu_utilization_pct"),
            avg_energy_per_output_token_joules=_weighted_avg(
                "avg_energy_per_output_token_joules"
            ),
            avg_throughput_per_watt=_weighted_avg("avg_throughput_per_watt"),
            total_prefill_energy_joules=sum(
                m.total_prefill_energy_joules for m in model_stats
            ),
            total_decode_energy_joules=sum(
                m.total_decode_energy_joules for m in model_stats
            ),
            total_ane_energy_joules=sum(m.total_ane_energy_joules for m in model_stats),
            total_soc_energy_joules=sum(m.total_soc_energy_joules for m in model_stats),
            avg_mean_itl_ms=_weighted_avg("avg_mean_itl_ms"),
            avg_median_itl_ms=_weighted_avg("avg_median_itl_ms"),
            avg_p95_itl_ms=_weighted_avg("avg_p95_itl_ms"),
            per_model=model_stats,
            per_engine=engine_stats,
        )

    def per_batch_stats(
        self,
        *,
        since: float | None = None,
        until: float | None = None,
        exclude_warmup: bool = False,
    ) -> list[dict[str, Any]]:
        """Aggregate telemetry by batch_id.

        Returns list of dicts with batch_id, total_requests, total_tokens,
        total_energy_joules, energy_per_token_joules.
        """
        clauses: list[str] = ["batch_id != ''"]
        params: list[Any] = []
        if since is not None:
            clauses.append("timestamp >= ?")
            params.append(since)
        if until is not None:
            clauses.append("timestamp <= ?")
            params.append(until)
        if exclude_warmup:
            clauses.append("is_warmup = 0")
        where = " WHERE " + " AND ".join(clauses)

        sql = (
            "SELECT batch_id,"
            " COUNT(*) AS total_requests,"
            " SUM(prompt_tokens + completion_tokens) AS total_tokens,"
            " SUM(energy_joules) AS total_energy_joules"
            f" FROM telemetry{where}"
            " GROUP BY batch_id ORDER BY total_requests DESC"
        )
        rows = self._fetch(sql, params)
        results: list[dict[str, Any]] = []
        for r in rows:
            total_tokens = r["total_tokens"] or 0
            total_energy = r["total_energy_joules"] or 0.0
            results.append(
                {
                    "batch_id": r["batch_id"],
                    "total_requests": r["total_requests"],
                    "total_tokens": total_tokens,
                    "total_energy_joules": total_energy,
                    "energy_per_token_joules": (
                        total_energy / total_tokens if total_tokens > 0 else 0.0
                    ),
                }
            )
        return results

    def export_records(
        self,
        *,
        since: float | None = None,
        until: float | None = None,
    ) -> list[dict[str, Any]]:
        where, params = self._time_filter(since, until)
        sql = f"SELECT * FROM telemetry{where} ORDER BY timestamp"
        rows = self._fetch(sql, params)
        return [dict(r) for r in rows]

    def record_count(self) -> int:
        rows = self._fetch("SELECT COUNT(*) FROM telemetry")
        return rows[0][0] if rows else 0

    def clear(self) -> int:
        count = self.record_count()
        if count:
            self._conn.execute("DELETE FROM telemetry")
            self._conn.commit()
        return count

    def close(self) -> None:
        self._conn.close()


__all__ = [
    "AggregatedStats",
    "EngineStats",
    "ModelStats",
    "TelemetryAggregator",
]

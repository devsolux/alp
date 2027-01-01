"""Apple Health connector -- reads HealthKit SQLite DB or iPhone Health export XML.

Two data sources are tried in order:
1. HealthKit SQLite DB at ``~/Library/Health/healthdb_secure.sqlite`` (macOS
   with HealthKit sync enabled).
2. Health Export XML placed by the user at
   ``~/.alp/connectors/apple_health_export/export.xml``.

Both are local-only; no API keys are needed. The HealthKit database is opened
read-only.

The ``apple_health_summary`` agent tool totals and averages a metric over a
date range from the daily documents the last sync indexed.
"""

from __future__ import annotations

import hashlib
import json
import logging
import sqlite3

# ElementTree never fetches external entities or DTDs, and expat >= 2.4.1
# (bundled with Python 3.13+) caps entity expansion. Tests pin this.
# nosemgrep: use-defused-xml
import xml.etree.ElementTree as ET
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from alp.connectors import _apple, _local_access
from alp.connectors._read_items import file_version, items_cursor, read_items
from alp.connectors._stubs import BaseConnector, Document, SyncStatus, to_utc
from alp.core.config import DEFAULT_CONFIG_DIR
from alp.core.registry import ConnectorRegistry

logger = logging.getLogger(__name__)

_DEFAULT_EXPORT_PATH = str(
    DEFAULT_CONFIG_DIR / "connectors" / "apple_health_export" / "export.xml"
)
_DEFAULT_HEALTHKIT_DB_PATH = str(
    Path.home() / "Library" / "Health" / "healthdb_secure.sqlite"
)

# HK record type identifiers we care about
_STEP_COUNT = "HKQuantityTypeIdentifierStepCount"
_SLEEP_ANALYSIS = "HKCategoryTypeIdentifierSleepAnalysis"
_HEART_RATE = "HKQuantityTypeIdentifierHeartRate"
_RESTING_HEART_RATE = "HKQuantityTypeIdentifierRestingHeartRate"
_ACTIVE_ENERGY = "HKQuantityTypeIdentifierActiveEnergyBurned"


def _parse_health_date(date_str: str) -> datetime:
    """Parse date strings from Apple Health export XML.

    Format is typically ``2024-03-15 08:00:00 -0700``.
    """
    # Strip sub-second precision if present, then parse
    try:
        return datetime.strptime(date_str.strip(), "%Y-%m-%d %H:%M:%S %z")
    except ValueError:
        # Fallback: try ISO-8601
        return datetime.fromisoformat(date_str.strip())


def _day_key(dt: datetime) -> str:
    """Return ``YYYY-MM-DD`` for a datetime."""
    return dt.strftime("%Y-%m-%d")


def _day_timestamp(day: str) -> datetime:
    """Return the aware UTC start of the local day ``YYYY-MM-DD``."""
    return to_utc(datetime.fromisoformat(day))


_SUMMARY_METRICS = {
    "steps": "steps",
    "sleep": "sleep",
    "heart_rate": "heart_rate",
    "active_energy": "active_energy",
    "workouts": "workout",
}
# How late a sample may reach the HealthKit database and still be counted.
_LATE_SAMPLES = timedelta(days=30)
_SUMMARY_MAX_DAYS = 3660
_SUMMARY_LIST_DAYS = 62


def _format_duration(seconds: float) -> str:
    """Return a human-readable duration like ``7h 23m``."""
    hours = int(seconds // 3600)
    minutes = int((seconds % 3600) // 60)
    if hours and minutes:
        return f"{hours}h {minutes:02d}m"
    if hours:
        return f"{hours}h"
    return f"{minutes}m"


@ConnectorRegistry.register("apple_health")
class AppleHealthConnector(BaseConnector):
    """Sync health data from Apple Health (local files only)."""

    connector_id = "apple_health"
    display_name = "Apple Health"
    auth_type = "local"
    cursor_expires = False

    def __init__(
        self,
        *,
        export_path: str = _DEFAULT_EXPORT_PATH,
        healthkit_db_path: str = _DEFAULT_HEALTHKIT_DB_PATH,
        knowledge_db_path: str = "",
    ) -> None:
        self._export_path = Path(export_path)
        self._healthkit_db_path = Path(healthkit_db_path)
        self._knowledge_db_path = (
            Path(knowledge_db_path)
            if knowledge_db_path
            else DEFAULT_CONFIG_DIR / "knowledge.db"
        )
        self._status = SyncStatus()

    # ------------------------------------------------------------------
    # BaseConnector interface
    # ------------------------------------------------------------------

    def is_connected(self) -> bool:
        """True once the user connected Health and HealthKit or an export exists."""
        return _local_access.granted(self.connector_id) and (
            _apple.present(self._healthkit_db_path) or _apple.present(self._export_path)
        )

    def disconnect(self) -> None:
        """Forget the opt-in; the export file stays where the user put it."""
        _local_access.revoke(self.connector_id)

    def local_setup_problem(self) -> str | None:
        if _apple.present(self._export_path):
            return None
        if _apple.present(self._healthkit_db_path):
            return _apple.store_problem(
                self.display_name, self._healthkit_db_path, app="Health"
            )
        return (
            "ALP found no Health data on this Mac. Export it from the Health "
            "app on your iPhone (your picture > Export All Health Data), unzip "
            f"it and put export.xml at {self._export_path}, then connect again."
        )

    def sync(
        self, *, since: datetime | None = None, cursor: str | None = None
    ) -> Iterator[Document]:
        """Yield health Documents, preferring HealthKit DB over export XML.

        Falls back to the export when the HealthKit database cannot be read,
        and raises when neither source can be.

        A day is one document that holds the day's total, so *since* starts at
        the beginning of its day: a later sync replaces that total with a
        newer one, never with what was measured since.

        *cursor* says what earlier syncs read. The HealthKit database is read
        whole the first time, then from 30 days before *since*: the watch and
        the phone deliver samples late, and only a day read again counts them.
        An unchanged export is not parsed again; a new one is read whole,
        because it holds days from before the last sync that no sync has seen.
        """
        read = read_items(cursor)
        self._last_cursor = items_cursor(read)
        self._status.state = "syncing"
        self._status.error = None
        try:
            # Try HealthKit SQLite first
            if self._healthkit_db_path.exists():
                database = self._healthkit_db_path.name
                first = since
                if cursor is not None:
                    known = since is not None and database in read
                    first = since - _LATE_SAMPLES if known else None
                try:
                    yield from self._sync_healthkit_db(since=first)
                    read[database] = True
                    self._last_cursor = items_cursor(read)
                    self._status.state = "idle"
                    self._status.last_sync = datetime.now(UTC)
                    return
                except (_apple.AppleError, sqlite3.Error):
                    if not self._export_path.exists():
                        raise
                    logger.debug(
                        "HealthKit DB not readable, falling back to export XML",
                        exc_info=True,
                    )

            # Fall back to export XML
            if self._export_path.exists():
                version = file_version(self._export_path.stat())
                if read.get(self._export_path.name) != version:
                    yield from self._sync_export_xml(
                        since=since if cursor is None else None
                    )
                    read[self._export_path.name] = version
                    self._last_cursor = items_cursor(read)

            self._status.state = "idle"
            self._status.last_sync = datetime.now(UTC)
        except Exception as exc:
            self._status.state = "error"
            self._status.error = str(exc)
            raise

    def sync_status(self) -> SyncStatus:
        return replace(self._status, cursor=self._last_cursor)

    # ------------------------------------------------------------------
    # HealthKit SQLite DB
    # ------------------------------------------------------------------

    def _sync_healthkit_db(
        self, *, since: datetime | None = None
    ) -> Iterator[Document]:
        """Read health data from the local HealthKit SQLite database."""
        conn = _apple.open_readonly(self._healthkit_db_path, app="Health")
        conn.row_factory = sqlite3.Row
        try:
            # Query quantity_samples joined with samples for step count,
            # heart rate, active energy.  The schema uses Apple's CF
            # absolute time (seconds since 2001-01-01).
            cf_epoch = datetime(2001, 1, 1, tzinfo=UTC)
            since_cf = 0.0
            if since:
                first_day = _day_timestamp(_day_key(since.astimezone()))
                since_cf = (first_day - cf_epoch).total_seconds()

            # Steps
            steps_by_day: dict[str, float] = defaultdict(float)
            rows = conn.execute(
                """
                SELECT s.start_date, qs.quantity
                FROM samples s
                JOIN quantity_samples qs ON s.data_id = qs.data_id
                WHERE s.data_type = 7 AND s.start_date >= ?
                """,
                (since_cf,),
            ).fetchall()
            for row in rows:
                dt = cf_epoch + timedelta(seconds=row["start_date"])
                # Group by the computer's local day, like the export's days.
                steps_by_day[_day_key(dt.astimezone())] += row["quantity"]

            for day, total in sorted(steps_by_day.items()):
                yield Document(
                    doc_id=f"apple_health-steps-{day}",
                    source="apple_health",
                    doc_type="steps",
                    content=json.dumps({"date": day, "steps": int(total)}),
                    title=f"{int(total):,} steps",
                    timestamp=_day_timestamp(day),
                    metadata={"data_type": "steps", "day": day},
                )
        finally:
            conn.close()

    # ------------------------------------------------------------------
    # Export XML
    # ------------------------------------------------------------------

    def _sync_export_xml(self, *, since: datetime | None = None) -> Iterator[Document]:
        """Stream-parse the Apple Health export XML and yield Documents."""
        steps_by_day: dict[str, float] = defaultdict(float)
        sleep_by_day: dict[str, list[dict[str, Any]]] = defaultdict(list)
        hr_by_day: dict[str, list[float]] = defaultdict(list)
        energy_by_day: dict[str, float] = defaultdict(float)
        workouts: list[dict[str, Any]] = []

        for event, elem in ET.iterparse(str(self._export_path), events=("end",)):
            tag = elem.tag

            if tag == "Record":
                rec_type = elem.get("type", "")
                start_str = elem.get("startDate", "")
                if not start_str:
                    elem.clear()
                    continue

                try:
                    start_dt = _parse_health_date(start_str)
                except (ValueError, TypeError):
                    elem.clear()
                    continue

                # The day as the export writes it, in the record's own zone.
                day = _day_key(start_dt)
                if since and day < _day_key(since.astimezone(start_dt.tzinfo)):
                    elem.clear()
                    continue

                if rec_type == _STEP_COUNT:
                    val = float(elem.get("value", 0))
                    steps_by_day[day] += val

                elif rec_type == _SLEEP_ANALYSIS:
                    end_str = elem.get("endDate", start_str)
                    try:
                        end_dt = _parse_health_date(end_str)
                    except (ValueError, TypeError):
                        end_dt = start_dt
                    sleep_by_day[day].append(
                        {
                            "start": start_str,
                            "end": end_str,
                            "value": elem.get("value", ""),
                            "duration_seconds": (end_dt - start_dt).total_seconds(),
                        }
                    )

                elif rec_type in (_HEART_RATE, _RESTING_HEART_RATE):
                    try:
                        hr_by_day[day].append(float(elem.get("value", 0)))
                    except (ValueError, TypeError):
                        pass

                elif rec_type == _ACTIVE_ENERGY:
                    try:
                        energy_by_day[day] += float(elem.get("value", 0))
                    except (ValueError, TypeError):
                        pass

                elem.clear()

            elif tag == "Workout":
                start_str = elem.get("startDate", "")
                if not start_str:
                    elem.clear()
                    continue

                try:
                    start_dt = _parse_health_date(start_str)
                except (ValueError, TypeError):
                    elem.clear()
                    continue

                if since and to_utc(start_dt) < to_utc(since):
                    elem.clear()
                    continue

                workouts.append(
                    {
                        "activity_type": elem.get("workoutActivityType", ""),
                        "duration_seconds": float(elem.get("duration", 0)),
                        "start": start_str,
                        "end": elem.get("endDate", ""),
                        "total_distance": elem.get("totalDistance", ""),
                        "total_energy_burned": elem.get("totalEnergyBurned", ""),
                    }
                )
                elem.clear()

            else:
                # Don't clear the root or other structural elements yet
                pass

        # Yield aggregated documents
        yield from self._yield_step_docs(steps_by_day)
        yield from self._yield_sleep_docs(sleep_by_day)
        yield from self._yield_hr_docs(hr_by_day)
        yield from self._yield_energy_docs(energy_by_day)
        yield from self._yield_workout_docs(workouts)

    # ------------------------------------------------------------------
    # Document builders
    # ------------------------------------------------------------------

    @staticmethod
    def _yield_step_docs(
        steps_by_day: dict[str, float],
    ) -> Iterator[Document]:
        for day in sorted(steps_by_day):
            total = int(steps_by_day[day])
            yield Document(
                doc_id=f"apple_health-steps-{day}",
                source="apple_health",
                doc_type="steps",
                content=json.dumps({"date": day, "steps": total}),
                title=f"{total:,} steps",
                timestamp=_day_timestamp(day),
                metadata={"data_type": "steps", "day": day},
            )

    @staticmethod
    def _yield_sleep_docs(
        sleep_by_day: dict[str, list[dict[str, Any]]],
    ) -> Iterator[Document]:
        for day in sorted(sleep_by_day):
            entries = sleep_by_day[day]
            total_seconds = sum(e["duration_seconds"] for e in entries)
            yield Document(
                doc_id=f"apple_health-sleep-{day}",
                source="apple_health",
                doc_type="sleep",
                content=json.dumps(
                    {"date": day, "total_seconds": total_seconds, "entries": entries}
                ),
                title=f"{_format_duration(total_seconds)} sleep",
                timestamp=_day_timestamp(day),
                metadata={"data_type": "sleep", "day": day},
            )

    @staticmethod
    def _yield_hr_docs(
        hr_by_day: dict[str, list[float]],
    ) -> Iterator[Document]:
        for day in sorted(hr_by_day):
            values = hr_by_day[day]
            avg = round(sum(values) / len(values), 1) if values else 0
            yield Document(
                doc_id=f"apple_health-heart_rate-{day}",
                source="apple_health",
                doc_type="heart_rate",
                content=json.dumps(
                    {
                        "date": day,
                        "avg_bpm": avg,
                        "min_bpm": min(values),
                        "max_bpm": max(values),
                        "samples": len(values),
                    }
                ),
                title=f"Avg {avg} bpm heart rate",
                timestamp=_day_timestamp(day),
                metadata={"data_type": "heart_rate", "day": day},
            )

    @staticmethod
    def _yield_energy_docs(
        energy_by_day: dict[str, float],
    ) -> Iterator[Document]:
        for day in sorted(energy_by_day):
            total = round(energy_by_day[day], 1)
            yield Document(
                doc_id=f"apple_health-active_energy-{day}",
                source="apple_health",
                doc_type="active_energy",
                content=json.dumps({"date": day, "kcal": total}),
                title=f"{total} kcal active energy",
                timestamp=_day_timestamp(day),
                metadata={"data_type": "active_energy", "day": day},
            )

    @staticmethod
    def _yield_workout_docs(
        workouts: list[dict[str, Any]],
    ) -> Iterator[Document]:
        for w in workouts:
            # Friendly activity name
            raw = w["activity_type"]
            activity = (
                raw.replace("HKWorkoutActivityType", "")
                if raw.startswith("HKWorkoutActivityType")
                else raw
            )

            # Build a descriptive title
            parts = [activity]
            if w.get("total_distance"):
                try:
                    parts.append(f"{float(w['total_distance']):.1f} km")
                except (ValueError, TypeError):
                    pass
            duration_s = w.get("duration_seconds", 0)
            if duration_s:
                parts.append(_format_duration(float(duration_s)))

            title = " -- ".join(parts) if len(parts) > 1 else activity

            # Deterministic doc_id from workout content
            digest = hashlib.sha256(json.dumps(w, sort_keys=True).encode()).hexdigest()[
                :12
            ]
            yield Document(
                doc_id=f"apple_health-workout-{digest}",
                source="apple_health",
                doc_type="workout",
                content=json.dumps(w),
                title=title,
                timestamp=to_utc(_parse_health_date(w["start"])),
                metadata={"data_type": "workout", "activity": activity},
            )

    # ------------------------------------------------------------------
    # Agent tools
    # ------------------------------------------------------------------

    def agent_tools(self) -> list[Any]:
        return [
            _apple.connector_tool(
                self,
                "apple_health_summary",
                "Summarize an Apple Health metric over a date range (totals, "
                "daily averages, best and worst days) from the synced daily "
                "data.",
                self._tool_summary,
                _apple.schema(
                    {
                        "metric": {
                            "type": "string",
                            "enum": sorted(_SUMMARY_METRICS),
                            "description": "What to summarize.",
                        },
                        "start": {
                            "type": "string",
                            "description": "First day, YYYY-MM-DD (default: 7 "
                            "days ago).",
                        },
                        "end": {
                            "type": "string",
                            "description": "Last day, YYYY-MM-DD (default: today).",
                        },
                    },
                    ("metric",),
                ),
            )
        ]

    def _indexed(self, doc_type: str) -> list[dict[str, Any]]:
        """Return the JSON content of the indexed ``apple_health`` documents."""
        if not self._knowledge_db_path.exists():
            return []
        conn = sqlite3.connect(
            f"{self._knowledge_db_path.absolute().as_uri()}?mode=ro", uri=True
        )
        try:
            rows = conn.execute(
                "SELECT content FROM knowledge_chunks WHERE source = ? "
                "AND doc_type = ? AND deleted_at IS NULL",
                ("apple_health", doc_type),
            ).fetchall()
        finally:
            conn.close()
        values: list[dict[str, Any]] = []
        for (content,) in rows:
            try:
                value = json.loads(content)
            except (TypeError, ValueError):
                continue
            if isinstance(value, dict):
                values.append(value)
        return values

    def _tool_summary(self, **params: Any) -> Any:
        metric = params.get("metric")
        if metric not in _SUMMARY_METRICS:
            raise _apple.tool_error(
                f"'metric' must be one of {', '.join(sorted(_SUMMARY_METRICS))}."
            )
        today = datetime.now().date()
        start = _apple.parse_when(params, "start") or today - timedelta(days=6)
        end = _apple.parse_when(params, "end") or today
        if isinstance(start, datetime):
            start = start.astimezone().date()
        if isinstance(end, datetime):
            end = end.astimezone().date()
        if end < start:
            raise _apple.tool_error("'end' is before 'start'.")
        if (end - start).days > _SUMMARY_MAX_DAYS:
            raise _apple.tool_error("The range is longer than ten years.")
        first, last = start.isoformat(), end.isoformat()

        def in_range(day: Any) -> bool:
            return isinstance(day, str) and first <= day[:10] <= last

        base: dict[str, Any] = {"metric": metric, "start": first, "end": last}
        if metric == "workouts":
            workouts = [w for w in self._indexed("workout") if in_range(w.get("start"))]
            by_activity: dict[str, int] = defaultdict(int)
            minutes = 0.0
            for workout in workouts:
                raw = str(workout.get("activity_type", ""))
                by_activity[raw.replace("HKWorkoutActivityType", "") or "Other"] += 1
                minutes += float(workout.get("duration_seconds") or 0) / 60
            return {
                **base,
                "workouts": len(workouts),
                "total_minutes": round(minutes),
                "by_activity": dict(sorted(by_activity.items())),
            }

        days = sorted(
            (
                d
                for d in self._indexed(_SUMMARY_METRICS[metric])
                if in_range(d.get("date"))
            ),
            key=lambda d: d["date"],
        )
        if not days:
            return {
                **base,
                "days_with_data": 0,
                "note": "No Apple Health data is synced for this range. Sync Apple "
                "Health, or pick another range.",
            }
        field, unit = {
            "steps": ("steps", "steps"),
            "sleep": ("total_seconds", "hours"),
            "heart_rate": ("avg_bpm", "bpm"),
            "active_energy": ("kcal", "kcal"),
        }[metric]
        scale = 1 / 3600 if metric == "sleep" else 1
        series = [(d["date"], float(d.get(field) or 0) * scale) for d in days]
        values = [value for _day, value in series]
        best = max(series, key=lambda item: item[1])
        worst = min(series, key=lambda item: item[1])
        summary: dict[str, Any] = {
            **base,
            "unit": unit,
            "days_with_data": len(series),
            "daily_average": round(sum(values) / len(values), 1),
            "highest": {"date": best[0], "value": round(best[1], 1)},
            "lowest": {"date": worst[0], "value": round(worst[1], 1)},
        }
        if metric in ("steps", "active_energy"):
            summary["total"] = round(sum(values), 1)
        if metric == "heart_rate":
            summary["min_bpm"] = min(float(d.get("min_bpm") or 0) for d in days)
            summary["max_bpm"] = max(float(d.get("max_bpm") or 0) for d in days)
        if len(series) <= _SUMMARY_LIST_DAYS:
            summary["days"] = [
                {"date": day, "value": round(value, 1)} for day, value in series
            ]
        return summary

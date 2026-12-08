"""Tests for AppleHealthConnector -- local HealthKit DB / export XML."""

from __future__ import annotations

import json
from datetime import datetime

import pytest

from alp.connectors import _local_access
from alp.connectors._stubs import Document
from alp.core.registry import ConnectorRegistry

_SAMPLE_EXPORT_XML = """\
<?xml version="1.0" encoding="UTF-8"?>
<HealthData>
  <Record type="HKQuantityTypeIdentifierStepCount" \
startDate="2024-03-15 08:00:00 -0700" \
endDate="2024-03-15 08:30:00 -0700" \
value="1234" sourceName="iPhone" unit="count"/>
  <Record type="HKQuantityTypeIdentifierStepCount" \
startDate="2024-03-15 12:00:00 -0700" \
endDate="2024-03-15 12:15:00 -0700" \
value="500" sourceName="iPhone" unit="count"/>
  <Record type="HKCategoryTypeIdentifierSleepAnalysis" \
startDate="2024-03-15 22:00:00 -0700" \
endDate="2024-03-16 06:00:00 -0700" \
value="HKCategoryValueSleepAnalysisAsleepCore" sourceName="iPhone"/>
  <Record type="HKQuantityTypeIdentifierHeartRate" \
startDate="2024-03-15 09:00:00 -0700" \
value="65" unit="count/min" sourceName="iPhone"/>
  <Record type="HKQuantityTypeIdentifierHeartRate" \
startDate="2024-03-15 15:00:00 -0700" \
value="75" unit="count/min" sourceName="iPhone"/>
  <Record type="HKQuantityTypeIdentifierActiveEnergyBurned" \
startDate="2024-03-15 07:30:00 -0700" \
value="350" unit="kcal" sourceName="iPhone"/>
  <Workout workoutActivityType="HKWorkoutActivityTypeRunning" \
duration="1800" \
startDate="2024-03-15 07:00:00 -0700" \
endDate="2024-03-15 07:30:00 -0700" \
totalDistance="5.2" totalEnergyBurned="300"/>
</HealthData>
"""


def test_apple_health_registered():
    """AppleHealthConnector is discoverable via ConnectorRegistry."""
    from alp.connectors.apple_health import AppleHealthConnector

    ConnectorRegistry.register_value("apple_health", AppleHealthConnector)
    assert ConnectorRegistry.contains("apple_health")
    cls = ConnectorRegistry.get("apple_health")
    assert cls.connector_id == "apple_health"
    assert cls.display_name == "Apple Health"
    assert cls.auth_type == "local"


@pytest.fixture(autouse=True)
def _not_connected():
    _local_access.revoke("apple_health")
    yield
    _local_access.revoke("apple_health")


def test_not_connected_no_files(tmp_path):
    """is_connected() returns False when neither data source exists."""
    from alp.connectors.apple_health import AppleHealthConnector

    connector = AppleHealthConnector(
        export_path=str(tmp_path / "nope.xml"),
        healthkit_db_path=str(tmp_path / "nope.sqlite"),
    )
    _local_access.grant("apple_health")
    assert connector.is_connected() is False


def test_connected_with_export(tmp_path):
    """Connected once the user connected Health and the export XML exists."""
    from alp.connectors.apple_health import AppleHealthConnector

    export_file = tmp_path / "export.xml"
    export_file.write_text(_SAMPLE_EXPORT_XML, encoding="utf-8")

    connector = AppleHealthConnector(
        export_path=str(export_file),
        healthkit_db_path=str(tmp_path / "nope.sqlite"),
    )
    assert connector.is_connected() is False  # never connected
    _local_access.grant("apple_health")
    assert connector.is_connected() is True


def test_sync_export_xml(tmp_path):
    """Sync from export XML yields correct Documents for each data type."""
    from alp.connectors.apple_health import AppleHealthConnector

    export_file = tmp_path / "export.xml"
    export_file.write_text(_SAMPLE_EXPORT_XML, encoding="utf-8")

    connector = AppleHealthConnector(
        export_path=str(export_file),
        healthkit_db_path=str(tmp_path / "nope.sqlite"),
    )
    docs = list(connector.sync())
    assert all(isinstance(d, Document) for d in docs)

    by_type = {}
    for d in docs:
        by_type.setdefault(d.doc_type, []).append(d)

    # Steps: two records on 2024-03-15 should be summed (1234 + 500 = 1734)
    assert "steps" in by_type
    step_doc = by_type["steps"][0]
    assert step_doc.source == "apple_health"
    step_data = json.loads(step_doc.content)
    assert step_data["steps"] == 1734
    assert "1,734" in step_doc.title

    # Sleep
    assert "sleep" in by_type
    sleep_doc = by_type["sleep"][0]
    sleep_data = json.loads(sleep_doc.content)
    assert sleep_data["total_seconds"] == 28800.0  # 8 hours
    assert "8h" in sleep_doc.title

    # Heart rate: avg of 65 and 75 = 70
    assert "heart_rate" in by_type
    hr_doc = by_type["heart_rate"][0]
    hr_data = json.loads(hr_doc.content)
    assert hr_data["avg_bpm"] == 70.0
    assert hr_data["min_bpm"] == 65.0
    assert hr_data["max_bpm"] == 75.0

    # Active energy
    assert "active_energy" in by_type
    energy_doc = by_type["active_energy"][0]
    energy_data = json.loads(energy_doc.content)
    assert energy_data["kcal"] == 350.0

    # Workout
    assert "workout" in by_type
    workout_doc = by_type["workout"][0]
    assert "Running" in workout_doc.title
    assert "5.2" in workout_doc.title
    workout_data = json.loads(workout_doc.content)
    assert workout_data["duration_seconds"] == 1800.0


def test_sync_with_since_filter(tmp_path):
    """Only records after the ``since`` date are included."""
    from alp.connectors.apple_health import AppleHealthConnector

    export_file = tmp_path / "export.xml"
    export_file.write_text(_SAMPLE_EXPORT_XML, encoding="utf-8")

    connector = AppleHealthConnector(
        export_path=str(export_file),
        healthkit_db_path=str(tmp_path / "nope.sqlite"),
    )
    # All sample data is from 2024-03-15; filtering after that should yield nothing
    docs = list(connector.sync(since=datetime(2025, 1, 1)))
    assert len(docs) == 0


def test_disconnect_forgets_the_opt_in(tmp_path):
    """disconnect() forgets the opt-in and leaves the files alone."""
    from alp.connectors.apple_health import AppleHealthConnector

    connector = AppleHealthConnector(
        export_path=str(tmp_path / "nope.xml"),
        healthkit_db_path=str(tmp_path / "nope.sqlite"),
    )
    _local_access.grant("apple_health")
    connector.disconnect()
    assert _local_access.granted("apple_health") is False
    connector.disconnect()  # idempotent


# The stdlib parser reads the export (semgrep use-defused-xml is suppressed on
# that basis). These pin that it refuses entity attacks.


@pytest.mark.parametrize("kind", ["external", "expansion-bomb"])
def test_sync_export_xml_refuses_entity_attacks(tmp_path, kind):
    import xml.etree.ElementTree as ET

    from alp.connectors.apple_health import AppleHealthConnector

    if kind == "external":
        secret = tmp_path / "secret.txt"
        secret.write_text("TOP-SECRET")
        doctype = f'<!ENTITY x SYSTEM "{secret.as_uri()}">'
        message = "undefined entity"
    else:
        entities = ['<!ENTITY e0 "lol">'] + [
            f'<!ENTITY e{i} "{f"&e{i - 1};" * 10}">' for i in range(1, 10)
        ]
        doctype = "".join(entities) + '<!ENTITY x "&e9;">'
        message = "amplification"
    export_file = tmp_path / "export.xml"
    export_file.write_text(
        f'<?xml version="1.0"?><!DOCTYPE HealthData [{doctype}]>'
        "<HealthData><Note>&x;</Note></HealthData>",
        encoding="utf-8",
    )
    connector = AppleHealthConnector(
        export_path=str(export_file),
        healthkit_db_path=str(tmp_path / "nope.sqlite"),
    )

    with pytest.raises(ET.ParseError, match=message):
        list(connector.sync())
    assert connector.sync_status().state == "error"


# ---------------------------------------------------------------------------
# HealthKit database, timestamps and the summary tool
# ---------------------------------------------------------------------------


def _healthkit_db(path, rows):
    import sqlite3

    conn = sqlite3.connect(path)
    conn.executescript(
        "CREATE TABLE samples (data_id INTEGER PRIMARY KEY, start_date REAL,"
        " data_type INTEGER);"
        "CREATE TABLE quantity_samples (data_id INTEGER, quantity REAL);"
    )
    for data_id, (start, quantity) in enumerate(rows, start=1):
        conn.execute("INSERT INTO samples VALUES (?, ?, 7)", (data_id, start))
        conn.execute("INSERT INTO quantity_samples VALUES (?, ?)", (data_id, quantity))
    conn.commit()
    conn.close()


def test_healthkit_db_is_opened_read_only(tmp_path, monkeypatch):
    """Regression: the HealthKit database was opened read-write."""
    from alp.connectors import _apple
    from alp.connectors import apple_health as module

    db = tmp_path / "healthdb_secure.sqlite"
    # 732196800 s after 2001-01-01 is 2024-03-15 12:00 UTC.
    _healthkit_db(db, [(732196800.0, 500.0), (732200400.0, 250.0)])
    opened = []
    real_open = _apple.open_readonly

    def spy(path, *, app):
        opened.append(path)
        return real_open(path, app=app)

    monkeypatch.setattr(module._apple, "open_readonly", spy)
    connector = module.AppleHealthConnector(
        export_path=str(tmp_path / "nope.xml"), healthkit_db_path=str(db)
    )
    docs = list(connector.sync())
    assert opened == [db]
    assert [json.loads(d.content)["steps"] for d in docs] == [750]
    assert all(d.timestamp.tzinfo is not None for d in docs)
    assert connector.sync_status().last_sync.tzinfo is not None


def test_unreadable_healthkit_db_without_export_raises(tmp_path):
    """Regression: an unreadable database was an empty sync."""
    import sqlite3

    from alp.connectors.apple_health import AppleHealthConnector

    db = tmp_path / "healthdb_secure.sqlite"
    db.write_bytes(b"not a database at all, just bytes" * 10)
    connector = AppleHealthConnector(
        export_path=str(tmp_path / "nope.xml"), healthkit_db_path=str(db)
    )
    with pytest.raises(sqlite3.DatabaseError):
        list(connector.sync())
    assert connector.sync_status().state == "error"


def test_unreadable_healthkit_db_falls_back_to_export(tmp_path):
    from alp.connectors.apple_health import AppleHealthConnector

    db = tmp_path / "healthdb_secure.sqlite"
    db.write_bytes(b"not a database at all, just bytes" * 10)
    export_file = tmp_path / "export.xml"
    export_file.write_text(_SAMPLE_EXPORT_XML, encoding="utf-8")
    connector = AppleHealthConnector(
        export_path=str(export_file), healthkit_db_path=str(db)
    )
    assert {d.doc_type for d in connector.sync()} >= {"steps", "sleep"}


def test_export_documents_have_aware_timestamps(tmp_path):
    """Regression: daily documents carried naive timestamps."""
    from alp.connectors.apple_health import AppleHealthConnector

    export_file = tmp_path / "export.xml"
    export_file.write_text(_SAMPLE_EXPORT_XML, encoding="utf-8")
    connector = AppleHealthConnector(
        export_path=str(export_file),
        healthkit_db_path=str(tmp_path / "nope.sqlite"),
    )
    docs = list(connector.sync())
    assert docs and all(d.timestamp.tzinfo is not None for d in docs)


def test_sync_since_aware_and_naive(tmp_path):
    from datetime import UTC

    from alp.connectors.apple_health import AppleHealthConnector

    export_file = tmp_path / "export.xml"
    export_file.write_text(_SAMPLE_EXPORT_XML, encoding="utf-8")
    connector = AppleHealthConnector(
        export_path=str(export_file),
        healthkit_db_path=str(tmp_path / "nope.sqlite"),
    )
    assert list(connector.sync(since=datetime(2025, 1, 1, tzinfo=UTC))) == []
    assert list(connector.sync(since=datetime(2025, 1, 1))) == []
    assert list(connector.sync(since=datetime(2024, 3, 1)))


@pytest.fixture
def indexed_health(tmp_path):
    """Sync the sample export through the real pipeline into a temp store."""
    from alp.connectors.apple_health import AppleHealthConnector
    from alp.connectors.pipeline import IngestionPipeline
    from alp.connectors.store import KnowledgeStore

    export_file = tmp_path / "export.xml"
    export_file.write_text(_SAMPLE_EXPORT_XML, encoding="utf-8")
    knowledge = tmp_path / "knowledge.db"
    connector = AppleHealthConnector(
        export_path=str(export_file),
        healthkit_db_path=str(tmp_path / "nope.sqlite"),
        knowledge_db_path=str(knowledge),
    )
    with KnowledgeStore(knowledge) as store:
        IngestionPipeline(store=store).ingest(connector.sync())
    return connector


def test_summary_tool_is_read_only(indexed_health):
    from tests.connectors.apple_fakes import tool_flags

    assert tool_flags(indexed_health) == {"apple_health_summary": False}


@pytest.mark.parametrize(
    "metric, expected",
    [
        ("steps", {"total": 1734.0, "daily_average": 1734.0, "unit": "steps"}),
        ("sleep", {"daily_average": 8.0, "unit": "hours"}),
        ("heart_rate", {"daily_average": 70.0, "min_bpm": 65.0, "max_bpm": 75.0}),
        ("active_energy", {"total": 350.0}),
        (
            "workouts",
            {"workouts": 1, "total_minutes": 30, "by_activity": {"Running": 1}},
        ),
    ],
)
def test_summary_tool(indexed_health, metric, expected):
    from tests.connectors.apple_fakes import run_tool

    ok, content = run_tool(
        indexed_health,
        "apple_health_summary",
        metric=metric,
        start="2024-03-10",
        end="2024-03-20",
    )
    assert ok
    for key, value in expected.items():
        assert content[key] == value, key


def test_summary_tool_without_data_and_bad_input(indexed_health):
    from tests.connectors.apple_fakes import run_tool

    ok, content = run_tool(
        indexed_health,
        "apple_health_summary",
        metric="steps",
        start="2023-01-01",
        end="2023-01-31",
    )
    assert (
        ok and content["days_with_data"] == 0 and "Sync Apple Health" in content["note"]
    )
    ok, content = run_tool(indexed_health, "apple_health_summary", metric="weight")
    assert not ok and "metric" in content
    ok, content = run_tool(
        indexed_health,
        "apple_health_summary",
        metric="steps",
        start="2024-03-20",
        end="2024-03-10",
    )
    assert not ok and "before" in content

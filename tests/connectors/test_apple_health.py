"""Tests for AppleHealthConnector -- local HealthKit DB / export XML."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from alp.connectors import _local_access
from alp.connectors._stubs import Document
from alp.core.registry import ConnectorRegistry
from tests.connectors.apple_fakes import new_york_zone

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


def _export(path, *records):
    """Write an export holding ``(type, local start, value)`` step-like records."""
    rows = "".join(
        f'<Record type="{kind}" startDate="{start} +0100" endDate="{end} +0100" '
        f'value="{value}"/>'
        for kind, start, end, value in records
    )
    path.write_text(f"<HealthData>{rows}</HealthData>", encoding="utf-8")


def _steps(start, value):
    return ("HKQuantityTypeIdentifierStepCount", start, start, value)


def _step_totals(index):
    days = [json.loads(text) for text in index.contents()]
    return {day["date"]: day["steps"] for day in days}


@pytest.fixture
def new_york_time(monkeypatch):
    yield from new_york_zone(monkeypatch)


def test_a_second_sync_on_a_day_keeps_its_whole_step_count(
    tmp_path, index, monkeypatch, new_york_time
):
    """Regression: the samples taken since the last sync were summed and stored
    as the day's total, so 6,500 steps became 500. The day is a local one, here
    one of 23 hours: New York's clocks went forward on 2026-03-08."""
    from alp.connectors.apple_health import AppleHealthConnector

    db = tmp_path / "healthdb_secure.sqlite"
    epoch = datetime(2001, 1, 1, tzinfo=UTC)

    def at(*when):
        return (datetime(*when).astimezone() - epoch).total_seconds()

    morning = (at(2026, 3, 8, 0, 0), 1000.0), (at(2026, 3, 8, 9, 0), 5000.0)
    _healthkit_db(db, [(at(2026, 3, 7, 23, 59), 7.0), *morning])
    connector = AppleHealthConnector(
        export_path=str(tmp_path / "nope.xml"), healthkit_db_path=str(db)
    )
    index.set_clock(monkeypatch)
    index.now = datetime(2026, 3, 8, 12, 0).astimezone()
    index.sync(connector)
    assert _step_totals(index) == {"2026-03-07": 7, "2026-03-08": 6000}

    db.unlink()
    _healthkit_db(
        db,
        [(at(2026, 3, 7, 23, 59), 7.0), *morning, (at(2026, 3, 8, 15, 0), 500.0)],
    )
    index.now = datetime(2026, 3, 8, 18, 0).astimezone()
    index.sync(connector)
    assert _step_totals(index) == {"2026-03-07": 7, "2026-03-08": 6500}


def _healthkit_index(tmp_path, samples):
    """A connector on a HealthKit database of ``(local time, steps)`` samples."""
    from alp.connectors.apple_health import AppleHealthConnector

    db = tmp_path / "healthdb_secure.sqlite"
    db.unlink(missing_ok=True)
    epoch = datetime(2001, 1, 1, tzinfo=UTC)
    _healthkit_db(
        db,
        [
            ((datetime.fromisoformat(when).astimezone() - epoch).total_seconds(), steps)
            for when, steps in samples
        ],
    )
    return AppleHealthConnector(
        export_path=str(tmp_path / "export.xml"), healthkit_db_path=str(db)
    )


def test_samples_that_reach_the_mac_late_are_counted(
    tmp_path, index, monkeypatch, new_york_time
):
    """Regression: steps the watch or the phone delivered after the last sync of
    their day were missing from that day's total for good."""
    index.set_clock(monkeypatch)
    march = [("2026-03-02 09:00", 1000.0), ("2026-03-20 09:00", 5000.0)]
    index.now = datetime(2026, 3, 20, 12, 0).astimezone()
    index.sync(_healthkit_index(tmp_path, [("2026-01-05 09:00", 9.0), *march]))

    late = [
        ("2026-01-05 10:00", 1.0),  # Over 30 days late: not noticed.
        ("2026-03-01 10:00", 70.0),
        ("2026-03-02 23:59", 500.0),
    ]
    index.now = datetime(2026, 3, 21, 8, 0).astimezone()
    connector = _healthkit_index(tmp_path, [("2026-01-05 09:00", 9.0), *march, *late])
    index.sync(connector)

    assert _step_totals(index) == {
        "2026-01-05": 9,
        "2026-03-01": 70,
        "2026-03-02": 1500,
        "2026-03-20": 5000,
    }
    assert index.sync(connector) == 0
    # The digest has no cursor and gets only the days it asks for.
    since = datetime(2026, 3, 20, 8, 0)
    assert [doc.metadata["day"] for doc in connector.sync(since=since)] == [
        "2026-03-20"
    ]


def test_a_database_that_becomes_readable_later_is_read_whole(tmp_path, index):
    """Full Disk Access given after months of syncing an old export: the days
    between the export and the last sync are only in the database."""
    from alp.connectors.apple_health import AppleHealthConnector

    export = tmp_path / "export.xml"
    _export(export, _steps("2026-03-02 09:00:00", 6000))
    index.sync(
        AppleHealthConnector(
            export_path=str(export), healthkit_db_path=str(tmp_path / "nope.sqlite")
        )
    )
    index.sync(_healthkit_index(tmp_path, [("2026-03-05 09:00", 7777.0)]))

    assert _step_totals(index) == {"2026-03-02": 6000, "2026-03-05": 7777}


def test_a_sync_that_works_again_clears_the_error(tmp_path):
    import xml.etree.ElementTree as ET

    from alp.connectors.apple_health import AppleHealthConnector

    export = tmp_path / "export.xml"
    connector = AppleHealthConnector(
        export_path=str(export), healthkit_db_path=str(tmp_path / "nope.sqlite")
    )
    export.write_text("<HealthData><Record", encoding="utf-8")
    with pytest.raises(ET.ParseError):
        list(connector.sync())
    _export(export, _steps("2026-03-02 09:00:00", 6000))
    list(connector.sync())

    assert connector.sync_status().error is None


def test_a_new_export_is_read_whole(tmp_path, index, monkeypatch):
    """Regression: a new export lost the days before the last sync, and the day
    of that sync kept only what was measured after it."""
    from alp.connectors.apple_health import AppleHealthConnector

    export = tmp_path / "export.xml"
    connector = AppleHealthConnector(
        export_path=str(export), healthkit_db_path=str(tmp_path / "nope.sqlite")
    )
    index.set_clock(monkeypatch)
    first = _steps("2026-03-02 09:00:00", 6000)
    _export(export, first)
    index.now = datetime(2026, 3, 2, 12, 0, tzinfo=UTC)
    index.sync(connector)
    index.now = datetime(2026, 3, 20, 12, 0, tzinfo=UTC)
    index.sync(connector)

    # Exported on the 10th, copied here after the sync on the 20th.
    _export(
        export,
        first,
        _steps("2026-03-02 15:00:00", 500),
        _steps("2026-03-05 09:00:00", 7777),
    )
    index.now = datetime(2026, 3, 21, 12, 0, tzinfo=UTC)
    index.sync(connector)
    assert _step_totals(index) == {"2026-03-02": 6500, "2026-03-05": 7777}


def test_an_export_that_was_being_copied_is_read_by_the_next_sync(tmp_path, index):
    import xml.etree.ElementTree as ET

    from alp.connectors.apple_health import AppleHealthConnector

    export = tmp_path / "export.xml"
    connector = AppleHealthConnector(
        export_path=str(export), healthkit_db_path=str(tmp_path / "nope.sqlite")
    )
    first = _steps("2026-03-02 09:00:00", 6000)
    _export(export, first)
    index.sync(connector)

    export.write_text("<HealthData><Record", encoding="utf-8")
    with pytest.raises(ET.ParseError):
        index.sync(connector)
    _export(export, first, _steps("2026-03-05 09:00:00", 7777))
    index.sync(connector)
    assert _step_totals(index) == {"2026-03-02": 6000, "2026-03-05": 7777}


def test_an_unchanged_export_is_not_parsed_again(tmp_path, index, monkeypatch):
    from alp.connectors import apple_health as module

    export = tmp_path / "export.xml"
    _export(export, _steps("2026-03-02 09:00:00", 6000))
    connector = module.AppleHealthConnector(
        export_path=str(export), healthkit_db_path=str(tmp_path / "nope.sqlite")
    )
    index.sync(connector)
    monkeypatch.setattr(module.ET, "iterparse", lambda *a, **k: pytest.fail("parsed"))
    assert index.sync(connector) == 0


@pytest.mark.parametrize("aware", [True, False], ids=["aware", "naive-local"])
def test_since_keeps_the_whole_first_day_of_every_daily_total(tmp_path, aware):
    """The digest asks for the last 24 hours without a cursor: the day that
    window starts in is a total too, not what is left of it."""
    from alp.connectors.apple_health import AppleHealthConnector

    export = tmp_path / "export.xml"
    records = []
    for day, steps, bpm, kcal in (("01", 1, 50, 1), ("02", 100, 60, 10)):
        morning, evening = f"2026-03-{day} 06:00:00", f"2026-03-{day} 22:00:00"
        for start, end in (
            (morning, f"2026-03-{day} 07:00:00"),
            (evening, f"2026-03-{day} 23:00:00"),
        ):
            records += [
                ("HKQuantityTypeIdentifierStepCount", start, start, steps),
                ("HKQuantityTypeIdentifierHeartRate", start, start, bpm),
                ("HKQuantityTypeIdentifierActiveEnergyBurned", start, start, kcal),
                ("HKCategoryTypeIdentifierSleepAnalysis", start, end, "Asleep"),
            ]
            bpm += 20
    _export(export, *records)
    connector = AppleHealthConnector(
        export_path=str(export), healthkit_db_path=str(tmp_path / "nope.sqlite")
    )
    since = datetime.fromisoformat("2026-03-02 12:00:00+01:00")
    if not aware:
        since = since.astimezone().replace(tzinfo=None)

    docs = {
        doc.doc_type: json.loads(doc.content) for doc in connector.sync(since=since)
    }

    assert {data["date"] for data in docs.values()} == {"2026-03-02"}
    assert docs["steps"]["steps"] == 200
    assert docs["active_energy"]["kcal"] == 20
    assert docs["sleep"]["total_seconds"] == 7200
    assert docs["heart_rate"]["min_bpm"] == 60
    assert docs["heart_rate"]["max_bpm"] == 80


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

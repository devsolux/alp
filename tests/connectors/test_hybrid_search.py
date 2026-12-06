"""Tests for source-aware HybridSearch behavior."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

from alp.connectors.hybrid_search import HybridSearch
from alp.connectors.store import KnowledgeStore


def _store_doc(
    store: KnowledgeStore,
    *,
    title: str,
    source: str,
    timestamp: datetime | str,
) -> None:
    timestamp_text = (
        timestamp.isoformat() if isinstance(timestamp, datetime) else timestamp
    )
    store.store(
        content=f"Title: {title}\nWhen: {timestamp_text}",
        source=source,
        doc_type="event" if source == "gcalendar" else "email",
        doc_id=f"{source}:{title.lower().replace(' ', '-')}",
        title=title,
        timestamp=timestamp,
    )


def test_next_calendar_events_returns_nearest_gcalendar_rows() -> None:
    """Generic upcoming-calendar queries should be chronological timelines."""
    store = KnowledgeStore(db_path=":memory:")
    _store_doc(
        store,
        title="Calendar Digest Email",
        source="gmail",
        timestamp=datetime(2999, 1, 1, 9, tzinfo=UTC),
    )
    _store_doc(
        store,
        title="Birthday Reminder",
        source="gcalendar",
        timestamp=datetime(2999, 12, 1, 9, tzinfo=UTC),
    )
    _store_doc(
        store,
        title="Music Lesson",
        source="gcalendar",
        timestamp=datetime(2999, 5, 26, 18, tzinfo=UTC),
    )
    _store_doc(
        store,
        title="Team Sync",
        source="gcalendar",
        timestamp=datetime(2999, 5, 27, 10, tzinfo=UTC),
    )

    search = HybridSearch(store)
    hits = search.search("what are my next calendar events?", limit=2)
    contraction_hits = search.search("what's next on my calendar?", limit=2)
    meetings_hits = search.search("what are my next meetings?", limit=2)
    mixed_source_hits = search.search(
        "what are my next calendar events?",
        sources=["gmail", "gcalendar"],
        limit=2,
    )

    assert [hit.title for hit in hits] == ["Music Lesson", "Team Sync"]
    assert all(hit.source == "gcalendar" for hit in hits)
    assert [hit.title for hit in contraction_hits] == ["Music Lesson", "Team Sync"]
    assert all(hit.source == "gcalendar" for hit in contraction_hits)
    assert [hit.title for hit in meetings_hits] == ["Music Lesson", "Team Sync"]
    assert all(hit.source == "gcalendar" for hit in meetings_hits)
    assert [hit.title for hit in mixed_source_hits] == ["Music Lesson", "Team Sync"]
    assert all(hit.source == "gcalendar" for hit in mixed_source_hits)


def test_empty_upcoming_calendar_filter_uses_ascending_start_time() -> None:
    """Planner-emitted structured calendar searches return nearest first."""
    store = KnowledgeStore(db_path=":memory:")
    _store_doc(
        store,
        title="Later Event",
        source="gcalendar",
        timestamp=datetime(2999, 8, 1, 9, tzinfo=UTC),
    )
    _store_doc(
        store,
        title="Sooner Event",
        source="gcalendar",
        timestamp=datetime(2999, 7, 1, 9, tzinfo=UTC),
    )

    hits = HybridSearch(store).search(
        "",
        sources=["gcalendar"],
        time_range=(datetime(2999, 1, 1, tzinfo=UTC), None),
        limit=2,
    )

    assert [hit.title for hit in hits] == ["Sooner Event", "Later Event"]


def test_upcoming_calendar_timeline_normalizes_timestamp_offsets() -> None:
    """Timeline filtering and ordering should compare instants, not ISO text."""
    store = KnowledgeStore(db_path=":memory:")
    _store_doc(
        store,
        title="Offset Earlier",
        source="gcalendar",
        timestamp="2999-07-01T00:30:00+02:00",
    )
    _store_doc(
        store,
        title="UTC Later",
        source="gcalendar",
        timestamp="2999-06-30T23:15:00+00:00",
    )

    search = HybridSearch(store)
    hits = search.search(
        "",
        sources=["gcalendar"],
        time_range=(datetime(2999, 6, 30, 22, tzinfo=UTC), None),
        limit=2,
    )
    later_hits = search.search(
        "",
        sources=["gcalendar"],
        time_range=(datetime(2999, 6, 30, 23, tzinfo=UTC), None),
        limit=2,
    )

    assert [hit.title for hit in hits] == ["Offset Earlier", "UTC Later"]
    assert [hit.title for hit in later_hits] == ["UTC Later"]


def test_upcoming_calendar_includes_today_all_day_events() -> None:
    """Upcoming calendar intent starts at the day boundary for all-day events."""
    store = KnowledgeStore(db_path=":memory:")
    _store_doc(
        store,
        title="All Day Today",
        source="gcalendar",
        timestamp="2999-07-01T00:00:00",
    )
    _store_doc(
        store,
        title="Morning Tomorrow",
        source="gcalendar",
        timestamp="2999-07-02T09:00:00+00:00",
    )

    hits = HybridSearch(store).search(
        "next calendar events",
        sources=["gcalendar"],
        time_range=(datetime(2999, 7, 1, 12, tzinfo=UTC), None),
        limit=2,
    )
    local_tz_hits = HybridSearch(store).search(
        "",
        sources=["gcalendar"],
        time_range=(
            datetime(
                2999,
                7,
                1,
                12,
                tzinfo=timezone(timedelta(hours=-7)),
            ),
            None,
        ),
        limit=2,
    )

    assert [hit.title for hit in hits] == ["All Day Today", "Morning Tomorrow"]
    assert [hit.title for hit in local_tz_hits] == [
        "All Day Today",
        "Morning Tomorrow",
    ]


class _AxisEmbedder:
    """Maps every text to the unit vector on its first axis."""

    def __init__(self, version: str) -> None:
        self.model_version = version

    def embed(self, texts: list[str]):  # type: ignore[no-untyped-def]
        import numpy as np

        return np.asarray([[1.0, 0.0, 0.0] for _ in texts], dtype=np.float32)

    def dim(self) -> int:
        return 3


def test_vector_recall_ignores_chunks_from_another_embedding_model() -> None:
    """Same-sized vectors from another model are not compared with the query."""
    import numpy as np

    store = KnowledgeStore(db_path=":memory:")
    vector = np.asarray([1.0, 0.0, 0.0], dtype=np.float32).tobytes()
    store.store(
        content="alpha note",
        source="obsidian",
        doc_id="obsidian:current",
        embedding=vector,
        embedding_model_version="ollama:bge-m3",
    )
    store.store(
        content="beta note",
        source="obsidian",
        doc_id="obsidian:stale",
        embedding=vector,
        embedding_model_version="ollama:nomic-embed-text",
    )

    search = HybridSearch(store, _AxisEmbedder("ollama:bge-m3"))  # type: ignore[arg-type]
    recalled = search._vector_recall("anything", "1=1", [])

    ids = {
        store._conn.execute(
            "SELECT doc_id FROM knowledge_chunks WHERE id = ?", (chunk_id,)
        ).fetchone()[0]
        for chunk_id, _score in recalled
    }
    assert ids == {"obsidian:current"}

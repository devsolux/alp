"""Tests for SyncEngine — checkpoint/resume connector orchestration."""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from alp.connectors._stubs import BaseConnector, Document, SyncStatus
from alp.connectors.oauth import ReconnectRequiredError
from alp.connectors.pipeline import IngestionPipeline
from alp.connectors.store import KnowledgeStore
from alp.connectors.sync_engine import SyncEngine, sync_error_message

# ---------------------------------------------------------------------------
# StubConnector test helper
# ---------------------------------------------------------------------------


class StubConnector(BaseConnector):
    """Minimal connector that replays a pre-built list of documents."""

    connector_id = "stub"
    display_name = "Stub"
    auth_type = "filesystem"

    def __init__(self, docs: list[Document]) -> None:
        self._docs = docs

    # BaseConnector abstract methods

    def is_connected(self) -> bool:
        return True

    def disconnect(self) -> None:
        pass

    def sync(
        self,
        *,
        since: datetime | None = None,
        cursor: str | None = None,
    ) -> Iterator[Document]:
        yield from self._docs

    def sync_status(self) -> SyncStatus:
        return SyncStatus(state="idle", items_synced=len(self._docs))


class RecordingConnector(BaseConnector):
    """Replays documents, recording `since` on each call, optionally
    raising partway through to simulate a sync that dies mid-stream."""

    connector_id = "recorder"
    display_name = "Recorder"
    auth_type = "filesystem"

    def __init__(
        self,
        docs: list[Document],
        *,
        fail_after: int | None = None,
    ) -> None:
        self._docs = docs
        self._fail_after = fail_after
        self.received_since: list[datetime | None] = []

    def is_connected(self) -> bool:
        return True

    def disconnect(self) -> None:
        pass

    def sync(
        self,
        *,
        since: datetime | None = None,
        cursor: str | None = None,
    ) -> Iterator[Document]:
        self.received_since.append(since)
        for i, doc in enumerate(self._docs):
            if self._fail_after is not None and i == self._fail_after:
                raise RuntimeError("connector exploded mid-sync")
            yield doc

    def sync_status(self) -> SyncStatus:
        return SyncStatus(state="idle", items_synced=len(self._docs))


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_doc(
    doc_id: str, source: str = "stub", content: str = "Test content."
) -> Document:
    return Document(
        doc_id=doc_id,
        source=source,
        doc_type="note",
        content=content,
        title=f"Doc {doc_id}",
        author="tester@example.com",
        timestamp=datetime(2025, 3, 1, tzinfo=UTC),
    )


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture()
def store(tmp_path: Path) -> KnowledgeStore:
    return KnowledgeStore(db_path=tmp_path / "knowledge.db")


@pytest.fixture()
def pipeline(store: KnowledgeStore) -> IngestionPipeline:
    return IngestionPipeline(store)


@pytest.fixture()
def engine(pipeline: IngestionPipeline, tmp_path: Path) -> SyncEngine:
    return SyncEngine(pipeline, state_db=str(tmp_path / "sync_state.db"))


# ---------------------------------------------------------------------------
# Test 1: sync_connector — 5 docs from StubConnector all stored
# ---------------------------------------------------------------------------


def test_sync_connector(engine: SyncEngine, store: KnowledgeStore) -> None:
    """StubConnector yields 5 docs; all are ingested and retrievable."""
    docs = [
        _make_doc(f"doc:{i}", content=f"Unique content for document {i}")
        for i in range(5)
    ]
    connector = StubConnector(docs)

    items = engine.sync(connector)

    assert items == 5
    # Each short doc produces exactly one chunk
    assert store.count() == 5


def test_repeat_sync_rewrites_edited_document_with_same_pipeline(
    engine: SyncEngine, store: KnowledgeStore
) -> None:
    """A long-lived SyncEngine must compare an edited document on each run."""
    doc = _make_doc("doc:edited", content="Original note content.")
    connector = StubConnector([doc])

    assert engine.sync(connector) == 1
    doc.content = "Updated note content."
    assert engine.sync(connector) == 1

    rows = store._conn.execute(
        "SELECT content FROM knowledge_chunks WHERE doc_id = ?", (doc.doc_id,)
    ).fetchall()
    assert [row[0] for row in rows] == ["Updated note content."]


# ---------------------------------------------------------------------------
# Test 2: sync_saves_checkpoint — checkpoint items_synced is correct
# ---------------------------------------------------------------------------


def test_sync_saves_checkpoint(engine: SyncEngine) -> None:
    """After a sync, get_checkpoint returns the correct items_synced count."""
    docs = [_make_doc(f"cp:doc:{i}") for i in range(3)]
    connector = StubConnector(docs)

    engine.sync(connector)

    cp = engine.get_checkpoint("stub")
    assert cp is not None
    assert cp["items_synced"] == 3
    assert cp["last_sync"] is not None
    assert cp["error"] is None


# ---------------------------------------------------------------------------
# Test 3: sync_status_for_unsynced — None for unknown connector
# ---------------------------------------------------------------------------


def test_sync_status_for_unsynced(engine: SyncEngine) -> None:
    """get_checkpoint returns None for a connector that has never been synced."""
    result = engine.get_checkpoint("never_synced_connector")
    assert result is None


# ---------------------------------------------------------------------------
# Test 4: sync_multiple_connectors — filter by source works
# ---------------------------------------------------------------------------


def test_sync_multiple_connectors(
    pipeline: IngestionPipeline, store: KnowledgeStore, tmp_path: Path
) -> None:
    """Two connectors with different sources can be filtered independently."""

    class StubConnectorA(StubConnector):
        connector_id = "stub_a"

    class StubConnectorB(StubConnector):
        connector_id = "stub_b"

    docs_a = [
        _make_doc(f"a:doc:{i}", source="source_a", content=f"Alpha content {i}")
        for i in range(3)
    ]
    docs_b = [
        _make_doc(f"b:doc:{i}", source="source_b", content=f"Beta content {i}")
        for i in range(4)
    ]

    engine = SyncEngine(pipeline, state_db=str(tmp_path / "multi_sync_state.db"))

    items_a = engine.sync(StubConnectorA(docs_a))
    items_b = engine.sync(StubConnectorB(docs_b))

    assert items_a == 3
    assert items_b == 4
    assert store.count() == 7

    # Filter by source: only source_a results
    results_a = store.retrieve("Alpha content", top_k=10, source="source_a")
    assert len(results_a) >= 1
    for r in results_a:
        assert r.metadata.get("source") == "source_a"

    # Filter by source: only source_b results
    results_b = store.retrieve("Beta content", top_k=10, source="source_b")
    assert len(results_b) >= 1
    for r in results_b:
        assert r.metadata.get("source") == "source_b"


# ---------------------------------------------------------------------------
# reset_checkpoint clears stale state after a connector swap
# ---------------------------------------------------------------------------


def test_reset_checkpoint_clears_state(engine: SyncEngine) -> None:
    """A connector reconfigured to point at an entirely different data
    source (e.g. a user swaps which Obsidian vault is connected) must not
    resume from the old source's checkpoint. reset_checkpoint() clears the
    saved cursor/items_synced/last_sync for a connector_id so the next
    sync starts fresh."""
    docs = [_make_doc(f"reset:doc:{i}") for i in range(5)]
    connector = StubConnector(docs)

    engine.sync(connector)
    assert engine.get_checkpoint("stub") is not None

    engine.reset_checkpoint("stub")

    assert engine.get_checkpoint("stub") is None


def test_sync_after_reset_does_not_inherit_prior_items_or_since(
    engine: SyncEngine,
) -> None:
    """After reset_checkpoint, a new sync must start item counting from
    zero and pass since=None -- not the old source's watermark, which
    could cause new items from a freshly-connected source to be silently
    skipped if their timestamps predate it."""

    class TrackingConnector(StubConnector):
        connector_id = "swap"

        def __init__(self, docs: list[Document]) -> None:
            super().__init__(docs)
            self.received_since: list[datetime | None] = []

        def sync(
            self,
            *,
            since: datetime | None = None,
            cursor: str | None = None,
        ) -> Iterator[Document]:
            self.received_since.append(since)
            yield from self._docs

    old_docs = [_make_doc(f"old:doc:{i}") for i in range(9)]
    engine.sync(TrackingConnector(old_docs))

    engine.reset_checkpoint("swap")

    new_docs = [_make_doc(f"new:doc:{i}") for i in range(1)]
    fresh = TrackingConnector(new_docs)
    items = engine.sync(fresh)

    assert fresh.received_since == [None]
    assert items == 1

    cp = engine.get_checkpoint("swap")
    assert cp is not None
    assert cp["items_synced"] == 1


def test_sync_honors_cancellation_before_ingestion(
    engine: SyncEngine,
    store: KnowledgeStore,
) -> None:
    cancel_event = threading.Event()
    cancel_event.set()

    items = engine.sync(
        StubConnector([_make_doc("cancelled:doc")]),
        cancel_event=cancel_event,
    )

    assert items == 0
    assert store.count() == 0


def test_sync_engine_context_manager_closes_sqlite(pipeline: IngestionPipeline) -> None:
    with SyncEngine(pipeline, state_db=":memory:") as scoped_engine:
        scoped_engine.get_checkpoint("stub")

    with pytest.raises(sqlite3.ProgrammingError):
        scoped_engine.get_checkpoint("stub")


# ---------------------------------------------------------------------------
# A failed or cancelled sync must not advance last_sync (#782)
# ---------------------------------------------------------------------------


def test_failed_sync_does_not_advance_last_sync(engine: SyncEngine) -> None:
    """A sync that dies partway through must preserve the prior watermark
    (None here, since this is the connector's first-ever sync) instead of
    recording the failure time as last_sync -- otherwise a retry would
    start from the failure time and permanently skip whatever the failed
    attempt never reached."""
    docs = [_make_doc(f"fail:doc:{i}") for i in range(5)]
    connector = RecordingConnector(docs, fail_after=3)

    with pytest.raises(RuntimeError, match="connector exploded mid-sync"):
        engine.sync(connector)

    cp = engine.get_checkpoint("recorder")
    assert cp is not None
    assert cp["last_sync"] is None
    assert cp["error"] is not None


def test_retry_after_failure_does_not_skip_the_failed_window(
    engine: SyncEngine,
) -> None:
    """End-to-end: after a failed sync, a retry must see the SAME `since`
    as the original attempt (None, since nothing ever succeeded) -- not a
    timestamp advanced by the failed attempt, which would silently skip
    the entire window the failure never got to process."""
    docs = [_make_doc(f"retry:doc:{i}") for i in range(5)]

    failing = RecordingConnector(docs, fail_after=3)
    with pytest.raises(RuntimeError):
        engine.sync(failing)
    assert failing.received_since == [None]

    retry = RecordingConnector(docs, fail_after=None)
    items = engine.sync(retry)

    assert retry.received_since == [None]
    assert items == 5

    cp = engine.get_checkpoint("recorder")
    assert cp is not None
    assert cp["last_sync"] is not None
    assert cp["error"] is None


def test_cancelled_sync_does_not_advance_last_sync(
    engine: SyncEngine,
    store: KnowledgeStore,
) -> None:
    """Disconnect cancellation is incomplete work, not a successful sync."""
    cancel_event = threading.Event()

    class CancellingConnector(StubConnector):
        connector_id = "cancel-watermark"

        def sync(self, **kwargs):
            yield _make_doc("kept")
            cancel_event.set()
            yield _make_doc("not-ingested")

    items = engine.sync(
        CancellingConnector([]),
        cancel_event=cancel_event,
    )

    assert items == 0
    assert store.count() == 0
    cp = engine.get_checkpoint("cancel-watermark")
    assert cp is not None
    assert cp["last_sync"] is None


# ---------------------------------------------------------------------------
# Cursors reported by the connector are saved and passed to the next sync
# ---------------------------------------------------------------------------


class PagedConnector(BaseConnector):
    """Pages of documents with cursors reported the way real connectors do.

    ``mode="page"`` mirrors Gmail/Drive: after finishing a page the cursor is
    the next page's token, and ``None`` once pagination is done.
    ``mode="change"`` mirrors Dropbox: only a completed sync reports a cursor.
    """

    connector_id = "paged"
    display_name = "Paged"
    auth_type = "filesystem"

    def __init__(
        self,
        pages: list[list[Document]],
        *,
        mode: str = "page",
        fail_at: int | None = None,
        reject_cursor: str | None = None,
    ) -> None:
        self._pages = pages
        self._mode = mode
        self._fail_at = fail_at
        self._reject_cursor = reject_cursor
        self._last_cursor: str | None = None
        self.received_cursors: list[str | None] = []

    def is_connected(self) -> bool:
        return True

    def disconnect(self) -> None:
        pass

    def sync(
        self,
        *,
        since: datetime | None = None,
        cursor: str | None = None,
    ) -> Iterator[Document]:
        self.received_cursors.append(cursor)
        if cursor is not None and cursor == self._reject_cursor:
            raise RuntimeError("cursor expired")
        # A change cursor lists changes only; here that is every page again.
        paged = cursor is not None and self._mode == "page"
        start = int(cursor.removeprefix("p")) - 1 if paged else 0
        index = sum(len(page) for page in self._pages[:start])
        for number, page in enumerate(self._pages[start:], start=start + 1):
            for doc in page:
                if index == self._fail_at:
                    raise RuntimeError("connector exploded mid-sync")
                index += 1
                yield doc
            if self._mode == "page":
                more = number < len(self._pages)
                self._last_cursor = f"p{number + 1}" if more else None
        if self._mode == "change":
            self._last_cursor = "changes-1"

    def sync_status(self) -> SyncStatus:
        return SyncStatus(state="idle", cursor=self._last_cursor)


def _pages(count: int, size: int = 2) -> list[list[Document]]:
    return [
        [_make_doc(f"p{p}-{i}", source="paged") for i in range(size)]
        for p in range(count)
    ]


def test_page_cursor_is_saved_after_each_batch_and_resumed_after_a_failure(
    engine: SyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("alp.connectors.sync_engine._BATCH_SIZE", 2)
    pages = _pages(3)
    failing = PagedConnector(pages, fail_at=5)
    with pytest.raises(RuntimeError):
        engine.sync(failing)
    # Pages 1 and 2 were ingested; the reported cursor points at page 2, so
    # resuming there loses nothing that the failed run did not store.
    assert engine.get_checkpoint("paged")["cursor"] == "p2"

    retry = PagedConnector(pages)
    engine.sync(retry)
    assert retry.received_cursors == ["p2"]
    # Pagination finished: the next sync starts from `since` again.
    assert engine.get_checkpoint("paged")["cursor"] is None


def test_change_cursor_is_kept_for_the_next_sync(engine: SyncEngine) -> None:
    first = PagedConnector(_pages(1), mode="change")
    engine.sync(first)
    assert engine.get_checkpoint("paged")["cursor"] == "changes-1"

    second = PagedConnector(_pages(1), mode="change")
    engine.sync(second)
    assert second.received_cursors == ["changes-1"]


def test_failure_before_any_document_drops_a_stale_cursor(engine: SyncEngine) -> None:
    engine.sync(PagedConnector(_pages(1), mode="change"))

    stale = PagedConnector(_pages(1), mode="change", reject_cursor="changes-1")
    with pytest.raises(RuntimeError):
        engine.sync(stale)
    checkpoint = engine.get_checkpoint("paged")
    assert checkpoint["cursor"] is None
    assert checkpoint["error"] == "cursor expired"

    fresh = PagedConnector(_pages(1), mode="change")
    engine.sync(fresh)
    assert fresh.received_cursors == [None]


def test_a_cursor_that_cannot_expire_survives_a_failure(engine: SyncEngine) -> None:
    """A list of what was read is still true after a failed run. Dropping it
    would bring the ``since`` filter back, which skips items that arrive late."""

    class ReadList(PagedConnector):
        cursor_expires = False

    engine.sync(ReadList(_pages(1), mode="change"))
    with pytest.raises(RuntimeError):
        engine.sync(ReadList(_pages(1), mode="change", reject_cursor="changes-1"))

    assert engine.get_checkpoint("paged")["cursor"] == "changes-1"


@pytest.mark.parametrize(
    ("exc", "message"),
    [
        (RuntimeError("Client error '401 Unauthorized'"), "Authentication failed"),
        (RuntimeError("HTTP 429"), "Rate limited"),
        (RuntimeError("403 Forbidden"), "Permission denied"),
        (RuntimeError("The read operation timeout"), "Connection timed out."),
        (ReconnectRequiredError("Slack", "HTTP 401."), "HTTP 401. Disconnect Slack"),
        (RuntimeError("No space left"), "No space left"),
    ],
)
def test_sync_error_message_is_written_for_the_user(
    exc: Exception, message: str
) -> None:
    assert sync_error_message(exc).startswith(message)


def test_a_part_that_could_not_be_read_is_kept_in_the_checkpoint(
    engine: SyncEngine,
) -> None:
    """Regression: a feed that failed while others worked was named only by the
    connector instance that synced, so a restart or another process lost it."""

    class TwoFeeds(PagedConnector):
        problem: str | None = "Could not fetch Tech: HTTP 404"

        def sync_status(self) -> SyncStatus:
            return SyncStatus(error=self.problem)

    connector = TwoFeeds(_pages(1))
    engine.sync(connector)
    checkpoint = engine.get_checkpoint("paged")
    assert checkpoint["error"] == "Could not fetch Tech: HTTP 404"
    assert checkpoint["last_sync"] is not None

    connector.problem = None
    engine.sync(connector)
    assert engine.get_checkpoint("paged")["error"] is None


def test_a_broken_sync_status_does_not_fail_the_sync(engine: SyncEngine) -> None:
    class BrokenStatus(PagedConnector):
        def sync_status(self) -> SyncStatus:
            raise RuntimeError("status unavailable")

    assert engine.sync(BrokenStatus(_pages(1))) == 2
    assert engine.get_checkpoint("paged")["cursor"] is None


def test_cursor_of_an_earlier_run_is_not_saved_after_a_disconnect(
    engine: SyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression: the router keeps connector instances across a disconnect.
    A change-cursor connector (Dropbox) still reported the previous run's
    cursor while the full re-index ran, so the progress checkpoint saved it,
    and the retry after a failure continued from it and skipped every file the
    failed run had not reached."""
    monkeypatch.setattr("alp.connectors.sync_engine._BATCH_SIZE", 2)
    connector = PagedConnector(_pages(3), mode="change")
    engine.sync(connector)
    assert engine.get_checkpoint("paged")["cursor"] == "changes-1"

    engine.reset_checkpoint("paged")  # what the disconnect purge does
    connector._fail_at = 5
    with pytest.raises(RuntimeError):
        engine.sync(connector)
    assert engine.get_checkpoint("paged")["cursor"] is None

    connector._fail_at = None
    connector.received_cursors.clear()
    engine.sync(connector)
    assert connector.received_cursors == [None]
    assert engine.get_checkpoint("paged")["cursor"] == "changes-1"


def test_page_cursor_of_an_earlier_run_is_not_saved_mid_page(
    engine: SyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A page-token connector (Gmail, Drive) reports its token only at a page
    boundary; a batch that ends inside the first page must not save the token
    a failed earlier run left behind."""
    monkeypatch.setattr("alp.connectors.sync_engine._BATCH_SIZE", 2)
    connector = PagedConnector(_pages(3, size=4), fail_at=7)
    with pytest.raises(RuntimeError):
        engine.sync(connector)
    assert engine.get_checkpoint("paged")["cursor"] == "p2"

    engine.reset_checkpoint("paged")
    connector._fail_at = 3  # inside page 1, after one ingested batch
    connector.received_cursors.clear()
    with pytest.raises(RuntimeError):
        engine.sync(connector)
    assert connector.received_cursors == [None]
    assert engine.get_checkpoint("paged")["cursor"] is None


_LAST_CURSOR_CONNECTORS = [
    ("alp.connectors.dropbox", "DropboxConnector"),
    ("alp.connectors.gmail", "GmailConnector"),
    ("alp.connectors.gdrive", "GDriveConnector"),
    ("alp.connectors.gcontacts", "GContactsConnector"),
    ("alp.connectors.granola", "GranolaConnector"),
    ("alp.connectors.notion", "NotionConnector"),
]


@pytest.mark.parametrize(
    ("module", "class_name"),
    _LAST_CURSOR_CONNECTORS,
    ids=[name for _, name in _LAST_CURSOR_CONNECTORS],
)
def test_reset_sync_cursor_clears_the_cursor_sync_status_reports(
    tmp_path: Path, module: str, class_name: str
) -> None:
    """The connectors that report a page or change cursor keep it in
    ``_last_cursor``, which ``BaseConnector.reset_sync_cursor`` clears."""
    import importlib

    cls = getattr(importlib.import_module(module), class_name)
    connector = cls(credentials_path=str(tmp_path / "credentials.json"))
    connector._last_cursor = "left-by-an-earlier-run"
    assert connector.sync_status().cursor == "left-by-an-earlier-run"

    connector.reset_sync_cursor()

    assert connector.sync_status().cursor is None


# ---------------------------------------------------------------------------
# A resumed run leaves the pages before its cursor to the next sync
# ---------------------------------------------------------------------------


class NewestFirstConnector(BaseConnector):
    """A mailbox listed newest first, whose page tokens anchor to an item.

    Gmail and Drive work this way: a token names the item the next page starts
    after, so an item that arrives later is on a page the token never reaches.
    """

    connector_id = "newest"
    display_name = "Newest first"
    auth_type = "filesystem"

    def __init__(self, items: dict[str, datetime]) -> None:
        self.items = items
        self.fail_after_pages: int | None = None
        self.reject_cursor = False
        self.calls: list[tuple[datetime | None, str | None]] = []

    def is_connected(self) -> bool:
        return True

    def disconnect(self) -> None:
        pass

    def sync(
        self, *, since: datetime | None = None, cursor: str | None = None
    ) -> Iterator[Document]:
        self.calls.append((since, cursor))
        if cursor is not None and self.reject_cursor:
            raise RuntimeError("page token expired")
        listed = sorted(self.items.items(), key=lambda item: item[1], reverse=True)
        if since is not None:
            listed = [item for item in listed if item[1] >= since]
        if cursor is not None:
            anchor = datetime.fromisoformat(cursor)
            listed = [item for item in listed if item[1] < anchor]
        for number, start in enumerate(range(0, len(listed), 2)):
            if number == self.fail_after_pages:
                raise RuntimeError("network down")
            page = listed[start : start + 2]
            for doc_id, _when in page[:-1]:
                yield _make_doc(doc_id, source="newest", content=f"Body {doc_id}")
            more = start + 2 < len(listed)
            self._last_cursor = page[-1][1].isoformat() if more else None
            yield _make_doc(page[-1][0], source="newest", content=f"Body {page[-1][0]}")

    def sync_status(self) -> SyncStatus:
        return SyncStatus(state="idle", cursor=self._last_cursor)


def _stored(store: KnowledgeStore) -> set[str]:
    rows = store._conn.execute("SELECT DISTINCT doc_id FROM knowledge_chunks")
    return {row[0] for row in rows}


@pytest.fixture()
def newest(monkeypatch: pytest.MonkeyPatch) -> NewestFirstConnector:
    monkeypatch.setattr("alp.connectors.sync_engine._BATCH_SIZE", 2)
    old = datetime.now(UTC) - timedelta(days=1)
    return NewestFirstConnector(
        {f"old-{i}": old - timedelta(minutes=i) for i in range(8)}
    )


def test_item_created_between_a_failed_run_and_its_retry_is_not_lost(
    engine: SyncEngine, store: KnowledgeStore, newest: NewestFirstConnector
) -> None:
    """Regression: the resumed run saved its own start time as ``last_sync``.
    It never re-read the pages before the cursor, so an item that appeared
    there since the failed run was older than every later ``since``."""
    newest.fail_after_pages = 1
    with pytest.raises(RuntimeError, match="network down"):
        engine.sync(newest)
    started = engine.get_checkpoint("newest")["run_started_at"]
    assert started is not None

    newest.items["between-runs"] = datetime.now(UTC)
    newest.fail_after_pages = None
    engine.sync(newest)  # resumes below the new item
    checkpoint = engine.get_checkpoint("newest")
    assert checkpoint["last_sync"] == started
    assert checkpoint["run_started_at"] is None
    assert "between-runs" not in _stored(store)

    engine.sync(newest)

    assert _stored(store) == set(newest.items)
    # The resumed run used the query its cursor belongs to.
    assert [since for since, _ in newest.calls] == [
        None,
        None,
        datetime.fromisoformat(started),
    ]


def test_several_interruptions_keep_the_earliest_start(
    engine: SyncEngine, store: KnowledgeStore, newest: NewestFirstConnector
) -> None:
    newest.fail_after_pages = 1
    with pytest.raises(RuntimeError):
        engine.sync(newest)
    started = engine.get_checkpoint("newest")["run_started_at"]
    newest.items["after-run-1"] = datetime.now(UTC)
    with pytest.raises(RuntimeError):
        engine.sync(newest)
    assert engine.get_checkpoint("newest")["run_started_at"] == started
    newest.items["after-run-2"] = datetime.now(UTC)

    newest.fail_after_pages = None
    engine.sync(newest)
    assert engine.get_checkpoint("newest")["last_sync"] == started
    engine.sync(newest)

    assert _stored(store) == set(newest.items)


def test_dropping_an_expired_cursor_forgets_the_interrupted_start(
    engine: SyncEngine, store: KnowledgeStore, newest: NewestFirstConnector
) -> None:
    """Without a cursor the next run lists everything again, so its own start
    time is the right watermark."""
    newest.fail_after_pages = 1
    with pytest.raises(RuntimeError):
        engine.sync(newest)
    started = engine.get_checkpoint("newest")["run_started_at"]
    newest.fail_after_pages = None
    newest.reject_cursor = True
    with pytest.raises(RuntimeError, match="expired"):
        engine.sync(newest)
    checkpoint = engine.get_checkpoint("newest")
    assert (checkpoint["cursor"], checkpoint["run_started_at"]) == (None, None)

    newest.items["later"] = datetime.now(UTC)
    engine.sync(newest)

    assert newest.calls[-1] == (None, None)
    assert _stored(store) == set(newest.items)
    assert engine.get_checkpoint("newest")["last_sync"] > started


def test_restore_checkpoint_keeps_the_interrupted_start(
    engine: SyncEngine, newest: NewestFirstConnector
) -> None:
    newest.fail_after_pages = 1
    with pytest.raises(RuntimeError):
        engine.sync(newest)
    saved = engine.get_checkpoint("newest")

    engine.reset_checkpoint("newest")
    engine.restore_checkpoint("newest", saved)

    assert engine.get_checkpoint("newest") == saved

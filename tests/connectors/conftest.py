"""Shared fixtures for the connector tests."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, tzinfo
from pathlib import Path
from typing import Any

import pytest

from alp.connectors import sync_engine
from alp.connectors._stubs import BaseConnector
from alp.connectors.pipeline import IngestionPipeline
from alp.connectors.store import KnowledgeStore


class Index:
    """The real SyncEngine, pipeline and store, to sync a connector repeatedly.

    Bugs of incremental syncs show only in the second run, in what the first
    one left in the checkpoint and the store.
    """

    def __init__(self, store: KnowledgeStore, engine: sync_engine.SyncEngine) -> None:
        self._store = store
        self._engine = engine
        # What the engine, and a module given to ``set_clock``, take as now.
        self.now: datetime | None = None

    def sync(self, connector: BaseConnector) -> int:
        """Run one sync; return the number of chunks it wrote."""
        return self._engine.sync(connector)

    def checkpoint(self, connector_id: str) -> dict[str, Any]:
        checkpoint = self._engine.get_checkpoint(connector_id)
        assert checkpoint is not None
        return checkpoint

    def _column(self, name: str) -> list[str]:
        rows = self._store._conn.execute(
            f"SELECT {name} FROM knowledge_chunks ORDER BY {name}"
        )
        return [row[0] for row in rows]

    def titles(self) -> list[str]:
        return self._column("title")

    def contents(self) -> list[str]:
        return self._column("content")

    def doc_ids(self) -> list[str]:
        return self._column("doc_id")

    def set_clock(self, monkeypatch: pytest.MonkeyPatch, *modules: Any) -> None:
        """Make the engine and *modules* read the time from :attr:`now`."""
        index = self

        class Clock(datetime):
            @classmethod
            def now(cls, tz: tzinfo | None = None) -> datetime:
                assert index.now is not None, "set index.now first"
                return index.now.astimezone(tz)

        for module in (sync_engine, *modules):
            monkeypatch.setattr(module, "datetime", Clock)


@pytest.fixture
def index(tmp_path: Path) -> Iterator[Index]:
    folder = tmp_path / "index"
    folder.mkdir()
    with KnowledgeStore(db_path=folder / "knowledge.db") as store:
        with sync_engine.SyncEngine(
            IngestionPipeline(store), state_db=str(folder / "sync_state.db")
        ) as engine:
            yield Index(store, engine)

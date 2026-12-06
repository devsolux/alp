"""Tests for re-embedding the knowledge store after the embedding model changes."""

from __future__ import annotations

import threading
from pathlib import Path

import numpy as np
import pytest

from alp.connectors.reindex import EmbeddingReindexer
from alp.connectors.store import KnowledgeStore
from alp.tools.storage.embeddings import Embedder

_OLD = np.asarray([1.0, 0.0], dtype=np.float32).tobytes()


class _Embedder(Embedder):
    def __init__(
        self,
        version: str = "ollama:bge-m3",
        *,
        fail: bool = False,
        gate: threading.Event | None = None,
    ) -> None:
        self._version = version
        self._fail = fail
        self._gate = gate
        self.batches: list[list[str]] = []

    @property
    def model_version(self) -> str:
        return self._version

    def embed(self, texts: list[str]) -> np.ndarray:
        if self._gate is not None:
            self._gate.wait(5)
        if self._fail:
            raise ConnectionError("ollama is not running")
        self.batches.append(texts)
        return np.asarray([[0.0, 1.0] for _ in texts], dtype=np.float32)

    def dim(self) -> int:
        return 2


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    path = tmp_path / "knowledge.db"
    with KnowledgeStore(path) as store:
        store.store(
            content="already current",
            doc_id="a",
            embedding=_OLD,
            embedding_model_version="ollama:bge-m3",
        )
        store.store(
            content="from the old model",
            doc_id="b",
            embedding=_OLD,
            embedding_model_version="ollama:nomic-embed-text",
        )
        store.store(content="never embedded", doc_id="c")
        store.store(content="   ", doc_id="blank")
    return path


def test_coverage_counts_current_stale_and_missing(db_path: Path) -> None:
    with KnowledgeStore(db_path) as store:
        assert store.embedding_coverage("ollama:bge-m3") == {
            "total": 3,
            "current": 1,
            "stale": 1,
            "missing": 1,
        }


def test_reindex_embeds_only_what_the_model_has_not(db_path: Path) -> None:
    reindexer = EmbeddingReindexer(db_path)
    embedder = _Embedder()

    assert reindexer.start(embedder)
    reindexer.join(5)

    progress = reindexer.progress()
    assert progress["state"] == "complete"
    assert progress["done"] == progress["total"] == 2
    assert sorted(text for batch in embedder.batches for text in batch) == [
        "from the old model",
        "never embedded",
    ]
    with KnowledgeStore(db_path) as store:
        assert store.embedding_coverage("ollama:bge-m3")["current"] == 3


def test_reindex_reports_failure(db_path: Path) -> None:
    reindexer = EmbeddingReindexer(db_path)

    assert reindexer.start(_Embedder(fail=True))
    reindexer.join(5)

    progress = reindexer.progress()
    assert progress["state"] == "failed"
    assert "not running" in str(progress["error"])
    with KnowledgeStore(db_path) as store:
        assert store.embedding_coverage("ollama:bge-m3")["current"] == 1


def test_only_one_run_at_a_time(db_path: Path) -> None:
    gate = threading.Event()
    reindexer = EmbeddingReindexer(db_path)

    assert reindexer.start(_Embedder(gate=gate))
    assert reindexer.running
    assert not reindexer.start(_Embedder())

    gate.set()
    reindexer.join(5)
    assert reindexer.progress()["state"] == "complete"


def test_cancel_stops_after_the_current_batch(db_path: Path) -> None:
    gate = threading.Event()
    reindexer = EmbeddingReindexer(db_path)

    reindexer.start(_Embedder(gate=gate))
    reindexer.cancel()
    gate.set()
    reindexer.join(5)

    assert reindexer.progress()["state"] == "cancelled"

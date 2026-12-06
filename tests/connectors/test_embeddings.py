"""Tests for the knowledge store's embedding codec in alp.connectors.embeddings."""

from __future__ import annotations

import numpy as np
import pytest

from alp.connectors.embeddings import decode_embedding, embed_text
from alp.tools.storage.embeddings import Embedder


class _FixedEmbedder(Embedder):
    def __init__(self, rows: np.ndarray | None = None, error: Exception | None = None):
        self._rows = rows
        self._error = error
        self.calls: list[list[str]] = []

    @property
    def model_version(self) -> str:
        return "fixed:test"

    def embed(self, texts: list[str]) -> np.ndarray:
        self.calls.append(texts)
        if self._error is not None:
            raise self._error
        assert self._rows is not None
        return self._rows

    def dim(self) -> int:
        return 3


def test_embed_text_round_trips_through_decode() -> None:
    embedder = _FixedEmbedder(np.asarray([[0.5, 0.25, -1.0]], dtype=np.float64))

    blob = embed_text(embedder, "hello")

    assert isinstance(blob, bytes)
    assert len(blob) == 3 * 4  # stored as float32 whatever the model returns
    decoded = decode_embedding(blob)
    assert decoded is not None
    assert decoded.dtype == np.float32
    assert decoded.tolist() == [0.5, 0.25, -1.0]
    assert embedder.calls == [["hello"]]


@pytest.mark.parametrize("text", ["", "   ", "\n\t"])
def test_embed_text_skips_blank_text(text: str) -> None:
    embedder = _FixedEmbedder(np.zeros((1, 3), dtype=np.float32))
    assert embed_text(embedder, text) is None
    assert embedder.calls == []


def test_embed_text_returns_none_when_the_model_fails(
    caplog: pytest.LogCaptureFixture,
) -> None:
    embedder = _FixedEmbedder(error=ConnectionError("refused"))

    assert embed_text(embedder, "hello") is None
    assert "fixed:test" in caplog.text


def test_embed_text_returns_none_for_an_empty_result() -> None:
    embedder = _FixedEmbedder(np.zeros((0, 3), dtype=np.float32))
    assert embed_text(embedder, "hello") is None


@pytest.mark.parametrize("blob", [None, b""])
def test_decode_embedding_treats_missing_blobs_as_absent(blob: bytes | None) -> None:
    assert decode_embedding(blob) is None

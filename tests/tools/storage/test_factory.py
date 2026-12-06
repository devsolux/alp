"""Tests for alp.tools.storage.factory.create_memory_backend."""

from __future__ import annotations

from typing import Any

import pytest

from alp.core.config import ALPConfig
from alp.core.registry import MemoryRegistry
from alp.tools.storage.factory import create_memory_backend

# Some CLI tests reload the storage modules, which replaces their classes, so
# these tests compare class names rather than class identity.


class _Recorder:
    """A backend stand-in that remembers its constructor arguments."""

    def __init__(self, **kwargs: Any) -> None:
        self.kwargs = kwargs


class _FileBackend(_Recorder):
    def __init__(self, db_path: str = "") -> None:
        super().__init__(db_path=db_path)


class _NoArgBackend(_Recorder):
    def __init__(self) -> None:
        super().__init__()


class _EmbeddingBackend(_Recorder):
    def __init__(self, embedder: Any = None) -> None:
        super().__init__(embedder=embedder)


class _KeywordOnlyEmbeddingBackend(_Recorder):
    def __init__(self, *, embedder: Any = None) -> None:
        super().__init__(embedder=embedder)


class _OwnFileBackend(_Recorder):
    def __init__(self, db_path: str = "own.db") -> None:
        super().__init__(db_path=db_path)


@pytest.fixture
def config(tmp_path) -> ALPConfig:
    config = ALPConfig()
    config.tools.storage.db_path = str(tmp_path / "memory.db")
    config.tools.storage.embedding_model = "bge-m3"
    config.engine.ollama.host = "http://gpu-box:11434"
    return config


def test_sqlite_opens_the_configured_database(config: ALPConfig) -> None:
    MemoryRegistry.register_value("sqlite", _FileBackend)

    backend = create_memory_backend(config)

    assert isinstance(backend, _FileBackend)
    assert backend.kwargs == {"db_path": config.tools.storage.db_path}


@pytest.mark.parametrize("cls", [_EmbeddingBackend, _KeywordOnlyEmbeddingBackend])
def test_dense_backends_get_the_configured_embedder(
    config: ALPConfig, cls: type[_Recorder]
) -> None:
    MemoryRegistry.register_value("dense", cls)

    backend = create_memory_backend(config, "dense")

    embedder = backend.kwargs["embedder"]
    assert type(embedder).__name__ == "OllamaEmbedder"
    assert embedder.model == "bge-m3"
    assert embedder.host == "http://gpu-box:11434"


def test_backends_without_arguments_get_none(config: ALPConfig) -> None:
    MemoryRegistry.register_value("bm25", _NoArgBackend)
    assert create_memory_backend(config, "bm25").kwargs == {}


def test_other_file_backends_keep_their_own_database(config: ALPConfig) -> None:
    """The memory db_path belongs to sqlite; the knowledge graph keeps its file."""
    MemoryRegistry.register_value("knowledge_graph", _OwnFileBackend)
    assert create_memory_backend(config, "knowledge_graph").kwargs == {
        "db_path": "own.db"
    }


def test_hybrid_fuses_bm25_and_dense(config: ALPConfig) -> None:
    MemoryRegistry.register_value("bm25", _NoArgBackend)
    MemoryRegistry.register_value("dense", _EmbeddingBackend)
    config.tools.storage.default_backend = "hybrid"

    backend = create_memory_backend(config)

    assert type(backend).__name__ == "HybridMemory"
    assert isinstance(backend._sparse, _NoArgBackend)
    assert isinstance(backend._dense, _EmbeddingBackend)


def test_unknown_backend_names_the_available_ones(config: ALPConfig) -> None:
    MemoryRegistry.register_value("sqlite", _FileBackend)

    with pytest.raises(KeyError, match="'nope' is not available. Available: sqlite"):
        create_memory_backend(config, "nope")

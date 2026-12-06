"""Build the memory backend that ``[tools.storage]`` names.

Every entry point (``alp serve``, ``alp ask``, ``alp memory``, the SDK, the
system builder and the agent manager) calls :func:`create_memory_backend`, so
each backend gets the same arguments wherever it is opened:

* ``sqlite`` stores in ``[tools.storage] db_path``.
* Backends that take an ``embedder`` (``dense``, ``faiss``) get the model from
  ``[tools.storage] embedding_model``.
* ``hybrid`` fuses ``bm25`` and ``dense``, both kept in memory, so its two
  halves always hold the same documents.
* ``knowledge`` and ``knowledge_graph`` keep their own database files.
"""

from __future__ import annotations

import inspect
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from alp.core.config import ALPConfig
    from alp.tools.storage._stubs import MemoryBackend


def create_memory_backend(config: ALPConfig, key: str | None = None) -> MemoryBackend:
    """Instantiate memory backend *key*, or the configured default.

    Raises
    ------
    KeyError
        When no backend is registered under the key (its optional
        dependency may be missing).
    """
    import alp.tools.storage  # noqa: F401 -- registers the built-in backends
    from alp.core.registry import MemoryRegistry
    from alp.tools.storage.embeddings import embedder_from_config

    storage = config.tools.storage
    key = key or storage.default_backend

    if key == "hybrid":
        from alp.tools.storage.hybrid import HybridMemory

        return HybridMemory(
            sparse=create_memory_backend(config, "bm25"),
            dense=create_memory_backend(config, "dense"),
        )

    if not MemoryRegistry.contains(key):
        available = ", ".join(sorted(MemoryRegistry.keys())) or "none"
        raise KeyError(
            f"Memory backend {key!r} is not available. Available: {available}"
        )

    backend_cls = MemoryRegistry.get(key)
    kwargs: dict[str, object] = {}
    if key == "sqlite":
        kwargs["db_path"] = storage.db_path
    if "embedder" in inspect.signature(backend_cls).parameters:
        kwargs["embedder"] = embedder_from_config(config)
    return backend_cls(**kwargs)


__all__ = ["create_memory_backend"]

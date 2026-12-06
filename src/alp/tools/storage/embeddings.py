"""Text embedding models for semantic search.

One embedding model serves the whole app: the dense memory backends, the
knowledge store behind Data Sources, research and ``alp ask``. It is the Ollama
model named by ``[tools.storage] embedding_model``, reached at the Ollama
address the chat engine uses. :func:`embedder_from_config` builds it.

Every stored vector records :attr:`Embedder.model_version`, so search compares
a query only with passages embedded by the same model.
"""

from __future__ import annotations

import concurrent.futures
import logging
import os
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from alp.core.config import ALPConfig

logger = logging.getLogger(__name__)

DEFAULT_EMBEDDING_MODEL = "nomic-embed-text"
DEFAULT_OLLAMA_HOST = "http://localhost:11434"


@dataclass(frozen=True, slots=True)
class EmbeddingModelInfo:
    """An Ollama embedding model ALP suggests in Settings."""

    name: str
    dimensions: int
    multilingual: bool


# Suggestions shown in Settings before anything is downloaded, fastest first.
# Installed embedding models are listed as well, whatever their name.
RECOMMENDED_EMBEDDING_MODELS: tuple[EmbeddingModelInfo, ...] = (
    EmbeddingModelInfo("nomic-embed-text", 768, multilingual=False),
    EmbeddingModelInfo("mxbai-embed-large", 1024, multilingual=False),
    EmbeddingModelInfo("bge-m3", 1024, multilingual=True),
    EmbeddingModelInfo("embeddinggemma", 768, multilingual=True),
    EmbeddingModelInfo("qwen3-embedding:0.6b", 1024, multilingual=True),
)


class Embedder(ABC):
    """A text embedding model.

    Subclasses implement :meth:`embed` and :meth:`dim`, and name themselves
    in :attr:`model_version`.
    """

    @abstractmethod
    def embed(self, texts: list[str]) -> Any:
        """Embed *texts* and return a float32 array of shape ``(n, dim)``."""

    @abstractmethod
    def dim(self) -> int:
        """Return the dimensionality of the embedding vectors."""

    @property
    @abstractmethod
    def model_version(self) -> str:
        """Identifier stored beside each vector, such as ``ollama:bge-m3``."""


class SentenceTransformerEmbedder(Embedder):
    """Embedder backed by ``sentence-transformers``, for SDK use.

    Parameters
    ----------
    model_name:
        HuggingFace model identifier.  Defaults to the lightweight
        ``all-MiniLM-L6-v2`` (384-dim, ~22 MB).
    """

    def __init__(self, model_name: str = "all-MiniLM-L6-v2") -> None:
        try:
            from sentence_transformers import (
                SentenceTransformer,
            )
        except ImportError as exc:
            raise ImportError(
                "sentence-transformers is required for "
                "SentenceTransformerEmbedder. Install it with: "
                "pip install sentence-transformers"
            ) from exc

        self._name = model_name
        self._model = SentenceTransformer(model_name)
        self._dim: int = self._model.get_sentence_embedding_dimension()

    @property
    def model_version(self) -> str:
        return f"sentence-transformers:{self._name}"

    def embed(self, texts: list[str]) -> Any:
        """Return a numpy array of shape ``(len(texts), dim)``."""
        return self._model.encode(texts, convert_to_numpy=True)

    def dim(self) -> int:
        """Return the embedding dimensionality."""
        return self._dim


class OllamaEmbedder(Embedder):
    """Embedder backed by an Ollama server's ``/api/embed`` endpoint.

    Sends batches in parallel (up to ``max_parallel``) since Ollama
    serializes items within a single HTTP request but happily serves
    multiple concurrent connections.

    Parameters
    ----------
    model:
        Ollama model tag; defaults to ``nomic-embed-text`` (768-dim).
    host:
        Ollama base URL. ``None`` uses ``OLLAMA_HOST``, then
        ``http://localhost:11434``, the same order as ``OllamaEngine``.
    batch_size:
        Items per HTTP request.  Larger batches help throughput but
        increase memory on the server.
    max_parallel:
        How many concurrent HTTP requests to issue.  Ollama CPU/GPU
        saturation is typically hit around 8.
    timeout_s:
        Per-request timeout.
    """

    def __init__(
        self,
        model: str = DEFAULT_EMBEDDING_MODEL,
        host: str | None = None,
        *,
        batch_size: int = 16,
        max_parallel: int = 8,
        timeout_s: float = 120.0,
    ) -> None:
        import httpx  # local import to keep module light if unused

        self._model = model
        self._host = (
            host or os.environ.get("OLLAMA_HOST") or DEFAULT_OLLAMA_HOST
        ).rstrip("/")
        self._batch_size = max(1, batch_size)
        self._max_parallel = max(1, max_parallel)
        self._timeout_s = timeout_s
        self._httpx = httpx
        self._dim_cached: int | None = None

    @property
    def model(self) -> str:
        """The Ollama model tag."""
        return self._model

    @property
    def host(self) -> str:
        """The Ollama base URL."""
        return self._host

    @property
    def model_version(self) -> str:
        return f"ollama:{self._model}"

    def is_available(self) -> bool:
        """Return True when Ollama answers and has the model downloaded."""
        return self._model in installed_ollama_models(self._host)

    def _embed_batch(self, texts: list[str]) -> list[list[float]]:
        """Issue one HTTP request for ``texts`` and return raw vectors."""
        resp = self._httpx.post(
            f"{self._host}/api/embed",
            json={"model": self._model, "input": texts},
            timeout=self._timeout_s,
        )
        resp.raise_for_status()
        data = resp.json()
        embeddings = data.get("embeddings")
        if not embeddings:
            raise RuntimeError(
                f"Ollama returned no embeddings for model {self._model!r}. "
                f"Response keys: {list(data.keys())}"
            )
        return embeddings

    def embed(self, texts: list[str]) -> Any:
        """Return a numpy array of shape ``(len(texts), dim)``.

        Float32, L2-normalized per row so callers can use dot-product
        as cosine similarity. Empty input → shape ``(0, dim)``.
        """
        import numpy as np

        if not texts:
            return np.zeros((0, self.dim()), dtype=np.float32)

        batches = [
            texts[i : i + self._batch_size]
            for i in range(0, len(texts), self._batch_size)
        ]

        results: list[list[list[float]] | None] = [None] * len(batches)
        with concurrent.futures.ThreadPoolExecutor(
            max_workers=min(self._max_parallel, len(batches)),
        ) as pool:
            future_to_idx = {
                pool.submit(self._embed_batch, batch): i
                for i, batch in enumerate(batches)
            }
            for future in concurrent.futures.as_completed(future_to_idx):
                results[future_to_idx[future]] = future.result()

        flat: list[list[float]] = []
        for batch_result in results:
            assert batch_result is not None  # all futures returned
            flat.extend(batch_result)

        arr = np.asarray(flat, dtype=np.float32)
        norms = np.linalg.norm(arr, axis=1, keepdims=True)
        norms = np.where(norms == 0, 1.0, norms)
        arr = arr / norms

        if self._dim_cached is None:
            self._dim_cached = int(arr.shape[1])
        return arr

    def dim(self) -> int:
        """Return the embedding dimensionality (probes the server on first call)."""
        if self._dim_cached is None:
            vecs = self._embed_batch(["probe"])
            self._dim_cached = len(vecs[0])
        return self._dim_cached


def ollama_host(config: ALPConfig) -> str:
    """The Ollama address: ``[engine.ollama] host``, ``OLLAMA_HOST``, the default."""
    configured = getattr(getattr(config.engine, "ollama", None), "host", "") or ""
    return (configured or os.environ.get("OLLAMA_HOST") or DEFAULT_OLLAMA_HOST).rstrip(
        "/"
    )


def embedder_from_config(config: ALPConfig | None = None) -> OllamaEmbedder:
    """The embedder ``[tools.storage] embedding_model`` names."""
    if config is None:
        from alp.core.config import load_config

        config = load_config()
    model = config.tools.storage.embedding_model.strip() or DEFAULT_EMBEDDING_MODEL
    return OllamaEmbedder(model, ollama_host(config))


def available_embedder(config: ALPConfig | None = None) -> OllamaEmbedder | None:
    """The configured embedder when Ollama has it downloaded, else ``None``.

    Ingestion and search call this so they embed whenever they can and fall
    back to keyword search otherwise.
    """
    embedder = embedder_from_config(config)
    return embedder if embedder.is_available() else None


def installed_ollama_models(host: str, *, timeout: float = 2.0) -> set[str]:
    """Tags Ollama at *host* has downloaded, with and without ``:latest``.

    Empty when Ollama does not answer, so callers treat "not running" and
    "not downloaded" alike.
    """
    import httpx

    try:
        resp = httpx.get(f"{host.rstrip('/')}/api/tags", timeout=timeout)
        resp.raise_for_status()
        models = resp.json().get("models", [])
    except (httpx.HTTPError, ValueError, AttributeError):
        return set()
    names: set[str] = set()
    for entry in models:
        name = entry.get("name", "") if isinstance(entry, dict) else ""
        if not name:
            continue
        names.add(name)
        if name.endswith(":latest"):
            names.add(name.removesuffix(":latest"))
    return names


__all__ = [
    "DEFAULT_EMBEDDING_MODEL",
    "DEFAULT_OLLAMA_HOST",
    "RECOMMENDED_EMBEDDING_MODELS",
    "EmbeddingModelInfo",
    "Embedder",
    "OllamaEmbedder",
    "SentenceTransformerEmbedder",
    "available_embedder",
    "embedder_from_config",
    "installed_ollama_models",
    "ollama_host",
]

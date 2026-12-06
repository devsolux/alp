"""Embedding storage for the knowledge store.

The knowledge store keeps each chunk's vector as float32 ``bytes`` in the
``embedding`` BLOB column of ``knowledge_chunks``, beside the embedder's
``model_version``. The model itself is the app-wide one from
:mod:`alp.tools.storage.embeddings`.

:func:`embed_text` degrades gracefully: when Ollama is unreachable or the model
fails it returns ``None``, so ingestion never fails because a sidecar service
is down and the chunk stays searchable by keyword.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import numpy as np

    from alp.tools.storage.embeddings import Embedder

logger = logging.getLogger(__name__)


def embed_text(embedder: Embedder, text: str) -> bytes | None:
    """Embed one string as float32 bytes, or ``None`` when it can't."""
    if not text or not text.strip():
        return None
    try:
        vectors = embedder.embed([text])
    except Exception as exc:  # noqa: BLE001 -- any transport or model failure
        logger.warning("embed_text: %s failed (%s)", embedder.model_version, exc)
        return None
    if len(vectors) == 0 or vectors[0].size == 0:
        return None
    import numpy as np

    return np.asarray(vectors[0], dtype=np.float32).tobytes()


def decode_embedding(blob: bytes | None, *, dtype=None) -> np.ndarray | None:
    """Reconstruct a 1-D vector from a BLOB written by :func:`embed_text`.

    Returns ``None`` when the input is missing or zero-length so callers can
    treat absent embeddings uniformly. ``dtype`` defaults to ``np.float32``
    (resolved lazily; numpy is imported only when a vector is decoded).
    """
    if not blob:
        return None
    import numpy as np

    return np.frombuffer(blob, dtype=dtype if dtype is not None else np.float32)


__all__ = ["decode_embedding", "embed_text"]

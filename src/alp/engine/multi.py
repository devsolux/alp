"""Multi-engine wrapper — routes requests to the right backend by model name."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Sequence
from contextlib import aclosing
from typing import Any

from alp.core.types import Message
from alp.engine._base import InferenceEngine
from alp.engine._stubs import ModelListUnavailable, StreamChunk
from alp.engine.cloud_models import is_cloud_model

logger = logging.getLogger(__name__)


class MultiEngine(InferenceEngine):
    """Wraps multiple engines and routes by model name.

    Models from each engine are discovered via ``list_models()``.
    When ``generate()`` or ``stream()`` is called, the model name
    is looked up to find which engine owns it.
    """

    engine_id = "multi"

    def __init__(self, engines: list[tuple[str, InferenceEngine]]) -> None:
        self._engines = engines
        self._model_map: dict[str, InferenceEngine] = {}
        self._model_key_map: dict[str, str] = {}
        self._refresh_map()

    def _refresh_map(self) -> None:
        model_map: dict[str, InferenceEngine] = {}
        key_map: dict[str, str] = {}
        for key, engine in self._engines:
            try:
                model_ids = engine.list_models()
            except Exception as exc:
                logger.debug("Failed to list models for %s: %s", key, exc)
                model_ids = ModelListUnavailable()
            if isinstance(model_ids, ModelListUnavailable):
                # A transient discovery outage must not erase known ownership
                # and let a private org/model request switch to a cloud route.
                model_ids = [
                    model
                    for model, owner in self._model_map.items()
                    if owner is engine and self._model_key_map.get(model) == key
                ]
            for model_id in model_ids:
                model_map[model_id] = engine
                key_map[model_id] = key
        self._model_map = model_map
        self._model_key_map = key_map

    def _engine_for(self, model: str) -> InferenceEngine:
        """Find the engine that owns a model, refreshing the map once if needed."""
        engine = self._model_map.get(model)
        if engine is not None:
            return engine
        # Refresh and retry (a new model may have been pulled)
        self._refresh_map()
        engine = self._model_map.get(model)
        if engine is not None:
            return engine
        # If model looks like a cloud model, route to the cloud engine
        # rather than falling back to the local engine (which would 404).
        if is_cloud_model(model):
            for key, eng in self._engines:
                if key == "cloud":
                    logger.info("Routing cloud model %r to cloud engine", model)
                    return eng
        # Non-cloud models: do NOT silently fall back to cloud. A transient
        # vLLM outage during a long agentic run would otherwise route every
        # call to cloud, producing confusing "invalid model ID" errors
        # across all tasks.
        raise ValueError(
            f"Model {model!r} not found in any engine "
            f"(known: {', '.join(sorted(self._model_map.keys())) or '<none>'}). "
            f"Check that the expected backend (e.g. vLLM server) is reachable."
        )

    async def _engine_for_stream(self, model: str) -> InferenceEngine:
        """:meth:`_engine_for`, for the event loop.

        A model that is not known yet makes it ask every engine over HTTP.
        """
        engine = self._model_map.get(model)
        if engine is None:
            engine = await asyncio.to_thread(self._engine_for, model)
        return engine

    def generate(
        self,
        messages: Sequence[Message],
        *,
        model: str,
        temperature: float = 0.7,
        max_tokens: int = 1024,
        **kwargs: Any,
    ) -> dict[str, Any]:
        return self._engine_for(model).generate(
            messages,
            model=model,
            temperature=temperature,
            max_tokens=max_tokens,
            **kwargs,
        )

    async def stream(
        self,
        messages: Sequence[Message],
        *,
        model: str,
        temperature: float = 0.7,
        max_tokens: int = 1024,
        **kwargs: Any,
    ) -> AsyncIterator[str]:
        engine = await self._engine_for_stream(model)
        # ``aclosing``: a caller that stops early also ends the engine's stream.
        async with aclosing(
            engine.stream(
                messages,
                model=model,
                temperature=temperature,
                max_tokens=max_tokens,
                **kwargs,
            )
        ) as tokens:
            async for token in tokens:
                yield token

    async def stream_full(
        self,
        messages: Sequence[Message],
        *,
        model: str,
        **kwargs: Any,
    ) -> AsyncIterator[StreamChunk]:
        """Delegate stream_full() to the engine that owns the model."""
        engine = await self._engine_for_stream(model)
        async with aclosing(
            engine.stream_full(messages, model=model, **kwargs)
        ) as chunks:
            async for chunk in chunks:
                yield chunk

    def list_models(self) -> list[str]:
        self._refresh_map()
        return list(self._model_map.keys())

    def engine_key_for(self, model: str) -> str | None:
        """Return the registry key of the engine advertising *model*."""
        key = self._model_key_map.get(model)
        if key is not None:
            return key
        self._refresh_map()
        return self._model_key_map.get(model)

    def served_by(self, model: str) -> str:
        """Name the engine a call for *model* went to, without asking any engine."""
        key = self._model_key_map.get(model)
        if key is None and is_cloud_model(model):
            key = "cloud"
        return key or self.engine_id

    def replace_engine(
        self, key: str, engine: InferenceEngine | None
    ) -> list[InferenceEngine]:
        """Put *engine* in place of the entry *key*, or drop the entry for ``None``.

        Returns the engines that were taken out, for the caller to close. Calls
        that are already running keep the engine they started with.
        """
        replaced = [eng for k, eng in self._engines if k == key]
        engines = [(k, eng) for k, eng in self._engines if k != key]
        if engine is not None:
            engines.append((key, engine))
        self._engines = engines
        self._refresh_map()
        return replaced

    def health(self) -> bool:
        return any(engine.health() for _key, engine in self._engines)

    def close(self) -> None:
        for _key, engine in self._engines:
            engine.close()


__all__ = ["MultiEngine"]

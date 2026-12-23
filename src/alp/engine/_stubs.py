"""ABC for inference engine backends.

Adapted from IPW's ``InferenceClient`` at ``src/ipw/clients/base.py``.
Phase 1 will provide concrete implementations (vLLM, Ollama, etc.).
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field
from typing import Any

from alp.core.types import Message


@dataclass(slots=True)
class StreamChunk:
    """A single chunk from a streaming LLM response.

    Used by ``stream_full()`` to yield rich streaming data including
    tool_calls fragments and finish_reason, unlike ``stream()`` which
    only yields plain content strings.

    ``content_blocks`` and ``tool_results`` are aggregate fields emitted
    once at end-of-stream so streaming callers reach parity with the
    non-streaming ``generate()`` return shape.
    """

    content: str | None = None
    tool_calls: list[dict[str, Any]] | None = None
    finish_reason: str | None = None
    usage: dict[str, Any] | None = None
    content_blocks: list[dict[str, Any]] | None = None
    tool_results: list[dict[str, Any]] | None = None


@dataclass(slots=True)
class ResponseFormat:
    """Structured output configuration for inference engines.

    Attributes:
        type: The response format type. ``"json_object"`` enables JSON mode
            (the model returns valid JSON). ``"json_schema"`` enables structured
            output constrained to a specific JSON Schema.
        schema: A JSON Schema dict used when *type* is ``"json_schema"``.
            Ignored for ``"json_object"`` mode.
    """

    type: str = "json_object"
    schema: dict[str, Any] | None = field(default=None)


class ModelListUnavailable(list[str]):
    """The empty model list of an engine that could not ask its server.

    A plain ``[]`` means the server answered and has no models. Callers that
    decide where a prompt goes must not take an outage for that answer.
    """


class InferenceEngine(ABC):
    """Base class for all inference engine backends.

    Subclasses must be registered via
    ``@EngineRegistry.register("name")`` to become discoverable.
    """

    engine_id: str
    is_cloud: bool = False

    @abstractmethod
    def generate(
        self,
        messages: Sequence[Message],
        *,
        model: str,
        temperature: float = 0.7,
        max_tokens: int = 1024,
        **kwargs: Any,
    ) -> dict[str, Any]:
        """Synchronous completion — returns a dict with ``content`` and ``usage``."""

    @abstractmethod
    async def stream(
        self,
        messages: Sequence[Message],
        *,
        model: str,
        temperature: float = 0.7,
        max_tokens: int = 1024,
        **kwargs: Any,
    ) -> AsyncIterator[str]:
        """Yield token strings as they are generated."""
        # NOTE: must contain a yield to satisfy the type checker
        yield ""  # pragma: no cover

    async def stream_full(
        self,
        messages: Sequence[Message],
        *,
        model: str,
        temperature: float = 0.7,
        max_tokens: int = 1024,
        **kwargs: Any,
    ) -> AsyncIterator[StreamChunk]:
        """Yield full StreamChunks including tool_calls and finish_reason.

        Default implementation wraps ``stream()`` (text only, no tool calls),
        so every engine supports it. Engines with native tool-call streaming
        should override this.
        """
        async for token in self.stream(
            messages,
            model=model,
            temperature=temperature,
            max_tokens=max_tokens,
            **kwargs,
        ):
            yield StreamChunk(content=token)
        yield StreamChunk(finish_reason="stop")

    @abstractmethod
    def list_models(self) -> list[str]:
        """Return identifiers of models available on this engine.

        Returns :class:`ModelListUnavailable` when the engine's server cannot
        be reached or gives no usable answer.
        """

    @abstractmethod
    def health(self) -> bool:
        """Return ``True`` when the engine is reachable and healthy."""

    def can_serve(self, model: str) -> bool:
        """Return ``True`` if this engine can serve *model*.

        Defaults to ``True``: local engines accept any model id (whether a
        specific model is *installed* is a separate concern from engine
        selection). Engines that multiplex provider-specific clients (e.g.
        the cloud engine) override this so selection can skip an engine whose
        client for the model's provider isn't configured (see #532).
        """
        return True

    def close(self) -> None:
        """Release resources (HTTP clients, connections, threads, etc.)."""

    def prepare(self, model: str) -> None:
        """Optional warm-up hook called before the first request."""


__all__ = [
    "InferenceEngine",
    "ModelListUnavailable",
    "ResponseFormat",
    "StreamChunk",
]

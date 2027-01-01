"""LiteLLM inference engine — unified access to 100+ LLM providers."""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from contextlib import aclosing
from typing import Any

from alp.core.registry import EngineRegistry
from alp.core.types import Message
from alp.engine._base import (
    InferenceEngine,
    messages_to_dicts,
    normalize_finish_reason,
    tool_call_deltas,
)
from alp.engine._http_async import require_stream_end
from alp.engine._sampling import SAMPLING_OPTIONS
from alp.engine._stubs import StreamChunk


@EngineRegistry.register("litellm")
class LiteLLMEngine(InferenceEngine):
    """Inference via LiteLLM — routes to any supported provider.

    LiteLLM normalizes all providers (OpenAI, Anthropic, Google, DeepSeek,
    Groq, Together, Fireworks, OpenRouter, Mistral, Cohere, xAI, Perplexity,
    etc.) to OpenAI-format input/output.  Model selection uses LiteLLM's
    ``provider/model`` convention, e.g. ``anthropic/claude-sonnet-5-5``.

    API keys are read from environment variables following each provider's
    convention (OPENAI_API_KEY, ANTHROPIC_API_KEY, GROQ_API_KEY, etc.).
    """

    engine_id = "litellm"
    is_cloud = True

    def __init__(
        self,
        *,
        api_base: str | None = None,
        default_model: str | None = None,
    ) -> None:
        self._api_base = api_base
        self._default_model = default_model

    def _call_kwargs(
        self,
        messages: Sequence[Message],
        *,
        model: str,
        temperature: float,
        max_tokens: int,
        **kwargs: Any,
    ) -> dict[str, Any]:
        """The ``litellm.completion`` arguments, with options that have a value."""
        call_kwargs: dict[str, Any] = {
            "model": model,
            "messages": messages_to_dicts(messages),
            "temperature": temperature,
            "max_tokens": max_tokens,
            **{key: value for key, value in kwargs.items() if value is not None},
        }
        if self._api_base:
            call_kwargs.setdefault("api_base", self._api_base)
        if any(option in call_kwargs for option in SAMPLING_OPTIONS):
            # LiteLLM knows what each provider supports; without this it raises
            # for an option the provider does not have.
            call_kwargs.setdefault("drop_params", True)
        return call_kwargs

    def generate(
        self,
        messages: Sequence[Message],
        *,
        model: str,
        temperature: float = 0.7,
        max_tokens: int = 1024,
        **kwargs: Any,
    ) -> dict[str, Any]:
        import litellm

        resp = litellm.completion(
            **self._call_kwargs(
                messages,
                model=model,
                temperature=temperature,
                max_tokens=max_tokens,
                **kwargs,
            )
        )

        choice = resp.choices[0]
        usage = resp.usage
        prompt_tokens = usage.prompt_tokens if usage else 0
        completion_tokens = usage.completion_tokens if usage else 0

        result: dict[str, Any] = {
            "content": choice.message.content or "",
            "usage": {
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "total_tokens": (usage.total_tokens if usage else 0),
            },
            "model": resp.model,
            "finish_reason": normalize_finish_reason(choice.finish_reason),
        }

        # Extract tool_calls in flat format (id, name, arguments)
        if hasattr(choice.message, "tool_calls") and choice.message.tool_calls:
            result["tool_calls"] = [
                {
                    "id": tc.id,
                    "name": tc.function.name,
                    "arguments": tc.function.arguments,
                }
                for tc in choice.message.tool_calls
            ]

        return result

    async def stream(
        self,
        messages: Sequence[Message],
        *,
        model: str,
        temperature: float = 0.7,
        max_tokens: int = 1024,
        **kwargs: Any,
    ) -> AsyncIterator[str]:
        """Yield the text of :meth:`stream_full`."""
        async with aclosing(
            self.stream_full(
                messages,
                model=model,
                temperature=temperature,
                max_tokens=max_tokens,
                **kwargs,
            )
        ) as chunks:
            async for chunk in chunks:
                if chunk.content:
                    yield chunk.content

    async def stream_full(
        self,
        messages: Sequence[Message],
        *,
        model: str,
        temperature: float = 0.7,
        max_tokens: int = 1024,
        **kwargs: Any,
    ) -> AsyncIterator[StreamChunk]:
        """Yield StreamChunks with content, tool_calls, finish_reason and usage."""
        import litellm

        call_kwargs = self._call_kwargs(
            messages,
            model=model,
            temperature=temperature,
            max_tokens=max_tokens,
            **kwargs,
        )
        call_kwargs["stream"] = True
        call_kwargs.setdefault("stream_options", {"include_usage": True})
        ended = False

        # ``acompletion`` + ``async for``: the sync ``litellm.completion`` used
        # before made a blocking network call (and blocking per-chunk reads)
        # inside this ``async def``, stalling the whole event loop between
        # tokens — the same bug the httpx engines' streaming paths had.
        async with aclosing(await litellm.acompletion(**call_kwargs)) as chunks:
            async for chunk in chunks:
                # The usage arrives in a last chunk that has no choices. LiteLLM
                # may leave the attribute out of the other chunks.
                usage = getattr(chunk, "usage", None)
                choice = chunk.choices[0] if chunk.choices else None
                delta = choice.delta if choice else None
                content = delta.content if delta else None
                tool_calls = tool_call_deltas(delta.tool_calls) if delta else None
                finish = choice.finish_reason if choice else None
                ended = ended or bool(finish)
                if content or tool_calls or finish or usage:
                    yield StreamChunk(
                        content=content,
                        tool_calls=tool_calls,
                        finish_reason=normalize_finish_reason(finish)
                        if finish
                        else None,
                        usage={
                            "prompt_tokens": usage.prompt_tokens,
                            "completion_tokens": usage.completion_tokens,
                            "total_tokens": usage.total_tokens,
                        }
                        if usage
                        else None,
                    )
        require_stream_end(ended, "LiteLLM")

    def list_models(self) -> list[str]:
        if self._default_model:
            return [self._default_model]
        return []

    def health(self) -> bool:
        try:
            import litellm  # noqa: F401

            return True
        except ImportError:
            return False


__all__ = ["LiteLLMEngine"]

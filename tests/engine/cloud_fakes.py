"""Async stand-ins for the provider SDKs, shared by the cloud streaming tests."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock


class AsyncStream:
    """A provider's stream: iterable, a context manager, and closable."""

    def __init__(self, items: Iterable[Any], final_message: Any = None) -> None:
        self._items = items
        self._final_message = final_message
        self.closed = False

    async def __aiter__(self):
        for item in self._items:
            yield item

    async def __aenter__(self) -> AsyncStream:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        self.closed = True

    async def get_final_message(self) -> Any:
        if self._final_message is None:
            raise RuntimeError("the stream has no message")
        return self._final_message


def async_stream(items: Iterable[Any]) -> AsyncMock:
    """An SDK method that answers with a stream of *items*."""
    return AsyncMock(return_value=AsyncStream(items))


def chat_chunk(
    content: str | None = None,
    *,
    tool_calls: list[Any] | None = None,
    finish_reason: str | None = None,
    usage: Any = None,
) -> SimpleNamespace:
    """A chunk of an OpenAI chat completion stream."""
    return SimpleNamespace(
        choices=[
            SimpleNamespace(
                delta=SimpleNamespace(content=content, tool_calls=tool_calls),
                finish_reason=finish_reason,
            )
        ],
        usage=usage,
    )


def usage_chunk(prompt_tokens: int, completion_tokens: int) -> SimpleNamespace:
    """The last chunk of a stream that was asked for its usage."""
    return SimpleNamespace(
        choices=[],
        usage=SimpleNamespace(
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=prompt_tokens + completion_tokens,
        ),
    )


def async_chat_client(create: Callable[..., Iterable[Any]]) -> SimpleNamespace:
    """An ``AsyncOpenAI`` whose ``create`` streams what *create* returns."""

    async def _create(**kwargs: Any) -> AsyncStream:
        return AsyncStream(create(**kwargs))

    return SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=_create))
    )


def use_async_client(engine: Any, provider: str, client: Any) -> None:
    """Make *engine* stream from *client* for *provider*."""
    engine._async_clients.register(provider, lambda: client)

"""Shared base for OpenAI-compatible ``/v1/`` engines."""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator, Sequence
from contextlib import aclosing
from typing import Any

import httpx

from alp.core.types import Message
from alp.engine._base import (
    EngineConnectionError,
    EngineContextLengthError,
    InferenceEngine,
    estimate_prompt_tokens,
    json_object_or_raise,
    looks_like_context_length_error,
    messages_to_dicts,
    normalize_finish_reason,
)
from alp.engine._http_async import (
    STREAM_TRANSPORT_ERRORS,
    AsyncHTTPEngineMixin,
)
from alp.engine._stubs import ModelListUnavailable, StreamChunk
from alp.intelligence.model_catalog import resolve_model_id_for_engine

logger = logging.getLogger(__name__)


class _OpenAICompatibleEngine(AsyncHTTPEngineMixin, InferenceEngine):
    """Base for engines that serve the OpenAI ``/v1/chat/completions`` API."""

    # vLLM/SGLang report context-window overflows in 400 bodies; the shared
    # ``_raise_stream_http_error`` types those as ``EngineContextLengthError``.
    _stream_400_signals_context_length = True

    engine_id: str = ""
    _default_host: str = "http://localhost:8000"
    _api_prefix: str = "/v1"
    # The server's own name for the ``repetition_penalty`` option.
    _repetition_penalty_key: str = "repetition_penalty"

    def __init__(
        self,
        host: str | None = None,
        *,
        api_key: str | None = None,
        timeout: float = 600.0,
    ) -> None:
        import os

        # Sanitize the engine id for env-var lookup ("openai-compat" ->
        # "OPENAI_COMPAT_..."); shells cannot set hyphenated variable names.
        env_prefix = self.engine_id.upper().replace("-", "_")
        self._host = (
            host or os.environ.get(f"{env_prefix}_HOST") or self._default_host
        ).rstrip("/")
        # Bearer auth for endpoints started with e.g. ``vllm serve --api-key``.
        # Setting it on the client covers generate/stream/stream_full/
        # list_models/health alike; ``None`` keeps requests header-free.
        self._api_key = api_key or os.environ.get(f"{env_prefix}_API_KEY") or None
        headers = (
            {"Authorization": f"Bearer {self._api_key}"} if self._api_key else None
        )
        # Used by the shared async streaming plumbing (AsyncHTTPEngineMixin) so
        # the bounded request timeout is applied to streaming reads, not just
        # the synchronous methods (a wedged token read fails at ``timeout``
        # rather than hanging the caller for the httpx default).
        self._timeout = timeout
        self._headers = headers
        # Injection seam for tests: an ``httpx.MockTransport`` swapped in here lets
        # the async stream path be exercised with a mocked transport and no real
        # server. ``None`` in production so httpx uses its default networking.
        self._async_transport: httpx.AsyncBaseTransport | None = None
        self._client = httpx.Client(
            base_url=self._host, timeout=timeout, headers=headers
        )

    # -- InferenceEngine interface ------------------------------------------

    def _resolve_model_id(self, model: str) -> str:
        return resolve_model_id_for_engine(model, self.engine_id)

    def _payload(
        self,
        messages: Sequence[Message],
        *,
        model: str,
        temperature: float,
        max_tokens: int,
        stream: bool,
        **kwargs: Any,
    ) -> dict[str, Any]:
        """The chat completion request, with options that have a value."""
        payload: dict[str, Any] = {
            "model": self._resolve_model_id(model),
            "messages": messages_to_dicts(messages),
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": stream,
            **{key: value for key, value in kwargs.items() if value is not None},
        }
        if "repetition_penalty" in payload:
            penalty = payload.pop("repetition_penalty")
            payload[self._repetition_penalty_key] = penalty
        # Default to tool_choice=auto when tools are provided
        if "tools" in payload and "tool_choice" not in payload:
            payload["tool_choice"] = "auto"
        return payload

    def generate(
        self,
        messages: Sequence[Message],
        *,
        model: str,
        temperature: float = 0.7,
        max_tokens: int = 1024,
        **kwargs: Any,
    ) -> dict[str, Any]:
        payload = self._payload(
            messages,
            model=model,
            temperature=temperature,
            max_tokens=max_tokens,
            stream=False,
            **kwargs,
        )
        try:
            url = f"{self._api_prefix}/chat/completions"
            resp = self._client.post(url, json=payload)
            if resp.status_code == 400 and "tools" in payload:
                payload.pop("tools", None)
                payload.pop("tool_choice", None)
                resp = self._client.post(url, json=payload)
            resp.raise_for_status()
        except (httpx.ConnectError, httpx.TimeoutException) as exc:
            raise EngineConnectionError(
                f"{self.engine_id} engine not reachable at {self._host}"
            ) from exc
        except httpx.HTTPStatusError as exc:
            error_detail = exc.response.text.strip()
            if exc.response.status_code == 404:
                detail_suffix = (
                    f" Response body: {error_detail}" if error_detail else ""
                )
                raise EngineConnectionError(
                    f"{self.engine_id} engine at {self._host} returned 404 for "
                    f"{self._api_prefix}/chat/completions. Make sure this port "
                    "is running an OpenAI-compatible chat server, not another "
                    f"local web service.{detail_suffix}"
                ) from exc
            detail_suffix = f": {error_detail}" if error_detail else ""
            raise EngineConnectionError(
                f"{self.engine_id} engine at {self._host} returned HTTP "
                f"{exc.response.status_code}{detail_suffix}"
            ) from exc
        data = json_object_or_raise(resp, f"{self.engine_id} engine at {self._host}")
        # Some servers send ``null`` for the parts they leave empty.
        usage = data.get("usage") or {}
        choices = data.get("choices") or []
        if not choices:
            return {
                "content": "",
                "usage": usage,
                "model": data.get("model", model),
                "finish_reason": "error",
            }
        choice = choices[0]
        message = choice.get("message") or {}
        # Ensure prompt_tokens reflects the full prompt size (including
        # system prompt and all conversation history).
        # OpenAI-compat APIs (vLLM, SGLang) report full counts — KV
        # caching is transparent, so evaluated == full.
        reported_prompt = usage.get("prompt_tokens") or 0
        estimated_prompt = estimate_prompt_tokens(messages)
        prompt_tokens = max(reported_prompt, estimated_prompt)
        completion_tokens = usage.get("completion_tokens") or 0
        result: dict[str, Any] = {
            "content": message.get("content") or "",
            "usage": {
                "prompt_tokens": prompt_tokens,
                "prompt_tokens_evaluated": reported_prompt or prompt_tokens,
                "completion_tokens": completion_tokens,
                "total_tokens": prompt_tokens + completion_tokens,
            },
            "model": data.get("model", model),
            "finish_reason": normalize_finish_reason(choice.get("finish_reason")),
        }
        # Extract tool calls if present
        raw_tool_calls = message.get("tool_calls")
        if raw_tool_calls:
            result["tool_calls"] = [
                {
                    "id": tc.get("id", ""),
                    "name": tc.get("function", {}).get("name", ""),
                    "arguments": tc.get("function", {}).get("arguments", "{}"),
                }
                for tc in raw_tool_calls
            ]
        return result

    async def _stream_chunks(
        self, payload: dict[str, Any]
    ) -> AsyncIterator[dict[str, Any]]:
        """Send *payload* and yield the decoded chunks of the answer."""
        url = f"{self._api_prefix}/chat/completions"
        try:
            # ASYNC streaming: ``httpx.AsyncClient`` + ``aiter_lines`` never
            # blocks the event loop between tokens (the previous SYNC
            # ``httpx.Client`` + ``iter_lines`` inside this ``async def`` blocked
            # the single uvicorn worker on every inter-token wait, serializing all
            # concurrent chats and letting one wedged read freeze the whole API).
            # The shared client keeps pooled connections across turns.
            client = self._get_async_client()
            answered = False
            while not answered:
                async with client.stream("POST", url, json=payload) as resp:
                    # ``not is_success`` covers 3xx as well as 4xx/5xx. With
                    # ``follow_redirects`` off (the default) an unexpected redirect
                    # would otherwise fall through to ``aiter_lines`` and surface
                    # as a silent EMPTY stream instead of a clean engine error.
                    if not resp.is_success:
                        # Load the (short) error body before touching ``.text``:
                        # a streaming response is otherwise unread.
                        await resp.aread()
                        if self._drop_unsupported(payload, resp):
                            continue
                        self._raise_stream_http_error(resp.status_code, resp.text)
                    async for line in resp.aiter_lines():
                        if not line.startswith("data:"):
                            continue
                        answered = True
                        data_str = line[len("data:") :].strip()
                        if data_str == "[DONE]":
                            break
                        try:
                            chunk = json.loads(data_str)
                        except json.JSONDecodeError:
                            continue
                        yield chunk
                    if not answered:
                        # A web page, say, would also be a silent EMPTY stream.
                        raise EngineConnectionError(
                            f"{self.engine_id} engine at {self._host} did not answer "
                            "with an event stream. Make sure the address belongs to "
                            "the model server."
                        )
        except STREAM_TRANSPORT_ERRORS as exc:
            # A wedged upstream read trips ``timeout`` (ReadTimeout) and is mapped
            # here, so the request fails cleanly at the configured bound instead
            # of hanging indefinitely (see STREAM_TRANSPORT_ERRORS for why the
            # set is exactly this narrow).
            raise EngineConnectionError(
                f"{self.engine_id} engine not reachable at {self._host}"
            ) from exc

    @staticmethod
    def _drop_unsupported(payload: dict[str, Any], resp: httpx.Response) -> bool:
        """Remove what the server refused from *payload*, if anything can go.

        Servers without tool support refuse the tools, as in ``generate``, and
        older ones refuse ``stream_options``. The usage goes first, unless the
        error is about tools: an answer needs them more.
        """
        if resp.status_code not in (400, 422) or looks_like_context_length_error(
            resp.text
        ):
            return False
        about_tools = "tools" in payload and "tool" in resp.text.lower()
        if not about_tools and payload.pop("stream_options", None) is not None:
            return True
        if resp.status_code == 400 and "tools" in payload:
            payload.pop("tools")
            payload.pop("tool_choice", None)
            return True
        return payload.pop("stream_options", None) is not None

    async def stream(
        self,
        messages: Sequence[Message],
        *,
        model: str,
        temperature: float = 0.7,
        max_tokens: int = 1024,
        **kwargs: Any,
    ) -> AsyncIterator[str]:
        payload = self._payload(
            messages,
            model=model,
            temperature=temperature,
            max_tokens=max_tokens,
            stream=True,
            **kwargs,
        )
        async with aclosing(self._stream_chunks(payload)) as chunks:
            async for chunk in chunks:
                # The final chunk may carry ``"choices": []`` (usage-only
                # chunk, as sent by OpenAI-style gateways).
                choice = (chunk.get("choices") or [{}])[0]
                content = (choice.get("delta") or {}).get("content")
                if content:
                    yield content

    async def stream_full(
        self,
        messages: Sequence[Message],
        *,
        model: str,
        temperature: float = 0.7,
        max_tokens: int = 1024,
        **kwargs: Any,
    ) -> AsyncIterator[StreamChunk]:
        """Yield StreamChunks with content, tool_calls, and finish_reason."""
        payload = self._payload(
            messages,
            model=model,
            temperature=temperature,
            max_tokens=max_tokens,
            stream=True,
            **kwargs,
        )
        # Servers report the token usage of a stream only when asked.
        payload.setdefault("stream_options", {"include_usage": True})
        async with aclosing(self._stream_chunks(payload)) as chunks:
            async for chunk in chunks:
                # The final chunk may carry ``"choices": []`` with only
                # ``usage``; keep the usage instead of raising IndexError.
                choice = (chunk.get("choices") or [{}])[0]
                delta = choice.get("delta") or {}
                finish = choice.get("finish_reason")
                content = delta.get("content")
                tool_calls = delta.get("tool_calls")
                usage = chunk.get("usage")

                if content or tool_calls or finish or usage:
                    yield StreamChunk(
                        content=content,
                        tool_calls=tool_calls,
                        finish_reason=normalize_finish_reason(finish)
                        if finish
                        else None,
                        usage=usage,
                    )

    def list_models(self) -> list[str]:
        try:
            resp = self._client.get(f"{self._api_prefix}/models")
            resp.raise_for_status()
            data = json_object_or_raise(
                resp, f"{self.engine_id} engine at {self._host}"
            )
        except (httpx.HTTPError, EngineConnectionError) as exc:
            logger.warning(
                "Failed to list models from %s at %s: %s",
                self.engine_id,
                self._host,
                exc,
            )
            return ModelListUnavailable()
        return [m["id"] for m in data.get("data") or []]

    def health(self) -> bool:
        try:
            resp = self._client.get(f"{self._api_prefix}/models", timeout=2.0)
            return resp.status_code == 200
        except Exception as exc:
            logger.debug(
                "%s health check failed at %s: %s",
                self.engine_id,
                self._host,
                exc,
            )
            return False

    def close(self) -> None:
        self._client.close()
        self._close_async_client()


# ``EngineContextLengthError`` moved to ``alp.engine._base``; re-exported
# here for callers/tests that import it from this module.
__all__ = ["_OpenAICompatibleEngine", "EngineContextLengthError"]

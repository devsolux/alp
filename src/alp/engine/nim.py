"""NVIDIA NIM inference engine — self-hosted inference microservices."""

from __future__ import annotations

import json
import logging
import os
from collections.abc import AsyncIterator, Sequence
from contextlib import aclosing
from typing import Any

import httpx

from alp.core._network import endpoint_is_local_network
from alp.core.registry import EngineRegistry
from alp.core.types import Message
from alp.engine._base import (
    EngineConnectionError,
    InferenceEngine,
    estimate_prompt_tokens,
    json_object_or_raise,
    messages_to_dicts,
    normalize_finish_reason,
)
from alp.engine._stubs import ModelListUnavailable, StreamChunk

logger = logging.getLogger(__name__)


def _host_is_local(host: str) -> bool:
    """Return True when *host* points at this machine or the local network."""
    return endpoint_is_local_network(host)


@EngineRegistry.register("nim")
class NIMEngine(InferenceEngine):
    """NVIDIA NIM inference engine.

    Supports local and remote NIM deployments with OpenAI-compatible API.
    NVIDIA-hosted endpoints need NIM_API_KEY. Without it the engine sends them
    nothing, not even a health check. A self-hosted NIM needs no key.
    """

    engine_id = "nim"
    _default_host = "https://integrate.api.nvidia.com"
    _api_prefix = "/v1"
    # Conservative class-level default: an unconfigured NIM talks to NVIDIA's
    # hosted endpoint. Engine fallback uses this flag to prefer the same
    # boundary, and without it a healthy local Ollama lost
    # to a remote API whenever the preferred engine was unavailable. The
    # instance value below reflects the host actually in use, so a self-hosted
    # NIM is still recognised as local.
    is_cloud = True

    def __init__(self, host: str | None = None, *, timeout: float = 600.0) -> None:
        env_host = os.environ.get("NIM_HOST")
        self._host = (host or env_host or self._default_host).rstrip("/")
        self.is_cloud = not _host_is_local(self._host)

        api_key = os.environ.get("NIM_API_KEY", "")
        self._api_key = api_key if api_key else None
        # NVIDIA lists its hosted models without a key, so asking it would make
        # a provider nobody set up look ready, and prompts would go there.
        hostname = httpx.URL(self._host).host
        self._key_missing = self._api_key is None and hostname.endswith(
            ".api.nvidia.com"
        )

        headers = {}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"

        self._timeout = timeout
        self._client = httpx.Client(
            base_url=self._host,
            timeout=timeout,
            headers=headers,
        )

    def _require_key(self) -> None:
        """Raise before a request that NVIDIA would refuse without a key."""
        if self._key_missing:
            raise EngineConnectionError(
                f"NIM engine at {self._host} needs a key. Set NIM_API_KEY, or "
                "NIM_HOST to the address of your own NIM."
            )

    def _get_headers(self) -> dict[str, str]:
        """Get headers for requests, including auth if configured."""
        headers = {}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        return headers

    def generate(
        self,
        messages: Sequence[Message],
        *,
        model: str,
        temperature: float = 0.7,
        max_tokens: int = 1024,
        **kwargs: Any,
    ) -> dict[str, Any]:
        self._require_key()
        payload: dict[str, Any] = {
            "model": model,
            "messages": messages_to_dicts(messages),
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": False,
            **{key: value for key, value in kwargs.items() if value is not None},
        }
        if "tools" in payload and "tool_choice" not in payload:
            payload["tool_choice"] = "auto"
        try:
            url = f"{self._api_prefix}/chat/completions"
            resp = self._client.post(url, json=payload, headers=self._get_headers())
            resp.raise_for_status()
        except (httpx.ConnectError, httpx.TimeoutException) as exc:
            raise EngineConnectionError(
                f"NIM engine not reachable at {self._host}"
            ) from exc
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code in (502, 503, 504):
                raise EngineConnectionError(
                    f"NIM engine at {self._host} returned {exc.response.status_code}"
                ) from exc
            raise
        data = json_object_or_raise(resp, f"NIM engine at {self._host}")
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
        self._require_key()
        url = f"{self._api_prefix}/chat/completions"
        try:
            async with httpx.AsyncClient(
                base_url=self._host,
                timeout=self._timeout,
                headers=self._get_headers(),
            ) as client:
                answered = False
                while not answered:
                    async with client.stream("POST", url, json=payload) as resp:
                        if resp.status_code in (400, 422):
                            await resp.aread()
                            # An older NIM may not know the option. Anything the
                            # caller asked for is never taken out.
                            if (
                                "stream_options" in payload
                                and "stream_options" in resp.text
                            ):
                                del payload["stream_options"]
                                continue
                        resp.raise_for_status()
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
                            raise EngineConnectionError(
                                f"NIM engine at {self._host} did not answer with an "
                                "event stream. Make sure the address belongs to the "
                                "model server."
                            )
        except (httpx.ConnectError, httpx.TimeoutException) as exc:
            raise EngineConnectionError(
                f"NIM engine not reachable at {self._host}"
            ) from exc
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code in (502, 503, 504):
                raise EngineConnectionError(
                    f"NIM engine at {self._host} returned {exc.response.status_code}"
                ) from exc
            raise

    async def stream(
        self,
        messages: Sequence[Message],
        *,
        model: str,
        temperature: float = 0.7,
        max_tokens: int = 1024,
        **kwargs: Any,
    ) -> AsyncIterator[str]:
        payload: dict[str, Any] = {
            "model": model,
            "messages": messages_to_dicts(messages),
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": True,
            **{key: value for key, value in kwargs.items() if value is not None},
        }
        if "tools" in payload and "tool_choice" not in payload:
            payload["tool_choice"] = "auto"
        async with aclosing(self._stream_chunks(payload)) as chunks:
            async for chunk in chunks:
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
        payload: dict[str, Any] = {
            "model": model,
            "messages": messages_to_dicts(messages),
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": True,
            # The token usage of a stream is reported only when asked for.
            "stream_options": {"include_usage": True},
            **{key: value for key, value in kwargs.items() if value is not None},
        }
        if "tools" in payload and "tool_choice" not in payload:
            payload["tool_choice"] = "auto"
        async with aclosing(self._stream_chunks(payload)) as chunks:
            async for chunk in chunks:
                # The usage arrives in a last chunk that has no choices.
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
        if self._key_missing:
            return ModelListUnavailable()
        try:
            resp = self._client.get(
                f"{self._api_prefix}/models",
                headers=self._get_headers(),
            )
            resp.raise_for_status()
            data = json_object_or_raise(resp, f"NIM engine at {self._host}")
        except (httpx.HTTPError, EngineConnectionError) as exc:
            logger.warning("Failed to list models from NIM at %s: %s", self._host, exc)
            return ModelListUnavailable()
        return [m["id"] for m in data.get("data") or []]

    def health(self) -> bool:
        if self._key_missing:
            return False
        try:
            resp = self._client.get(
                f"{self._api_prefix}/health/ready",
                timeout=2.0,
                headers=self._get_headers(),
            )
            if resp.status_code == 200:
                return True
        except Exception:
            pass
        try:
            resp = self._client.get(
                f"{self._api_prefix}/models",
                timeout=2.0,
                headers=self._get_headers(),
            )
            return resp.status_code == 200
        except Exception as exc:
            logger.debug("NIM health check failed at %s: %s", self._host, exc)
            return False

    def close(self) -> None:
        self._client.close()

    def __repr__(self) -> str:
        return f"NIMEngine(host={self._host})"

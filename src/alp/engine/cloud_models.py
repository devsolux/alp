"""Cloud provider model lists: live from each provider, built-in as a fallback.

A provider's list is read from its own models endpoint with the key the person
configured, and kept for ten minutes. Only chat models the cloud engine routes
to that provider are kept, with the engine's routing prefix (``openrouter/``,
``atlascloud/``). Without a key, or when the provider cannot be reached or
answers with something that is not a model list, the built-in list from
:mod:`alp.engine.cloud` stands in. Any other id still works when typed by hand.

Requests go only to each provider's fixed API host, never follow a redirect,
and never send a key to a host other than its own provider's. OpenRouter's
list is public, so it is read without the key.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

import httpx

from alp.engine.cloud import (
    _ANTHROPIC_MODELS,
    _ATLASCLOUD_POPULAR,
    _DEEPSEEK_MODELS,
    _GOOGLE_MODELS,
    _MINIMAX_MODELS,
    _OPENAI_MODELS,
    _OPENROUTER_POPULAR,
    _is_anthropic_model,
    _is_atlascloud_model,
    _is_codex_model,
    _is_deepseek_model,
    _is_google_model,
    _is_minimax_model,
    _is_openai_model,
    _is_openrouter_model,
)

logger = logging.getLogger(__name__)

ListFormat = Literal["openai", "gemini"]
ModelSource = Literal["live", "builtin"]

#: How long a live list is reused before the provider is asked again.
CACHE_SECONDS = 600.0
#: A refresh the person asks for reuses a list younger than this.
MIN_REFRESH_SECONDS = 30.0
#: Per-request time limit.
REQUEST_TIMEOUT_SECONDS = 10.0
#: The largest list read. OpenRouter's is about 1 MB.
MAX_RESPONSE_BYTES = 4 * 1024 * 1024
#: The most models returned per provider. OpenRouter lists about 500.
MAX_MODELS = 1000
#: Longest model id kept, as the desktop shell allows.
MAX_MODEL_ID_LEN = 256

# Words in a model id that mark it as something other than a chat model.
_EMBEDDING_MARKERS = ("embed", "rerank", "minilm", "bge-", "bge_", "e5-", "e5_")
_NON_CHAT_MARKERS = (
    "tts",
    "whisper",
    "transcribe",
    "speech",
    "audio",
    "realtime",
    "dall-e",
    "image",
    "imagen",
    "veo",
    "moderation",
    "aqa",
)


@dataclass(frozen=True)
class CloudProviderSpec:
    """Where a provider lists its models and how to ask."""

    id: str
    name: str
    #: Environment variables that hold the key, first match wins.
    key_env: tuple[str, ...]
    models_url: str
    list_format: ListFormat
    builtin_models: tuple[str, ...]
    #: The routing prefix the cloud engine puts before this provider's ids.
    model_prefix: str = ""
    #: The header that carries the key; ``None`` means ``Authorization: Bearer``.
    key_header: str | None = None
    extra_headers: tuple[tuple[str, str], ...] = ()
    #: ``False`` for a public list, which is read without the key.
    send_key: bool = True


# Same providers, addresses and key names as CLOUD_PROVIDERS in
# frontend/src-tauri/src/lib.rs, so setup and the server agree.
PROVIDERS: tuple[CloudProviderSpec, ...] = (
    CloudProviderSpec(
        id="anthropic",
        name="Anthropic",
        key_env=("ANTHROPIC_API_KEY",),
        models_url="https://api.anthropic.com/v1/models?limit=1000",
        list_format="openai",
        builtin_models=tuple(_ANTHROPIC_MODELS),
        key_header="x-api-key",
        extra_headers=(("anthropic-version", "2023-06-01"),),
    ),
    CloudProviderSpec(
        id="openai",
        name="OpenAI",
        key_env=("OPENAI_API_KEY",),
        models_url="https://api.openai.com/v1/models",
        list_format="openai",
        builtin_models=tuple(_OPENAI_MODELS),
    ),
    CloudProviderSpec(
        id="google",
        name="Google Gemini",
        key_env=("GEMINI_API_KEY", "GOOGLE_API_KEY"),
        models_url="https://generativelanguage.googleapis.com/v1beta/models?pageSize=1000",
        list_format="gemini",
        builtin_models=tuple(_GOOGLE_MODELS),
        key_header="x-goog-api-key",
    ),
    CloudProviderSpec(
        id="openrouter",
        name="OpenRouter",
        key_env=("OPENROUTER_API_KEY",),
        models_url="https://openrouter.ai/api/v1/models",
        list_format="openai",
        builtin_models=tuple(_OPENROUTER_POPULAR),
        model_prefix="openrouter/",
        send_key=False,
    ),
    CloudProviderSpec(
        id="deepseek",
        name="DeepSeek",
        key_env=("DEEPSEEK_API_KEY",),
        models_url="https://api.deepseek.com/models",
        list_format="openai",
        builtin_models=tuple(_DEEPSEEK_MODELS),
    ),
    CloudProviderSpec(
        id="minimax",
        name="MiniMax",
        key_env=("MINIMAX_API_KEY",),
        models_url="https://api.minimax.io/v1/models",
        list_format="openai",
        builtin_models=tuple(_MINIMAX_MODELS),
    ),
    CloudProviderSpec(
        id="atlascloud",
        name="Atlas Cloud",
        key_env=("ATLASCLOUD_API_KEY",),
        models_url="https://api.atlascloud.ai/v1/models",
        list_format="openai",
        builtin_models=tuple(_ATLASCLOUD_POPULAR),
        model_prefix="atlascloud/",
    ),
)


def provider_spec(provider_id: str) -> CloudProviderSpec | None:
    return next((spec for spec in PROVIDERS if spec.id == provider_id), None)


def provider_for_model(model: str) -> str | None:
    """The provider the cloud engine sends *model* to, in the order of
    ``CloudEngine._client_for_model``, or ``None`` for one it would decline."""
    if _is_codex_model(model):
        return None
    if _is_openrouter_model(model):
        return "openrouter"
    if _is_atlascloud_model(model):
        return "atlascloud"
    if _is_minimax_model(model):
        return "minimax"
    if _is_deepseek_model(model):
        return "deepseek"
    if _is_anthropic_model(model):
        return "anthropic"
    if _is_google_model(model):
        return "google"
    if _is_openai_model(model):
        return "openai"
    return None


def is_cloud_model(model: str) -> bool:
    """Whether the cloud engine, Codex included, would serve *model*."""
    return _is_codex_model(model) or provider_for_model(model) is not None


def looks_non_chat(model: str) -> bool:
    """Whether the id names an embedding, speech, image, video or moderation model."""
    name = model.lower()
    return any(marker in name for marker in (*_EMBEDDING_MARKERS, *_NON_CHAT_MARKERS))


def _valid_id(value: object) -> bool:
    return (
        isinstance(value, str)
        and 0 < len(value) <= MAX_MODEL_ID_LEN
        and not value.startswith("-")
        and all(33 <= ord(ch) <= 126 for ch in value)
    )


def parse_model_ids(body: Any, list_format: ListFormat) -> list[str] | None:
    """The ids in a model list, or ``None`` when *body* is not one.

    ``openai``: ``{"data": [{"id": ...}]}``; entries whose
    ``architecture.output_modalities`` (OpenRouter) leave out text are dropped.
    ``gemini``: ``{"models": [{"name": "models/..."}]}``, text generators only,
    without the ``models/`` prefix.
    """
    if not isinstance(body, dict):
        return None
    if list_format == "gemini":
        entries = body.get("models")
        if not isinstance(entries, list):
            return None
        ids = []
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            methods = entry.get("supportedGenerationMethods")
            if isinstance(methods, list) and "generateContent" not in methods:
                continue
            name = entry.get("name")
            if isinstance(name, str):
                ids.append(name.removeprefix("models/"))
        return [i for i in ids if _valid_id(i)]
    entries = body.get("data")
    if not isinstance(entries, list):
        return None
    ids = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        outputs = (entry.get("architecture") or {}).get("output_modalities")
        if isinstance(outputs, list) and "text" not in outputs:
            continue
        model_id = entry.get("id")
        if _valid_id(model_id):
            ids.append(model_id)
    return ids


def chat_models(spec: CloudProviderSpec, ids: Sequence[str]) -> list[str]:
    """*ids* as the cloud engine names them: prefixed, routed to *spec*, chat
    models only, without duplicates, at most :data:`MAX_MODELS`."""
    models: list[str] = []
    seen: set[str] = set()
    for raw in ids:
        model = (
            raw
            if not spec.model_prefix or raw.startswith(spec.model_prefix)
            else f"{spec.model_prefix}{raw}"
        )
        if model in seen or looks_non_chat(model):
            continue
        if provider_for_model(model) != spec.id:
            continue
        seen.add(model)
        models.append(model)
        if len(models) == MAX_MODELS:
            break
    return models


def order_models(live: Sequence[str], builtin: Sequence[str]) -> list[str]:
    """The live list with the built-in picks it still has first, in the
    built-in order, then the rest in the provider's own order. A built-in id
    the provider no longer lists is left out."""
    available = set(live)
    first = [model for model in builtin if model in available]
    chosen = set(first)
    return first + [model for model in live if model not in chosen]


def configured_key(spec: CloudProviderSpec, env: Mapping[str, str]) -> str | None:
    for name in spec.key_env:
        value = (env.get(name) or "").strip()
        if value:
            return value
    return None


@dataclass(frozen=True)
class ProviderModels:
    """One provider's models, as the model picker shows them."""

    id: str
    name: str
    key_configured: bool
    source: ModelSource
    models: list[str]

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "key_configured": self.key_configured,
            "source": self.source,
            "models": list(self.models),
        }


class CloudModelCatalog:
    """Live model lists per provider and key, cached for :data:`CACHE_SECONDS`."""

    def __init__(
        self,
        *,
        cache_seconds: float = CACHE_SECONDS,
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Any = time.monotonic,
    ) -> None:
        self._cache_seconds = cache_seconds
        self._transport = transport
        self._clock = clock
        # (provider id, key digest) -> (fetched at, models). A digest, not the
        # key, so the cache never holds a second copy of a secret.
        self._cache: dict[tuple[str, str], tuple[float, list[str]]] = {}
        self._locks: dict[tuple[str, str], asyncio.Lock] = {}

    @staticmethod
    def _cache_key(spec: CloudProviderSpec, api_key: str) -> tuple[str, str]:
        return spec.id, hashlib.sha256(api_key.encode()).hexdigest()

    async def _fetch(self, spec: CloudProviderSpec, api_key: str) -> list[str] | None:
        headers = dict(spec.extra_headers)
        if spec.send_key:
            if spec.key_header:
                headers[spec.key_header] = api_key
            else:
                headers["Authorization"] = f"Bearer {api_key}"
        try:
            async with (
                httpx.AsyncClient(
                    timeout=REQUEST_TIMEOUT_SECONDS,
                    follow_redirects=False,
                    transport=self._transport,
                ) as client,
                client.stream("GET", spec.models_url, headers=headers) as resp,
            ):
                if resp.status_code != 200:
                    logger.info(
                        "%s model list answered HTTP %s; using the built-in list",
                        spec.name,
                        resp.status_code,
                    )
                    return None
                body = bytearray()
                async for chunk in resp.aiter_bytes():
                    body.extend(chunk)
                    if len(body) > MAX_RESPONSE_BYTES:
                        logger.info("%s model list is too large", spec.name)
                        return None
        except httpx.HTTPError as exc:
            logger.info(
                "%s model list unavailable (%s); using the built-in list",
                spec.name,
                type(exc).__name__,
            )
            return None
        try:
            parsed = json.loads(bytes(body))
        except ValueError:
            return None
        ids = parse_model_ids(parsed, spec.list_format)
        if ids is None:
            return None
        return chat_models(spec, ids)

    async def provider_models(
        self,
        spec: CloudProviderSpec,
        api_key: str | None,
        *,
        refresh: bool = False,
    ) -> ProviderModels:
        """*spec*'s models: live when *api_key* is set and the provider
        answers with a non-empty list, else the built-in list."""
        builtin = list(spec.builtin_models)
        if not api_key:
            return ProviderModels(spec.id, spec.name, False, "builtin", builtin)
        key = self._cache_key(spec, api_key)
        lock = self._locks.setdefault(key, asyncio.Lock())
        async with lock:
            now = self._clock()
            cached = self._cache.get(key)
            max_age = MIN_REFRESH_SECONDS if refresh else self._cache_seconds
            if cached is not None and now - cached[0] < max_age:
                live = cached[1]
            else:
                fetched = await self._fetch(spec, api_key)
                live = fetched or []
                if fetched:
                    self._cache[key] = (now, fetched)
                elif cached is not None:
                    live = cached[1]
        if not live:
            return ProviderModels(spec.id, spec.name, True, "builtin", builtin)
        return ProviderModels(
            spec.id, spec.name, True, "live", order_models(live, builtin)
        )

    async def all_providers(
        self,
        env: Mapping[str, str] | None = None,
        *,
        refresh: bool = False,
    ) -> list[ProviderModels]:
        """Every provider's models, asked in parallel."""
        source = os.environ if env is None else env
        return list(
            await asyncio.gather(
                *(
                    self.provider_models(
                        spec, configured_key(spec, source), refresh=refresh
                    )
                    for spec in PROVIDERS
                )
            )
        )


__all__ = [
    "PROVIDERS",
    "CloudModelCatalog",
    "CloudProviderSpec",
    "ProviderModels",
    "chat_models",
    "is_cloud_model",
    "looks_non_chat",
    "order_models",
    "parse_model_ids",
    "provider_for_model",
    "provider_spec",
]

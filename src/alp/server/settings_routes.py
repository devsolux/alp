"""Settings the web UI and the desktop app manage.

* ``GET /v1/settings`` and ``PATCH /v1/settings`` read and change the editable
  keys. A change is validated, written to ``config.toml`` (comments kept, file
  replaced atomically) and applied to the running server.
* ``/v1/settings/embeddings`` reports the embedding model, whether Ollama has
  it, the embedding models it could use instead and how much of the knowledge
  store the current model has embedded. ``…/reindex`` re-embeds the rest.
* ``/v1/settings/speech`` lists speech-to-text and text-to-speech engines,
  Whisper models and voices.

Only the keys in :data:`EDITABLE_SETTINGS` can be changed here; everything
else stays a ``config.toml`` or ``alp config set`` matter.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import math
import os
import re
import time
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from alp.speech.catalog import (
    STATIC_VOICE_ENGINES,
    STT_ENGINE_ORDER,
    STT_ENGINES,
    TTS_ENGINE_ORDER,
    TTS_ENGINES,
    WHISPER_MODEL_NAMES,
    WHISPER_MODELS,
    SpeechEngine,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/v1/settings", tags=["settings"])


# ---------------------------------------------------------------------------
# Editable keys
# ---------------------------------------------------------------------------

Parser = Callable[[Any], Any]

# Ollama model names: ``name``, ``name:tag``, ``namespace/name:tag`` and
# ``hf.co/user/repo:quant``.
_OLLAMA_MODEL_RE = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9._-]*(?:/[A-Za-z0-9][A-Za-z0-9._-]*)*(?::[A-Za-z0-9._-]+)?$"
)
_LANGUAGE_RE = re.compile(r"^(?:[a-z]{2,3})?$")
_VOICE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{0,64}$")


def _text(pattern: re.Pattern[str], max_length: int, what: str) -> Parser:
    def parse(value: Any) -> str:
        if not isinstance(value, str):
            raise ValueError("must be text")
        value = value.strip()
        if len(value) > max_length or not pattern.fullmatch(value):
            raise ValueError(f"is not a valid {what}")
        return value

    return parse


def _required(parser: Parser) -> Parser:
    def parse(value: Any) -> Any:
        parsed = parser(value)
        if parsed == "":
            raise ValueError("must not be empty")
        return parsed

    return parse


def _choice(options: tuple[str, ...] | frozenset[str]) -> Parser:
    def parse(value: Any) -> str:
        if not isinstance(value, str) or value not in options:
            raise ValueError(f"must be one of {', '.join(sorted(options))}")
        return value

    return parse


def _integer(low: int, high: int) -> Parser:
    def parse(value: Any) -> int:
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError("must be a whole number")
        if not low <= value <= high:
            raise ValueError(f"must be between {low} and {high}")
        return value

    return parse


def _number(low: float, high: float) -> Parser:
    def parse(value: Any) -> float:
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise ValueError("must be a number")
        number = float(value)
        if not math.isfinite(number) or not low <= number <= high:
            raise ValueError(f"must be between {low:g} and {high:g}")
        return round(number, 3)

    return parse


def _boolean(value: Any) -> bool:
    if not isinstance(value, bool):
        raise ValueError("must be true or false")
    return value


EDITABLE_SETTINGS: dict[str, Parser] = {
    "tools.storage.embedding_model": _required(
        _text(_OLLAMA_MODEL_RE, 200, "Ollama model name")
    ),
    "agent.context_from_memory": _boolean,
    "tools.storage.context_top_k": _integer(1, 50),
    "tools.storage.context_min_score": _number(0.0, 1.0),
    "tools.storage.context_max_tokens": _integer(128, 32768),
    "speech.backend": _choice(("auto", *STT_ENGINE_ORDER)),
    "speech.model": _choice(WHISPER_MODEL_NAMES),
    "speech.language": _text(_LANGUAGE_RE, 3, "ISO 639 language code"),
    "speech.tts_backend": _choice(TTS_ENGINE_ORDER),
    "speech.voice_id": _text(_VOICE_ID_RE, 64, "voice ID"),
    "speech.voice_speed": _number(0.5, 2.0),
}

# Changes the running server cannot pick up by itself.
_RESTART_KEYS_FOR_DENSE_MEMORY = frozenset({"tools.storage.embedding_model"})
_DENSE_MEMORY_BACKENDS = frozenset({"dense", "faiss", "hybrid"})


def _config(request: Request) -> Any:
    config = getattr(request.app.state, "config", None)
    if config is None:
        from alp.core.config import load_config

        config = load_config()
        request.app.state.config = config
    return config


def _get(config: Any, key: str) -> Any:
    value = config
    for part in key.split("."):
        value = getattr(value, part)
    return value


def _set(config: Any, key: str, value: Any) -> None:
    *parents, leaf = key.split(".")
    target = config
    for part in parents:
        target = getattr(target, part)
    setattr(target, leaf, value)


def _values(config: Any) -> dict[str, Any]:
    return {key: _get(config, key) for key in EDITABLE_SETTINGS}


def _static_voice_ids(engine: str) -> set[str]:
    return {voice.id for voice in _static_voices(engine)}


def _validate(config: Any, raw: Any) -> dict[str, Any]:
    """Parse a PATCH body into ``{key: value}`` or raise a 422 naming each problem."""
    if not isinstance(raw, dict) or not isinstance(raw.get("values"), dict):
        raise HTTPException(status_code=422, detail='Body must be {"values": {...}}')
    values: dict[str, Any] = raw["values"]
    if not values:
        raise HTTPException(status_code=422, detail="No settings to change")

    errors: dict[str, str] = {}
    parsed: dict[str, Any] = {}
    for key, value in values.items():
        parser = EDITABLE_SETTINGS.get(key)
        if parser is None:
            errors[key] = "cannot be changed here"
            continue
        try:
            parsed[key] = parser(value)
        except ValueError as exc:
            errors[key] = str(exc)

    engine = parsed.get("speech.tts_backend", config.speech.tts_backend)
    if "speech.tts_backend" in parsed and "speech.voice_id" not in parsed:
        if parsed["speech.tts_backend"] != config.speech.tts_backend:
            from alp.speech._tts_discovery import default_voice_for

            parsed["speech.voice_id"] = default_voice_for(engine)
    voice = parsed.get("speech.voice_id")
    if (
        voice
        and "speech.voice_id" not in errors
        and engine in STATIC_VOICE_ENGINES
        and voice not in _static_voice_ids(engine)
    ):
        errors["speech.voice_id"] = f"is not a {TTS_ENGINES[engine].name} voice"

    if errors:
        raise HTTPException(status_code=422, detail={"errors": errors})
    return parsed


def _settings_lock(app: Any) -> asyncio.Lock:
    lock = getattr(app.state, "settings_lock", None)
    if lock is None:
        lock = asyncio.Lock()
        app.state.settings_lock = lock
    return lock


@router.get("")
async def get_settings(request: Request) -> dict[str, Any]:
    """Current values of every key ``PATCH /v1/settings`` accepts."""
    return {"values": _values(_config(request))}


@router.patch("")
async def update_settings(request: Request) -> dict[str, Any]:
    """Validate, save and apply settings.

    Body: ``{"values": {"speech.voice_id": "bf_emma", ...}}``. All keys are
    checked before anything is written, so a bad value changes nothing.
    """
    from alp.core.config import get_config_path, load_config, write_config_values

    try:
        body = await request.json()
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="Body must be JSON") from exc

    app = request.app
    config = _config(request)
    async with _settings_lock(app):
        parsed = _validate(config, body)
        changed = {k: v for k, v in parsed.items() if _get(config, k) != v}
        if changed:
            path = Path(getattr(config, "_config_path", None) or get_config_path())
            try:
                await asyncio.to_thread(write_config_values, path, changed)
            except OSError as exc:
                logger.exception("Could not write %s", path)
                raise HTTPException(
                    status_code=500, detail="Could not save config.toml"
                ) from exc
            for key, value in changed.items():
                _set(config, key, value)
            # Code that calls load_config() itself (connector syncs, research)
            # reads the new file instead of the cached copy.
            cache_clear = getattr(load_config, "cache_clear", None)
            if callable(cache_clear):
                cache_clear()
            _apply_side_effects(app, set(changed))

    restart = sorted(
        key
        for key in changed
        if key in _RESTART_KEYS_FOR_DENSE_MEMORY
        and config.tools.storage.default_backend in _DENSE_MEMORY_BACKENDS
    )
    return {
        "values": _values(config),
        "changed": sorted(changed),
        "restart_required": restart,
    }


def _apply_side_effects(app: Any, changed: set[str]) -> None:
    from alp.server.api_routes import reset_tts_backend

    if "speech.tts_backend" in changed:
        reset_tts_backend(app)
    if changed & {"speech.backend", "speech.model"}:
        _start_stt_reload(app)


# ---------------------------------------------------------------------------
# Speech
# ---------------------------------------------------------------------------


def _start_stt_reload(app: Any) -> None:
    """Rebuild the speech-to-text backend in the background.

    Loading Whisper can download the model, so the request that changed the
    setting does not wait for it. Settings polls ``loading`` until it is done.
    """
    from alp.speech._discovery import get_speech_backend

    generation = getattr(app.state, "stt_generation", 0) + 1
    app.state.stt_generation = generation
    app.state.stt_error = ""
    config = app.state.config

    async def reload() -> None:
        try:
            backend = await asyncio.to_thread(get_speech_backend, config)
            error = "" if backend is not None else "unavailable"
        except Exception as exc:  # noqa: BLE001 -- reported in Settings
            logger.warning("Speech-to-text reload failed: %s", exc)
            backend, error = None, "unavailable"
        if getattr(app.state, "stt_generation", 0) != generation:
            return
        app.state.speech_backend = backend
        app.state.stt_error = error

    app.state.stt_reload_task = asyncio.get_running_loop().create_task(reload())


def _engine(engine: SpeechEngine) -> dict[str, Any]:
    return {
        "id": engine.id,
        "name": engine.name,
        "local": engine.local,
        "missing": engine.missing(),
        "key_name": engine.key_name,
    }


def _speech_status(app: Any) -> dict[str, Any]:
    config = app.state.config
    speech = config.speech
    task = getattr(app.state, "stt_reload_task", None)
    stt_backend = getattr(app.state, "speech_backend", None)
    tts_backend = (
        getattr(app.state, "tts_backend", None)
        if getattr(app.state, "tts_resolved", False)
        else None
    )
    return {
        "stt": {
            "engine": speech.backend,
            "model": speech.model,
            "language": speech.language,
            "active": getattr(stt_backend, "backend_id", None),
            "loading": task is not None and not task.done(),
            "error": getattr(app.state, "stt_error", ""),
            "engines": [_engine(STT_ENGINES[key]) for key in STT_ENGINE_ORDER],
            "models": [asdict(model) for model in WHISPER_MODELS],
        },
        "tts": {
            "engine": speech.tts_backend,
            "voice_id": speech.voice_id,
            "speed": speech.voice_speed,
            "active": getattr(tts_backend, "backend_id", None),
            "engines": [_engine(TTS_ENGINES[key]) for key in TTS_ENGINE_ORDER],
        },
    }


@router.get("/speech")
async def speech_settings(request: Request) -> dict[str, Any]:
    """Speech engines, Whisper models and the current choices."""
    _config(request)
    return _speech_status(request.app)


@router.post("/speech/reload")
async def reload_speech(request: Request) -> dict[str, Any]:
    """Pick up changed speech API keys: re-resolve TTS and rebuild STT."""
    from alp.server.api_routes import reset_tts_backend

    _config(request)
    app = request.app
    reset_tts_backend(app)
    _VOICE_CACHE.clear()
    _start_stt_reload(app)
    return _speech_status(app)


def _static_voices(engine: str) -> list[Any]:
    if engine == "kokoro":
        from alp.speech.kokoro_tts import _KOKORO_VOICES, kokoro_voice

        return [kokoro_voice(voice_id) for voice_id in _KOKORO_VOICES]
    if engine == "openai_tts":
        from alp.speech.openai_tts import OPENAI_VOICES
        from alp.speech.tts import VoiceInfo

        return [VoiceInfo(id=voice, name=voice.title()) for voice in OPENAI_VOICES]
    return []


def _cloud_voices(engine: str) -> list[Any]:
    if engine == "cartesia":
        from alp.speech.cartesia_tts import CartesiaTTSBackend

        return CartesiaTTSBackend().available_voices()
    if engine == "elevenlabs":
        from alp.speech.elevenlabs_tts import ElevenLabsTTSBackend

        return ElevenLabsTTSBackend().available_voices()
    return []


# Cloud voice lists change rarely; keep them for a while so reopening Settings
# does not call the provider again. Keyed by a digest of the API key, so a new
# key fetches a fresh list.
_VOICE_CACHE_TTL_S = 600.0
_VOICE_CACHE: dict[tuple[str, str], tuple[float, list[Any]]] = {}


def _key_digest(engine: SpeechEngine) -> str:
    key = os.environ.get(engine.key_name, "").strip()
    return hashlib.sha256(key.encode()).hexdigest()[:16]


@router.get("/speech/voices")
async def speech_voices(
    request: Request,
    engine: str = Query(..., description="Text-to-speech engine ID"),
) -> dict[str, Any]:
    """Voices one text-to-speech engine offers.

    Kokoro and OpenAI voices are built in. Cartesia and ElevenLabs voices are
    fetched from the provider with the user's key, only when asked for.
    """
    spec = TTS_ENGINES.get(engine)
    if spec is None:
        raise HTTPException(status_code=404, detail=f"Unknown voice engine {engine!r}")
    config = _config(request)
    selected = config.speech.voice_id if config.speech.tts_backend == engine else ""
    missing = spec.missing()

    if engine in STATIC_VOICE_ENGINES:
        voices = _static_voices(engine)
    elif missing:
        voices = []
    else:
        cache_key = (engine, _key_digest(spec))
        cached = _VOICE_CACHE.get(cache_key)
        if cached is not None and time.monotonic() - cached[0] < _VOICE_CACHE_TTL_S:
            voices = cached[1]
        else:
            try:
                voices = await asyncio.to_thread(_cloud_voices, engine)
            except Exception as exc:  # noqa: BLE001 -- provider errors stay generic
                status = getattr(getattr(exc, "response", None), "status_code", None)
                logger.warning(
                    "Listing %s voices failed (%s)", spec.name, type(exc).__name__
                )
                detail = (
                    f"{spec.name} rejected the API key"
                    if status in (401, 403)
                    else f"Could not load voices from {spec.name}"
                )
                raise HTTPException(status_code=502, detail=detail) from None
            _VOICE_CACHE[cache_key] = (time.monotonic(), voices)

    return {
        "engine": engine,
        "missing": missing,
        "selected": selected,
        "voices": [asdict(voice) for voice in voices],
    }


# ---------------------------------------------------------------------------
# Embeddings
# ---------------------------------------------------------------------------


def _knowledge_db(app: Any) -> Path:
    configured = getattr(app.state, "knowledge_db_path", None)
    if configured:
        return Path(configured)
    from alp.core.config import DEFAULT_CONFIG_DIR

    return DEFAULT_CONFIG_DIR / "knowledge.db"


def _reindexer(app: Any) -> Any:
    reindexer = getattr(app.state, "embedding_reindexer", None)
    if reindexer is None:
        from alp.connectors.reindex import EmbeddingReindexer

        reindexer = EmbeddingReindexer(_knowledge_db(app))
        app.state.embedding_reindexer = reindexer
    return reindexer


def _coverage(db_path: Path, model_version: str) -> dict[str, int]:
    if not db_path.exists():
        return {"total": 0, "current": 0, "stale": 0, "missing": 0}
    from alp.connectors.store import KnowledgeStore

    with KnowledgeStore(db_path) as store:
        return store.embedding_coverage(model_version)


async def _ollama_embedding_models(host: str) -> tuple[bool, dict[str, dict[str, Any]]]:
    """``(reachable, {name: info})`` for the embedding models Ollama has.

    Ollama reports ``capabilities: ["embedding"]`` from ``/api/show``; older
    servers that leave it out are judged by the model name.
    """
    import httpx

    from alp.server.model_capabilities import is_embed_only_model

    try:
        async with httpx.AsyncClient(timeout=3.0) as client:
            tags = await client.get(f"{host}/api/tags")
            tags.raise_for_status()
            entries = tags.json().get("models", [])
            if not isinstance(entries, list):
                entries = []
            names = [
                entry["name"]
                for entry in entries
                if isinstance(entry, dict) and isinstance(entry.get("name"), str)
            ]
            sizes = {
                entry["name"]: entry.get("size")
                for entry in entries
                if isinstance(entry, dict) and isinstance(entry.get("name"), str)
            }
            limit = asyncio.Semaphore(8)

            async def capabilities(name: str) -> list[str] | None:
                async with limit:
                    try:
                        resp = await client.post(
                            f"{host}/api/show", json={"model": name}
                        )
                        resp.raise_for_status()
                        caps = resp.json().get("capabilities")
                    except (httpx.HTTPError, ValueError, AttributeError):
                        return None
                    return caps if isinstance(caps, list) else None

            found = await asyncio.gather(*(capabilities(name) for name in names))
    except (httpx.HTTPError, ValueError, AttributeError):
        return False, {}

    models: dict[str, dict[str, Any]] = {}
    for name, caps in zip(names, found, strict=True):
        embedding = (
            "embedding" in caps if caps is not None else is_embed_only_model(name)
        )
        if embedding:
            size = sizes.get(name)
            models[name.removesuffix(":latest")] = {
                "size": size if isinstance(size, int) else None
            }
    return True, models


@router.get("/embeddings")
async def embedding_settings(request: Request) -> dict[str, Any]:
    """The embedding model, its status and what else could embed."""
    from alp.tools.storage.embeddings import (
        RECOMMENDED_EMBEDDING_MODELS,
        embedder_from_config,
    )

    app = request.app
    embedder = embedder_from_config(_config(request))
    reachable, installed = await _ollama_embedding_models(embedder.host)
    coverage = await asyncio.to_thread(
        _coverage, _knowledge_db(app), embedder.model_version
    )

    models: list[dict[str, Any]] = []
    listed: set[str] = set()
    for info in RECOMMENDED_EMBEDDING_MODELS:
        models.append(
            {
                "name": info.name,
                "installed": info.name in installed,
                "recommended": True,
                "dimensions": info.dimensions,
                "multilingual": info.multilingual,
                "size": installed.get(info.name, {}).get("size"),
            }
        )
        listed.add(info.name)
    for name in sorted({*installed, embedder.model} - listed):
        models.append(
            {
                "name": name,
                "installed": name in installed,
                "recommended": False,
                "dimensions": None,
                "multilingual": None,
                "size": installed.get(name, {}).get("size"),
            }
        )

    return {
        "model": embedder.model,
        "model_version": embedder.model_version,
        "host": embedder.host,
        "ollama_running": reachable,
        "installed": embedder.model in installed,
        "models": models,
        "coverage": coverage,
        "reindex": _reindexer(app).progress(),
    }


@router.post("/embeddings/reindex", status_code=202)
async def start_reindex(request: Request) -> Any:
    """Re-embed knowledge the current model has not embedded yet."""
    from alp.tools.storage.embeddings import (
        embedder_from_config,
        installed_ollama_models,
    )

    app = request.app
    reindexer = _reindexer(app)
    if reindexer.running:
        raise HTTPException(status_code=409, detail="Re-embedding is already running")
    embedder = embedder_from_config(_config(request))
    installed = await asyncio.to_thread(installed_ollama_models, embedder.host)
    if not installed:
        raise HTTPException(
            status_code=503, detail=f"Ollama is not reachable at {embedder.host}"
        )
    if embedder.model not in installed:
        raise HTTPException(
            status_code=409, detail=f"Download {embedder.model} before re-embedding"
        )
    if not await asyncio.to_thread(reindexer.start, embedder):
        raise HTTPException(status_code=409, detail="Re-embedding is already running")
    return JSONResponse(status_code=202, content=reindexer.progress())


@router.delete("/embeddings/reindex")
async def cancel_reindex(request: Request) -> dict[str, Any]:
    """Stop a running re-embed after its current batch."""
    reindexer = _reindexer(request.app)
    reindexer.cancel()
    return reindexer.progress()


__all__ = ["EDITABLE_SETTINGS", "router"]

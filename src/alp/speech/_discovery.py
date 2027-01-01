"""Auto-discover available speech-to-text backends."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from alp.core.config import ALPConfig
    from alp.speech._stubs import SpeechBackend

# Priority order: local first, then cloud
DISCOVERY_ORDER = [
    "faster-whisper",
    "openai",
    "deepgram",
]


def _create_backend(
    key: str,
    config: ALPConfig,
) -> SpeechBackend | None:
    """Try to instantiate a speech backend by registry key."""
    from alp.core.registry import SpeechRegistry

    if not SpeechRegistry.contains(key):
        return None

    try:
        backend_cls = SpeechRegistry.get(key)

        if key == "faster-whisper":
            return backend_cls(
                model_size=config.speech.model,
                device=config.speech.device,
                compute_type=config.speech.compute_type,
            )
        elif key == "openai":
            api_key = os.environ.get("OPENAI_API_KEY", "")
            if not api_key:
                return None
            return backend_cls(api_key=api_key)
        elif key == "deepgram":
            api_key = os.environ.get("DEEPGRAM_API_KEY", "")
            if not api_key:
                return None
            return backend_cls(api_key=api_key)
        else:
            return backend_cls()
    except Exception:
        return None


def get_speech_backend(config: ALPConfig, engine: str = "") -> SpeechBackend | None:
    """Resolve *engine*, or ``config.speech.backend`` when it is empty.

    ``"auto"`` tries the backends in priority order and returns the first
    healthy one. Any other engine is the only one tried.
    """
    # Trigger registration of built-in backends
    import alp.speech  # noqa: F401

    backend_key = engine or config.speech.backend

    if backend_key != "auto":
        backend = _create_backend(backend_key, config)
        if backend is None:
            return None
        try:
            return backend if backend.health() else None
        except Exception:
            return None

    # Auto-discovery: try each in priority order
    for key in DISCOVERY_ORDER:
        backend = _create_backend(key, config)
        if backend is None:
            continue
        try:
            if backend.health():
                return backend
        except Exception:
            continue

    return None

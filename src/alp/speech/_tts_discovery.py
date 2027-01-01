"""Auto-discover available text-to-speech backends.

Mirrors ``speech/_discovery.py``, which does the same for speech-to-text. The
CLI voice chat and the API server share these selection rules.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from alp.speech.elevenlabs_tts import _DEFAULT_VOICE_ID as _ELEVENLABS_VOICE_ID

if TYPE_CHECKING:
    from alp.core.config import ALPConfig

logger = logging.getLogger(__name__)

# The order Settings lists the engines in: local first, then cloud.
TTS_BACKEND_ORDER = ("kokoro", "openai_tts", "cartesia", "elevenlabs")

# Engines that speak on this device. Every other one sends the text to its provider.
LOCAL_TTS_BACKENDS = frozenset({"kokoro"})

# Voice IDs are backend-specific and NOT portable. ``speech.voice_id`` applies
# only to ``speech.tts_backend``; if synthesis falls back to another backend we
# use that backend's own default rather than passing an unrecognized ID through.
BACKEND_DEFAULT_VOICE = {
    "kokoro": "bm_george",  # British male
    "openai_tts": "onyx",  # deepest OpenAI preset
    "cartesia": "",  # no safe static default; let Cartesia choose
    "elevenlabs": _ELEVENLABS_VOICE_ID,
}


def default_voice_for(backend_id: str) -> str:
    """Return the fallback voice ID for *backend_id*, or an empty string."""
    return BACKEND_DEFAULT_VOICE.get(backend_id, "")


def get_tts_backend(
    preferred: str = "",
    *,
    attempted: set[str] | None = None,
) -> Any | None:
    """Return the *preferred* TTS backend, or a healthy on-device one instead.

    A cloud engine gets the text of a reply only when it is the preferred one:
    a local choice never falls back to the cloud, and a cloud choice never
    falls back to another provider, whatever keys are set.

    ``attempted`` lets a caller carry state across calls so a backend that
    already failed is not retried; it is mutated in place.
    """
    # Import triggers built-in backend registration only when voice output is
    # actually requested.
    import alp.speech  # noqa: F401
    from alp.core.registry import TTSRegistry

    seen = attempted if attempted is not None else set()

    on_device = (key for key in TTS_BACKEND_ORDER if key in LOCAL_TTS_BACKENDS)
    for key in dict.fromkeys((preferred, *on_device)):
        if not key or key in seen:
            continue
        seen.add(key)
        if not TTSRegistry.contains(key):
            continue
        try:
            candidate = TTSRegistry.get(key)()
            if candidate.health():
                return candidate
        except Exception:
            logger.debug("TTS backend %s unavailable", key, exc_info=True)
            continue
    return None


def voice_preferences(config: ALPConfig) -> tuple[str, str, float]:
    """Resolve ``(tts_backend, voice_id, speed)`` from *config*."""
    speech = getattr(config, "speech", None)
    return (
        getattr(speech, "tts_backend", "kokoro") or "kokoro",
        getattr(speech, "voice_id", "") or "",
        float(getattr(speech, "voice_speed", 1.0)),
    )


__all__ = [
    "BACKEND_DEFAULT_VOICE",
    "LOCAL_TTS_BACKENDS",
    "TTS_BACKEND_ORDER",
    "default_voice_for",
    "get_tts_backend",
    "voice_preferences",
]

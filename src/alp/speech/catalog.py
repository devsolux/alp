"""What Settings can offer for speech: engines, Whisper models and voices.

Checks here are cheap. An engine counts as available when its package is
installed (local engines) or its API key is set (cloud engines); nothing is
constructed, so asking never loads a model.
"""

from __future__ import annotations

import importlib.util
import os
from dataclasses import dataclass

from alp.speech._discovery import DISCOVERY_ORDER
from alp.speech._tts_discovery import TTS_BACKEND_ORDER


@dataclass(frozen=True, slots=True)
class SpeechEngine:
    """A speech-to-text or text-to-speech engine.

    ``package`` is the Python package a local engine needs; ``key_name`` the
    environment variable a cloud engine reads its API key from.
    """

    id: str
    name: str
    package: str = ""
    key_name: str = ""

    @property
    def local(self) -> bool:
        return not self.key_name

    def missing(self) -> str:
        """``"package"`` or ``"key"`` when the engine cannot run, else ``""``."""
        if self.package and importlib.util.find_spec(self.package) is None:
            return "package"
        if self.key_name and not os.environ.get(self.key_name, "").strip():
            return "key"
        return ""


STT_ENGINES: dict[str, SpeechEngine] = {
    "faster-whisper": SpeechEngine(
        "faster-whisper", "Whisper", package="faster_whisper"
    ),
    "openai": SpeechEngine("openai", "OpenAI", key_name="OPENAI_API_KEY"),
    "deepgram": SpeechEngine(
        "deepgram", "Deepgram", package="deepgram", key_name="DEEPGRAM_API_KEY"
    ),
}

TTS_ENGINES: dict[str, SpeechEngine] = {
    "kokoro": SpeechEngine("kokoro", "Kokoro", package="kokoro"),
    "openai_tts": SpeechEngine("openai_tts", "OpenAI", key_name="OPENAI_API_KEY"),
    "cartesia": SpeechEngine("cartesia", "Cartesia", key_name="CARTESIA_API_KEY"),
    "elevenlabs": SpeechEngine(
        "elevenlabs", "ElevenLabs", key_name="ELEVENLABS_API_KEY"
    ),
}

# Engines whose voice list is fixed and known without a network call.
STATIC_VOICE_ENGINES = frozenset({"kokoro", "openai_tts"})


@dataclass(frozen=True, slots=True)
class WhisperModel:
    """A Whisper model size for local transcription (approximate download)."""

    name: str
    size_mb: int


WHISPER_MODELS: tuple[WhisperModel, ...] = (
    WhisperModel("tiny", 75),
    WhisperModel("base", 145),
    WhisperModel("small", 485),
    WhisperModel("medium", 1500),
    WhisperModel("large-v3-turbo", 1600),
    WhisperModel("large-v3", 3100),
)

WHISPER_MODEL_NAMES = frozenset(model.name for model in WHISPER_MODELS)

# Settings lists engines in the order discovery tries them.
STT_ENGINE_ORDER: tuple[str, ...] = tuple(DISCOVERY_ORDER)
TTS_ENGINE_ORDER: tuple[str, ...] = TTS_BACKEND_ORDER


__all__ = [
    "STATIC_VOICE_ENGINES",
    "STT_ENGINES",
    "STT_ENGINE_ORDER",
    "TTS_ENGINE_ORDER",
    "TTS_ENGINES",
    "WHISPER_MODELS",
    "WHISPER_MODEL_NAMES",
    "SpeechEngine",
    "WhisperModel",
]

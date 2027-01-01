"""Audio transcription tool: Whisper on this device, or a cloud engine.

Without a ``provider`` the tool uses the engine chosen for dictation
(``[speech] backend``), so a file stays on this device whenever dictation does.
"""

from __future__ import annotations

import os
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any

from alp.core.registry import ToolRegistry
from alp.core.types import ToolResult
from alp.tools._stubs import BaseTool, ToolSpec

if TYPE_CHECKING:
    from alp.speech._stubs import SpeechBackend

_SUPPORTED_FORMATS = {".mp3", ".wav", ".m4a", ".ogg", ".flac", ".webm"}
_MAX_FILE_SIZE_BYTES = 25 * 1024 * 1024  # 25 MB


@ToolRegistry.register("audio_transcribe")
class AudioTranscribeTool(BaseTool):
    """Transcribe audio files with the dictation engine, Whisper or OpenAI."""

    tool_id = "audio_transcribe"
    is_local = False

    def __init__(self) -> None:
        # The loaded engine and the settings it was made from: loading a
        # Whisper model takes seconds, so it is kept between calls.
        self._engine: SpeechBackend | None = None
        self._engine_settings: tuple[str, ...] = ()
        self._engine_lock = threading.Lock()

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="audio_transcribe",
            description=(
                "Transcribe an audio file to text."
                " Supports mp3, wav, m4a, ogg, flac, and webm formats."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "file_path": {
                        "type": "string",
                        "description": "Path to the audio file to transcribe.",
                    },
                    "language": {
                        "type": "string",
                        "description": "Optional language code (e.g. 'en', 'es').",
                    },
                    "provider": {
                        "type": "string",
                        "description": (
                            "'local' (Whisper on this device) or 'openai'"
                            " (sends the file to OpenAI). Leave it out to use"
                            " the engine chosen for dictation."
                        ),
                    },
                },
                "required": ["file_path"],
            },
            category="media",
            required_capabilities=["file:read"],
        )

    def execute(self, **params: Any) -> ToolResult:
        file_path = params.get("file_path", "")
        if not file_path:
            return ToolResult(
                tool_name="audio_transcribe",
                content="No file_path provided.",
                success=False,
            )

        path = Path(file_path)

        if not path.exists():
            return ToolResult(
                tool_name="audio_transcribe",
                content=f"File not found: {file_path}",
                success=False,
            )

        # Validate format
        suffix = path.suffix.lower()
        if suffix not in _SUPPORTED_FORMATS:
            return ToolResult(
                tool_name="audio_transcribe",
                content=(
                    f"Unsupported audio format '{suffix}'."
                    f" Supported: {', '.join(sorted(_SUPPORTED_FORMATS))}."
                ),
                success=False,
            )

        # Validate file size
        try:
            file_size = path.stat().st_size
        except OSError as exc:
            return ToolResult(
                tool_name="audio_transcribe",
                content=f"Cannot stat file: {exc}",
                success=False,
            )

        if file_size > _MAX_FILE_SIZE_BYTES:
            return ToolResult(
                tool_name="audio_transcribe",
                content=(
                    f"File too large: {file_size} bytes"
                    f" (max {_MAX_FILE_SIZE_BYTES} bytes / 25 MB)."
                ),
                success=False,
            )

        provider = params.get("provider") or ""
        language = params.get("language")

        if provider in ("", "local"):
            return self._transcribe_with_engine(path, provider, language)

        if provider != "openai":
            return ToolResult(
                tool_name="audio_transcribe",
                content=(
                    f"Unsupported provider '{provider}'. Supported: 'openai', 'local'."
                ),
                success=False,
            )

        # OpenAI Whisper provider
        try:
            import openai
        except ImportError:
            return ToolResult(
                tool_name="audio_transcribe",
                content=(
                    "openai package not installed. Install with: pip install openai"
                ),
                success=False,
            )

        api_key = os.environ.get("OPENAI_API_KEY")
        if not api_key:
            return ToolResult(
                tool_name="audio_transcribe",
                content="No API key configured. Set OPENAI_API_KEY.",
                success=False,
            )

        try:
            client = openai.OpenAI()
            kwargs: dict[str, Any] = {"model": "whisper-1"}
            if language:
                kwargs["language"] = language

            with open(file_path, "rb") as f:
                kwargs["file"] = f
                transcription = client.audio.transcriptions.create(**kwargs)

            text = transcription.text
            metadata: dict[str, Any] = {
                "file_path": str(path.resolve()),
                "provider": provider,
            }
            if language:
                metadata["language"] = language
            if hasattr(transcription, "duration"):
                metadata["duration_ms"] = int(transcription.duration * 1000)

            return ToolResult(
                tool_name="audio_transcribe",
                content=text,
                success=True,
                metadata=metadata,
            )
        except Exception as exc:
            return ToolResult(
                tool_name="audio_transcribe",
                content=f"Transcription error: {exc}",
                success=False,
            )

    def _speech_engine(self, provider: str) -> SpeechBackend | None:
        """The engine for *provider*: on-device Whisper, or the configured one."""
        from alp.core.config import load_config
        from alp.speech._discovery import get_speech_backend

        config = load_config()
        speech = config.speech
        key = "faster-whisper" if provider == "local" else speech.backend
        settings = (key, speech.model, speech.device, speech.compute_type)
        with self._engine_lock:
            if self._engine is None or self._engine_settings != settings:
                self._engine = get_speech_backend(config, key)
                self._engine_settings = settings
            return self._engine

    def _transcribe_with_engine(
        self, path: Path, provider: str, language: str | None
    ) -> ToolResult:
        """Transcribe *path* with a speech engine of the dictation settings."""
        try:
            engine = self._speech_engine(provider)
            if engine is None:
                return ToolResult(
                    tool_name="audio_transcribe",
                    content=(
                        "No speech-to-text engine is ready. Install Whisper with:"
                        " uv sync --inexact --extra speech, or choose a cloud"
                        " engine in Settings > Dictation and save its key."
                    ),
                    success=False,
                )
            result = engine.transcribe(
                path.read_bytes(),
                format=path.suffix.lower().lstrip("."),
                language=language or None,
            )
        except Exception as exc:
            return ToolResult(
                tool_name="audio_transcribe",
                content=f"Transcription error: {exc}",
                success=False,
            )
        metadata: dict[str, Any] = {
            "file_path": str(path.resolve()),
            "provider": engine.backend_id,
            "duration_ms": int(result.duration_seconds * 1000),
        }
        if language or result.language:
            metadata["language"] = language or result.language
        return ToolResult(
            tool_name="audio_transcribe",
            content=result.text,
            success=True,
            metadata=metadata,
        )


__all__ = ["AudioTranscribeTool"]

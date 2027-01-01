"""Tests for the audio_transcribe tool."""

from __future__ import annotations

import builtins
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from alp.core.config import ALPConfig
from alp.speech._stubs import TranscriptionResult
from alp.tools.audio_tool import AudioTranscribeTool


class TestAudioTranscribeTool:
    def test_spec(self):
        tool = AudioTranscribeTool()
        assert tool.spec.name == "audio_transcribe"
        assert tool.spec.category == "media"
        assert "file_path" in tool.spec.parameters["properties"]
        assert "file_path" in tool.spec.parameters["required"]
        assert tool.spec.required_capabilities == ["file:read"]

    def test_tool_id(self):
        tool = AudioTranscribeTool()
        assert tool.tool_id == "audio_transcribe"

    def test_no_file_path(self):
        tool = AudioTranscribeTool()
        result = tool.execute(file_path="")
        assert result.success is False
        assert "No file_path" in result.content

    def test_no_file_path_param(self):
        tool = AudioTranscribeTool()
        result = tool.execute()
        assert result.success is False
        assert "No file_path" in result.content

    def test_file_not_found(self):
        tool = AudioTranscribeTool()
        result = tool.execute(file_path="/nonexistent/audio.mp3")
        assert result.success is False
        assert "File not found" in result.content

    def test_unsupported_format(self, tmp_path):
        f = tmp_path / "audio.xyz"
        f.write_text("not audio", encoding="utf-8")
        tool = AudioTranscribeTool()
        result = tool.execute(file_path=str(f))
        assert result.success is False
        assert "Unsupported audio format" in result.content

    def test_file_too_large(self, tmp_path):
        f = tmp_path / "large.mp3"
        # Create a file that appears to exceed 25 MB
        # Write a small file first, then mock stat to report large size
        f.write_bytes(b"\x00" * 1024)

        tool = AudioTranscribeTool()
        # Mock the stat to return a size > 25 MB
        import unittest.mock

        large_stat = MagicMock()
        large_stat.st_size = 26 * 1024 * 1024  # 26 MB

        with unittest.mock.patch("pathlib.Path.stat", return_value=large_stat):
            result = tool.execute(file_path=str(f))
        assert result.success is False
        assert "File too large" in result.content

    def test_unsupported_provider(self, tmp_path):
        f = tmp_path / "audio.mp3"
        f.write_bytes(b"\x00" * 100)
        tool = AudioTranscribeTool()
        result = tool.execute(file_path=str(f), provider="google")
        assert result.success is False
        assert "Unsupported provider" in result.content

    def test_openai_not_installed(self, tmp_path, monkeypatch):
        f = tmp_path / "audio.mp3"
        f.write_bytes(b"\x00" * 100)

        monkeypatch.delitem(sys.modules, "openai", raising=False)
        original_import = builtins.__import__

        def _mock_import(name, *args, **kwargs):
            if name == "openai":
                raise ImportError("No module named 'openai'")
            return original_import(name, *args, **kwargs)

        monkeypatch.setattr(builtins, "__import__", _mock_import)

        tool = AudioTranscribeTool()
        result = tool.execute(file_path=str(f), provider="openai")
        assert result.success is False
        assert "openai package not installed" in result.content

    def test_no_api_key(self, tmp_path, monkeypatch):
        f = tmp_path / "audio.mp3"
        f.write_bytes(b"\x00" * 100)

        monkeypatch.delenv("OPENAI_API_KEY", raising=False)
        mock_openai = MagicMock()
        monkeypatch.setitem(sys.modules, "openai", mock_openai)

        tool = AudioTranscribeTool()
        result = tool.execute(file_path=str(f), provider="openai")
        assert result.success is False
        assert "No API key" in result.content

    def test_successful_transcription(self, tmp_path, monkeypatch):
        f = tmp_path / "audio.mp3"
        f.write_bytes(b"\x00" * 100)

        monkeypatch.setenv("OPENAI_API_KEY", "test-key")

        mock_transcription = MagicMock()
        mock_transcription.text = "Hello, this is a transcription."
        mock_transcription.duration = 5.5

        mock_client = MagicMock()
        mock_client.audio.transcriptions.create.return_value = mock_transcription

        mock_openai = MagicMock()
        mock_openai.OpenAI.return_value = mock_client
        monkeypatch.setitem(sys.modules, "openai", mock_openai)

        tool = AudioTranscribeTool()
        result = tool.execute(file_path=str(f), provider="openai")
        assert result.success is True
        assert result.content == "Hello, this is a transcription."
        assert result.metadata["provider"] == "openai"
        assert result.metadata["duration_ms"] == 5500

    def test_successful_transcription_with_language(self, tmp_path, monkeypatch):
        f = tmp_path / "audio.wav"
        f.write_bytes(b"\x00" * 100)

        monkeypatch.setenv("OPENAI_API_KEY", "test-key")

        mock_transcription = MagicMock()
        mock_transcription.text = "Hola mundo."
        # No duration attribute
        del mock_transcription.duration

        mock_client = MagicMock()
        mock_client.audio.transcriptions.create.return_value = mock_transcription

        mock_openai = MagicMock()
        mock_openai.OpenAI.return_value = mock_client
        monkeypatch.setitem(sys.modules, "openai", mock_openai)

        tool = AudioTranscribeTool()
        result = tool.execute(file_path=str(f), provider="openai", language="es")
        assert result.success is True
        assert result.content == "Hola mundo."
        assert result.metadata["language"] == "es"

    def test_api_error(self, tmp_path, monkeypatch):
        f = tmp_path / "audio.mp3"
        f.write_bytes(b"\x00" * 100)

        monkeypatch.setenv("OPENAI_API_KEY", "test-key")

        mock_client = MagicMock()
        mock_client.audio.transcriptions.create.side_effect = RuntimeError("API error")

        mock_openai = MagicMock()
        mock_openai.OpenAI.return_value = mock_client
        monkeypatch.setitem(sys.modules, "openai", mock_openai)

        tool = AudioTranscribeTool()
        result = tool.execute(file_path=str(f), provider="openai")
        assert result.success is False
        assert "Transcription error" in result.content

    def test_supported_formats_accepted(self, tmp_path):
        """All supported formats pass the format check (fail later due to no API)."""
        tool = AudioTranscribeTool()
        for ext in [".mp3", ".wav", ".m4a", ".ogg", ".flac", ".webm"]:
            f = tmp_path / f"audio{ext}"
            f.write_bytes(b"\x00" * 100)
            result = tool.execute(file_path=str(f), provider="openai")
            # Should not fail on format — will fail on API/import instead
            assert "Unsupported audio format" not in result.content

    def test_to_openai_function(self):
        tool = AudioTranscribeTool()
        fn = tool.to_openai_function()
        assert fn["type"] == "function"
        assert fn["function"]["name"] == "audio_transcribe"


class _Engine:
    """A speech engine that records what it was asked to transcribe."""

    def __init__(self, backend_id: str, error: Exception | None = None) -> None:
        self.backend_id = backend_id
        self.error = error
        self.calls: list[dict] = []

    def transcribe(self, audio, *, format="wav", language=None, hotwords=None):
        self.calls.append({"audio": audio, "format": format, "language": language})
        if self.error:
            raise self.error
        return TranscriptionResult(text="Guten Tag.", language="de", duration_seconds=2)


class TestDictationEngine:
    """Without 'openai' the tool runs on the engines of the dictation settings."""

    @pytest.fixture
    def engines(self, monkeypatch):
        """Serve one engine per key and record which keys were asked for."""
        config = ALPConfig()
        asked: list[str] = []
        served: dict[str, _Engine | None] = {}

        def resolve(_config, engine=""):
            asked.append(engine)
            return served.get(engine)

        monkeypatch.setattr("alp.core.config.load_config", lambda: config)
        monkeypatch.setattr("alp.speech._discovery.get_speech_backend", resolve)
        # Any use of OpenAI would raise.
        monkeypatch.setitem(sys.modules, "openai", None)
        return SimpleNamespace(config=config, asked=asked, served=served)

    def test_local_uses_whisper_on_this_device(self, tmp_path, engines):
        f = tmp_path / "Note.WAV"
        f.write_bytes(b"audio")
        engines.config.speech.backend = "openai"
        whisper = engines.served["faster-whisper"] = _Engine("faster-whisper")

        result = AudioTranscribeTool().execute(file_path=str(f), provider="local")

        assert result.success is True
        assert result.content == "Guten Tag."
        assert engines.asked == ["faster-whisper"]
        assert whisper.calls == [{"audio": b"audio", "format": "wav", "language": None}]
        assert result.metadata["provider"] == "faster-whisper"
        assert result.metadata["language"] == "de"
        assert result.metadata["duration_ms"] == 2000

    def test_no_provider_follows_the_dictation_engine(self, tmp_path, engines):
        f = tmp_path / "note.mp3"
        f.write_bytes(b"audio")
        engines.config.speech.backend = "deepgram"
        engine = engines.served["deepgram"] = _Engine("deepgram")

        result = AudioTranscribeTool().execute(file_path=str(f), language="de")

        assert result.success is True
        assert engines.asked == ["deepgram"]
        assert engine.calls[0]["language"] == "de"

    def test_engine_is_kept_until_the_settings_change(self, tmp_path, engines):
        f = tmp_path / "note.mp3"
        f.write_bytes(b"audio")
        engines.served["faster-whisper"] = _Engine("faster-whisper")
        tool = AudioTranscribeTool()

        tool.execute(file_path=str(f), provider="local")
        tool.execute(file_path=str(f), provider="local")
        assert engines.asked == ["faster-whisper"]

        engines.config.speech.model = "small"
        tool.execute(file_path=str(f), provider="local")
        assert engines.asked == ["faster-whisper", "faster-whisper"]

    def test_missing_engine_is_an_error_not_a_cloud_call(self, tmp_path, engines):
        f = tmp_path / "note.mp3"
        f.write_bytes(b"audio")
        result = AudioTranscribeTool().execute(file_path=str(f), provider="local")
        assert result.success is False
        assert "No speech-to-text engine is ready" in result.content

    def test_engine_failure_is_reported(self, tmp_path, engines):
        f = tmp_path / "note.mp3"
        f.write_bytes(b"audio")
        engines.served["faster-whisper"] = _Engine(
            "faster-whisper", RuntimeError("bad audio")
        )
        result = AudioTranscribeTool().execute(file_path=str(f), provider="local")
        assert result.success is False
        assert result.content == "Transcription error: bad audio"

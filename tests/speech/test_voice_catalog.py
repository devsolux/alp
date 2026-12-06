"""Tests for the speech engines, Whisper models and voices Settings offers."""

from __future__ import annotations

import httpx
import pytest

from alp.speech import catalog
from alp.speech._discovery import DISCOVERY_ORDER
from alp.speech._tts_discovery import BACKEND_DEFAULT_VOICE, TTS_BACKEND_ORDER
from alp.speech.cartesia_tts import _cartesia_voices
from alp.speech.elevenlabs_tts import _voices
from alp.speech.kokoro_tts import KokoroTTSBackend, kokoro_voice
from alp.speech.openai_tts import OPENAI_VOICES, OpenAITTSBackend
from alp.speech.tts import VoiceInfo


def test_catalog_covers_every_discoverable_engine() -> None:
    assert set(catalog.STT_ENGINES) == set(DISCOVERY_ORDER)
    assert set(catalog.TTS_ENGINES) == set(TTS_BACKEND_ORDER)
    assert catalog.STT_ENGINE_ORDER == tuple(DISCOVERY_ORDER)


def test_default_whisper_model_is_offered() -> None:
    from alp.core.config import SpeechConfig

    assert SpeechConfig().model in catalog.WHISPER_MODEL_NAMES


def test_cloud_engines_need_their_key(monkeypatch: pytest.MonkeyPatch) -> None:
    engine = catalog.TTS_ENGINES["elevenlabs"]
    monkeypatch.delenv("ELEVENLABS_API_KEY", raising=False)
    assert not engine.local
    assert engine.missing() == "key"

    monkeypatch.setenv("ELEVENLABS_API_KEY", "  ")
    assert engine.missing() == "key"

    monkeypatch.setenv("ELEVENLABS_API_KEY", "sk-test")
    assert engine.missing() == ""


def test_local_engines_need_their_package(monkeypatch: pytest.MonkeyPatch) -> None:
    engine = catalog.TTS_ENGINES["kokoro"]
    monkeypatch.setattr(catalog.importlib.util, "find_spec", lambda name: None)
    assert engine.local
    assert engine.missing() == "package"

    monkeypatch.setattr(catalog.importlib.util, "find_spec", lambda name: object())
    assert engine.missing() == ""


@pytest.mark.parametrize(
    ("voice_id", "expected"),
    [
        ("bm_george", VoiceInfo("bm_george", "George", "en-GB", "male")),
        ("af_heart", VoiceInfo("af_heart", "Heart", "en-US", "female")),
        ("zf_xiaoxiao", VoiceInfo("zf_xiaoxiao", "Xiaoxiao", "zh-CN", "female")),
        ("ff_siwis", VoiceInfo("ff_siwis", "Siwis", "fr-FR", "female")),
    ],
)
def test_kokoro_voice_is_described_from_its_id(
    voice_id: str, expected: VoiceInfo
) -> None:
    assert kokoro_voice(voice_id) == expected


def test_static_voice_lists_include_the_default_voices() -> None:
    kokoro = {voice.id for voice in KokoroTTSBackend().available_voices()}
    openai = {voice.id for voice in OpenAITTSBackend(api_key="").available_voices()}

    assert BACKEND_DEFAULT_VOICE["kokoro"] in kokoro
    assert BACKEND_DEFAULT_VOICE["openai_tts"] in openai
    assert openai == set(OPENAI_VOICES)
    assert all(
        voice.language and voice.gender
        for voice in KokoroTTSBackend().available_voices()
    )


@pytest.mark.parametrize(
    "payload",
    [
        {"data": [{"id": "v1", "name": "Ava", "language": "en", "gender": "feminine"}]},
        [{"id": "v1", "name": "Ava", "language": "en", "gender": "feminine"}],
    ],
)
def test_cartesia_voices_accept_pages_and_lists(payload: object) -> None:
    assert _cartesia_voices(payload) == [VoiceInfo("v1", "Ava", "en", "female")]


def test_cartesia_voices_skip_entries_without_an_id() -> None:
    assert _cartesia_voices({"data": [{"name": "nameless"}, "junk"]}) == []
    with pytest.raises(ValueError):
        _cartesia_voices({"data": "nope"})


def test_elevenlabs_voices_read_names_languages_and_genders() -> None:
    response = httpx.Response(
        200,
        json={
            "voices": [
                {
                    "voice_id": "abc",
                    "name": "Rachel",
                    "labels": {"gender": "Female"},
                    "verified_languages": [{"language": "en", "locale": "en-US"}],
                },
                {"voice_id": "def", "labels": {"gender": "neutral", "language": "de"}},
            ]
        },
        request=httpx.Request("GET", "https://api.elevenlabs.io/v1/voices"),
    )

    assert _voices(response) == [
        VoiceInfo("abc", "Rachel", "en-US", "female"),
        VoiceInfo("def", "def", "de", ""),
    ]

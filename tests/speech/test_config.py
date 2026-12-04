"""Tests for speech configuration."""

from alp.core.config import ALPConfig, SpeechConfig


def test_speech_config_defaults():
    cfg = SpeechConfig()
    assert cfg.backend == "auto"
    assert cfg.model == "base"
    assert cfg.language == ""
    assert cfg.device == "auto"
    assert cfg.compute_type == "float16"


def test_alp_config_has_speech():
    cfg = ALPConfig()
    assert hasattr(cfg, "speech")
    assert isinstance(cfg.speech, SpeechConfig)
    assert cfg.speech.backend == "auto"


def test_alp_system_has_speech_backend():
    """ALPSystem has a speech_backend attribute."""
    from alp.system import ALPSystem

    assert "speech_backend" in ALPSystem.__dataclass_fields__

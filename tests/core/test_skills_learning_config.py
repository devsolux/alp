"""Tests for SkillsLearningConfig and its wiring into LearningConfig."""

from __future__ import annotations

from alp.core.config import LearningConfig, SkillsLearningConfig
from alp.core.paths import get_config_dir


class TestSkillsLearningConfig:
    def test_defaults(self):
        cfg = SkillsLearningConfig()
        # overlay_dir resolves under the env-aware ALP root (#462),
        # defaulting to <home>/learning/skills.
        assert cfg.overlay_dir == str(get_config_dir() / "learning" / "skills")


class TestLearningConfigSkillsField:
    def test_skills_field_present(self):
        cfg = LearningConfig()
        assert hasattr(cfg, "skills")
        assert isinstance(cfg.skills, SkillsLearningConfig)

"""Tests for LearningConfig and its integration into ALPConfig."""

from __future__ import annotations

from pathlib import Path

from alp.core.config import (
    ALPConfig,
    HardwareInfo,
    LearningConfig,
    generate_default_toml,
    load_config,
)


class TestLearningConfig:
    def test_defaults(self) -> None:
        cfg = LearningConfig()
        assert cfg.training_enabled is False
        assert cfg.routing.policy == "heuristic"

    def test_alp_config_has_learning(self) -> None:
        cfg = ALPConfig()
        assert hasattr(cfg, "learning")
        assert isinstance(cfg.learning, LearningConfig)
        assert cfg.learning.routing.policy == "heuristic"

    def test_toml_loading_with_learning(self, tmp_path: Path) -> None:
        toml_file = tmp_path / "config.toml"
        toml_file.write_text(
            '[learning.routing]\npolicy = "learned"\n\n'
            "[learning.agent.dspy]\nmin_traces = 7\n"
        )
        cfg = load_config(toml_file)
        assert cfg.learning.routing.policy == "learned"
        assert cfg.learning.agent.dspy.min_traces == 7

    def test_toml_loading_nested(self, tmp_path: Path) -> None:
        toml_file = tmp_path / "config.toml"
        toml_file.write_text(
            "[learning]\ntraining_enabled = true\n\n"
            '[learning.routing]\npolicy = "learned"\n'
        )
        cfg = load_config(toml_file)
        assert cfg.learning.training_enabled is True
        assert cfg.learning.routing.policy == "learned"

    def test_toml_loading_without_learning(self, tmp_path: Path) -> None:
        toml_file = tmp_path / "config.toml"
        toml_file.write_text("[engine]\n")
        cfg = load_config(toml_file)
        assert cfg.learning.routing.policy == "heuristic"

    def test_generate_default_toml_includes_learning(self) -> None:
        hw = HardwareInfo()
        toml_str = generate_default_toml(hw)
        assert "[learning.routing]" in toml_str
        assert 'policy = "heuristic"' in toml_str

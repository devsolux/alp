"""Tests for skills.sources config section."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from alp.core.config import SkillsConfig, SkillSourceConfig, load_config


class TestSkillSourceConfig:
    def test_default_filter_empty(self):
        cfg = SkillSourceConfig(source="hermes")
        assert cfg.source == "hermes"
        assert cfg.filter == {}
        assert cfg.url == ""

    def test_with_filter(self):
        cfg = SkillSourceConfig(
            source="hermes",
            filter={"category": ["research", "coding"]},
        )
        assert cfg.filter["category"] == ["research", "coding"]


class TestSkillsConfigWithSources:
    def test_default_no_sources(self):
        cfg = SkillsConfig()
        assert cfg.enabled is True
        assert cfg.active == ""
        assert cfg.sources == []

    def test_can_add_sources(self):
        cfg = SkillsConfig(
            sources=[
                SkillSourceConfig(source="hermes"),
                SkillSourceConfig(source="openclaw"),
            ]
        )
        assert len(cfg.sources) == 2
        assert cfg.sources[0].source == "hermes"

    def test_loads_source_tables_as_config_objects(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        monkeypatch.setenv("ALP_HOME", str(tmp_path / "home"))
        toml_file = tmp_path / "config.toml"
        toml_file.write_text(
            "[[skills.sources]]\n"
            'source = "hermes"\n'
            'filter = { category = ["productivity"] }\n\n'
            "[[skills.sources]]\n"
            'source = "github"\n'
            'url = "https://github.com/example/skill-library"\n'
        )

        load_config.cache_clear()
        try:
            cfg = load_config(toml_file)
        finally:
            load_config.cache_clear()

        assert cfg.skills.sources == [
            SkillSourceConfig(
                source="hermes",
                filter={"category": ["productivity"]},
            ),
            SkillSourceConfig(
                source="github",
                url="https://github.com/example/skill-library",
            ),
        ]


@pytest.mark.parametrize(
    "removed",
    ["auto_discover", "auto_sync", "nudge_interval", "max_depth"],
)
def test_removed_skills_keys_are_gone(removed: str) -> None:
    assert not hasattr(SkillsConfig(), removed)


def test_old_skills_keys_still_load_with_a_warning(
    tmp_path: Path, monkeypatch, caplog
) -> None:
    """A config written for the removed keys keeps loading; ALP warns."""
    monkeypatch.setenv("ALP_HOME", str(tmp_path / "home"))
    toml_file = tmp_path / "config.toml"
    toml_file.write_text(
        "[skills]\n"
        'active = "local:notes"\n'
        "auto_discover = true\n"
        "auto_sync = true\n"
        "nudge_interval = 15\n"
        "max_depth = 5\n\n"
        "[[skills.sources]]\n"
        'source = "hermes"\n'
        "auto_update = true\n"
    )

    load_config.cache_clear()
    try:
        with caplog.at_level(logging.WARNING, logger="alp.core.config"):
            cfg = load_config(toml_file)
    finally:
        load_config.cache_clear()

    assert cfg.skills.active == "local:notes"
    assert cfg.skills.sources == [SkillSourceConfig(source="hermes")]
    warned = " ".join(record.getMessage() for record in caplog.records)
    for key in (
        "skills.auto_discover",
        "skills.auto_sync",
        "skills.nudge_interval",
        "skills.max_depth",
        "skills.sources.auto_update",
    ):
        assert key in warned

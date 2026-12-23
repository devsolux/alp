"""Tests for the system prompt that ``[agent]`` configures."""

from __future__ import annotations

import pytest

from alp.agents.prompt_loader import configured_system_prompt
from alp.core.config import load_config


@pytest.fixture
def load_agent_section(tmp_path):
    """Load a config file with the given ``[agent]`` lines."""

    def load(*lines: str):
        path = tmp_path / "config.toml"
        path.write_text("\n".join(["[agent]", *lines]))
        return load_config(path)

    return load


def test_without_a_prompt(load_agent_section):
    assert configured_system_prompt(load_agent_section()) == ""


def test_inline_prompt_wins_over_the_file(load_agent_section, tmp_path):
    (tmp_path / "prompt.md").write_text("from the file")
    config = load_agent_section(
        'system_prompt = "inline"', 'system_prompt_path = "prompt.md"'
    )
    assert configured_system_prompt(config) == "inline"


@pytest.mark.parametrize("style", ["relative", "absolute", "home"])
def test_file(load_agent_section, tmp_path, monkeypatch, style):
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / "prompt.md").write_text("Sei höflich.\n", encoding="utf-8")
    path = {
        "relative": "prompt.md",
        "absolute": str(tmp_path / "prompt.md"),
        "home": "~/prompt.md",
    }[style]
    # A blank inline prompt counts as unset.
    config = load_agent_section(
        'system_prompt = "  "', f'system_prompt_path = "{path}"'
    )
    assert configured_system_prompt(config) == "Sei höflich."


def test_unreadable_file_is_reported(load_agent_section, tmp_path, caplog):
    config = load_agent_section('system_prompt_path = "missing.md"')
    assert configured_system_prompt(config) == ""
    assert str(tmp_path / "missing.md") in caplog.text

"""Templates expand ``system_prompt_template`` when an agent is created."""

from __future__ import annotations

import pytest

from alp.agents.manager import AgentManager
from alp.agents.service import AgentService

pytestmark = pytest.mark.usefixtures("builtin_agent_types")


def _from_template(tmp_path, **config):
    mgr = AgentManager(db_path=str(tmp_path / "test.db"))
    agent = AgentService(mgr).create(
        actor="test",
        name="Test Agent",
        template_id="research_monitor",
        config=config,
    )
    mgr.close()
    return agent


def test_template_prompt_includes_the_instruction(tmp_path):
    config = _from_template(tmp_path, instruction="Monitor AI safety papers")["config"]
    assert "Monitor AI safety papers" in config.get("system_prompt", "")
    assert "system_prompt_template" not in config


def test_template_without_instruction_still_has_a_prompt(tmp_path):
    config = _from_template(tmp_path)["config"]
    assert len(config["system_prompt"]) > 100


def test_template_icon_is_kept(tmp_path):
    assert _from_template(tmp_path)["config"].get("icon") == "🔬"

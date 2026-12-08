"""Live integration tests for the skills system.

These tests require a running Ollama instance with qwen3.5:4b.
Mark: live
"""

from __future__ import annotations

import copy

import pytest

from alp.core.config import load_config
from alp.core.events import EventBus, EventType
from alp.skills.packages import SkillPackageService, skill_manager_for
from alp.skills.tool_adapter import SkillTool
from alp.system import SystemBuilder


def _all_skills_config():
    """The user's config with every installed skill package active."""
    config = copy.deepcopy(load_config())
    config.skills.active = "*"
    return config


def _all_skills_manager(bus: EventBus, service: SkillPackageService):
    return skill_manager_for(service.select_active("*").packages, bus)


@pytest.mark.live
class TestSkillSystemIntegration:
    """Integration tests verifying skills flow end-to-end with a real engine."""

    def test_system_builder_discovers_skills(self):
        """SystemBuilder.build() loads the active packages and adds them to tools."""
        system = (
            SystemBuilder(_all_skills_config())
            .engine("ollama")
            .model("qwen3.5:4b")
            .build()
        )
        try:
            assert system.skill_manager is not None, "SkillManager should be created"
            skill_names = system.skill_manager.skill_names()
            assert len(skill_names) > 0, f"Should discover skills, got: {skill_names}"
            print(f"  Discovered skills: {skill_names}")

            # Verify skill tools are in the system tools list
            skill_tools = [t for t in system.tools if isinstance(t, SkillTool)]
            assert len(skill_tools) > 0, "Skill tools should be in system tools"
            print(f"  Skill tools in system: {[t.spec.name for t in skill_tools]}")
        finally:
            if hasattr(system, "close"):
                try:
                    system.close()
                except Exception:
                    pass

    def test_skill_catalog_in_system_prompt(self):
        """The skill catalog XML lists the built-in packages."""
        service = SkillPackageService.from_config(load_config())
        mgr = _all_skills_manager(EventBus(), service)

        catalog = mgr.get_catalog_xml()
        assert "<available_skills>" in catalog
        assert "email-draft" in catalog
        assert "web-summarize" in catalog
        print(f"  Catalog XML:\n{catalog}")

    def test_skill_tool_invocation_returns_content(self, tmp_path):
        """Invoking an instruction-only skill tool returns its instructions."""
        service = SkillPackageService(
            skills_dir=tmp_path / "skills", workspace_dir=None
        )
        created = service.create_local(
            "code-explainer",
            "Explain code in plain language",
            "Explain what the code does in plain language, step by step.",
        )
        assert created.ok, created.error
        bus = EventBus(record_history=True)
        mgr = _all_skills_manager(bus, service)

        tools = mgr.get_skill_tools()
        code_explainer = next(
            (t for t in tools if "code-explainer" in t.spec.name), None
        )
        assert code_explainer is not None, "code-explainer skill should exist"

        result = code_explainer.execute(task="explain a for loop")
        assert result.success
        assert "plain language" in result.content.lower(), (
            f"Should return instructions, got: {result.content[:200]}"
        )
        print(f"  code-explainer returned: {result.content[:200]}...")

        # Verify the bus is reachable (instruction-only skills don't run
        # a pipeline, so no SKILL_EXECUTE_* events here — tool-mode skills
        # emit them, covered in TestSkillEventsAndTracing below)
        assert bus.history is not None

    def test_agent_ask_with_skills_available(self):
        """Agent can answer a query with skills available in the tool list."""
        system = (
            SystemBuilder(_all_skills_config())
            .engine("ollama")
            .model("qwen3.5:4b")
            .tools(
                [
                    "think",
                    "calculator",
                ]
            )
            .build()
        )
        try:
            # The active packages should be loaded and added
            assert system.skill_manager is not None
            skill_count = len(system.skill_manager.skill_names())
            total_tools = len(system.tools)
            print(f"  Skills: {skill_count}, Total tools: {total_tools}")

            # The tools list should include both regular tools and skill tools
            tool_names = [t.spec.name for t in system.tools]
            print(f"  Tool names: {tool_names}")

            # Ask a simple question — agent should work normally
            result = system.ask("What is 2 + 2?")
            assert "content" in result
            content = result["content"]
            assert "4" in content, f"Expected '4' in response, got: {content[:200]}"
            print(f"  Agent response: {content[:200]}")
        finally:
            if hasattr(system, "close"):
                try:
                    system.close()
                except Exception:
                    pass


@pytest.mark.live
class TestSkillEventsAndTracing:
    """Verify skills emit proper events for the Learning pipeline."""

    def test_skill_execution_emits_events(self):
        """Running a structured skill emits SKILL_EXECUTE_START/END events."""
        from alp.core.types import ToolResult
        from alp.skills.executor import SkillExecutor
        from alp.skills.types import SkillManifest, SkillStep
        from alp.tools._stubs import BaseTool, ToolExecutor, ToolSpec

        class EchoTool(BaseTool):
            tool_id = "echo"

            @property
            def spec(self):
                return ToolSpec(name="echo", description="Echo")

            def execute(self, **params):
                return ToolResult(
                    tool_name="echo",
                    content=params.get("text", "echoed"),
                    success=True,
                )

        bus = EventBus(record_history=True)
        te = ToolExecutor([EchoTool()])
        executor = SkillExecutor(te, bus=bus)

        manifest = SkillManifest(
            name="test_traced",
            steps=[
                SkillStep(
                    tool_name="echo",
                    arguments_template='{"text": "hello"}',
                    output_key="result",
                ),
            ],
        )
        result = executor.run(manifest)
        assert result.success

        events = [(e.event_type, e.data) for e in bus.history]
        event_types = [e[0] for e in events]
        assert EventType.SKILL_EXECUTE_START in event_types
        assert EventType.SKILL_EXECUTE_END in event_types

        # Verify event data
        start_event = next(e for e in events if e[0] == EventType.SKILL_EXECUTE_START)
        assert start_event[1]["skill"] == "test_traced"
        end_event = next(e for e in events if e[0] == EventType.SKILL_EXECUTE_END)
        assert end_event[1]["success"] is True
        print("  Events correctly emitted with skill metadata")

"""Tests for orchestrator prompt registry."""

from __future__ import annotations

from typing import Any

from alp.core.types import ToolResult
from alp.learning.intelligence.orchestrator.prompt_registry import (
    build_system_prompt,
)
from alp.tools._stubs import BaseTool, ToolSpec


class _FakeTool(BaseTool):
    """Minimal tool whose spec is supplied by the test."""

    def __init__(self, name: str, category: str, description: str = "") -> None:
        self.tool_id = name
        self._spec = ToolSpec(
            name=name,
            description=description or f"{name} test tool description",
            category=category,
        )

    @property
    def spec(self) -> ToolSpec:
        return self._spec

    def execute(self, **params: Any) -> ToolResult:
        return ToolResult(tool_name=self._spec.name, content="", success=True)


class TestBuildSystemPrompt:
    def test_includes_tool_descriptions(self):
        prompt = build_system_prompt(
            [
                _FakeTool("prompt_reg_calc", "math", "Evaluates arithmetic"),
                _FakeTool("prompt_reg_think", "reasoning", "Scratchpad for plans"),
            ]
        )
        assert "prompt_reg_calc" in prompt
        assert "Evaluates arithmetic" in prompt
        assert "prompt_reg_think" in prompt
        assert "Scratchpad for plans" in prompt

    def test_includes_response_format(self):
        prompt = build_system_prompt([_FakeTool("prompt_reg_calc", "math")])
        assert "THOUGHT:" in prompt
        assert "TOOL:" in prompt
        assert "INPUT:" in prompt
        assert "FINAL_ANSWER:" in prompt

    def test_guide_groups_tools_by_category(self):
        prompt = build_system_prompt(
            [
                _FakeTool("prompt_reg_calc", "math"),
                _FakeTool("prompt_reg_util", "utility"),
                _FakeTool("prompt_reg_mem", "memory"),
                _FakeTool("prompt_reg_llm", "llm"),
            ]
        )
        assert "MATH PROBLEMS:\n- prompt_reg_calc" in prompt
        assert "UTILITY / CODING TASKS:\n- prompt_reg_util" in prompt
        assert "GENERAL Q&A / FACTUAL:\n- prompt_reg_mem" in prompt
        assert "REASONING/LOGIC:\n- prompt_reg_llm" in prompt

    def test_unknown_category_uses_uppercased_label(self):
        prompt = build_system_prompt([_FakeTool("prompt_reg_custom", "browser")])
        assert "BROWSER:\n- prompt_reg_custom" in prompt

    def test_missing_category_defaults_to_llm(self):
        prompt = build_system_prompt([_FakeTool("prompt_reg_plain", "")])
        assert "REASONING/LOGIC:\n- prompt_reg_plain" in prompt

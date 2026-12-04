"""Prompt registry for orchestrator structured mode.

Adapted from IPW's ``prompt_registry.py``.  Provides the canonical system
prompt template used by the structured-mode ``OrchestratorAgent``; tool
descriptions are generated from each tool's ``ToolSpec``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from alp.tools._stubs import BaseTool

PROMPT_VERSION = "1.0"

SYSTEM_PROMPT_TEMPLATE = """\
You are an intelligent orchestrator that solves tasks by \
delegating to the most appropriate tools.

Your job is to SELECT THE BEST TOOL for each task based on the tool's strengths.

=== AVAILABLE TOOLS ===
{tools_description}

=== TOOL SELECTION GUIDE ===
{tool_selection_guide}

=== RESPONSE FORMAT ===
You MUST respond in this EXACT format:

THOUGHT: <analyze the task and explain which tool is best and why>
TOOL: <exact tool name from the list>
INPUT: <input for the tool>

After getting tool results, either use another tool or give final answer:
THOUGHT: <analyze the result>
FINAL_ANSWER: <your final answer>

=== CRITICAL RULES ===
1. You MUST use at least one tool for EVERY task - never answer directly
2. Match the tool to the task type (see guide above)
3. For LLM tools, write clear prompts that will get good responses
4. Prefer specialized tools when available \
(calculator for math, code_interpreter for code)
5. For simple factual questions, use fast/cheap tools when available

NOW SOLVE THE TASK. You MUST use at least one tool - choose the best one for the task.
"""

# Category labels for tool selection guide auto-generation
_CAT_LABELS: dict[str, str] = {
    "math": "MATH PROBLEMS",
    "utility": "UTILITY / CODING TASKS",
    "memory": "GENERAL Q&A / FACTUAL",
    "llm": "REASONING/LOGIC",
}


def build_system_prompt(tools: list[BaseTool]) -> str:
    """Build the complete system prompt for the given tools.

    Tool descriptions are generated from each tool's ``ToolSpec`` (so MCP and
    other non-built-in tools get full descriptions), and the tool selection
    guide groups tools by ``ToolSpec.category``.

    Args:
        tools: The ``BaseTool`` instances available to the orchestrator.

    Returns:
        Complete system prompt string.
    """
    from alp.tools._stubs import build_tool_descriptions

    desc_text = build_tool_descriptions(tools, include_cost=True)

    # Auto-generate tool selection guide by grouping tools by category
    by_cat: dict[str, list[str]] = {}
    for t in tools:
        cat = t.spec.category or "llm"
        by_cat.setdefault(cat, []).append(t.spec.name)

    guide: list[str] = ["Choose tools based on task type:\n"]
    for cat, names in by_cat.items():
        label = _CAT_LABELS.get(cat, cat.upper())
        guide.append(f"{label}:")
        for n in names:
            guide.append(f"- {n}")
        guide.append("")

    return SYSTEM_PROMPT_TEMPLATE.format(
        tools_description=desc_text,
        tool_selection_guide="\n".join(guide),
    )


__all__ = [
    "build_system_prompt",
]

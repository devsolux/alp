"""SimpleAgent — single-turn query-to-response agent (no tool calling)."""

from __future__ import annotations

from typing import Any

from alp.agents._stubs import AgentContext, AgentResult, BaseAgent
from alp.core.registry import AgentRegistry


@AgentRegistry.register("simple")
class SimpleAgent(BaseAgent):
    """Single-turn agent: query -> model -> response.  No tool calling."""

    agent_id = "simple"
    supports_managed_tool_fallback = True

    def run(
        self,
        input: str,
        context: AgentContext | None = None,
        **kwargs: Any,
    ) -> AgentResult:
        """Single-turn: build messages, call engine, return result."""
        self._emit_turn_start(input)

        messages = self._build_messages(input, context)
        result = self._generate(messages)
        content = result.get("content", "")

        self._emit_turn_end(content_length=len(content))

        return AgentResult(
            content=content,
            turns=1,
            metadata={
                **(result.get("usage") or {}),
                "finish_reason": result.get("finish_reason", ""),
            },
        )


__all__ = ["SimpleAgent"]

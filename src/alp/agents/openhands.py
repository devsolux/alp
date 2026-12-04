"""OpenHandsAgent -- wraps the real openhands-sdk for AI-driven development.

Requires the ``openhands-sdk`` package (``uv sync --extra openhands``).
For the native CodeAct-style agent, see :mod:`alp.agents.native_openhands`.
"""

from __future__ import annotations

import os
from typing import Any

from alp.agents._stubs import AgentContext, AgentResult, BaseAgent
from alp.core.events import EventBus
from alp.core.registry import AgentRegistry
from alp.engine._stubs import InferenceEngine


@AgentRegistry.register("openhands")
class OpenHandsAgent(BaseAgent):
    """Agent that wraps the real openhands-sdk package.

    This is a thin adapter that delegates to the ``openhands-sdk``
    library for AI-driven software development tasks.  Requires
    ``openhands-sdk`` to be installed.
    """

    agent_id = "openhands"
    required_capabilities = ("code:execute", "file:read", "file:write")
    _default_temperature = 0.7
    _default_max_tokens = 1024

    def __init__(
        self,
        engine: InferenceEngine,
        model: str,
        *,
        bus: EventBus | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        workspace: str | None = None,
        api_key: str | None = None,
        capability_policy: Any | None = None,
        rate_limiter: Any | None = None,
        agent_id: str | None = None,
    ) -> None:
        super().__init__(
            engine,
            model,
            bus=bus,
            temperature=temperature,
            max_tokens=max_tokens,
            capability_policy=capability_policy,
            rate_limiter=rate_limiter,
            agent_id=agent_id,
        )
        self._workspace = workspace or os.getcwd()
        self._api_key = api_key or os.environ.get("LLM_API_KEY", "")

    def run(
        self,
        input: str,
        context: AgentContext | None = None,
        **kwargs: Any,
    ) -> AgentResult:
        denied = self._execution_denied_result()
        if denied is not None:
            return denied
        try:
            from openhands.sdk import (  # type: ignore[import-untyped]
                LLM,
                Agent,
                Conversation,
            )
        except ImportError:
            raise ImportError(
                "OpenHandsAgent requires the openhands-sdk package. "
                "Install it with: uv sync --extra openhands"
            ) from None

        self._emit_turn_start(input)

        llm = LLM(model=self._model, api_key=self._api_key)
        agent = Agent(llm=llm)
        conversation = Conversation(agent=agent, workspace=self._workspace)
        conversation.send_message(input)
        conversation.run()

        # Extract result from conversation
        messages = conversation.get_messages()
        content = messages[-1].content if messages else ""

        self._emit_turn_end(turns=1)
        return AgentResult(content=content, turns=1)


__all__ = ["OpenHandsAgent"]

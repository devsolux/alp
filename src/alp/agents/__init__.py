"""Agents primitive — multi-turn reasoning and tool use."""

from __future__ import annotations

from alp.agents._stubs import (
    AgentContext,
    AgentResult,
    BaseAgent,
    ToolUsingAgent,
)

# Import agent modules to trigger @AgentRegistry.register() decorators
try:
    import alp.agents.simple  # noqa: F401
except ImportError:
    pass

try:
    import alp.agents.orchestrator  # noqa: F401
except ImportError:
    pass

try:
    import alp.agents.native_react  # noqa: F401
except ImportError:
    pass

try:
    import alp.agents.native_openhands  # noqa: F401
except ImportError:
    pass

try:
    import alp.agents.openhands  # noqa: F401
except ImportError:
    pass

try:
    import alp.agents.rlm  # noqa: F401
except ImportError:
    pass

try:
    import alp.agents.claude_code  # noqa: F401
except ImportError:
    pass

try:
    import alp.agents.opencode  # noqa: F401
except ImportError:
    pass

try:
    import alp.agents.operative  # noqa: F401
except ImportError:
    pass

try:
    import alp.agents.monitor  # noqa: F401
except ImportError:
    pass

try:
    import alp.agents.monitor_operative  # noqa: F401
except ImportError:
    pass

try:
    import alp.agents.deep_research  # noqa: F401
except ImportError:
    pass

try:
    import alp.agents.morning_digest  # noqa: F401
except ImportError:
    pass

# Hybrid local+cloud paradigm agents (Minions, Conductor, Archon, Advisors,
# SkillOrchestra, ToolOrchestra). Each module registers under its own name
# via @AgentRegistry.register(). Optional deps may make some unavailable.
try:
    import alp.agents.hybrid  # noqa: F401
except ImportError:
    pass

__all__ = ["AgentContext", "AgentResult", "BaseAgent", "ToolUsingAgent"]

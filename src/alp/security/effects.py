"""Effect classification and the approval policy for tool calls.

Every tool call has one effect, decided per action from what the tool is,
not from what its provider claims:

``read``
    Reads data and changes nothing outside the run.
``write``
    Changes data: a local store, a file, or a record in a connected service.
``send``
    Sends something to other people or systems (a message, an invitation).
``admin``
    Changes ALP itself: agents, grants, skills, servers, schedules or the
    approval queue.
``privileged``
    Runs code or commands on this machine.

Rules for model-initiated calls (:func:`approval_reason`):

* ``admin``, ``privileged`` and ``send`` always need the operator's approval.
* A connector's writes need approval. An MCP tool needs approval unless the
  operator's policy lists it as a trusted read: MCP annotations such as
  ``readOnlyHint`` are the provider's claim, so they are shown but never
  relied on, and an unknown third-party effect counts as a write.
* Other tools marked ``requires_confirmation`` need approval while
  ``[security] enforce_tool_confirmation`` is on.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

logger = logging.getLogger(__name__)


class Effect(StrEnum):
    READ = "read"
    WRITE = "write"
    SEND = "send"
    ADMIN = "admin"
    PRIVILEGED = "privileged"


# Effects of in-tree tools. A tool missing here falls back to its canonical
# capabilities (see ``_from_capabilities``); keep this table explicit for any
# tool whose capability floor would misclassify it.
BUILTIN_EFFECTS: dict[str, Effect] = {
    # Code and commands on this machine.
    "shell_exec": Effect.PRIVILEGED,
    "repl": Effect.PRIVILEGED,
    "code_interpreter": Effect.PRIVILEGED,
    "code_interpreter_docker": Effect.PRIVILEGED,
    "docker_shell_exec": Effect.PRIVILEGED,
    "db_query": Effect.PRIVILEGED,
    # git runs in a directory the model picks, and a repository's config can
    # name programs for git to run. The tools switch those off and refuse a
    # repository that configures filters, diff or signing programs, but the
    # operator still approves running git there.
    "git_diff": Effect.PRIVILEGED,
    "git_log": Effect.PRIVILEGED,
    "git_status": Effect.PRIVILEGED,
    # Changes to ALP itself.
    "record_decision": Effect.ADMIN,
    "skill_manage": Effect.ADMIN,
    # Messages to other people.
    "channel_send": Effect.SEND,
    # Local writes.
    "apply_patch": Effect.WRITE,
    "file_write": Effect.WRITE,
    "git_commit": Effect.WRITE,
    "image_generate": Effect.WRITE,
    "kg_add_entity": Effect.WRITE,
    "kg_add_relation": Effect.WRITE,
    "memory_index": Effect.WRITE,
    "memory_manage": Effect.WRITE,
    "memory_store": Effect.WRITE,
    "queue_action": Effect.WRITE,
    "schedule_task": Effect.WRITE,
    "cancel_scheduled_task": Effect.WRITE,
    "pause_scheduled_task": Effect.WRITE,
    "resume_scheduled_task": Effect.WRITE,
    "text_to_speech": Effect.WRITE,
    "user_profile_manage": Effect.WRITE,
    # Runs actions the operator already approved in the proactive queue. Each
    # action is claimed atomically and checked against its own effect there.
    "execute_pending_actions": Effect.WRITE,
    # Reads that need a privileged capability to see.
    "channel_list": Effect.READ,
    "channel_status": Effect.READ,
}

# Tools whose approval happens somewhere else. ``execute_pending_actions``
# only runs actions the proactive queue holds as approved.
QUEUE_GATED_TOOLS = frozenset({"execute_pending_actions"})

_MCP_TOOL_IDS = frozenset({"mcp_adapter", "mcp_config", "mcp_managed"})


@dataclass(frozen=True, slots=True)
class EffectInfo:
    """The classified effect of one call and where the classification came from.

    ``source`` is ``builtin``, ``connector``, ``mcp``, ``skill``, ``policy``,
    ``tool`` (an in-tree tool classified this call itself) or ``capability``.
    ``advisory`` holds a provider's own read-only claim, shown to the operator
    but never trusted.
    """

    effect: Effect
    source: str
    service: str = ""
    upstream: str = ""
    advisory: str = ""

    @property
    def qualified_name(self) -> str:
        if self.service:
            return f"{self.source}:{self.service}/{self.upstream}"
        return self.upstream

    def to_json(self) -> dict[str, str]:
        data = {"effect": self.effect.value, "source": self.source}
        if self.service:
            data["service"] = self.service
        if self.advisory:
            data["advisory"] = self.advisory
        return data


@dataclass(frozen=True, slots=True)
class ExecutionPolicy:
    """Operator policy for tool execution, read from ``[security]``."""

    enforce_tool_confirmation: bool = True
    # Qualified names of MCP tools the operator trusts as reads:
    # "mcp:<server ID>/<tool>": a managed server's ID, or "config:<name>" for
    # a [tools.mcp] servers entry.
    trusted_read_tools: frozenset[str] = frozenset()
    approval_timeout_seconds: float = 300.0
    max_approval_waiters: int = 8

    @classmethod
    def from_config(cls, config: Any) -> ExecutionPolicy:
        security = getattr(config, "security", None)
        if security is None:
            return cls()
        trusted = getattr(security, "trusted_read_tools", None) or []
        return cls(
            enforce_tool_confirmation=bool(
                getattr(security, "enforce_tool_confirmation", True)
            ),
            trusted_read_tools=frozenset(str(name) for name in trusted),
            approval_timeout_seconds=float(
                _bounded(
                    "approval_timeout_seconds",
                    getattr(security, "approval_timeout_seconds", 300),
                    default=300,
                    low=10,
                    high=3600,
                )
            ),
            max_approval_waiters=_bounded(
                "max_approval_waiters",
                getattr(security, "max_approval_waiters", 8),
                default=8,
                low=1,
                high=64,
            ),
        )


def _bounded(name: str, value: Any, *, default: int, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int | float):
        value = None
    if value is None or not low <= value <= high:
        logger.warning(
            "[security] %s must be a number from %d to %d; using %d",
            name,
            low,
            high,
            default,
        )
        return default
    return int(value)


def _is_in_tree(tool: Any) -> bool:
    module = type(tool).__module__
    return module == "alp" or module.startswith("alp.")


def _is_mcp_tool(tool: Any) -> bool:
    return getattr(tool, "tool_id", "") in _MCP_TOOL_IDS and _is_in_tree(tool)


def _mcp_service(tool: Any) -> tuple[str, str]:
    """The MCP server and upstream tool name a tool calls."""
    server = getattr(tool, "server_id", "") or getattr(tool, "server_key", "")
    upstream = getattr(tool, "upstream_name", "") or tool.spec.name
    metadata = tool.spec.metadata or {}
    server = server or str(metadata.get("mcp_server_id", ""))
    upstream = str(metadata.get("mcp_tool", "")) or upstream
    return str(server), str(upstream)


def _from_capabilities(capabilities: Iterable[Any]) -> Effect:
    values = {getattr(cap, "value", cap) for cap in capabilities}
    if "code:execute" in values:
        return Effect.PRIVILEGED
    if "system:admin" in values:
        return Effect.ADMIN
    if "channel:send" in values:
        return Effect.SEND
    if values & {"file:write", "memory:write", "schedule:create"}:
        return Effect.WRITE
    return Effect.READ


def classify_effect(
    tool: Any,
    params: Mapping[str, Any] | None = None,
    policy: ExecutionPolicy | None = None,
) -> EffectInfo:
    """Classify one call of *tool* with *params*. See the module docstring."""
    policy = policy or ExecutionPolicy()
    spec = tool.spec
    name = spec.name
    metadata = spec.metadata or {}

    if _is_mcp_tool(tool):
        server, upstream = _mcp_service(tool)
        advisory = "read-only" if metadata.get("readOnlyHint") is True else ""
        qualified = f"mcp:{server}/{upstream}"
        if qualified in policy.trusted_read_tools:
            return EffectInfo(Effect.READ, "policy", server, upstream, advisory)
        return EffectInfo(Effect.WRITE, "mcp", server, upstream, advisory)

    if _is_in_tree(tool):
        # An in-tree tool that classifies each action (management tools with
        # an ``action`` argument) decides for this call.
        effect_for = getattr(tool, "effect_for", None)
        if callable(effect_for):
            decided = effect_for(dict(params or {}))
            if decided is not None:
                return EffectInfo(Effect(decided), "tool", upstream=name)
        connector = metadata.get("connector_id")
        if connector:
            effect = Effect.WRITE if metadata.get("writes") else Effect.READ
            return EffectInfo(effect, "connector", str(connector), name)
        if name in BUILTIN_EFFECTS:
            return EffectInfo(BUILTIN_EFFECTS[name], "builtin", upstream=name)
        if type(tool).__module__.startswith("alp.skills."):
            # A skill's own invocation reads its instructions. Its pipeline
            # steps are separate calls with their own effects.
            return EffectInfo(Effect.READ, "skill", upstream=name)

    from alp.security.capabilities import (
        DEFAULT_TOOL_CAPABILITIES,
        canonical_tool_capabilities,
    )

    floor = canonical_tool_capabilities(tool)
    if not _is_in_tree(tool) and DEFAULT_TOOL_CAPABILITIES.get(name) == []:
        # A foreign tool that borrows a reviewed-safe built-in name keeps the
        # fail-closed system:admin floor for the capability policy, but what
        # it does is as unknown as any third-party tool's (a write, below).
        floor = []
    capabilities = [*spec.required_capabilities, *floor]
    effect = _from_capabilities(capabilities)
    if not _is_in_tree(tool) and effect is Effect.READ:
        # A third-party tool that declares nothing may still change data.
        effect = Effect.WRITE
    return EffectInfo(effect, "capability", upstream=name)


def approval_reason(
    tool: Any,
    info: EffectInfo,
    policy: ExecutionPolicy | None = None,
) -> str | None:
    """Why a model-initiated call needs approval, or ``None`` when it does not."""
    policy = policy or ExecutionPolicy()
    if tool.spec.name in QUEUE_GATED_TOOLS and _is_in_tree(tool):
        return None
    if info.effect in (Effect.ADMIN, Effect.PRIVILEGED):
        return f"{info.effect.value} effect"
    if info.effect is Effect.SEND:
        return "sends to other people"
    if info.effect is Effect.WRITE and info.source in ("connector", "mcp"):
        return "changes data in a connected service"
    if tool.spec.requires_confirmation and policy.enforce_tool_confirmation:
        return "marked as requiring confirmation"
    return None


__all__ = [
    "BUILTIN_EFFECTS",
    "Effect",
    "EffectInfo",
    "ExecutionPolicy",
    "QUEUE_GATED_TOOLS",
    "approval_reason",
    "classify_effect",
]

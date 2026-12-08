"""Canonical managed-agent tool resolution.

Managed agents can run through streaming HTTP, immediate/scheduled ticks, or
the persistent-agent CLI.  Those paths must bind the same live tool instances:
agent-type grants first, then configured native tools, then the tools of
connected connectors, then MCP adapters. When the connector and MCP tools are
more than ``[tools] max_advertised_tools``, they are reached through
``find_tools`` and ``call_tool`` (:mod:`alp.agents.tool_catalog`) instead of
being advertised one by one.
"""

from __future__ import annotations

import importlib
import logging
import sys
import weakref
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

BROWSER_SUB_TOOLS = (
    "browser_navigate",
    "browser_click",
    "browser_type",
    "browser_screenshot",
    "browser_extract",
    "browser_axtree",
)

_MEMORY_TOOLS = frozenset(
    {"retrieval", "memory_store", "memory_search", "memory_index", "memory_retrieve"}
)
_CHANNEL_TOOLS = frozenset({"channel_send", "channel_list", "channel_status"})
# Connector and MCP tools beyond this many are found and called through
# find_tools/call_tool. ``[tools] max_advertised_tools`` overrides it.
DEFAULT_MAX_ADVERTISED_TOOLS = 40
# Advertised directly even when the rest is deferred: the search over
# everything the connectors indexed.
_ALWAYS_ADVERTISED = frozenset({"connectors_search"})


class _SpecOverrideTool:
    """Delegate execution while exposing an agent-configured OpenAI schema."""

    def __init__(self, wrapped: Any, advertised_spec: dict[str, Any]) -> None:
        self._wrapped = wrapped
        self._advertised_spec = advertised_spec

    @property
    def spec(self) -> Any:
        base = self._wrapped.spec
        function = self._advertised_spec.get("function", {})
        return replace(
            base,
            name=function.get("name", base.name),
            description=function.get("description", base.description),
            parameters=function.get("parameters", base.parameters),
        )

    def execute(self, **params: Any) -> Any:
        return self._wrapped.execute(**params)

    def to_openai_function(self) -> dict[str, Any]:
        return self._advertised_spec

    def __getattr__(self, name: str) -> Any:
        return getattr(self._wrapped, name)


def _tool_name(tool: Any) -> str:
    try:
        return str(tool.spec.name)
    except Exception:
        return ""


def _spec_name(spec: Mapping[str, Any]) -> str:
    function = spec.get("function")
    if not isinstance(function, Mapping):
        return ""
    name = function.get("name")
    return str(name) if name else ""


def _openai_spec(tool: Any) -> dict[str, Any]:
    to_openai_function = getattr(tool, "to_openai_function", None)
    if callable(to_openai_function):
        try:
            advertised = to_openai_function()
        except Exception:
            logger.debug(
                "Failed to build advertised schema for tool %r; falling back "
                "to its ToolSpec",
                _tool_name(tool),
                exc_info=True,
            )
        else:
            if isinstance(advertised, Mapping) and _spec_name(advertised):
                return dict(advertised)
            logger.debug(
                "Tool %r returned an invalid advertised schema; falling back "
                "to its ToolSpec",
                _tool_name(tool),
            )

    spec = tool.spec
    return {
        "type": "function",
        "function": {
            "name": spec.name,
            "description": spec.description,
            "parameters": spec.parameters,
        },
    }


def _close_resources(resources: tuple[Any, ...]) -> None:
    for resource in reversed(resources):
        close = getattr(resource, "close", None)
        if callable(close):
            try:
                close()
            except Exception:
                logger.debug("Failed to close resolved tool resource", exc_info=True)


@dataclass
class ResolvedAgentTools:
    """One resolved toolkit, with views for agent loops and raw streaming."""

    instances: list[Any] = field(default_factory=list)
    extra_specs: list[dict[str, Any]] = field(default_factory=list)
    advertised_specs: list[dict[str, Any]] = field(default_factory=list)
    owned_resources: list[Any] = field(default_factory=list, repr=False)
    # Readiness of each assigned skill (skill ID -> status JSON).
    skill_status: dict[str, dict[str, Any]] = field(default_factory=dict)
    _closed: bool = field(default=False, init=False, repr=False)
    _finalizer: weakref.finalize = field(init=False, repr=False)

    def __post_init__(self) -> None:
        # This fallback covers exceptions anywhere after resolution, including
        # before an executor/response installs its normal explicit cleanup.
        self._finalizer = weakref.finalize(
            self,
            _close_resources,
            tuple(self.owned_resources),
        )

    @property
    def by_name(self) -> dict[str, Any]:
        return {name: tool for tool in self.instances if (name := _tool_name(tool))}

    @property
    def openai_specs(self) -> list[dict[str, Any]]:
        specs: list[dict[str, Any]] = []
        seen: set[str] = set()
        advertised = self.advertised_specs
        if not advertised:
            advertised = [*map(_openai_spec, self.instances), *self.extra_specs]
        for spec in advertised:
            name = _spec_name(spec)
            if name and name in seen:
                continue
            specs.append(spec)
            if name:
                seen.add(name)
        return specs

    def close(self) -> None:
        """Close request-local resources; MCP connections belong to the runtime."""

        if self._closed:
            return
        self._closed = True
        self._finalizer()

    def __enter__(self) -> ResolvedAgentTools:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()


def agent_supports_tools(agent_type: str) -> bool:
    """Whether a managed agent type can call tools during its runs.

    Agent types that drive an external program (``claude_code``,
    ``opencode``) do not; MCP discovery is skipped for them.
    """
    from alp.core.registry import AgentRegistry

    try:
        import alp.agents  # noqa: F401
    except Exception:
        pass
    if not agent_type or not AgentRegistry.contains(agent_type):
        return False
    agent_cls = AgentRegistry.get(agent_type)
    return bool(
        getattr(agent_cls, "accepts_tools", False)
        or getattr(agent_cls, "supports_managed_tool_fallback", False)
    )


def ensure_registries_populated() -> None:
    """Populate tool/channel registries, including after tests clear them."""

    from alp.core.registry import ChannelRegistry, ToolRegistry

    try:
        import alp.channels  # noqa: F401
    except Exception:
        pass

    try:
        import alp.tools  # noqa: F401
    except Exception:
        pass

    browser_modules = ("alp.tools.browser", "alp.tools.browser_axtree")
    for module_name in browser_modules:
        try:
            importlib.import_module(module_name)
        except Exception:
            pass

    if not ChannelRegistry.keys():
        for module_name in list(sys.modules):
            if module_name.startswith("alp.channels.") and not module_name.endswith(
                "_stubs"
            ):
                try:
                    importlib.reload(sys.modules[module_name])
                except Exception:
                    pass

    if not ToolRegistry.keys():
        for module_name in list(sys.modules):
            if (
                module_name.startswith("alp.tools.")
                and not module_name.endswith("_stubs")
                and not module_name.endswith("agent_tools")
            ):
                try:
                    importlib.reload(sys.modules[module_name])
                except Exception:
                    pass

    if not any(ToolRegistry.contains(name) for name in BROWSER_SUB_TOOLS):
        for module_name in browser_modules:
            module = sys.modules.get(module_name)
            if module is not None:
                try:
                    importlib.reload(module)
                except Exception:
                    pass


def instantiate_registered_tool(
    tool_cls: Any,
    name: str,
    *,
    engine: Any,
    model: str,
    memory_backend: Any = None,
    channel_backend: Any = None,
    app_config: Any = None,
) -> Any:
    """Instantiate a registry tool with its runtime dependencies."""
    from alp.tools._stubs import is_control_tool

    if is_control_tool(tool_cls):
        # Control tools belong to the operator's chat, never to an agent.
        raise ValueError(f"{name!r} is a control tool")
    if name in _MEMORY_TOOLS:
        if memory_backend is None:
            logger.warning(
                "Memory tool %r instantiated without a backend — calls will "
                "return no results.",
                name,
            )
        return tool_cls(backend=memory_backend)
    if name in _CHANNEL_TOOLS:
        if channel_backend is None:
            logger.warning(
                "Channel tool %r instantiated without a channel — calls will "
                "fail with 'No channel backend configured'.",
                name,
            )
        return tool_cls(channel=channel_backend)
    if name == "llm":
        return tool_cls(engine=engine, model=model)
    from alp.tools._paths import file_tool_kwargs

    return tool_cls(**file_tool_kwargs(name, app_config))


def build_deep_research_tools(
    engine: Any,
    model: str,
    knowledge_db_path: str | Path | None = None,
) -> list[Any]:
    """Construct the live knowledge tools granted to ``deep_research``."""

    if not knowledge_db_path:
        from alp.core.config import DEFAULT_CONFIG_DIR

        knowledge_db_path = DEFAULT_CONFIG_DIR / "knowledge.db"

    path = Path(knowledge_db_path)
    if not path.exists():
        return []

    from alp.connectors.retriever import TwoStageRetriever
    from alp.connectors.store import KnowledgeStore
    from alp.tools.knowledge_search import KnowledgeSearchTool
    from alp.tools.knowledge_sql import KnowledgeSQLTool
    from alp.tools.scan_chunks import ScanChunksTool
    from alp.tools.think import ThinkTool

    store = KnowledgeStore(str(path))
    try:
        retriever = TwoStageRetriever(store)
        return [
            KnowledgeSearchTool(retriever=retriever),
            KnowledgeSQLTool(store=store),
            ScanChunksTool(store=store, engine=engine, model=model),
            ThinkTool(),
        ]
    except Exception:
        store.close()
        raise


def _normalized_tool_config(tool_config: Any) -> list[Any]:
    if not tool_config:
        return []
    if isinstance(tool_config, str):
        return [part.strip() for part in tool_config.split(",") if part.strip()]
    if isinstance(tool_config, Mapping):
        return [dict(tool_config)]
    try:
        return list(tool_config)
    except TypeError:
        return []


def resolve_agent_tools(
    agent_record: Mapping[str, Any],
    *,
    engine: Any,
    model: str,
    memory_backend: Any = None,
    channel_backend: Any = None,
    mcp_tools: Iterable[Any] = (),
    connector_tools: Iterable[Any] = (),
    knowledge_db_path: str | Path | None = None,
    app_config: Any = None,
    skills: Sequence[Any] = (),
    bus: Any = None,
    tool_scope: frozenset[str] | None = None,
    extra_tools: Sequence[Any] = (),
    capability_policy: Any = None,
    rate_limiter: Any = None,
) -> ResolvedAgentTools:
    """Resolve the effective live toolkit for a managed agent.

    Resolution is stable and first-wins: agent-type grants take precedence
    over configured registry tools, then connector tools, then MCP tools.
    *mcp_tools* must already be the agent's grant (``McpRuntime.agent_tools``)
    and *connector_tools* its granted connectors' tools
    (``agent_connector_tools``); ``config["mcp_tools"] = false`` and
    ``config["connector_tools"] = false`` still exclude them here.

    *skills* are the agent's assigned skills
    (``alp.agents.skill_access.load_assigned_skills``). Each runnable one is
    added as a tool whose pipeline is limited to this toolkit; the others are
    left out and reported in ``skill_status``. Skill steps run under
    *capability_policy* and *rate_limiter*, like the agent's direct calls.

    *tool_scope* (a delegated team task) keeps only the named tools, never an
    admin or control tool, and builds skills over that narrowed toolkit.
    *extra_tools* are added last, outside the scope (a lead's ``delegate``).
    """

    ensure_registries_populated()
    from alp.core.registry import ChannelRegistry, ToolRegistry

    config = agent_record.get("config") or {}
    if not isinstance(config, Mapping):
        config = {}

    instances: list[Any] = []
    extra_specs: list[dict[str, Any]] = []
    advertised_specs: list[dict[str, Any]] = []
    owned_resources: list[Any] = []
    seen: set[str] = set()

    def in_scope(tool: Any) -> bool:
        if tool_scope is None:
            return True
        name = _tool_name(tool)
        return bool(name) and name in tool_scope and not is_admin_tool(tool)

    def add_instance(
        tool: Any,
        *,
        advertised_spec: dict[str, Any] | None = None,
    ) -> None:
        name = _tool_name(tool)
        if not name or name in seen or not in_scope(tool):
            return
        instances.append(tool)
        advertised_specs.append(advertised_spec or _openai_spec(tool))
        seen.add(name)

    use_mcp = config.get("mcp_tools", True) is not False
    mcp_tool_list = list(mcp_tools) if use_mcp else []
    use_connectors = config.get("connector_tools", True) is not False
    connector_tool_list = list(connector_tools) if use_connectors else []
    mcp_by_name: dict[str, Any] = {}
    for tool in mcp_tool_list:
        name = _tool_name(tool)
        if name and name not in mcp_by_name:
            mcp_by_name[name] = tool

    if agent_record.get("agent_type") == "deep_research":
        granted_tools = build_deep_research_tools(
            engine=engine,
            model=model,
            knowledge_db_path=knowledge_db_path,
        )
        owned_ids: set[int] = set()
        for tool in granted_tools:
            resource = getattr(tool, "_store", None)
            if (
                resource is not None
                and callable(getattr(resource, "close", None))
                and id(resource) not in owned_ids
            ):
                owned_resources.append(resource)
                owned_ids.add(id(resource))
            add_instance(tool)

    for entry in _normalized_tool_config(config.get("tools")):
        if isinstance(entry, Mapping):
            raw_spec = entry if isinstance(entry, dict) else dict(entry)
            name = _spec_name(raw_spec)
            if name and name in seen:
                continue

            backing_tool = None
            if name and not ChannelRegistry.contains(name):
                if ToolRegistry.contains(name):
                    try:
                        backing_tool = instantiate_registered_tool(
                            ToolRegistry.get(name),
                            name,
                            engine=engine,
                            model=model,
                            memory_backend=memory_backend,
                            channel_backend=channel_backend,
                            app_config=app_config,
                        )
                    except Exception as exc:
                        logger.warning(
                            "Could not instantiate tool '%s' (%s) — "
                            "advertising its custom spec without execution",
                            name,
                            exc,
                        )
                elif name in mcp_by_name:
                    backing_tool = mcp_by_name[name]

            if backing_tool is not None:
                add_instance(
                    _SpecOverrideTool(backing_tool, raw_spec),
                    advertised_spec=raw_spec,
                )
            else:
                logger.warning(
                    "Custom tool spec '%s' has no registered or MCP execution "
                    "backend — dropping",
                    name or "<unnamed>",
                )
            continue
        if not isinstance(entry, str):
            continue

        names = BROWSER_SUB_TOOLS if entry == "browser" else (entry,)
        for name in names:
            if name in seen:
                continue
            if ChannelRegistry.contains(name):
                continue
            if not ToolRegistry.contains(name):
                logger.warning(
                    "Tool '%s' referenced in agent config but not in ToolRegistry",
                    name,
                )
                continue
            try:
                add_instance(
                    instantiate_registered_tool(
                        ToolRegistry.get(name),
                        name,
                        engine=engine,
                        model=model,
                        memory_backend=memory_backend,
                        channel_backend=channel_backend,
                        app_config=app_config,
                    )
                )
            except Exception as exc:
                logger.warning(
                    "Could not instantiate tool '%s' (%s) — dropping", name, exc
                )

    # Connector and MCP tools that no configured entry already claimed.
    service_tools: list[Any] = []
    service_names: set[str] = set()
    for tool in [*connector_tool_list, *mcp_tool_list]:
        name = _tool_name(tool)
        if name and name not in seen and name not in service_names and in_scope(tool):
            service_tools.append(tool)
            service_names.add(name)
    # Skills check their requirements against every tool the agent has,
    # including service tools that end up behind find_tools/call_tool.
    skill_toolkit = None
    if skills:
        from alp.agents.skill_access import build_skill_tools

        skill_toolkit = build_skill_tools(
            skills,
            [*instances, *service_tools],
            bus=bus,
            agent_id=str(agent_record.get("id") or ""),
            capability_policy=capability_policy,
            rate_limiter=rate_limiter,
        )
        for tool in skill_toolkit.tools:
            add_instance(tool)

    budget = _max_advertised_tools(app_config)
    # A scoped toolkit names every tool explicitly: advertise them all.
    if tool_scope is not None or len(service_tools) <= budget:
        for tool in service_tools:
            add_instance(tool)
    else:
        from alp.agents.tool_catalog import CallToolTool, FindToolsTool

        deferred: dict[str, Any] = {}
        for tool in service_tools:
            name = _tool_name(tool)
            if name in _ALWAYS_ADVERTISED:
                add_instance(tool)
            else:
                deferred[name] = tool
        if deferred:
            add_instance(FindToolsTool(deferred))
            add_instance(CallToolTool(deferred))
        logger.info(
            "Agent %s: %d connector/MCP tools exceed the %d advertised; "
            "reachable through find_tools and call_tool",
            agent_record.get("name") or agent_record.get("id") or "?",
            len(deferred),
            budget,
        )

    if tool_scope is not None:
        extra_specs = []
    for tool in extra_tools:
        name = _tool_name(tool)
        if name and name not in seen:
            instances.append(tool)
            advertised_specs.append(_openai_spec(tool))
            seen.add(name)

    return ResolvedAgentTools(
        instances=instances,
        extra_specs=extra_specs,
        advertised_specs=advertised_specs,
        owned_resources=owned_resources,
        skill_status=skill_toolkit.statuses if skill_toolkit is not None else {},
    )


def is_admin_tool(tool: Any) -> bool:
    """A control tool or one that needs ``system:admin`` (kept out of teams)."""
    from alp.tools._stubs import is_control_tool

    if is_control_tool(tool):
        return True
    spec = getattr(tool, "spec", None)
    caps = getattr(spec, "required_capabilities", None) or ()
    return any(str(getattr(cap, "value", cap)) == "system:admin" for cap in caps)


def _max_advertised_tools(app_config: Any) -> int:
    tools_config = getattr(app_config, "tools", None)
    value = getattr(tools_config, "max_advertised_tools", None)
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return DEFAULT_MAX_ADVERTISED_TOOLS


def resolve_tool_specs(tool_config: Any) -> list[dict[str, Any]]:
    """Return the OpenAI tool specs for *tool_config* without keeping instances."""

    specs: list[dict[str, Any]] = []
    seen: set[str] = set()
    for entry in _normalized_tool_config(tool_config):
        if isinstance(entry, dict):
            specs.append(entry)
            name = _spec_name(entry)
            if name:
                seen.add(name)
            continue
        resolved = resolve_agent_tools(
            {"config": {"tools": [entry]}},
            engine=None,
            model="",
        )
        for spec in resolved.openai_specs:
            name = _spec_name(spec)
            if name and name in seen:
                continue
            specs.append(spec)
            if name:
                seen.add(name)
    return specs


__all__ = [
    "BROWSER_SUB_TOOLS",
    "DEFAULT_MAX_ADVERTISED_TOOLS",
    "ResolvedAgentTools",
    "agent_supports_tools",
    "build_deep_research_tools",
    "ensure_registries_populated",
    "instantiate_registered_tool",
    "resolve_agent_tools",
    "resolve_tool_specs",
]

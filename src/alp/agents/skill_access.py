"""The skills a managed agent is assigned, checked against what it may use.

An agent runs only the skill packages assigned to it (``agents.db``), never
the chat's ``[skills].active`` selection. Each assigned skill is checked
against the agent's effective toolkit, the same one its run uses:

* A missing required item hides the skill from the model and it cannot be
  invoked. A missing optional item only degrades it.
* A skill's pipeline may use only its ``allowed-tools`` (or, without that
  field, the agent's whole toolkit), plus the tools its MCP slots resolve to.
  It can never reach a tool the agent itself does not have.
* Nested skills resolve only among the agent's own runnable skills.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from alp.skills.requirements import (
    CONFIG_SERVER_PREFIX,
    RequirementsError,
    RequirementStatus,
    ToolkitView,
    check_requirements,
    requirements_of,
    toolkit_view,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class AssignedSkill:
    """One assignment, with its package loaded (or why it could not be)."""

    skill_id: str
    active: bool
    slots: Mapping[str, str]
    manifest: Any = None
    problems: tuple[str, ...] = ()


def load_assigned_skills(
    manager: Any, agent_id: str, packages: Any
) -> list[AssignedSkill]:
    """The agent's assignments with their manifests from *packages*.

    *packages* is the skill package service (``get(skill_id)`` returns an
    object with ``manifest`` and ``problems``, or ``None``).
    """
    out: list[AssignedSkill] = []
    for row in manager.list_skill_assignments(agent_id=agent_id):
        package = None
        problems: tuple[str, ...] = ()
        if packages is None:
            problems = ("The skill catalog is not available",)
        else:
            try:
                package = packages.get(row["skill_id"])
            except Exception:
                logger.warning(
                    "Could not load skill %s", row["skill_id"], exc_info=True
                )
            if package is None:
                problems = ("The skill package is not installed",)
            else:
                problems = tuple(getattr(package, "problems", ()) or ())
        out.append(
            AssignedSkill(
                skill_id=row["skill_id"],
                active=bool(row["active"]),
                slots=dict(row.get("slots") or {}),
                manifest=getattr(package, "manifest", None),
                problems=problems,
            )
        )
    return out


def skill_packages_for(holder: Any, config: Any = None) -> Any:
    """The skill package service kept on *holder* (app state or system).

    Built from *config* on first use and cached on *holder*; ``None`` when
    it cannot be built (the agent then runs without skills).
    """
    packages = getattr(holder, "skill_packages", None)
    if packages is not None:
        return packages
    try:
        from alp.skills.packages import SkillPackageService

        if config is None:
            from alp.core.config import load_config

            config = load_config()
        from alp.skills.packages import agent_store_assignments

        packages = SkillPackageService.from_config(
            config, assignments=agent_store_assignments(config)
        )
    except Exception:
        logger.warning("Skill packages are not available", exc_info=True)
        return None
    try:
        holder.skill_packages = packages
    except Exception:
        pass
    return packages


@dataclass(slots=True)
class SkillToolkit:
    """The skill tools for one run and the status of every assignment."""

    tools: list[Any] = field(default_factory=list)
    statuses: dict[str, dict[str, Any]] = field(default_factory=dict)


def _status_json(
    assigned: AssignedSkill, status: RequirementStatus | None, reason: str = ""
) -> dict[str, Any]:
    data: dict[str, Any] = {
        "skill_id": assigned.skill_id,
        "active": assigned.active,
        "slots": dict(assigned.slots),
        "package_problems": list(assigned.problems),
    }
    if status is None:
        data["state"] = "unavailable"
        data["problems"] = []
        data["reason"] = reason
    else:
        data.update(status.to_json())
        if reason:
            data["reason"] = reason
    return data


def check_assigned(
    assigned: AssignedSkill, view: ToolkitView
) -> tuple[RequirementStatus | None, str]:
    """The requirement status of one assignment, or ``(None, reason)``."""
    if not assigned.active:
        return None, "Turned off for this agent"
    if assigned.manifest is None or assigned.problems:
        return None, "; ".join(assigned.problems) or "The skill could not be loaded"
    try:
        requirements = requirements_of(assigned.manifest)
    except RequirementsError as exc:
        return None, f"Invalid requirements: {exc}"
    return check_requirements(requirements, view, assigned.slots), ""


def build_skill_tools(
    assigned: Sequence[AssignedSkill],
    agent_tools: Sequence[Any],
    *,
    bus: Any = None,
    agent_id: str = "",
    capability_policy: Any = None,
    rate_limiter: Any = None,
) -> SkillToolkit:
    """Wrap the agent's runnable skills as tools over its own toolkit.

    Each step runs under the agent's *capability_policy* and *rate_limiter*,
    the same checks as a direct call to that tool.
    """
    from alp.core.events import EventBus
    from alp.skills.executor import SkillExecutor
    from alp.skills.tool_adapter import SkillTool
    from alp.tools._stubs import ToolExecutor

    result = SkillToolkit()
    if not assigned:
        return result
    view = toolkit_view(agent_tools)
    by_name = {tool.spec.name: tool for tool in agent_tools}
    runnable: dict[str, tuple[Any, list[Any]]] = {}
    for item in assigned:
        status, reason = check_assigned(item, view)
        result.statuses[item.skill_id] = _status_json(item, status, reason)
        if status is None or not status.runnable:
            continue
        manifest = item.manifest
        if manifest.disable_model_invocation:
            continue
        allowed = set(manifest.allowed_tools)
        if allowed:
            scope = {name for name in allowed if name in by_name}
            try:
                requirements = requirements_of(manifest)
                scope.update(
                    name
                    for name in (
                        *requirements.requires.tools,
                        *requirements.optional.tools,
                    )
                    if name in by_name
                )
            except RequirementsError:
                pass
            scope.update(name for name in status.exposed_mcp_tools if name in by_name)
        else:
            scope = set(by_name)
        runnable[manifest.name] = (manifest, [by_name[name] for name in sorted(scope)])

    bus = bus or EventBus()

    def executor_for(scope_tools: list[Any]) -> Any:
        return ToolExecutor(
            scope_tools,
            bus,
            capability_policy=capability_policy,
            rate_limiter=rate_limiter,
            agent_id=agent_id,
        )

    def resolver_for(scope_tools: list[Any]):
        def resolve(name: str, context: dict[str, Any]):
            # Nested skills: only the agent's own runnable skills, and never
            # with more tools than the calling skill has.
            entry = runnable.get(name)
            if entry is None:
                raise KeyError(f"Skill '{name}' is not available to this agent")
            manifest, tools = entry
            allowed = {t.spec.name for t in scope_tools}
            narrowed = [t for t in tools if t.spec.name in allowed]
            executor = SkillExecutor(executor_for(narrowed), bus=bus)
            executor.set_skill_resolver(resolver_for(narrowed))
            return executor.run(manifest, initial_context=context)

        return resolve

    for manifest, tools in runnable.values():
        executor = SkillExecutor(executor_for(tools), bus=bus)
        executor.set_skill_resolver(resolver_for(tools))
        result.tools.append(SkillTool(manifest, executor))
    return result


def describe_skills(
    manager: Any,
    agent: Mapping[str, Any],
    *,
    packages: Any = None,
    app_state: Any = None,
) -> list[dict[str, Any]]:
    """Readiness of every assigned skill, from grants only (no connections).

    MCP tool lists come from what the runtime last saw; a server it has not
    listed yet leaves required MCP tools *unverified* rather than missing.
    """
    assigned = load_assigned_skills(manager, agent["id"], packages)
    if not assigned:
        return []
    view = _grant_view(manager, agent, app_state)
    out: list[dict[str, Any]] = []
    for item in assigned:
        status, reason = check_assigned(item, view)
        out.append(_status_json(item, status, reason))
    return out


def _grant_view(manager: Any, agent: Mapping[str, Any], app_state: Any) -> ToolkitView:
    from alp.agents.service import registry_connector_status

    config = agent.get("config") or {}
    grants = manager.grants(agent["id"])
    connectors: set[str] = set()
    if config.get("connector_tools", True) is not False:
        for grant in grants.connectors:
            if (
                grant["active"]
                and registry_connector_status(grant["connector_id"]) == "connected"
            ):
                connectors.add(grant["connector_id"])
    mcp_tools: dict[str, frozenset[str] | None] = {}
    exposed: dict[str, dict[str, str]] = {}
    if config.get("mcp_tools", True) is not False:
        runtime = None
        if app_state is not None:
            try:
                from alp.server.mcp_routes import get_mcp_runtime

                runtime = get_mcp_runtime(app_state)
            except Exception:
                runtime = None
        from alp.mcp.runtime import managed_tool_name

        servers = {row["id"]: row for row in manager.list_mcp_servers()}
        for grant in grants.mcp:
            row = servers.get(grant["server_id"])
            if row is None or not row["active"] or not grant["active"]:
                continue
            known = _known_tools(runtime, row["id"])
            names = _granted(known, grant["tool_selection"])
            mcp_tools[row["id"]] = names
            if names is not None:
                exposed[row["id"]] = {n: managed_tool_name(row["id"], n) for n in names}
        for grant in grants.config_mcp:
            if not grant["active"]:
                continue
            key = runtime.config_server_key(grant["server_name"]) if runtime else None
            known = _known_tools(runtime, key) if key else None
            names = _granted(known, grant["tool_selection"])
            sid = f"{CONFIG_SERVER_PREFIX}{grant['server_name']}"
            mcp_tools[sid] = names
            if names is not None:
                exposed[sid] = {n: n for n in names}
    return ToolkitView(
        tools=frozenset(),
        connectors=frozenset(connectors),
        mcp_tools=mcp_tools,
        mcp_exposed=exposed,
    )


def _known_tools(runtime: Any, key: str | None) -> set[str] | None:
    if runtime is None or not key:
        return None
    tools = runtime.status(key).tools
    if tools is None:
        return None
    return {str(tool.get("name")) for tool in tools if tool.get("name")}


def _granted(
    known: set[str] | None, selection: list[str] | None
) -> frozenset[str] | None:
    if selection is not None:
        names = set(selection)
        return frozenset(names & known if known is not None else names)
    return None if known is None else frozenset(known)


__all__ = [
    "AssignedSkill",
    "skill_packages_for",
    "SkillToolkit",
    "build_skill_tools",
    "check_assigned",
    "describe_skills",
    "load_assigned_skills",
]

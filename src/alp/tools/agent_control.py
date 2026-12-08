"""Chat control tools that manage persistent agents and what they may use.

``agent_manage``, ``agent_skill_manage``, ``agent_mcp_manage`` and
``agent_connector_manage`` are control tools: the executor offers them only to
runs that an operator session started on a server with ``[server]
control_tools = true``. They are not in the tool registry: only
:func:`alp.server.control_tools.build_control_tools` creates them, so no
tool list built from names can include them.

Listing and reading run directly. Every change is an admin action, done in
three steps:

1. The executor asks the tool to prepare the change: the
   :class:`~alp.agents.service.AgentService` validates it and returns a plan
   (what changes, warnings, the revision it applies to).
2. The operator approves that plan; the card shows it. The approval is bound
   to the plan's digest.
3. The tool plans again and applies only a plan with the approved digest. A
   change made elsewhere in the meantime voids the approval.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Mapping
from typing import Any

from alp.core.types import ToolResult
from alp.tools._stubs import PREPARED_DIGEST_PARAM, BaseTool, PreparedCall, ToolSpec

logger = logging.getLogger(__name__)

ServiceFactory = Callable[[], Any]
Catalog = Callable[[], list[dict[str, Any]]]

_AGENT_PARAM = {
    "type": "string",
    "maxLength": 200,
    "description": "The agent's ID or its exact name.",
}
_TOOLS_PARAM = {
    "type": ["array", "null"],
    "items": {"type": "string", "maxLength": 128},
    "maxItems": 200,
    "description": (
        "Tool names the agent may call; null allows every tool, [] none. "
        "Omit to keep the current selection."
    ),
}


def _actor() -> str:
    from alp.core.run_context import current_run

    run = current_run()
    if run is None:
        return "chat"
    who = run.actor.operator_id or run.actor.id or run.actor.kind
    return f"chat:{who}"


def plan_preview(plan: Any) -> dict[str, Any]:
    """The approval card's view of an :class:`~alp.agents.service.AgentPlan`."""
    data = plan.to_json()
    verb = {"create": "Create", "update": "Change", "archive": "Archive"}[
        data["action"]
    ]
    changes: list[str] = []
    for key, value in (data["diff"] or {}).items():
        if key == "config" and data["action"] != "create":
            changes.extend(
                f"{field}: {json.dumps(change['before'], default=str)} → "
                f"{json.dumps(change['after'], default=str)}"
                for field, change in value.items()
            )
        elif isinstance(value, Mapping) and "after" in value:
            if key == "config":
                changes.extend(
                    f"{field}: {json.dumps(after, default=str)}"
                    for field, after in (value["after"] or {}).items()
                )
            else:
                changes.append(f"{key}: {json.dumps(value['after'], default=str)}")
    for grant in data["grants"]:
        op = {"add": "Grant", "remove": "Revoke", "update": "Change"}[grant["op"]]
        extra = ", ".join(
            f"{k}={json.dumps(v, default=str)}" for k, v in grant["after"].items()
        )
        changes.append(
            f"{op} {grant['kind']} {grant['id']}" + (f" ({extra})" if extra else "")
        )
    return {
        "summary": f"{verb} agent {data['name']!r}"
        + (
            f" (revision {data['expected_revision']})"
            if data["expected_revision"]
            else ""
        ),
        "changes": changes,
        "warnings": list(data["warnings"]),
        "agent_id": data["agent_id"],
        "revision": data["expected_revision"],
        "digest": data["digest"],
    }


class _AgentControlTool(BaseTool):
    """Shared plan → approve → apply flow of the agent control tools."""

    control_tool = True
    is_local = True
    READ_ACTIONS: frozenset[str] = frozenset({"list"})
    CHANGE_ACTIONS: frozenset[str] = frozenset()

    def __init__(self, service: ServiceFactory | Any | None = None) -> None:
        self._service = service

    # ── Plumbing ──────────────────────────────────────────────────

    def _get_service(self) -> Any:
        service = self._service
        if callable(service) and not hasattr(service, "plan_update"):
            service = service()
        if service is None:
            raise RuntimeError("Agent management is not available on this server.")
        return service

    def _result(self, data: Any, *, ok: bool = True) -> ToolResult:
        return ToolResult(
            tool_name=self.tool_id,
            success=ok,
            content=json.dumps(data, ensure_ascii=False, default=str),
        )

    def _error(self, exc: Exception) -> ToolResult:
        from alp.agents.service import AgentServiceError

        if isinstance(exc, AgentServiceError):
            return self._result({"error": exc.to_json()}, ok=False)
        return self._result({"error": {"message": str(exc)}}, ok=False)

    def effect_for(self, params: dict[str, Any]) -> str:
        """Reading is a read; every change is an admin action."""
        return "read" if params.get("action") in self.READ_ACTIONS else "admin"

    def _agent(self, service: Any, params: Mapping[str, Any]) -> dict[str, Any]:
        from alp.agents.service import AgentServiceError

        ref = params.get("agent")
        if not isinstance(ref, str) or not ref.strip():
            raise AgentServiceError(
                "agent_required", "Name the agent ('agent').", kind="invalid"
            )
        return service.resolve(ref.strip())

    # ── Subclass hooks ────────────────────────────────────────────

    def _read(self, service: Any, params: Mapping[str, Any]) -> Any:
        raise NotImplementedError

    def _plan(self, service: Any, params: Mapping[str, Any]) -> Any:
        raise NotImplementedError

    # ── The flow ──────────────────────────────────────────────────

    def prepare_call(self, params: dict[str, Any]) -> PreparedCall | ToolResult | None:
        """Plan a change so the operator approves exactly that plan."""
        if params.get("action") in self.READ_ACTIONS:
            return None
        try:
            service = self._get_service()
            plan = self._plan(service, params)
        except Exception as exc:
            return self._error(exc)
        if plan.is_empty():
            return self._result({"changed": False, "message": "Nothing to change."})
        digest = plan.digest()

        def recheck() -> str | None:
            try:
                again = self._plan(self._get_service(), params)
            except Exception as exc:
                return f"the change is no longer valid: {exc}"
            if again.digest() != digest:
                return "the agent changed while the approval was pending."
            return None

        return PreparedCall(preview=plan_preview(plan), digest=digest, recheck=recheck)

    def execute(self, **params: Any) -> ToolResult:
        approved = params.pop(PREPARED_DIGEST_PARAM, None)
        action = params.get("action")
        try:
            service = self._get_service()
            if action in self.READ_ACTIONS:
                return self._result(self._read(service, params))
            if action not in self.CHANGE_ACTIONS:
                return self._result(
                    {"error": {"message": f"Unknown action {action!r}"}}, ok=False
                )
            if approved is None:
                # Only the guarded executor prepares a change; a direct call
                # never applies one.
                return self._result(
                    {
                        "error": {
                            "code": "not_prepared",
                            "message": "Changes run only through the guarded "
                            "tool executor, after the operator approves them.",
                        }
                    },
                    ok=False,
                )
            plan = self._plan(service, params)
            if plan.is_empty():
                return self._result({"changed": False, "message": "Nothing to change."})
            if plan.digest() != approved:
                return self._result(
                    {
                        "error": {
                            "code": "plan_changed",
                            "message": "The agent changed after the approval; "
                            "nothing was applied. Review the change again.",
                        }
                    },
                    ok=False,
                )
            agent = service.apply(plan, actor=_actor())
        except Exception as exc:
            return self._error(exc)
        return self._result(
            {
                "changed": True,
                "agent": _agent_summary(agent),
                "applied": plan_preview(plan),
            }
        )


def _agent_summary(agent: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "id": agent["id"],
        "name": agent["name"],
        "agent_type": agent["agent_type"],
        "status": agent["status"],
        "revision": agent.get("revision"),
    }


def _grant_item(params: Mapping[str, Any], ident: str, *, remove: bool) -> dict:
    item: dict[str, Any] = {"id": ident}
    if remove:
        item["remove"] = True
    action = params.get("action")
    if action == "activate":
        item["active"] = True
    elif action == "deactivate":
        item["active"] = False
    if "tools" in params and action in {"grant", "set_tools"}:
        item["tools"] = params["tools"]
    return item


# ── agent_manage ──────────────────────────────────────────────────


class AgentManageTool(_AgentControlTool):
    """List, create, edit and archive persistent agents (operator chats only)."""

    tool_id = "agent_manage"
    READ_ACTIONS = frozenset({"list", "get", "templates"})
    CHANGE_ACTIONS = frozenset({"create", "update", "archive"})

    @property
    def spec(self) -> ToolSpec:
        from alp.agents.service import CONFIG_FIELDS

        return ToolSpec(
            name="agent_manage",
            description=(
                "Manage the user's persistent agents. 'list', 'get' and "
                "'templates' read. 'create', 'update' and 'archive' change an "
                "agent: the operator sees the exact change and approves it "
                "first. Agree on the change with the user before calling. "
                "New agents get no skills, MCP servers or connectors; grant "
                "them with agent_skill_manage, agent_mcp_manage and "
                "agent_connector_manage. Config fields: "
                + ", ".join(sorted(CONFIG_FIELDS))
                + "."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": sorted(self.READ_ACTIONS | self.CHANGE_ACTIONS),
                    },
                    "agent": _AGENT_PARAM,
                    "name": {"type": "string", "maxLength": 120},
                    "agent_type": {"type": "string", "maxLength": 64},
                    "template": {
                        "type": "string",
                        "maxLength": 120,
                        "description": "Template ID for 'create'.",
                    },
                    "config": {
                        "type": "object",
                        "description": (
                            "Config fields to set (create) or change (update); "
                            "null clears a field."
                        ),
                    },
                },
                "required": ["action"],
            },
            category="agents",
            required_capabilities=["system:admin"],
        )

    def _read(self, service: Any, params: Mapping[str, Any]) -> Any:
        action = params.get("action")
        if action == "list":
            return {
                "agents": [_agent_summary(a) for a in service.manager.list_agents()]
            }
        if action == "templates":
            return {
                "templates": [
                    {
                        "id": t.get("id"),
                        "name": t.get("name"),
                        "description": t.get("description", ""),
                        "agent_type": t.get("agent_type", "monitor_operative"),
                    }
                    for t in service.manager.list_templates()
                ]
            }
        agent = self._agent(service, params)
        described = service.describe(agent["id"])
        described["revisions"] = described["revisions"][-5:]
        return described

    def _plan(self, service: Any, params: Mapping[str, Any]) -> Any:
        action = params.get("action")
        config = params.get("config")
        if config is not None and not isinstance(config, Mapping):
            from alp.agents.service import AgentServiceError

            raise AgentServiceError(
                "invalid_config", "config must be an object", kind="invalid"
            )
        if action == "create":
            return service.plan_create(
                name=params.get("name"),
                agent_type=params.get("agent_type") or "monitor_operative",
                config=config,
                template_id=params.get("template") or None,
            )
        agent = self._agent(service, params)
        if action == "archive":
            return service.plan_archive(agent["id"], expected_revision=None)
        return service.plan_update(
            agent["id"],
            expected_revision=None,
            name=params.get("name"),
            agent_type=params.get("agent_type"),
            config=config,
        )


# ── agent_skill_manage ────────────────────────────────────────────


class AgentSkillManageTool(_AgentControlTool):
    """Assign installed skills to an agent (operator chats only)."""

    tool_id = "agent_skill_manage"
    CHANGE_ACTIONS = frozenset({"assign", "unassign", "activate", "deactivate", "bind"})

    def __init__(
        self,
        service: ServiceFactory | Any | None = None,
        *,
        skill_catalog: Catalog | None = None,
    ) -> None:
        super().__init__(service)
        self._catalog = skill_catalog

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="agent_skill_manage",
            description=(
                "Give a persistent agent installed skills. 'list' shows the "
                "agent's skills and the installed ones. 'assign', 'unassign', "
                "'activate', 'deactivate' and 'bind' (map a skill's MCP slot "
                "to a server: a managed server ID or 'config:<name>') change "
                "the agent after the operator approves. A skill runs only "
                "when the agent also has the tools, connectors and MCP "
                "servers it requires."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": sorted(self.READ_ACTIONS | self.CHANGE_ACTIONS),
                    },
                    "agent": _AGENT_PARAM,
                    "skill": {
                        "type": "string",
                        "maxLength": 300,
                        "description": "Skill ID, e.g. 'builtin:email-draft'.",
                    },
                    "slots": {
                        "type": "object",
                        "description": "Slot name → server ID, or null to unbind.",
                    },
                },
                "required": ["action", "agent"],
            },
            category="agents",
            required_capabilities=["system:admin"],
        )

    def _read(self, service: Any, params: Mapping[str, Any]) -> Any:
        agent = self._agent(service, params)
        grants = service.manager.grants(agent["id"]).to_json()
        out: dict[str, Any] = {
            "agent": _agent_summary(agent),
            "skills": grants["skills"],
        }
        if self._catalog is not None:
            try:
                out["installed"] = self._catalog()
            except Exception:
                logger.warning("Listing installed skills failed", exc_info=True)
        return out

    def _plan(self, service: Any, params: Mapping[str, Any]) -> Any:
        from alp.agents.service import AgentServiceError, GrantRequest

        agent = self._agent(service, params)
        skill = params.get("skill")
        if not isinstance(skill, str) or not skill.strip():
            raise AgentServiceError(
                "skill_required", "Name the skill ('skill').", kind="invalid"
            )
        action = params.get("action")
        item: dict[str, Any] = {"id": skill.strip()}
        if action == "unassign":
            item["remove"] = True
        elif action == "deactivate":
            item["active"] = False
        else:
            item["active"] = True
        if action in {"assign", "bind"} and params.get("slots") is not None:
            item["slots"] = params["slots"]
        return service.plan_update(
            agent["id"],
            expected_revision=None,
            grants=GrantRequest.from_json({"skills": [item]}),
        )


# ── agent_mcp_manage ──────────────────────────────────────────────


class AgentMcpManageTool(_AgentControlTool):
    """Grant MCP servers and their tools to an agent (operator chats only)."""

    tool_id = "agent_mcp_manage"
    CHANGE_ACTIONS = frozenset(
        {"grant", "revoke", "set_tools", "activate", "deactivate"}
    )

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="agent_mcp_manage",
            description=(
                "Give a persistent agent access to MCP servers. 'list' shows "
                "the agent's grants and every server it could get. 'grant', "
                "'revoke', 'set_tools', 'activate' and 'deactivate' change "
                "the agent after the operator approves. 'server' is a managed "
                "server ID or name, or 'config:<name>' for a [tools.mcp] "
                "server. This only grants servers that are already set up; "
                "adding a server is done in Settings."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": sorted(self.READ_ACTIONS | self.CHANGE_ACTIONS),
                    },
                    "agent": _AGENT_PARAM,
                    "server": {"type": "string", "maxLength": 200},
                    "tools": _TOOLS_PARAM,
                },
                "required": ["action", "agent"],
            },
            category="agents",
            required_capabilities=["system:admin"],
        )

    def _read(self, service: Any, params: Mapping[str, Any]) -> Any:
        agent = self._agent(service, params)
        grants = service.manager.grants(agent["id"]).to_json()
        return {
            "agent": _agent_summary(agent),
            "mcp": grants["mcp"],
            "config_mcp": grants["config_mcp"],
            "servers": [
                {"id": s["id"], "name": s["name"], "active": bool(s["active"])}
                for s in service.manager.list_mcp_servers()
            ],
            "config_servers": [f"config:{n}" for n in service.config_server_names()],
        }

    def _plan(self, service: Any, params: Mapping[str, Any]) -> Any:
        from alp.agents.service import AgentServiceError, GrantRequest
        from alp.skills.requirements import CONFIG_SERVER_PREFIX

        agent = self._agent(service, params)
        ref = params.get("server")
        if not isinstance(ref, str) or not ref.strip():
            raise AgentServiceError(
                "server_required", "Name the MCP server ('server').", kind="invalid"
            )
        ref = ref.strip()
        remove = params.get("action") == "revoke"
        if ref.lower().startswith(CONFIG_SERVER_PREFIX):
            name = ref[len(CONFIG_SERVER_PREFIX) :]
            grants = {"config_mcp": [_grant_item(params, name, remove=remove)]}
        else:
            server_id = _managed_server_id(service.manager, ref)
            grants = {"mcp": [_grant_item(params, server_id, remove=remove)]}
        return service.plan_update(
            agent["id"], expected_revision=None, grants=GrantRequest.from_json(grants)
        )


def _managed_server_id(manager: Any, ref: str) -> str:
    """A managed server's ID from its ID or unique (case-insensitive) name."""
    from alp.agents.service import AgentServiceError

    if manager.get_mcp_server(ref) is not None:
        return ref
    wanted = ref.lower()
    matches = [
        s for s in manager.list_mcp_servers() if s["name"].strip().lower() == wanted
    ]
    if len(matches) == 1:
        return matches[0]["id"]
    if not matches:
        raise AgentServiceError(
            "server_not_found", f"No MCP server {ref!r}", kind="not_found"
        )
    raise AgentServiceError(
        "server_ambiguous",
        f"Several MCP servers are named {ref!r}; use an ID",
        kind="conflict",
        details={"candidates": [{"id": s["id"], "name": s["name"]} for s in matches]},
    )


# ── agent_connector_manage ────────────────────────────────────────


class AgentConnectorManageTool(_AgentControlTool):
    """Grant connected connectors to an agent (operator chats only)."""

    tool_id = "agent_connector_manage"
    CHANGE_ACTIONS = frozenset(
        {"grant", "revoke", "set_tools", "activate", "deactivate"}
    )

    def __init__(
        self,
        service: ServiceFactory | Any | None = None,
        *,
        connector_catalog: Catalog | None = None,
    ) -> None:
        super().__init__(service)
        self._catalog = connector_catalog

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="agent_connector_manage",
            description=(
                "Give a persistent agent access to connectors (Gmail, Notion "
                "and so on). 'list' shows the agent's grants and the "
                "connectors. 'grant', 'revoke', 'set_tools', 'activate' and "
                "'deactivate' change the agent after the operator approves; "
                "'search' turns the connector's synced data on or off in the "
                "agent's connectors_search. Only connected connectors can be "
                "granted: the user connects them in Settings → Connectors."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": sorted(self.READ_ACTIONS | self.CHANGE_ACTIONS),
                    },
                    "agent": _AGENT_PARAM,
                    "connector": {"type": "string", "maxLength": 64},
                    "tools": _TOOLS_PARAM,
                    "search": {"type": "boolean"},
                },
                "required": ["action", "agent"],
            },
            category="agents",
            required_capabilities=["system:admin"],
        )

    def _read(self, service: Any, params: Mapping[str, Any]) -> Any:
        agent = self._agent(service, params)
        grants = service.manager.grants(agent["id"]).to_json()
        out: dict[str, Any] = {
            "agent": _agent_summary(agent),
            "connectors": grants["connectors"],
        }
        if self._catalog is not None:
            try:
                out["available"] = self._catalog()
            except Exception:
                logger.warning("Listing connectors failed", exc_info=True)
        return out

    def _plan(self, service: Any, params: Mapping[str, Any]) -> Any:
        from alp.agents.service import AgentServiceError, GrantRequest

        agent = self._agent(service, params)
        ref = params.get("connector")
        if not isinstance(ref, str) or not ref.strip():
            raise AgentServiceError(
                "connector_required",
                "Name the connector ('connector').",
                kind="invalid",
            )
        item = _grant_item(params, ref.strip(), remove=params.get("action") == "revoke")
        if "search" in params and params.get("action") in {"grant", "set_tools"}:
            item["search"] = params["search"]
        return service.plan_update(
            agent["id"],
            expected_revision=None,
            grants=GrantRequest.from_json({"connectors": [item]}),
        )


AGENT_CONTROL_TOOLS = (
    AgentManageTool,
    AgentSkillManageTool,
    AgentMcpManageTool,
    AgentConnectorManageTool,
)

__all__ = [
    "AGENT_CONTROL_TOOLS",
    "AgentConnectorManageTool",
    "AgentManageTool",
    "AgentMcpManageTool",
    "AgentSkillManageTool",
    "plan_preview",
]

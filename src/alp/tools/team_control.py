"""``team_manage``: the operator chat's team tool.

A control tool, like the agent management tools
(:mod:`alp.tools.agent_control`): offered only to runs an operator session
started on a server with ``[server] control_tools = true``, and not in the
tool registry.

Reading (``list``, ``get``, ``runs``, ``run_status``) runs directly. Every
change (``create``, ``update``, ``add_member``, ``update_member``,
``remove_member``, ``pause``, ``resume``, ``archive``) and starting a run
(``run``) is planned first; the approval card shows the plan — for a run,
which agents take part, their models and where those run, the tools each may
use and the data each receives — and the tool applies only the approved plan.

A run started here runs inside the chat's run: members' guarded actions ask
the same operator, and the chat stream shows the delegation tree.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Callable, Mapping
from typing import Any

from alp.core.types import ToolResult
from alp.tools._stubs import PREPARED_DIGEST_PARAM, BaseTool, PreparedCall, ToolSpec

logger = logging.getLogger(__name__)

READ_ACTIONS = frozenset({"list", "get", "runs", "run_status"})
CHANGE_ACTIONS = frozenset(
    {
        "create",
        "update",
        "add_member",
        "update_member",
        "remove_member",
        "pause",
        "resume",
        "archive",
    }
)
RUN_ACTION = "run"

_STATUS = {"pause": "paused", "resume": "active", "archive": "archived"}


def _actor() -> str:
    from alp.core.run_context import current_run

    run = current_run()
    if run is None:
        return "chat"
    who = run.actor.operator_id or run.actor.id or run.actor.kind
    return f"chat:{who}"


class _RunPlan:
    """A run the operator approves: the team at one revision, one task."""

    def __init__(self, team: Mapping[str, Any], task: str, scope: dict[str, Any]):
        self.team = team
        self.task = task
        self.scope = scope

    def is_empty(self) -> bool:
        return False

    def digest(self) -> str:
        payload = {
            "team_id": self.team["id"],
            "revision": self.team["revision"],
            "task": self.task,
        }
        return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()

    def preview(self) -> dict[str, Any]:
        changes = []
        for agent in self.scope["agents"]:
            where = (
                f"{agent['model']} at {agent['provider']}"
                if agent.get("remote")
                else f"{agent['model'] or 'default model'} (local)"
            )
            tools = ", ".join(agent["tools"]) or "no tools"
            line = (
                f"{agent['role']} {agent['name']}: {where}; tools: {tools}; "
                f"receives: {', '.join(agent['data'])}"
            )
            if agent.get("expansion"):
                line += f"; beyond the lead: {', '.join(agent['expansion'])}"
            changes.append(line)
        warnings = list(self.scope.get("problems", []))
        for agent in self.scope["agents"]:
            if not agent.get("available", True):
                warnings.append(f"{agent['name']}: {agent.get('reason', '')}")
        if self.scope.get("remote_providers"):
            warnings.append(
                "The task and shared context go to "
                + ", ".join(self.scope["remote_providers"])
                + "."
            )
        return {
            "summary": f"Run team '{self.team['name']}': {self.task[:200]}",
            "changes": changes,
            "warnings": warnings,
            "team_id": self.team["id"],
            "revision": self.team["revision"],
            "digest": self.digest(),
        }


def team_plan_preview(plan: Any) -> dict[str, Any]:
    """The approval card's view of a :class:`~alp.teams.service.TeamPlan`."""
    data = plan.to_json()
    preview = {
        "summary": data["summary"],
        "changes": list(data["changes"]),
        "warnings": list(data["warnings"]),
        "team_id": data["team_id"],
        "revision": data["expected_revision"],
        "digest": data["digest"],
    }
    scope = data.get("scope") or {}
    for agent in scope.get("agents", []):
        if agent.get("remote"):
            preview["warnings"].append(
                f"{agent['name']} runs on {agent['provider']}: delegated tasks "
                "leave this machine."
            )
    return preview


class TeamManageTool(BaseTool):
    """See the module docstring."""

    tool_id = "team_manage"
    control_tool = True
    is_local = True

    def __init__(self, runtime: Callable[[], Any] | Any) -> None:
        self._runtime = runtime

    def _get_runtime(self) -> Any:
        runtime = self._runtime
        if callable(runtime) and not hasattr(runtime, "service"):
            runtime = runtime()
        if runtime is None:
            raise RuntimeError("Teams are not available on this server.")
        return runtime

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="team_manage",
            description=(
                "Manage teams of agents (a lead that delegates tasks to members) "
                "and start team runs. Reads run at once; every change and every "
                "run asks the operator first and shows what it will do. "
                "Actions: list, get, runs, run_status, create, update, "
                "add_member, update_member, remove_member, pause, resume, "
                "archive, run."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": sorted(READ_ACTIONS | CHANGE_ACTIONS | {RUN_ACTION}),
                    },
                    "team": {
                        "type": "string",
                        "maxLength": 200,
                        "description": "The team's ID or name.",
                    },
                    "name": {"type": "string", "maxLength": 80},
                    "description": {"type": "string", "maxLength": 2000},
                    "lead": {
                        "type": "string",
                        "maxLength": 200,
                        "description": "The lead agent's ID or name.",
                    },
                    "agent": {
                        "type": "string",
                        "maxLength": 200,
                        "description": "The member agent (member actions).",
                    },
                    "members": {
                        "type": "array",
                        "maxItems": 16,
                        "items": {
                            "type": "object",
                            "properties": {
                                "agent": {"type": "string", "maxLength": 200},
                                "description": {"type": "string", "maxLength": 2000},
                                "tools": {
                                    "type": "array",
                                    "items": {"type": "string", "maxLength": 128},
                                    "maxItems": 128,
                                },
                                "share_context": {"type": "boolean"},
                                "leads_team": {"type": "string", "maxLength": 200},
                            },
                            "required": ["agent"],
                        },
                        "description": "Every member (update replaces the list).",
                    },
                    "tools": {
                        "type": "array",
                        "items": {"type": "string", "maxLength": 128},
                        "maxItems": 128,
                        "description": "Tool names the member may use.",
                    },
                    "share_context": {"type": "boolean"},
                    "leads_team": {
                        "type": "string",
                        "maxLength": 200,
                        "description": (
                            "A team the member leads, to delegate on to "
                            '("" removes the link).'
                        ),
                    },
                    "settings": {"type": "object"},
                    "schedule": {"type": "object"},
                    "task": {
                        "type": "string",
                        "maxLength": 4000,
                        "description": "The task of a run.",
                    },
                    "run_id": {"type": "string", "maxLength": 100},
                },
                "required": ["action"],
            },
            category="admin",
            timeout_seconds=900.0,
        )

    def effect_for(self, params: dict[str, Any]) -> str:
        return "read" if params.get("action") in READ_ACTIONS else "admin"

    # ── Helpers ──────────────────────────────────────────────────

    def _result(self, data: Any, *, ok: bool = True) -> ToolResult:
        return ToolResult(
            tool_name="team_manage",
            success=ok,
            content=json.dumps(data, ensure_ascii=False, default=str),
        )

    def _error(self, exc: Exception) -> ToolResult:
        to_json = getattr(exc, "to_json", None)
        if callable(to_json):
            return self._result({"error": to_json()}, ok=False)
        return self._result({"error": {"message": str(exc)}}, ok=False)

    @staticmethod
    def _team_ref(params: Mapping[str, Any]) -> str:
        from alp.teams.service import TeamServiceError

        ref = params.get("team")
        if not isinstance(ref, str) or not ref.strip():
            raise TeamServiceError("team_required", "Name the team ('team').")
        return ref.strip()

    def _read(self, runtime: Any, params: Mapping[str, Any]) -> Any:
        action = params["action"]
        service = runtime.service
        if action == "list":
            return {
                "teams": [
                    {
                        "id": t["id"],
                        "name": t["name"],
                        "status": t["status"],
                        "lead": service.agent_names(t).get(t["lead_agent_id"]),
                        "members": len(t["members"]),
                    }
                    for t in service.list()
                ]
            }
        if action == "get":
            return service.describe(self._team_ref(params))
        if action == "runs":
            team = service.get(self._team_ref(params))
            return {"runs": runtime.runner.store.list_runs(team["id"], limit=10)}
        run_id = params.get("run_id")
        if not isinstance(run_id, str) or not run_id:
            from alp.teams.service import TeamServiceError

            raise TeamServiceError("run_required", "Name the run ('run_id').")
        return runtime.runner.describe(run_id)

    def _plan(self, runtime: Any, params: Mapping[str, Any]) -> Any:
        from alp.teams.service import TeamServiceError

        service = runtime.service
        action = params["action"]
        if action == "create":
            return service.plan_create(
                name=params.get("name"),
                lead=str(params.get("lead") or ""),
                members=params.get("members") or [],
                description=str(params.get("description") or ""),
                settings=params.get("settings"),
                schedule=params.get("schedule"),
            )
        team = self._team_ref(params)
        if action == "update":
            return service.plan_update(
                team,
                expected_revision=None,
                name=params.get("name"),
                lead=params.get("lead"),
                members=params.get("members"),
                description=params.get("description"),
                settings=params.get("settings"),
                schedule=params.get("schedule"),
            )
        if action in {"add_member", "update_member", "remove_member"}:
            agent = params.get("agent")
            if not isinstance(agent, str) or not agent.strip():
                raise TeamServiceError("agent_required", "Name the member ('agent').")
            if action == "add_member":
                current = service.get(team)
                target = service.resolve_agent(agent.strip())
                if any(m["agent_id"] == target["id"] for m in current["members"]):
                    raise TeamServiceError(
                        "already_member", f"{target['name']!r} is already on the team."
                    )
            fields = {
                key: params.get(key)
                for key in ("description", "tools", "share_context", "leads_team")
                if key in params
            }
            return service.plan_member(
                team,
                expected_revision=None,
                agent=agent.strip(),
                remove=action == "remove_member",
                **fields,
            )
        if action in _STATUS:
            return service.plan_status(team, _STATUS[action], expected_revision=None)
        if action == RUN_ACTION:
            task = str(params.get("task") or "").strip()
            if not task:
                raise TeamServiceError("task_required", "A run needs a task ('task').")
            found = service.get(team)
            return _RunPlan(found, task, service.run_scope(found))
        raise TeamServiceError("unknown_action", f"Unknown action {action!r}.")

    @staticmethod
    def _preview(plan: Any) -> dict[str, Any]:
        if isinstance(plan, _RunPlan):
            return plan.preview()
        return team_plan_preview(plan)

    # ── The flow ─────────────────────────────────────────────────

    def prepare_call(self, params: dict[str, Any]) -> PreparedCall | ToolResult | None:
        if params.get("action") in READ_ACTIONS:
            return None
        try:
            runtime = self._get_runtime()
            plan = self._plan(runtime, params)
        except Exception as exc:
            return self._error(exc)
        if plan.is_empty():
            return self._result({"changed": False, "message": "Nothing to change."})
        if isinstance(plan, _RunPlan) and plan.scope.get("problems"):
            return self._result(
                {
                    "error": {
                        "code": "team_not_runnable",
                        "message": " ".join(plan.scope["problems"]),
                    }
                },
                ok=False,
            )
        digest = plan.digest()

        def recheck() -> str | None:
            try:
                again = self._plan(self._get_runtime(), params)
            except Exception as exc:
                return f"the change is no longer valid: {exc}"
            if again.digest() != digest:
                return "the team changed while the approval was pending."
            return None

        return PreparedCall(preview=self._preview(plan), digest=digest, recheck=recheck)

    def execute(self, **params: Any) -> ToolResult:
        approved = params.pop(PREPARED_DIGEST_PARAM, None)
        action = params.get("action")
        try:
            runtime = self._get_runtime()
            if action in READ_ACTIONS:
                return self._result(self._read(runtime, params))
            if action not in CHANGE_ACTIONS and action != RUN_ACTION:
                return self._result(
                    {"error": {"message": f"Unknown action {action!r}"}}, ok=False
                )
            if approved is None:
                return self._result(
                    {
                        "error": {
                            "code": "not_prepared",
                            "message": "Changes and runs go through the guarded "
                            "tool executor, after the operator approves them.",
                        }
                    },
                    ok=False,
                )
            plan = self._plan(runtime, params)
            if plan.is_empty():
                return self._result({"changed": False, "message": "Nothing to change."})
            if plan.digest() != approved:
                return self._result(
                    {
                        "error": {
                            "code": "plan_changed",
                            "message": "The team changed after the approval; "
                            "nothing was done. Review it again.",
                        }
                    },
                    ok=False,
                )
            if isinstance(plan, _RunPlan):
                return self._run(runtime, plan)
            team = runtime.service.apply(plan, actor=_actor())
        except Exception as exc:
            return self._error(exc)
        return self._result(
            {
                "changed": True,
                "team": {
                    "id": team["id"],
                    "name": team["name"],
                    "status": team["status"],
                    "revision": team["revision"],
                },
                "applied": self._preview(plan),
            }
        )

    def _run(self, runtime: Any, plan: _RunPlan) -> ToolResult:
        from alp.core.run_context import current_run

        parent = current_run()
        ticket = runtime.runner.admit(
            plan.team["id"], plan.task, parent=parent, trigger="chat"
        )
        described = runtime.runner.execute(ticket)
        run = described["run"]
        return self._result(
            {
                "run_id": run["id"],
                "status": run["status"],
                "reason": run["reason"],
                "result": run["result"],
                "tokens": run["tokens_used"],
                "delegations": _summarize(described["delegations"]),
            },
            ok=run["status"] in {"completed", "review_needed"},
        )


def _summarize(tree: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "agent_id": node["agent_id"],
            "status": node["status"],
            "reason": node["reason"],
            "result": (node["result"] or "")[:1000],
            "children": _summarize(node.get("children", [])),
        }
        for node in tree
    ]


__all__ = ["TeamManageTool", "team_plan_preview"]

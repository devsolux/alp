"""Validated team changes and run previews.

The web UI, the CLI and the ``team_manage`` chat tool share this service.
Each change is planned first (:class:`TeamPlan`): the plan shows what will
change and what a run of the team may reach, and :meth:`TeamService.apply`
writes exactly that plan in one transaction.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from alp.agents.grants import AgentStoreError, StoreConflict, StoreNotFound
from alp.teams.limits import TEAM_OVERRIDABLE, TeamLimits, check_override
from alp.teams.store import (
    SCHEDULE_TYPES,
    MemberSpec,
    TeamSpec,
    TeamStore,
    new_team_id,
)

MAX_NAME_LENGTH = 80
MAX_DESCRIPTION_LENGTH = 2_000
MAX_INSTRUCTIONS_LENGTH = 4_000
MAX_SCOPE_TOOLS = 128
MIN_INTERVAL_SECONDS = 60
_TOOL_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")
_NAME_RE = re.compile(r"^[^\x00-\x1f\x7f]+$")

# Team settings besides the limit overrides.
SETTING_KEYS = frozenset({"allow_remote_models", "instructions", *TEAM_OVERRIDABLE})

_STATUS_CODES = {"not_found": 404, "conflict": 409, "invalid": 422}


class TeamServiceError(Exception):
    """A request the service refused. ``code`` is stable for clients."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        kind: str = "invalid",
        details: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.kind = kind
        self.details = dict(details or {})

    @property
    def status_code(self) -> int:
        return _STATUS_CODES.get(self.kind, 400)

    def to_json(self) -> dict[str, Any]:
        out: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.details:
            out["details"] = self.details
        return out

    @classmethod
    def from_store(cls, exc: AgentStoreError) -> TeamServiceError:
        kind = (
            "not_found"
            if isinstance(exc, StoreNotFound)
            else "conflict"
            if isinstance(exc, StoreConflict)
            else "invalid"
        )
        return cls(exc.code, exc.message, kind=kind)


def _invalid(code: str, message: str, **details: Any) -> TeamServiceError:
    return TeamServiceError(code, message, kind="invalid", details=details)


# ── Plans ─────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class TeamPlan:
    """A validated team change that has not been applied."""

    action: str  # create, update, pause, resume, archive
    team_id: str
    expected_revision: int | None
    spec: TeamSpec | None = None
    status: str | None = None
    changes: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    scope: dict[str, Any] = field(default_factory=dict)
    team_name: str = ""

    def is_empty(self) -> bool:
        return not self.changes

    def summary(self) -> str:
        name = (
            self.spec.name if self.spec is not None else self.team_name or self.team_id
        )
        verbs = {
            "create": "Create team",
            "update": "Update team",
            "pause": "Pause team",
            "resume": "Resume team",
            "archive": "Archive team",
        }
        return f"{verbs.get(self.action, self.action)} '{name}'"

    def digest(self) -> str:
        """Identifies exactly this operation (for binding an approval to it).

        A new team's ID is drawn when the plan is made, so planning the same
        create twice gives two IDs: it is left out.
        """
        payload = {
            "action": self.action,
            "team_id": None if self.action == "create" else self.team_id,
            "revision": self.expected_revision,
            "spec": self.spec.to_json() if self.spec is not None else None,
            "status": self.status,
        }
        return hashlib.sha256(
            json.dumps(payload, sort_keys=True, default=str).encode()
        ).hexdigest()

    def to_json(self) -> dict[str, Any]:
        return {
            "action": self.action,
            "team_id": self.team_id,
            "expected_revision": self.expected_revision,
            "summary": self.summary(),
            "spec": self.spec.to_json() if self.spec is not None else None,
            "status": self.status,
            "changes": list(self.changes),
            "warnings": list(self.warnings),
            "scope": self.scope,
            "digest": self.digest(),
            "empty": self.is_empty(),
        }


# ── Member input ──────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class MemberInput:
    """A member as a client names it (agent and linked team by ID or name)."""

    agent: str
    description: str = ""
    tools: tuple[str, ...] = ()
    share_context: bool = False
    leads_team: str | None = None

    @classmethod
    def from_json(cls, raw: Any) -> MemberInput:
        if isinstance(raw, str):
            return cls(agent=raw)
        if not isinstance(raw, Mapping):
            raise _invalid("invalid_member", "Each member must be an object.")
        agent = raw.get("agent") or raw.get("agent_id")
        if not isinstance(agent, str) or not agent.strip():
            raise _invalid("invalid_member", "Each member needs an agent.")
        tools = raw.get("tools", raw.get("tool_scope", []))
        if not isinstance(tools, list) or not all(isinstance(t, str) for t in tools):
            raise _invalid(
                "invalid_scope", f"Member {agent!r}: tools must be a list of names."
            )
        description = raw.get("description", "")
        if not isinstance(description, str):
            raise _invalid("invalid_member", "A member description must be text.")
        share = raw.get("share_context", False)
        if not isinstance(share, bool):
            raise _invalid("invalid_member", "share_context must be true or false.")
        leads = raw.get("leads_team", raw.get("leads_team_id"))
        if leads is not None and (not isinstance(leads, str) or not leads.strip()):
            raise _invalid("invalid_member", "leads_team must be a team ID or name.")
        return cls(
            agent=agent.strip(),
            description=description,
            tools=tuple(t.strip() for t in tools),
            share_context=share,
            leads_team=leads.strip() if isinstance(leads, str) else None,
        )


# ── Service ───────────────────────────────────────────────────────


AgentCheck = Callable[[Mapping[str, Any]], "str | None"]
ModelFor = Callable[[Mapping[str, Any]], str]


class TeamService:
    """Create, edit, pause and archive teams; preview what a run may reach.

    *availability* says why an agent cannot take a task now (the executor's
    ``task_availability``); *model_for* names the model a task runs on.
    Without them, the preview reports the configured model only.
    """

    def __init__(
        self,
        store: TeamStore,
        limits: TeamLimits,
        *,
        availability: AgentCheck | None = None,
        model_for: ModelFor | None = None,
        scheduler: Any = None,
    ) -> None:
        self._store = store
        self._limits = limits
        self._availability = availability
        self._model_for = model_for
        self._scheduler = scheduler

    @property
    def store(self) -> TeamStore:
        return self._store

    def attach_scheduler(self, scheduler: Any) -> None:
        """Tell *scheduler* (``sync()``) whenever a team changes."""
        self._scheduler = scheduler

    @property
    def limits(self) -> TeamLimits:
        return self._limits

    # ── Reads ─────────────────────────────────────────────────────

    def get(self, team_ref: str) -> dict[str, Any]:
        team = self._store.find(team_ref)
        if team is None:
            raise TeamServiceError("team_not_found", "Team not found", kind="not_found")
        return team

    def list(self, *, include_archived: bool = False) -> list[dict[str, Any]]:
        return self._store.list(include_archived=include_archived)

    def describe(self, team_ref: str) -> dict[str, Any]:
        """The team, its member agents' names and the scope a run gets."""
        team = self.get(team_ref)
        return {
            "team": team,
            "agents": self.agent_names(team),
            "scope": self.run_scope(team),
            "limits": self._limits.for_team(team["settings"]).to_json(),
        }

    def resolve_agent(self, ref: str) -> dict[str, Any]:
        manager = self._store.manager
        agent = manager.get_agent(ref)
        if agent is None:
            matches = [
                a
                for a in manager.list_agents()
                if str(a.get("name", "")).lower() == ref.lower()
                and a.get("status") != "archived"
            ]
            if len(matches) == 1:
                agent = matches[0]
            elif len(matches) > 1:
                raise _invalid(
                    "ambiguous_agent",
                    f"Several agents are named {ref!r}; use the agent ID.",
                )
        if agent is None:
            raise _invalid("agent_not_found", f"No agent {ref!r}.", agent=ref)
        return agent

    def agent_names(self, team: Mapping[str, Any]) -> dict[str, str]:
        manager = self._store.manager
        out: dict[str, str] = {}
        for member in team.get("members", []):
            agent = manager.get_agent(member["agent_id"])
            out[member["agent_id"]] = (
                str(agent.get("name")) if agent else member["agent_id"]
            )
        return out

    # ── Validation ────────────────────────────────────────────────

    def _check_name(self, name: Any, *, team_id: str | None) -> str:
        if not isinstance(name, str) or not name.strip():
            raise _invalid("invalid_name", "A team needs a name.")
        name = name.strip()
        if len(name) > MAX_NAME_LENGTH or not _NAME_RE.match(name):
            raise _invalid(
                "invalid_name",
                f"A team name has at most {MAX_NAME_LENGTH} printable characters.",
            )
        for other in self._store.list():
            if other["id"] != team_id and other["name"].lower() == name.lower():
                raise TeamServiceError(
                    "name_taken", f"A team is already named {name!r}.", kind="conflict"
                )
        return name

    def _check_settings(self, raw: Any) -> dict[str, Any]:
        if raw is None:
            return {}
        if not isinstance(raw, Mapping):
            raise _invalid("invalid_settings", "Team settings must be an object.")
        out: dict[str, Any] = {}
        for key, value in raw.items():
            if key not in SETTING_KEYS:
                raise _invalid("invalid_settings", f"Unknown team setting {key!r}.")
            if key == "allow_remote_models":
                if not isinstance(value, bool):
                    raise _invalid(
                        "invalid_settings", "allow_remote_models must be true or false."
                    )
                out[key] = value
            elif key == "instructions":
                if not isinstance(value, str) or len(value) > MAX_INSTRUCTIONS_LENGTH:
                    raise _invalid(
                        "invalid_settings",
                        f"instructions are text of at most {MAX_INSTRUCTIONS_LENGTH} "
                        "characters.",
                    )
                if value.strip():
                    out[key] = value.strip()
            else:
                problem = check_override(key, value)
                if problem:
                    raise _invalid("invalid_settings", problem)
                kind = type(getattr(self._limits, key))
                out[key] = kind(value)
        return out

    def _check_schedule(
        self, raw: Any, current: Mapping[str, Any] | None = None
    ) -> tuple[str, str, str]:
        base = dict(current or {"type": "manual", "value": "", "task": ""})
        if raw is not None:
            if not isinstance(raw, Mapping):
                raise _invalid("invalid_schedule", "A schedule must be an object.")
            for key in raw:
                if key not in {"type", "value", "task"}:
                    raise _invalid("invalid_schedule", f"Unknown schedule key {key!r}.")
            base.update({k: v for k, v in raw.items() if v is not None})
        kind = str(base.get("type") or "manual")
        value = str(base.get("value") or "").strip()
        task = str(base.get("task") or "").strip()
        if kind not in SCHEDULE_TYPES:
            raise _invalid(
                "invalid_schedule",
                f"Schedule type is one of {', '.join(SCHEDULE_TYPES)}.",
            )
        if kind == "manual":
            return kind, "", task
        if not task:
            raise _invalid("invalid_schedule", "A scheduled team needs a task to run.")
        if len(task) > MAX_INSTRUCTIONS_LENGTH:
            raise _invalid("invalid_schedule", "The scheduled task is too long.")
        if kind == "interval":
            try:
                seconds = int(value)
            except ValueError:
                raise _invalid(
                    "invalid_schedule", "An interval is a number of seconds."
                ) from None
            if seconds < MIN_INTERVAL_SECONDS:
                raise _invalid(
                    "invalid_schedule",
                    f"An interval is at least {MIN_INTERVAL_SECONDS} seconds.",
                )
            value = str(seconds)
        else:
            try:
                from croniter import croniter

                valid = croniter.is_valid(value)
            except ImportError:
                valid = False
            if not valid:
                raise _invalid(
                    "invalid_schedule", f"{value!r} is not a cron expression."
                )
        return kind, value, task

    def _check_members(
        self,
        team_id: str,
        lead_ref: str,
        members: Sequence[MemberInput],
        current: Mapping[str, Any] | None,
    ) -> tuple[str, list[MemberSpec], list[str]]:
        """The lead's ID, the member specs (lead first) and warnings."""
        from alp.agents.tool_resolver import agent_supports_tools

        warnings: list[str] = []
        lead = self.resolve_agent(lead_ref)
        lead_id = str(lead["id"])
        by_agent: dict[str, MemberInput] = {}
        for item in members:
            agent = self.resolve_agent(item.agent)
            agent_id = str(agent["id"])
            if agent_id in by_agent:
                raise _invalid(
                    "duplicate_member",
                    f"{agent.get('name')!r} is listed twice.",
                    agent_id=agent_id,
                )
            by_agent[agent_id] = item
        if lead_id not in by_agent:
            # The lead keeps its current entry, or joins with no tools of its
            # own (it can still delegate).
            kept = None
            if current is not None:
                kept = next(
                    (m for m in current["members"] if m["agent_id"] == lead_id), None
                )
            by_agent[lead_id] = MemberInput(
                agent=lead_id,
                description=kept["description"] if kept else "",
                tools=tuple(kept["tool_scope"]) if kept else (),
                share_context=kept["share_context"] if kept else False,
                leads_team=None,
            )
        if len(by_agent) > self._limits.max_members:
            raise _invalid(
                "too_many_members",
                f"A team has at most {self._limits.max_members} agents, the lead "
                "included.",
            )
        if len(by_agent) < 2:
            warnings.append("The team has no members besides the lead.")

        specs: list[MemberSpec] = []
        for agent_id, item in sorted(
            by_agent.items(), key=lambda kv: (kv[0] != lead_id, kv[0])
        ):
            agent = self._store.manager.get_agent(agent_id) or {}
            name = agent.get("name") or agent_id
            if agent.get("status") == "archived":
                raise _invalid(
                    "agent_archived", f"{name!r} is archived.", agent_id=agent_id
                )
            if not agent_supports_tools(str(agent.get("agent_type", ""))):
                raise _invalid(
                    "unsupported_agent",
                    f"{name!r} ({agent.get('agent_type')}) cannot call tools, so it "
                    "cannot follow a team's tool policy.",
                    agent_id=agent_id,
                )
            tools = self._check_scope(name, item.tools)
            if len(item.description) > MAX_DESCRIPTION_LENGTH:
                raise _invalid("invalid_member", f"{name!r}: description is too long.")
            leads_team_id = None
            if item.leads_team:
                if agent_id == lead_id:
                    raise _invalid(
                        "invalid_link",
                        "The lead delegates through this team; link members only.",
                    )
                linked = self._store.find(item.leads_team)
                if linked is None or linked["status"] == "archived":
                    raise _invalid(
                        "team_not_found",
                        f"{name!r}: no team {item.leads_team!r} to link.",
                    )
                if linked["id"] == team_id:
                    raise TeamServiceError(
                        "team_cycle",
                        f"{name!r} cannot link back to this team.",
                        kind="conflict",
                    )
                if linked["lead_agent_id"] != agent_id:
                    raise _invalid(
                        "invalid_link",
                        f"{name!r} does not lead {linked['name']!r}.",
                    )
                leads_team_id = linked["id"]
            specs.append(
                MemberSpec(
                    agent_id=agent_id,
                    role="lead" if agent_id == lead_id else "member",
                    description=item.description.strip(),
                    tool_scope=tools,
                    # The lead gets the whole task; there is no context to share.
                    share_context=item.share_context and agent_id != lead_id,
                    leads_team_id=leads_team_id,
                )
            )
        return lead_id, specs, warnings

    def _check_scope(self, name: str, tools: Sequence[str]) -> tuple[str, ...]:
        seen: list[str] = []
        for tool in tools:
            if tool in {"*", "all"} or not _TOOL_NAME_RE.match(tool):
                raise _invalid(
                    "invalid_scope",
                    f"{name!r}: {tool!r} is not a tool name. Name each tool a "
                    "delegated task may use.",
                )
            if tool not in seen:
                seen.append(tool)
        if len(seen) > MAX_SCOPE_TOOLS:
            raise _invalid(
                "invalid_scope", f"{name!r}: at most {MAX_SCOPE_TOOLS} tools."
            )
        return tuple(sorted(seen))

    # ── Plans ─────────────────────────────────────────────────────

    def plan_create(
        self,
        *,
        name: Any,
        lead: str,
        members: Sequence[Any] = (),
        description: str = "",
        settings: Any = None,
        schedule: Any = None,
    ) -> TeamPlan:
        team_id = new_team_id()
        spec, warnings = self._spec(
            team_id,
            current=None,
            name=name,
            lead=lead,
            members=members,
            description=description,
            settings=settings,
            schedule=schedule,
        )
        changes = [f"Create team '{spec.name}' led by {self._name(spec.lead_agent_id)}"]
        changes += [self._member_line("Add", m) for m in spec.members]
        changes += _settings_lines({}, dict(spec.settings))
        if spec.schedule_type != "manual":
            changes.append(f"Schedule: {spec.schedule_type} {spec.schedule_value}")
        return TeamPlan(
            action="create",
            team_id=team_id,
            expected_revision=None,
            spec=spec,
            changes=changes,
            warnings=warnings,
            scope=self._spec_scope(spec),
        )

    def plan_update(
        self,
        team_ref: str,
        *,
        expected_revision: int | None,
        name: Any = None,
        lead: str | None = None,
        members: Sequence[Any] | None = None,
        description: str | None = None,
        settings: Any = None,
        schedule: Any = None,
    ) -> TeamPlan:
        team = self.get(team_ref)
        self._check_revision(team, expected_revision)
        if team["status"] == "archived":
            raise TeamServiceError(
                "team_archived", "The team is archived.", kind="conflict"
            )
        current_members = [
            MemberInput(
                agent=m["agent_id"],
                description=m["description"],
                tools=tuple(m["tool_scope"]),
                share_context=m["share_context"],
                leads_team=m["leads_team_id"],
            )
            for m in team["members"]
        ]
        merged_settings = dict(team["settings"])
        if settings is not None:
            if not isinstance(settings, Mapping):
                raise _invalid("invalid_settings", "Team settings must be an object.")
            for key, value in settings.items():
                if value is None:
                    merged_settings.pop(key, None)
                else:
                    merged_settings[key] = value
        spec, warnings = self._spec(
            team["id"],
            current=team,
            name=team["name"] if name is None else name,
            lead=team["lead_agent_id"] if lead is None else lead,
            members=current_members if members is None else members,
            description=team["description"] if description is None else description,
            settings=merged_settings,
            schedule=schedule,
        )
        changes = self._diff(team, spec)
        return TeamPlan(
            action="update",
            team_id=team["id"],
            expected_revision=team["revision"],
            spec=spec,
            changes=changes,
            warnings=warnings,
            scope=self._spec_scope(spec),
        )

    def plan_member(
        self,
        team_ref: str,
        *,
        expected_revision: int | None,
        agent: str,
        remove: bool = False,
        **member: Any,
    ) -> TeamPlan:
        """Add, change or remove one member (the lead is replaced, not removed).

        A field left out or ``None`` keeps its value; ``leads_team=""`` removes
        the member's link to the team it leads.
        """
        team = self.get(team_ref)
        changes = {k: v for k, v in member.items() if v is not None}
        if changes.get("leads_team") == "":
            changes["leads_team"] = None
        target = self.resolve_agent(agent)
        target_id = str(target["id"])
        if remove and target_id == team["lead_agent_id"]:
            raise TeamServiceError(
                "lead_required",
                "Name a new lead before taking the current one off the team, or "
                "pause or archive the team.",
                kind="conflict",
            )
        members: list[Any] = []
        found = False
        for m in team["members"]:
            entry = {
                "agent": m["agent_id"],
                "description": m["description"],
                "tools": m["tool_scope"],
                "share_context": m["share_context"],
                "leads_team": m["leads_team_id"],
            }
            if m["agent_id"] == target_id:
                found = True
                if remove:
                    continue
                entry.update(changes)
            members.append(entry)
        if remove and not found:
            raise _invalid(
                "not_a_member", f"{target.get('name')!r} is not on the team."
            )
        if not found and not remove:
            members.append({"agent": target_id, **changes})
        return self.plan_update(
            team["id"], expected_revision=expected_revision, members=members
        )

    def plan_status(
        self, team_ref: str, status: str, *, expected_revision: int | None
    ) -> TeamPlan:
        team = self.get(team_ref)
        self._check_revision(team, expected_revision)
        action = {"paused": "pause", "active": "resume", "archived": "archive"}.get(
            status
        )
        if action is None:
            raise _invalid("invalid_status", f"Unknown team status {status!r}.")
        if team["status"] == "archived":
            raise TeamServiceError(
                "team_archived", "The team is archived.", kind="conflict"
            )
        changes = (
            []
            if team["status"] == status
            else [f"Status: {team['status']} -> {status}"]
        )
        warnings = []
        if status in {"paused", "archived"} and self._store.running_runs():
            running = [
                r for r in self._store.running_runs() if r["team_id"] == team["id"]
            ]
            if running:
                warnings.append(
                    f"{len(running)} run(s) of this team stop dispatching new "
                    "delegations; work already started finishes."
                )
        return TeamPlan(
            action=action,
            team_id=team["id"],
            expected_revision=team["revision"],
            status=status,
            changes=changes,
            warnings=warnings,
            team_name=team["name"],
        )

    def apply(self, plan: TeamPlan, *, actor: str) -> dict[str, Any]:
        """Write *plan* in one transaction and return the team."""
        try:
            if plan.action == "create":
                assert plan.spec is not None
                team = self._store.create(
                    plan.team_id, plan.spec, actor=actor, changes=plan.changes
                )
            elif plan.action == "update":
                assert plan.spec is not None
                team = self._store.replace(
                    plan.team_id,
                    plan.spec,
                    expected_revision=plan.expected_revision,
                    actor=actor,
                    changes=plan.changes,
                )
            else:
                assert plan.status is not None
                team = self._store.set_status(
                    plan.team_id,
                    plan.status,
                    expected_revision=plan.expected_revision,
                    actor=actor,
                    changes=plan.changes,
                )
        except AgentStoreError as exc:
            raise TeamServiceError.from_store(exc) from None
        self._sync_schedule(team)
        return team

    # ── Conveniences ──────────────────────────────────────────────

    def create(self, *, actor: str, **kwargs: Any) -> dict[str, Any]:
        return self.apply(self.plan_create(**kwargs), actor=actor)

    def update(
        self, team_ref: str, *, actor: str, expected_revision: int | None, **kwargs: Any
    ) -> dict[str, Any]:
        plan = self.plan_update(team_ref, expected_revision=expected_revision, **kwargs)
        if plan.is_empty():
            return self.get(plan.team_id)
        return self.apply(plan, actor=actor)

    def set_status(
        self,
        team_ref: str,
        status: str,
        *,
        actor: str,
        expected_revision: int | None = None,
    ) -> dict[str, Any]:
        plan = self.plan_status(team_ref, status, expected_revision=expected_revision)
        if plan.is_empty():
            return self.get(plan.team_id)
        return self.apply(plan, actor=actor)

    # ── Run scope ─────────────────────────────────────────────────

    def run_scope(self, team: Mapping[str, Any]) -> dict[str, Any]:
        """What a run of *team* may reach, and what stops it from running.

        For each agent: its model and where that model runs, whether it can
        take a task now, its tools, and the data it receives. ``expansion``
        names member tools the lead does not hold itself: delegation reaches
        them on the lead's behalf.
        """
        manager = self._store.manager
        lead_id = team["lead_agent_id"]
        settings = team.get("settings") or {}
        allow_remote = bool(settings.get("allow_remote_models"))
        lead_tools: set[str] = set()
        agents: list[dict[str, Any]] = []
        problems: list[str] = []
        providers: set[str] = set()
        for member in team["members"]:
            agent = manager.get_agent(member["agent_id"])
            entry = _member_scope(member, agent)
            if member["agent_id"] == lead_id:
                lead_tools = set(member["tool_scope"])
            if agent is None:
                entry["available"] = False
                entry["reason"] = "The agent no longer exists."
            else:
                model = self._model_for(agent) if self._model_for else _model(agent)
                provider = model_provider(model)
                entry["model"] = model
                entry["provider"] = provider or "local"
                entry["remote"] = provider is not None
                if provider is not None:
                    providers.add(provider)
                reason = self._availability(agent) if self._availability else None
                if reason is None and agent.get("status") == "archived":
                    reason = "The agent is archived."
                if reason is None and provider is not None and not allow_remote:
                    reason = (
                        f"Its model runs at {provider}; the team does not allow "
                        "remote models."
                    )
                entry["available"] = reason is None
                entry["reason"] = reason or ""
            agents.append(entry)
            if member["agent_id"] == lead_id and not entry["available"]:
                problems.append(f"The lead cannot run: {entry['reason']}")
        for entry in agents:
            if entry["agent_id"] != lead_id:
                entry["expansion"] = sorted(set(entry["tools"]) - lead_tools)
        if team.get("status") != "active":
            problems.append(f"The team is {team.get('status')}.")
        return {
            "agents": agents,
            "remote_providers": sorted(providers),
            "allow_remote_models": allow_remote,
            "expansion": sorted({t for e in agents for t in e.get("expansion", [])}),
            "problems": problems,
        }

    # ── Internals ─────────────────────────────────────────────────

    def _spec(
        self,
        team_id: str,
        *,
        current: Mapping[str, Any] | None,
        name: Any,
        lead: str,
        members: Sequence[Any],
        description: Any,
        settings: Any,
        schedule: Any,
    ) -> tuple[TeamSpec, list[str]]:
        if (
            not isinstance(description, str)
            or len(description) > MAX_DESCRIPTION_LENGTH
        ):
            raise _invalid(
                "invalid_description",
                f"A description has at most {MAX_DESCRIPTION_LENGTH} characters.",
            )
        if not isinstance(lead, str) or not lead.strip():
            raise _invalid("lead_required", "A team needs a lead agent.")
        inputs = [
            m if isinstance(m, MemberInput) else MemberInput.from_json(m)
            for m in members
        ]
        clean_name = self._check_name(name, team_id=team_id)
        lead_id, specs, warnings = self._check_members(
            team_id, lead.strip(), inputs, current
        )
        clean_settings = self._check_settings(settings)
        kind, value, task = self._check_schedule(
            schedule, current["schedule"] if current else None
        )
        spec = TeamSpec(
            name=clean_name,
            lead_agent_id=lead_id,
            description=description.strip(),
            settings=clean_settings,
            schedule_type=kind,
            schedule_value=value,
            schedule_task=task,
            members=specs,
        )
        scope = self._spec_scope(spec)
        if scope["remote_providers"] and not clean_settings.get("allow_remote_models"):
            warnings.append(
                "Some members use a remote model ("
                + ", ".join(scope["remote_providers"])
                + "). They cannot take tasks until the team allows remote models."
            )
        elif scope["remote_providers"]:
            warnings.append(
                "Delegated tasks and shared context go to "
                + ", ".join(scope["remote_providers"])
                + "."
            )
        for entry in scope["agents"]:
            if entry["reason"] and "remote" not in entry["reason"]:
                warnings.append(f"{entry['name']}: {entry['reason']}")
        if scope["expansion"]:
            warnings.append(
                "Members can use tools the lead does not hold: "
                + ", ".join(scope["expansion"])
                + "."
            )
        return spec, warnings

    def _spec_scope(self, spec: TeamSpec) -> dict[str, Any]:
        team = {
            "lead_agent_id": spec.lead_agent_id,
            "settings": dict(spec.settings),
            "status": "active",
            "members": [{**m.to_json(), "active": True} for m in spec.members],
        }
        return self.run_scope(team)

    def _diff(self, team: Mapping[str, Any], spec: TeamSpec) -> list[str]:
        changes: list[str] = []
        if team["name"] != spec.name:
            changes.append(f"Name: {team['name']!r} -> {spec.name!r}")
        if team["description"] != spec.description:
            changes.append("Description changed")
        if team["lead_agent_id"] != spec.lead_agent_id:
            changes.append(
                f"Lead: {self._name(team['lead_agent_id'])} -> "
                f"{self._name(spec.lead_agent_id)}"
            )
        before = {m["agent_id"]: m for m in team["members"]}
        after = {m.agent_id: m for m in spec.members}
        for agent_id, member in after.items():
            old = before.get(agent_id)
            if old is None:
                changes.append(self._member_line("Add", member))
                continue
            fresh = member.to_json()
            for key in ("tool_scope", "share_context", "description"):
                if old[key] != fresh[key]:
                    changes.append(
                        f"{self._name(agent_id)}: {key} "
                        f"{_short(old[key])} -> {_short(fresh[key])}"
                    )
            if old["leads_team_id"] != fresh["leads_team_id"]:
                changes.append(
                    f"{self._name(agent_id)}: delegates to "
                    f"{self._team_name(old['leads_team_id'])} -> "
                    f"{self._team_name(fresh['leads_team_id'])}"
                )
        for agent_id in before:
            if agent_id not in after:
                changes.append(f"Remove {self._name(agent_id)}")
        changes += _settings_lines(team["settings"], dict(spec.settings))
        old_schedule = team["schedule"]
        new_schedule = {
            "type": spec.schedule_type,
            "value": spec.schedule_value,
            "task": spec.schedule_task,
        }
        if old_schedule != new_schedule:
            changes.append(
                f"Schedule: {old_schedule['type']} {old_schedule['value']} -> "
                f"{spec.schedule_type} {spec.schedule_value}".rstrip()
            )
        return changes

    def _member_line(self, verb: str, member: MemberSpec) -> str:
        tools = ", ".join(member.tool_scope) or "no tools"
        line = f"{verb} {member.role} {self._name(member.agent_id)} ({tools})"
        if member.share_context:
            line += ", receives the lead's context"
        if member.leads_team_id:
            line += f", delegates to team {self._team_name(member.leads_team_id)}"
        return line

    def _name(self, agent_id: str) -> str:
        agent = self._store.manager.get_agent(agent_id)
        return repr(str(agent.get("name"))) if agent else agent_id

    def _team_name(self, team_id: str | None) -> str:
        if not team_id:
            return "no team"
        team = self._store.get(team_id)
        return repr(str(team["name"])) if team else team_id

    @staticmethod
    def _check_revision(team: Mapping[str, Any], expected: int | None) -> None:
        if expected is not None and int(expected) != int(team["revision"]):
            raise TeamServiceError(
                "revision_conflict",
                f"The team changed (revision {team['revision']}, expected "
                f"{expected}). Reload it and try again.",
                kind="conflict",
            )

    def _sync_schedule(self, team: Mapping[str, Any]) -> None:
        sync = getattr(self._scheduler, "sync", None)
        if callable(sync):
            try:
                sync()
            except Exception:
                import logging

                logging.getLogger(__name__).warning(
                    "Could not update the team schedules", exc_info=True
                )


def _member_scope(
    member: Mapping[str, Any], agent: Mapping[str, Any] | None
) -> dict[str, Any]:
    data = ["task"]
    if member.get("share_context"):
        data.append("lead context")
    return {
        "agent_id": member["agent_id"],
        "name": str(agent.get("name")) if agent else member["agent_id"],
        "role": member["role"],
        "tools": list(member["tool_scope"]),
        "data": data,
        "leads_team_id": member.get("leads_team_id"),
        "model": "",
        "provider": "local",
        "remote": False,
        "available": True,
        "reason": "",
    }


def _model(agent: Mapping[str, Any]) -> str:
    config = agent.get("config") or {}
    return str(config.get("model") or "")


def model_provider(model: str) -> str | None:
    """The remote provider *model* runs at, or ``None`` for a local model."""
    if not model:
        return None
    from alp.engine.cloud_models import is_cloud_model, provider_for_model

    if not is_cloud_model(model):
        return None
    return provider_for_model(model) or "openai"


def _short(value: Any) -> str:
    if isinstance(value, list):
        return "[" + ", ".join(map(str, value)) + "]"
    text = repr(value)
    return text if len(text) <= 60 else text[:57] + "..."


def _settings_lines(before: Mapping[str, Any], after: Mapping[str, Any]) -> list[str]:
    lines = []
    for key in sorted(set(before) | set(after)):
        if before.get(key) != after.get(key):
            lines.append(
                f"Setting {key}: {_short(before.get(key))} -> {_short(after.get(key))}"
            )
    return lines


__all__ = [
    "MemberInput",
    "model_provider",
    "SETTING_KEYS",
    "TeamPlan",
    "TeamService",
    "TeamServiceError",
]

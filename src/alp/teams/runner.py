"""Team runs: a lead agent delegating tasks to its members.

A run starts with :meth:`TeamRunner.admit` (checks, idempotency, a root slot)
and runs with :meth:`TeamRunner.execute`. The lead gets its membership's tools
plus one ``delegate`` tool listing the team's members. Each delegation runs the
member as a one-shot task (:meth:`AgentExecutor.run_task`) with the tools its
membership names, intersected with the member's live grants, and never an
admin or control tool. A member linked to a team it leads gets a ``delegate``
tool for that team, down to the depth limit.

Every delegation of one root run shares the run's deadline, delegation count,
active slots and token budget (:class:`RunBudget`). Each outcome is recorded
in the run tree and streamed as ``delegation_start`` / ``delegation_end``
events; the lead gets a structured result for every attempt, including
refusals, so it can explain what happened. Both events name the member's
child run (``member_run_id``), which the member's own events, such as
``approval_required``, carry as their ``run_id``.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from alp.agents.grants import StoreConflict
from alp.agents.tasks import (
    MAX_CONTEXT_CHARS,
    MAX_RESULT_CHARS,
    MAX_TASK_CHARS,
    TASK_BUSY,
    TASK_CANCELLED,
    TASK_OK,
    TASK_TIMEOUT,
    TASK_UNAVAILABLE,
    AgentTask,
    TaskResult,
    bounded,
)
from alp.core.run_context import (
    ACTOR_SCHEDULER,
    Actor,
    RunContext,
    current_run,
    use_run,
)
from alp.core.types import ToolResult
from alp.teams.limits import TeamLimits
from alp.teams.service import TeamService, model_provider
from alp.teams.store import (
    RUN_CANCELLED,
    RUN_COMPLETED,
    RUN_FAILED,
    RUN_REVIEW_NEEDED,
    RUN_RUNNING,
    RUN_TIMEOUT,
    TeamStore,
    new_delegation_id,
    new_team_run_id,
)
from alp.tools._stubs import BaseTool, ToolSpec

logger = logging.getLogger(__name__)

# Delegation outcomes besides the task statuses (ok, busy, failed, ...).
DELEGATION_REFUSED = "refused"
DELEGATION_REVIEW_NEEDED = "review_needed"

# How long a finished run waits for work a timed-out delegate call left
# running, after cancelling it.
_DRAIN_SECONDS = 30.0

TEAM_EVENTS = frozenset(
    {
        "team_run_start",
        "team_run_end",
        "delegation_start",
        "delegation_end",
        "tool_call_start",
        "tool_call_end",
        "approval_required",
        "approval_decision",
    }
)


class TeamRunError(Exception):
    """A run that could not start. ``code`` is stable for clients."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        status_code: int = 409,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.details = dict(details or {})

    def to_json(self) -> dict[str, Any]:
        out: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.details:
            out["details"] = self.details
        return out


class RunBudget:
    """Tokens of one root run: reserved before each delegation, reconciled
    once with what the member actually used.

    After a task whose usage is unknown, nothing more is dispatched.
    """

    def __init__(self, total: int) -> None:
        self.total = max(0, int(total))
        self.used = 0
        self.reserved = 0
        self.unknown = False
        self._lock = threading.Lock()

    def reserve(self, amount: int) -> str | None:
        """Reserve *amount*; return why not, or ``None``."""
        with self._lock:
            if self.unknown:
                return (
                    "The token usage of earlier work is unknown, so the run "
                    "dispatches nothing more."
                )
            free = self.total - self.used - self.reserved
            if free < amount:
                return (
                    f"The run's token budget is spent: {max(0, free)} of "
                    f"{self.total} left, {amount} needed."
                )
            self.reserved += amount
            return None

    def release(self, amount: int) -> None:
        with self._lock:
            self.reserved = max(0, self.reserved - amount)

    def settle(self, amount: int, actual: int | None) -> None:
        with self._lock:
            self.reserved = max(0, self.reserved - amount)
            if actual is None:
                self.unknown = True
            else:
                self.used += max(0, actual)

    def to_json(self) -> dict[str, Any]:
        with self._lock:
            return {
                "total": self.total,
                "used": self.used,
                "reserved": self.reserved,
                "unknown": self.unknown,
            }


@dataclass(eq=False)
class _RunState:
    run_id: str
    team: dict[str, Any]
    task: str
    trigger: str
    limits: TeamLimits
    root: RunContext
    budget: RunBudget
    slots: threading.BoundedSemaphore
    admitted: int = 0
    inflight: int = 0
    reviews: list[dict[str, Any]] = field(default_factory=list)
    lock: threading.Lock = field(default_factory=threading.Lock)
    idle: threading.Condition = field(init=False)

    def __post_init__(self) -> None:
        self.idle = threading.Condition(self.lock)

    def on_event(self, name: str, data: dict[str, Any]) -> None:
        if name == "approval_unavailable":
            with self.lock:
                self.reviews.append(
                    {
                        "tool": data.get("tool", ""),
                        "effect": data.get("effect", ""),
                        "run_id": data.get("run_id", ""),
                    }
                )


@dataclass(frozen=True, slots=True)
class TeamRunTicket:
    """An admitted run (or the existing run its idempotency key names)."""

    record: dict[str, Any]
    existing: bool = False
    state: _RunState | None = None


class DelegateTool(BaseTool):
    """``delegate(member, task, context?)`` for one team at one depth."""

    tool_id = "delegate"

    def __init__(
        self,
        runner: TeamRunner,
        state: _RunState,
        team: Mapping[str, Any],
        *,
        from_agent_id: str,
        depth: int,
        parent_delegation_id: str | None,
        path: tuple[str, ...],
        names: Mapping[str, str],
    ) -> None:
        self._runner = runner
        self._state = state
        self._team_id = str(team["id"])
        self._team_name = str(team["name"])
        self._from_agent_id = from_agent_id
        self._depth = depth
        self._parent_delegation_id = parent_delegation_id
        self._path = path
        self._eligible = [
            {
                "agent_id": m["agent_id"],
                "name": names.get(m["agent_id"], m["agent_id"]),
                "description": m["description"],
                "tools": list(m["tool_scope"]),
            }
            for m in team["members"]
            if m["agent_id"] != from_agent_id
        ]
        # Delegated text leaves this machine when a member's model is remote:
        # the executor's outbound check then scans the arguments.
        self.is_local = not any(
            entry.get("remote") for entry in runner.remote_members(team)
        )

    @property
    def spec(self) -> ToolSpec:
        lines = []
        for entry in self._eligible:
            tools = ", ".join(entry["tools"]) or "no tools"
            about = f": {entry['description']}" if entry["description"] else ""
            lines.append(f"- {entry['name']}{about} (tools: {tools})")
        members = "\n".join(lines) or "(no members)"
        member: dict[str, Any] = {
            "type": "string",
            "maxLength": 200,
            "description": "The member's name (or agent ID).",
        }
        if self._eligible:
            member["enum"] = sorted(
                {e["name"] for e in self._eligible}
                | {e["agent_id"] for e in self._eligible}
            )
        return ToolSpec(
            name="delegate",
            description=(
                f"Give one task to a member of team '{self._team_name}' and get "
                "its result. The member works with its own tools and sees only "
                "the task (and the context, if it may receive it). Returns the "
                "member's answer, or why it could not run (busy, refused, "
                f"timeout, ...).\nMembers:\n{members}"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "member": member,
                    "task": {
                        "type": "string",
                        "minLength": 1,
                        "maxLength": MAX_TASK_CHARS,
                        "description": "What the member should do.",
                    },
                    "context": {
                        "type": "string",
                        "maxLength": MAX_CONTEXT_CHARS,
                        "description": (
                            "Background the member needs. Members that may not "
                            "receive context get the task only."
                        ),
                    },
                },
                "required": ["member", "task"],
            },
            category="team",
            timeout_seconds=float(self._state.limits.run_timeout_seconds),
        )

    def effect_for(self, params: dict[str, Any]) -> str:
        # Handing over a task changes nothing; each member's own actions
        # are checked (and approved) when the member takes them.
        return "read"

    def execute(self, **params: Any) -> ToolResult:
        return self._runner._delegate(
            self,
            str(params.get("member") or ""),
            str(params.get("task") or ""),
            str(params.get("context") or ""),
        )


class TeamRunner:
    """Admits, runs, cancels and recovers team runs. One per process."""

    def __init__(
        self,
        service: TeamService,
        executor: Any,
        *,
        limits: TeamLimits | None = None,
        audit: Any = None,
    ) -> None:
        self._service = service
        self._store: TeamStore = service.store
        self._executor = executor
        self._limits = limits or service.limits
        self._audit = audit
        self._root_slots = threading.BoundedSemaphore(self._limits.max_root_runs)
        self._active: dict[str, _RunState] = {}
        self._lock = threading.Lock()

    @property
    def service(self) -> TeamService:
        return self._service

    @property
    def store(self) -> TeamStore:
        return self._store

    @property
    def executor(self) -> Any:
        return self._executor

    # ── Admission ────────────────────────────────────────────────

    def admit(
        self,
        team_ref: str,
        task: str,
        *,
        parent: RunContext | None = None,
        actor: Actor | None = None,
        trigger: str = "api",
        idempotency_key: str | None = None,
    ) -> TeamRunTicket:
        """Check and record a run, or return the run *idempotency_key* names.

        *parent* (an interactive request) lends the run its actor and
        approver, and cancelling it cancels the run. Without it the run is
        non-interactive: a guarded action reports that review is needed.
        """
        from alp.teams.service import TeamServiceError

        try:
            team = self._service.get(team_ref)
        except TeamServiceError as exc:
            raise TeamRunError(exc.code, exc.message, status_code=404) from None
        task = (task or "").strip()
        if not task:
            raise TeamRunError("task_required", "A run needs a task.", status_code=422)
        if len(task) > MAX_TASK_CHARS:
            raise TeamRunError(
                "task_too_long",
                f"A task has at most {MAX_TASK_CHARS} characters.",
                status_code=422,
            )
        who = parent.actor if parent is not None else (actor or _scheduler_actor())
        actor_key = _actor_key(who)
        digest = _request_digest(team["id"], task)
        key = (idempotency_key or "").strip() or None
        if key is not None:
            if len(key) > 200:
                raise TeamRunError(
                    "invalid_idempotency_key",
                    "An idempotency key has at most 200 characters.",
                    status_code=422,
                )
            existing = self._store.run_by_key(actor_key, key)
            if existing is not None:
                return self._same_request(existing, digest)

        if team["status"] != "active":
            raise TeamRunError("team_not_active", f"The team is {team['status']}.")
        scope = self._service.run_scope(team)
        if scope["problems"]:
            raise TeamRunError(
                "team_not_runnable",
                " ".join(scope["problems"]),
                details={"scope": scope},
            )
        if not self._root_slots.acquire(blocking=False):
            raise TeamRunError(
                "busy",
                f"{self._limits.max_root_runs} team runs are already running. "
                "Try again when one finishes.",
                status_code=429,
            )
        run_id = new_team_run_id()
        try:
            record = self._store.insert_run(
                run_id=run_id,
                team=team,
                actor=actor_key,
                trigger=trigger,
                task=task,
                idempotency_key=key,
                request_digest=digest,
            )
        except StoreConflict:
            self._root_slots.release()
            existing = self._store.run_by_key(actor_key, key or "")
            if existing is None:
                raise
            return self._same_request(existing, digest)
        except Exception:
            self._root_slots.release()
            raise

        limits = self._limits.for_team(team["settings"])
        root = RunContext(
            actor=who,
            run_id=run_id,
            root_run_id=run_id,
            agent_id=team["lead_agent_id"],
            parent_run_id=parent.run_id if parent is not None else "",
            parent=parent,
            approver=parent.approver if parent is not None else None,
            deadline=time.monotonic() + float(limits.run_timeout_seconds),
        )
        state = _RunState(
            run_id=run_id,
            team=team,
            task=task,
            trigger=trigger,
            limits=limits,
            root=root,
            budget=RunBudget(limits.run_token_budget),
            slots=threading.BoundedSemaphore(limits.max_active_delegations),
        )
        with self._lock:
            self._active[run_id] = state
        return TeamRunTicket(record=record, state=state)

    def _same_request(self, existing: dict[str, Any], digest: str) -> TeamRunTicket:
        if existing["request_digest"] != digest:
            raise TeamRunError(
                "idempotency_conflict",
                "This idempotency key was used for a different request.",
                details={"run_id": existing["id"]},
            )
        return TeamRunTicket(record=existing, existing=True)

    # ── Execution ────────────────────────────────────────────────

    def execute(self, ticket: TeamRunTicket) -> dict[str, Any]:
        """Run an admitted run to the end; return its record and tree."""
        state = ticket.state
        if state is None:
            return self.describe(ticket.record["id"])
        root = state.root
        root.add_sink(state.on_event)
        team = state.team
        lead_id = team["lead_agent_id"]
        lead = next(m for m in team["members"] if m["agent_id"] == lead_id)
        names = self._service.agent_names(team)
        outcome: TaskResult | None = None
        failure = ""
        try:
            root.emit(
                "team_run_start",
                {
                    "team_run_id": state.run_id,
                    "team_id": team["id"],
                    "team_name": team["name"],
                    "lead_agent_id": lead_id,
                    "trigger": state.trigger,
                },
            )
            delegate = DelegateTool(
                self,
                state,
                team,
                from_agent_id=lead_id,
                depth=0,
                parent_delegation_id=None,
                path=(team["id"],),
                names=names,
            )
            task = AgentTask(
                task=state.task,
                tool_scope=frozenset(lead["tool_scope"]),
                extra_tools=(delegate,),
                instructions=_lead_instructions(team, names),
            )
            with use_run(root):
                outcome = self._executor.run_task(
                    lead_id, task, run=root.child(agent_id=lead_id)
                )
        except Exception as exc:
            logger.warning("Team run %s failed", state.run_id, exc_info=True)
            failure = str(exc)[:500] or type(exc).__name__
        finally:
            self._drain(state)
            root.remove_sink(state.on_event)
            with self._lock:
                self._active.pop(state.run_id, None)
            self._root_slots.release()

        status, reason = _run_status(outcome, failure, state)
        tokens = state.budget.used
        if outcome is not None and outcome.tokens is not None:
            tokens += outcome.tokens
        with state.lock:
            admitted = state.admitted
        self._store.finish_run(
            state.run_id,
            status=status,
            reason=reason,
            result=bounded(outcome.content if outcome else "", MAX_RESULT_CHARS),
            tokens_used=tokens,
            delegations=admitted,
        )
        self._audit_run(state, status, reason, tokens, admitted)
        root.emit(
            "team_run_end",
            {
                "team_run_id": state.run_id,
                "team_id": team["id"],
                "status": status,
                "reason": reason,
                "tokens": tokens,
                "delegations": admitted,
            },
        )
        return self.describe(state.run_id)

    def run(self, team_ref: str, task: str, **kwargs: Any) -> dict[str, Any]:
        """Admit and execute in one call (the CLI and the scheduler)."""
        return self.execute(self.admit(team_ref, task, **kwargs))

    def _drain(self, state: _RunState) -> None:
        """Stop and wait for delegations a timed-out call left running."""
        with state.lock:
            if state.inflight == 0:
                return
        if not state.root.cancelled:
            state.root.cancel("finished")
        with state.idle:
            state.idle.wait_for(lambda: state.inflight == 0, timeout=_DRAIN_SECONDS)

    # ── Delegation ───────────────────────────────────────────────

    def remote_members(self, team: Mapping[str, Any]) -> list[dict[str, Any]]:
        out = []
        for member in team["members"]:
            agent = self._store.manager.get_agent(member["agent_id"])
            if agent is None:
                continue
            provider = model_provider(self._model_for(agent))
            out.append({"agent_id": member["agent_id"], "remote": provider is not None})
        return out

    def _model_for(self, agent: Mapping[str, Any]) -> str:
        task_model = getattr(self._executor, "task_model", None)
        if callable(task_model):
            return str(task_model(dict(agent)) or "")
        return str((agent.get("config") or {}).get("model") or "")

    def _delegate(
        self, tool: DelegateTool, member_ref: str, task: str, context: str
    ) -> ToolResult:
        state = tool._state
        caller = current_run() or state.root
        team = self._store.get(tool._team_id)
        members = {m["agent_id"]: m for m in (team or {}).get("members", [])}
        names = self._service.agent_names(team) if team else {}
        target = _resolve_member(member_ref, members, names, tool._from_agent_id)
        if target is None:
            eligible = [names.get(a, a) for a in members if a != tool._from_agent_id]
            return _tool_result(
                {
                    "status": "invalid",
                    "reason": f"{member_ref!r} is not a member of this team.",
                    "members": eligible,
                },
                ok=False,
            )
        agent_id = target["agent_id"]
        agent_name = names.get(agent_id, agent_id)
        depth = tool._depth + 1
        limits = state.limits
        task_text = bounded(task.strip(), MAX_TASK_CHARS)
        shared = (
            bounded(context.strip(), MAX_CONTEXT_CHARS)
            if target["share_context"]
            else ""
        )
        delegation_id = new_delegation_id()
        base = {
            "delegation_id": delegation_id,
            "parent_delegation_id": tool._parent_delegation_id,
            "team_run_id": state.run_id,
            "team_id": tool._team_id,
            "from_agent_id": tool._from_agent_id,
            "agent_id": agent_id,
            "agent_name": agent_name,
            "depth": depth,
        }

        def refuse(status: str, reason: str) -> ToolResult:
            self._store.insert_delegation(
                delegation_id=delegation_id,
                run_id=state.run_id,
                parent_id=tool._parent_delegation_id,
                team_id=tool._team_id,
                from_agent_id=tool._from_agent_id,
                agent_id=agent_id,
                depth=depth,
                task=task_text,
                context=shared,
                status=status,
                reason=reason,
            )
            # A refused delegation starts no member run.
            refused = {**base, "member_run_id": ""}
            caller.emit("delegation_start", {**refused, "task": task_text[:500]})
            caller.emit(
                "delegation_end",
                {**refused, "status": status, "reason": reason, "tokens": 0},
            )
            return _tool_result(
                {
                    "delegation_id": delegation_id,
                    "member": agent_name,
                    "status": status,
                    "reason": reason,
                },
                ok=False,
            )

        # Checks that need no slot, cheapest first.
        if caller.cancelled:
            status = (
                TASK_TIMEOUT if caller.cancel_reason == "deadline" else TASK_CANCELLED
            )
            return refuse(status, f"The run was {caller.cancel_reason or 'cancelled'}.")
        if team is None or team["status"] != "active":
            return refuse(
                TASK_CANCELLED,
                f"The team is {team['status'] if team else 'gone'}; nothing new "
                "is dispatched.",
            )
        if depth > limits.max_depth:
            return refuse(
                DELEGATION_REFUSED,
                f"Delegation is limited to depth {limits.max_depth}.",
            )
        agent = self._store.manager.get_agent(agent_id)
        if agent is None:
            return refuse(TASK_UNAVAILABLE, "The agent no longer exists.")
        problem = self._executor.task_availability(agent)
        if problem:
            return refuse(TASK_UNAVAILABLE, problem)
        provider = model_provider(self._model_for(agent))
        if provider is not None and not (team.get("settings") or {}).get(
            "allow_remote_models"
        ):
            return refuse(
                TASK_UNAVAILABLE,
                f"Its model runs at {provider}; the team does not allow remote models.",
            )
        reservation = int(limits.delegation_token_reservation)
        balance = _member_balance(agent)
        if balance is not None and balance < reservation:
            return refuse(
                DELEGATION_REFUSED,
                f"The member has {balance} tokens of budget left; a task reserves "
                f"{reservation}.",
            )

        # Count, budget and slot, all or nothing.
        with state.lock:
            if state.admitted >= limits.max_delegations:
                verdict: tuple[str, str] | None = (
                    DELEGATION_REFUSED,
                    f"The run has used all {limits.max_delegations} delegations.",
                )
            else:
                verdict = None
                spent = state.budget.reserve(reservation)
                if spent:
                    verdict = (DELEGATION_REFUSED, spent)
                elif not state.slots.acquire(blocking=False):
                    state.budget.release(reservation)
                    verdict = (
                        TASK_BUSY,
                        f"{limits.max_active_delegations} member tasks are already "
                        "running in this run. Try again when one finishes.",
                    )
                else:
                    state.admitted += 1
                    state.inflight += 1
        if verdict is not None:
            return refuse(*verdict)

        result: TaskResult | None = None
        reviews: list[dict[str, Any]] = []
        # The member's own events (tool calls, approvals) carry this run's ID,
        # so the start and end name it for clients to match them up.
        member_run = caller.child(agent_id=agent_id)
        started = {**base, "member_run_id": member_run.run_id}
        try:
            self._store.insert_delegation(
                delegation_id=delegation_id,
                run_id=state.run_id,
                parent_id=tool._parent_delegation_id,
                team_id=tool._team_id,
                from_agent_id=tool._from_agent_id,
                agent_id=agent_id,
                depth=depth,
                task=task_text,
                context=shared,
                status=RUN_RUNNING,
                tokens_reserved=reservation,
            )
            caller.emit("delegation_start", {**started, "task": task_text[:500]})
            member_run.add_sink(
                lambda name, data: (
                    reviews.append(data) if name == "approval_unavailable" else None
                )
            )
            extra = self._nested_tools(state, tool, target, depth, delegation_id)
            member_task = AgentTask(
                task=task_text,
                context=shared,
                tool_scope=frozenset(target["tool_scope"]),
                extra_tools=extra,
                max_tokens=reservation,
                instructions=_member_instructions(
                    agent_name, tool._team_name, names.get(tool._from_agent_id, "")
                ),
            )
            result = self._executor.run_task(agent_id, member_task, run=member_run)
        except Exception as exc:
            logger.warning("Delegation %s failed", delegation_id, exc_info=True)
            result = TaskResult("failed", reason=str(exc)[:500], tokens=None)
        finally:
            state.slots.release()
            tokens = result.tokens if result is not None else None
            state.budget.settle(reservation, tokens)
            with state.lock:
                state.inflight -= 1
                if result is not None and result.status in {
                    TASK_BUSY,
                    TASK_UNAVAILABLE,
                }:
                    state.admitted -= 1  # never ran
                state.idle.notify_all()

        status = result.status
        reason = result.reason
        if status == TASK_OK and reviews:
            status = DELEGATION_REVIEW_NEEDED
            reason = "Needs approval for: " + ", ".join(
                sorted({str(r.get("tool", "")) for r in reviews})
            )
        content = bounded(result.content, MAX_RESULT_CHARS)
        self._store.finish_delegation(
            delegation_id,
            status=status,
            reason=reason,
            result=content,
            tokens_used=result.tokens or 0,
            trace_id=result.trace_id,
        )
        caller.emit(
            "delegation_end",
            {
                **started,
                "status": status,
                "reason": reason,
                "tokens": result.tokens,
                "duration": round(result.duration, 3),
                "trace_id": result.trace_id,
                "result": content[:500],
            },
        )
        return _tool_result(
            {
                "delegation_id": delegation_id,
                "member": agent_name,
                "status": status,
                "reason": reason,
                "content": content,
                "tokens": result.tokens,
            },
            ok=status in {TASK_OK, DELEGATION_REVIEW_NEEDED},
        )

    def _nested_tools(
        self,
        state: _RunState,
        tool: DelegateTool,
        member: Mapping[str, Any],
        depth: int,
        delegation_id: str,
    ) -> tuple[Any, ...]:
        linked_id = member.get("leads_team_id")
        if not linked_id or depth + 1 > state.limits.max_depth:
            return ()
        if linked_id in tool._path:
            logger.warning(
                "Team run %s: skipping a delegation loop through %s",
                state.run_id,
                linked_id,
            )
            return ()
        linked = self._store.get(linked_id)
        if (
            linked is None
            or linked["status"] != "active"
            or linked["lead_agent_id"] != member["agent_id"]
        ):
            return ()
        return (
            DelegateTool(
                self,
                state,
                linked,
                from_agent_id=member["agent_id"],
                depth=depth,
                parent_delegation_id=delegation_id,
                path=(*tool._path, linked_id),
                names=self._service.agent_names(linked),
            ),
        )

    # ── Control and reads ────────────────────────────────────────

    def cancel(self, run_id: str, reason: str = "cancelled") -> bool:
        """Cancel a run of this process; ``False`` if it is not running here."""
        with self._lock:
            state = self._active.get(run_id)
        if state is None:
            return False
        state.root.cancel(reason)
        return True

    def is_active(self, run_id: str) -> bool:
        with self._lock:
            return run_id in self._active

    def active_runs(self) -> list[str]:
        with self._lock:
            return list(self._active)

    def budget(self, run_id: str) -> dict[str, Any] | None:
        with self._lock:
            state = self._active.get(run_id)
        return state.budget.to_json() if state is not None else None

    def describe(self, run_id: str) -> dict[str, Any]:
        """The run record and its delegation tree."""
        record = self._store.get_run(run_id)
        if record is None:
            raise TeamRunError("run_not_found", "Run not found.", status_code=404)
        return {
            "run": {**record, "active": self.is_active(run_id)},
            "delegations": _tree(self._store.delegations(run_id)),
            "budget": self.budget(run_id),
        }

    def recover(self) -> list[str]:
        """Mark runs whose process stopped as interrupted (at startup)."""
        orphans = self._store.interrupt_orphans()
        if orphans:
            logger.warning(
                "Marked %d interrupted team run(s): %s",
                len(orphans),
                ", ".join(orphans),
            )
        return orphans

    def _audit_run(
        self, state: _RunState, status: str, reason: str, tokens: int, delegations: int
    ) -> None:
        """Record the finished run in the security audit log (when there is one)."""
        if self._audit is None:
            return
        from alp.security.types import SecurityEvent, SecurityEventType

        preview = (
            f"team_run={state.run_id} team={state.team['id']} "
            f"actor={_actor_key(state.root.actor)} trigger={state.trigger} "
            f"delegations={delegations} tokens={tokens} reviews={len(state.reviews)}"
        )
        if reason:
            preview += f" reason={reason[:200]}"
        try:
            self._audit.log(
                SecurityEvent(
                    event_type=SecurityEventType.ACTION_OUTCOME,
                    timestamp=time.time(),
                    content_preview=preview,
                    action_taken=status,
                )
            )
        except Exception:
            logger.warning("Could not audit team run %s", state.run_id, exc_info=True)


# ── Helpers ───────────────────────────────────────────────────────


def _scheduler_actor() -> Actor:
    return Actor(kind=ACTOR_SCHEDULER, id="team-scheduler")


def _actor_key(actor: Actor) -> str:
    return f"{actor.kind}:{actor.operator_id or actor.id}"


def _request_digest(team_id: str, task: str) -> str:
    payload = json.dumps({"team_id": team_id, "task": task}, sort_keys=True)
    return hashlib.sha256(payload.encode()).hexdigest()


def _resolve_member(
    ref: str,
    members: Mapping[str, Mapping[str, Any]],
    names: Mapping[str, str],
    exclude: str,
) -> Mapping[str, Any] | None:
    ref = ref.strip()
    if not ref:
        return None
    if ref in members and ref != exclude:
        return members[ref]
    matches = [
        m
        for agent_id, m in members.items()
        if agent_id != exclude and names.get(agent_id, "").lower() == ref.lower()
    ]
    return matches[0] if len(matches) == 1 else None


def _member_balance(agent: Mapping[str, Any]) -> int | None:
    """Tokens left in the member's lifetime budget, or ``None`` (no budget)."""
    config = agent.get("config") or {}
    limit = config.get("max_total_tokens") or 0
    if not isinstance(limit, int) or limit <= 0:
        return None
    return max(0, limit - int(agent.get("total_tokens") or 0))


def _tool_result(data: dict[str, Any], *, ok: bool) -> ToolResult:
    return ToolResult(
        tool_name="delegate",
        content=json.dumps(data, ensure_ascii=False, default=str),
        success=ok,
        metadata={"status": data.get("status", "")},
    )


def _run_status(
    outcome: TaskResult | None, failure: str, state: _RunState
) -> tuple[str, str]:
    if outcome is None:
        return RUN_FAILED, failure or "The run failed."
    if outcome.status == TASK_OK:
        if state.reviews:
            tools = sorted({r["tool"] for r in state.reviews if r.get("tool")})
            return (
                RUN_REVIEW_NEEDED,
                "Needs the operator's approval for: "
                + ", ".join(tools)
                + ". Run it again from an interactive session to approve.",
            )
        return RUN_COMPLETED, ""
    if outcome.status == TASK_TIMEOUT:
        return RUN_TIMEOUT, outcome.reason or "The run's time ran out."
    if outcome.status == TASK_CANCELLED:
        return RUN_CANCELLED, outcome.reason or "cancelled"
    return RUN_FAILED, outcome.reason or f"The lead's task ended: {outcome.status}."


def _lead_instructions(team: Mapping[str, Any], names: Mapping[str, str]) -> str:
    lines = [
        f"You lead the team '{team['name']}'. Plan the work, hand tasks to "
        "members with the `delegate` tool, and combine their results into "
        "your answer. Each member works only with its own tools. A delegation "
        "can come back busy, refused, timed out or needing review: say so in "
        "your answer instead of guessing what the member would have done.",
    ]
    custom = (team.get("settings") or {}).get("instructions")
    if custom:
        lines.append(str(custom))
    if team.get("description"):
        lines.append(f"About the team: {team['description']}")
    lead_id = team["lead_agent_id"]
    roster = [
        f"- {names.get(m['agent_id'], m['agent_id'])}"
        + (f": {m['description']}" if m["description"] else "")
        for m in team["members"]
        if m["agent_id"] != lead_id
    ]
    if roster:
        lines.append("Members:\n" + "\n".join(roster))
    return "\n\n".join(lines)


def _member_instructions(name: str, team_name: str, lead_name: str) -> str:
    by = f" {lead_name}" if lead_name else " The lead"
    return (
        f"You are {name}, a member of the team '{team_name}'.{by} gave you the "
        "task below. Do it with your tools and reply with the result. If you "
        "cannot finish it, say what is missing."
    )


def _tree(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Delegations nested under their parent (roots first, oldest first)."""
    nodes = {row["id"]: {**row, "children": []} for row in rows}
    roots: list[dict[str, Any]] = []
    for row in rows:
        node = nodes[row["id"]]
        parent = nodes.get(row["parent_id"] or "")
        (parent["children"] if parent is not None else roots).append(node)
    return roots


__all__ = [
    "DELEGATION_REFUSED",
    "DELEGATION_REVIEW_NEEDED",
    "TEAM_EVENTS",
    "DelegateTool",
    "RunBudget",
    "TeamRunError",
    "TeamRunTicket",
    "TeamRunner",
]

"""``/v1/teams``: team lifecycle, memberships, templates and runs.

Changes go through :class:`~alp.teams.service.TeamService` (``dry_run``
returns the plan without writing). Creating, importing, editing, pausing and
archiving a team needs the operator session; reads, dry runs and runs need
only the API key. ``POST /v1/teams/{id}/runs`` starts a run:

* ``stream: true`` streams the run's events as SSE (``team_run_start``,
  ``delegation_start``/``delegation_end``, tool and approval events,
  ``team_run_end``) and ends with a ``done`` event. When an operator session
  started the request, guarded actions show approval cards; closing the
  stream cancels the run.
* otherwise the run starts in the background and the response returns its
  record (202). Nobody can approve in a background run: a guarded action
  makes it end ``review_needed``.

An ``Idempotency-Key`` header (or ``idempotency_key``) makes a retried
request return the run it already started.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter, Header, HTTPException, Request
from fastapi.responses import PlainTextResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/v1/teams", tags=["teams"])

_RUNTIME_LOCK = threading.Lock()


# ── Runtime ───────────────────────────────────────────────────────


def team_runtime(app_state: Any) -> Any:
    """The app's :class:`~alp.teams.TeamRuntime`, built on first use."""
    runtime = getattr(app_state, "team_runtime", None)
    if runtime is not None:
        return runtime
    with _RUNTIME_LOCK:
        runtime = getattr(app_state, "team_runtime", None)
        if runtime is not None:
            return runtime
        manager = getattr(app_state, "agent_manager", None)
        if manager is None:
            raise HTTPException(
                status_code=503, detail="Agent management is not available."
            )
        from alp.agents.executor import AgentExecutor
        from alp.server.agent_manager_routes import (
            _get_runtime_event_bus,
            _make_lightweight_system,
        )
        from alp.teams import build_team_runtime

        config = getattr(app_state, "config", None)
        executor = AgentExecutor(
            manager=manager,
            event_bus=_get_runtime_event_bus(app_state),
            trace_store=getattr(app_state, "trace_store", None),
        )
        executor.set_system(
            _make_lightweight_system(
                getattr(app_state, "engine", None),
                getattr(app_state, "model", ""),
                config,
                app_state,
            )
        )
        runtime = build_team_runtime(
            manager,
            executor,
            config,
            audit=getattr(app_state, "audit_logger", None),
        )
        runtime.runner.recover()
        app_state.team_runtime = runtime
        return runtime


def start_team_scheduler(app_state: Any) -> None:
    """Start scheduled team runs when ``[teams]`` is on (server startup)."""
    config = getattr(app_state, "config", None)
    teams = getattr(config, "teams", None)
    if config is None or not getattr(teams, "enabled", True):
        return
    if getattr(app_state, "agent_manager", None) is None:
        return
    try:
        team_runtime(app_state).scheduler.start()
    except Exception:
        logger.warning("Could not start the team scheduler", exc_info=True)


def stop_teams(app_state: Any, timeout: float = 10.0) -> None:
    """Stop scheduling and cancel this process's team runs (shutdown)."""
    runtime = getattr(app_state, "team_runtime", None)
    if runtime is None:
        return
    runtime.scheduler.request_stop()
    for run_id in runtime.runner.active_runs():
        runtime.runner.cancel(run_id, "server stopping")
    runtime.scheduler.wait_stopped(timeout)


def _enabled(request: Request) -> Any:
    config = getattr(request.app.state, "config", None)
    teams = getattr(config, "teams", None)
    if teams is not None and not getattr(teams, "enabled", True):
        raise HTTPException(status_code=404, detail="Teams are turned off ([teams]).")
    return team_runtime(request.app.state)


def _actor(request: Request) -> str:
    from alp.server.agent_manager_routes import request_actor

    return request_actor(request)


def _require_change(request: Request, *, dry_run: bool) -> None:
    from alp.server.agent_manager_routes import require_change

    require_change(request, dry_run=dry_run)


def _service_error(exc: Exception) -> HTTPException:
    from alp.teams.service import TeamServiceError

    if isinstance(exc, TeamServiceError):
        return HTTPException(status_code=exc.status_code, detail=exc.to_json())
    raise exc


def _run_error(exc: Exception) -> HTTPException:
    from alp.teams.runner import TeamRunError

    if isinstance(exc, TeamRunError):
        return HTTPException(status_code=exc.status_code, detail=exc.to_json())
    raise exc


def _with_plan(team: dict[str, Any], plan: Any) -> dict[str, Any]:
    return {"team": team, "plan": plan.to_json()}


# ── Models ────────────────────────────────────────────────────────


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class MemberModel(_Strict):
    agent: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=2000)
    tools: list[str] = Field(default_factory=list, max_length=128)
    share_context: bool = False
    leads_team: str | None = Field(default=None, max_length=200)


class CreateTeamRequest(_Strict):
    name: str = Field(min_length=1, max_length=80)
    lead: str = Field(min_length=1, max_length=200)
    members: list[MemberModel] = Field(default_factory=list, max_length=32)
    description: str = Field(default="", max_length=2000)
    settings: dict[str, Any] | None = None
    schedule: dict[str, Any] | None = None
    dry_run: bool = False


class UpdateTeamRequest(_Strict):
    expected_revision: int | None = None
    name: str | None = Field(default=None, max_length=80)
    lead: str | None = Field(default=None, max_length=200)
    members: list[MemberModel] | None = Field(default=None, max_length=32)
    description: str | None = Field(default=None, max_length=2000)
    # Merged into the current settings; a null value removes a setting.
    settings: dict[str, Any] | None = None
    schedule: dict[str, Any] | None = None
    dry_run: bool = False


class StatusRequest(_Strict):
    status: str
    expected_revision: int | None = None
    dry_run: bool = False


class ImportRequest(_Strict):
    text: str | None = Field(default=None, max_length=256 * 1024)
    template: str | None = Field(default=None, max_length=100)
    mapping: dict[str, str] = Field(default_factory=dict)
    name: str | None = Field(default=None, max_length=80)
    dry_run: bool = True


class RunRequest(_Strict):
    task: str = Field(min_length=1, max_length=4000)
    stream: bool = False
    idempotency_key: str | None = Field(default=None, max_length=200)


def _members(items: list[MemberModel] | None) -> list[dict[str, Any]] | None:
    if items is None:
        return None
    return [item.model_dump() for item in items]


# ── Teams ─────────────────────────────────────────────────────────


@router.get("")
def list_teams(request: Request, include_archived: bool = False) -> dict[str, Any]:
    runtime = _enabled(request)
    service = runtime.service
    teams = service.list(include_archived=include_archived)
    return {
        "teams": [{**team, "agents": service.agent_names(team)} for team in teams],
        "limits": service.limits.to_json(),
    }


@router.post("")
def create_team(req: CreateTeamRequest, request: Request) -> dict[str, Any]:
    from alp.teams.service import TeamServiceError

    _require_change(request, dry_run=req.dry_run)
    service = _enabled(request).service
    try:
        plan = service.plan_create(
            name=req.name,
            lead=req.lead,
            members=_members(req.members) or [],
            description=req.description,
            settings=req.settings,
            schedule=req.schedule,
        )
        if req.dry_run:
            return {"team": None, "plan": plan.to_json()}
        team = service.apply(plan, actor=_actor(request))
    except TeamServiceError as exc:
        raise _service_error(exc) from None
    return _with_plan(team, plan)


@router.get("/templates")
def list_templates(request: Request) -> dict[str, Any]:
    from alp.teams.portable import TemplateError, builtin_templates, parse_template

    _enabled(request)
    out = []
    for name, text in sorted(builtin_templates().items()):
        try:
            template = parse_template(text)
        except TemplateError as exc:
            logger.warning("Built-in team template %s is invalid: %s", name, exc)
            continue
        out.append(
            {
                "id": name,
                "name": template.name,
                "description": template.description,
                "members": [
                    {
                        "key": m.key,
                        "name": m.name,
                        "description": m.description,
                        "tools": list(m.tools),
                        "skills": list(m.skills),
                        "services": list(m.services),
                    }
                    for m in template.members
                ],
                "text": text,
            }
        )
    return {"templates": out}


@router.post("/import")
def import_team(req: ImportRequest, request: Request) -> dict[str, Any]:
    from alp.teams.portable import TemplateError, builtin_templates, preview_import
    from alp.teams.service import TeamServiceError

    _require_change(request, dry_run=req.dry_run)
    service = _enabled(request).service
    if (req.text is None) == (req.template is None):
        raise HTTPException(
            status_code=422,
            detail={"code": "invalid_argument", "message": "Send text or template."},
        )
    text = req.text
    if req.template is not None:
        text = builtin_templates().get(req.template)
        if text is None:
            raise HTTPException(
                status_code=404,
                detail={"code": "template_not_found", "message": "No such template."},
            )
    packages = getattr(request.app.state, "skill_packages", None)
    lookup = getattr(packages, "get", None)
    try:
        preview = preview_import(
            service,
            text or "",
            mapping=req.mapping,
            name=req.name,
            skill_installed=(lambda sid: lookup(sid) is not None) if lookup else None,
        )
    except TemplateError as exc:
        raise HTTPException(
            status_code=422,
            detail={"code": "invalid_template", "message": str(exc)},
        ) from None
    if req.dry_run or not preview.ready:
        return {"preview": preview.to_json(), "team": None}
    try:
        team = service.apply(preview.plan, actor=_actor(request))
    except TeamServiceError as exc:
        raise _service_error(exc) from None
    return {"preview": preview.to_json(), "team": team}


@router.get("/tool-options/{agent_id}")
def tool_options(agent_id: str, request: Request) -> dict[str, Any]:
    """The tools *agent_id* has now, to choose a membership's scope from."""
    runtime = _enabled(request)
    try:
        tools = runtime.runner.executor.toolkit_tools(agent_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None
    return {
        "agent_id": agent_id,
        "tools": [t for t in tools if t["name"] != "delegate"],
    }


# ── Runs (by run ID) ──────────────────────────────────────────────


@router.get("/runs/{run_id}")
def get_run(run_id: str, request: Request) -> dict[str, Any]:
    from alp.teams.runner import TeamRunError

    runtime = _enabled(request)
    try:
        return runtime.runner.describe(run_id)
    except TeamRunError as exc:
        raise _run_error(exc) from None


@router.post("/runs/{run_id}/cancel")
def cancel_run(run_id: str, request: Request) -> dict[str, Any]:
    runtime = _enabled(request)
    record = runtime.runner.store.get_run(run_id)
    if record is None:
        raise HTTPException(status_code=404, detail="Run not found.")
    if not runtime.runner.cancel(run_id, "cancelled"):
        raise HTTPException(
            status_code=409,
            detail={
                "code": "not_running",
                "message": "The run is not running in this server.",
                "status": record["status"],
            },
        )
    return {"run_id": run_id, "cancelled": True}


# ── One team ──────────────────────────────────────────────────────


@router.get("/{team_id}")
def get_team(team_id: str, request: Request) -> dict[str, Any]:
    from alp.teams.service import TeamServiceError

    service = _enabled(request).service
    try:
        described = service.describe(team_id)
    except TeamServiceError as exc:
        raise _service_error(exc) from None
    history = service.store.get(described["team"]["id"], history=True)
    described["history"] = history["members"] if history else []
    described["revisions"] = history["revisions"] if history else []
    return described


@router.patch("/{team_id}")
def update_team(
    team_id: str, req: UpdateTeamRequest, request: Request
) -> dict[str, Any]:
    from alp.teams.service import TeamServiceError

    _require_change(request, dry_run=req.dry_run)
    service = _enabled(request).service
    try:
        plan = service.plan_update(
            team_id,
            expected_revision=req.expected_revision,
            name=req.name,
            lead=req.lead,
            members=_members(req.members),
            description=req.description,
            settings=req.settings,
            schedule=req.schedule,
        )
        if req.dry_run:
            return {"team": service.get(team_id), "plan": plan.to_json()}
        team = (
            service.get(team_id)
            if plan.is_empty()
            else service.apply(plan, actor=_actor(request))
        )
    except TeamServiceError as exc:
        raise _service_error(exc) from None
    return _with_plan(team, plan)


@router.post("/{team_id}/status")
def set_status(team_id: str, req: StatusRequest, request: Request) -> dict[str, Any]:
    from alp.teams.service import TeamServiceError

    _require_change(request, dry_run=req.dry_run)
    service = _enabled(request).service
    try:
        plan = service.plan_status(
            team_id, req.status, expected_revision=req.expected_revision
        )
        if req.dry_run:
            return {"team": service.get(team_id), "plan": plan.to_json()}
        team = (
            service.get(team_id)
            if plan.is_empty()
            else service.apply(plan, actor=_actor(request))
        )
    except TeamServiceError as exc:
        raise _service_error(exc) from None
    return _with_plan(team, plan)


@router.delete("/{team_id}")
def archive_team(
    team_id: str,
    request: Request,
    expected_revision: int | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    return set_status(
        team_id,
        StatusRequest(
            status="archived", expected_revision=expected_revision, dry_run=dry_run
        ),
        request,
    )


@router.get("/{team_id}/export", response_class=PlainTextResponse)
def export_team(team_id: str, request: Request) -> PlainTextResponse:
    from alp.teams.portable import export_team as export
    from alp.teams.service import TeamServiceError

    service = _enabled(request).service
    try:
        text = export(service, team_id)
    except TeamServiceError as exc:
        raise _service_error(exc) from None
    return PlainTextResponse(text, media_type="application/toml")


@router.get("/{team_id}/runs")
def list_runs(team_id: str, request: Request, limit: int = 20) -> dict[str, Any]:
    from alp.teams.service import TeamServiceError

    runtime = _enabled(request)
    try:
        team = runtime.service.get(team_id)
    except TeamServiceError as exc:
        raise _service_error(exc) from None
    runs = runtime.runner.store.list_runs(team["id"], limit=limit)
    return {
        "runs": [{**run, "active": runtime.runner.is_active(run["id"])} for run in runs]
    }


class _RunResponse(StreamingResponse):
    """A run's events. The run is cancelled when the client goes away.

    Starlette never starts the events of a client that left before the first
    one, so a ``finally`` among them would not run.
    """

    def __init__(self, events: AsyncIterator[str], stream: Any) -> None:
        super().__init__(events, media_type="text/event-stream")
        self._stream = stream

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            self._stream.close()


@router.post("/{team_id}/runs", response_model=None)
async def start_run(
    team_id: str,
    req: RunRequest,
    request: Request,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> Any:
    from alp.server.runs import RunEventStream, StreamDone, request_run, sse_event
    from alp.teams.runner import TEAM_EVENTS, TeamRunError

    runtime = _enabled(request)
    runner = runtime.runner
    key = req.idempotency_key or idempotency_key
    parent = request_run(request, interactive=req.stream)
    try:
        ticket = runner.admit(
            team_id,
            req.task,
            parent=parent if req.stream else None,
            actor=parent.actor,
            trigger="api",
            idempotency_key=key,
        )
    except TeamRunError as exc:
        raise _run_error(exc) from None

    if ticket.existing or not req.stream:
        if not ticket.existing:
            from alp.server.agent_manager_routes import _start_managed_worker

            try:
                _start_managed_worker(
                    request.app.state,
                    lambda: runner.execute(ticket),
                    name=f"team-run-{ticket.record['id']}",
                )
            except RuntimeError as exc:
                runner.cancel(ticket.record["id"], "server stopping")
                runner.execute(ticket)
                raise HTTPException(status_code=503, detail=str(exc)) from None
        from fastapi.responses import JSONResponse

        return JSONResponse(
            status_code=200 if ticket.existing else 202,
            content={"run": ticket.record, "existing": ticket.existing},
        )

    stream = RunEventStream(parent, TEAM_EVENTS)
    # The run starts before the response does. Only execute() gives the slot of
    # an admitted run back, and a client that is already gone never gets to the
    # first event.
    items = stream.run(lambda: runner.execute(ticket))

    async def events():
        yield sse_event("team_run", {"run": ticket.record})
        async for item in items:
            if isinstance(item, StreamDone):
                if item.error is not None:
                    yield sse_event(
                        "error", {"message": str(item.error) or "The run failed."}
                    )
                else:
                    yield sse_event("done", item.value)
            else:
                yield item

    return _RunResponse(events(), stream)


__all__ = [
    "router",
    "start_team_scheduler",
    "stop_teams",
    "team_runtime",
]

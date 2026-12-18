"""``alp team`` — teams: a lead agent that delegates tasks to member agents.

Every change is planned first. The plan shows what changes, its warnings and,
for a create or an update, what a run of the team may reach: each agent's
tools, the data it receives, where its model runs, and the tools members hold
that the lead does not. The command asks before it applies the plan; ``--yes``
applies it without asking, and without a terminal nothing is applied unless
``--yes`` is given.

``alp team run`` runs a team in this process. Guarded actions ask on the
terminal, are approved up front by ``--yes`` (and audited), or, without a
terminal, end the run ``review_needed``.
"""

from __future__ import annotations

import datetime
import sys
import threading
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import click
from rich.console import Console
from rich.markup import escape
from rich.table import Table

CLI_ACTOR = "cli"
RECENT_RUNS = 5

# How long a cancelled run may take to stop after Ctrl+C.
_CANCEL_WAIT_SECONDS = 40.0

_YES_HELP = "Apply without asking. Without a terminal, nothing changes without it."
_RUN_YES_HELP = (
    "Approve every tool call that needs approval (commands, writes, sends) "
    "without asking. Each one is still recorded in the audit log. Without it, "
    "a terminal asks for each one; without a terminal they do not run."
)


# ── Runtime ───────────────────────────────────────────────────────


@dataclass(slots=True)
class _Context:
    """The team runtime of one command and the config it was built from."""

    runtime: Any
    config: Any

    @property
    def service(self) -> Any:
        return self.runtime.service

    @property
    def runner(self) -> Any:
        return self.runtime.runner

    @property
    def manager(self) -> Any:
        return self.runtime.service.store.manager


# Engine modes of :func:`_open_runtime`.
STORE_ONLY = "store"  # reads that show no run scope
ENGINE_PREFERRED = "preferred"  # plans and run scopes
ENGINE_REQUIRED = "required"  # runs


def _check_enabled(config: Any) -> None:
    teams = getattr(config, "teams", None)
    if teams is not None and not getattr(teams, "enabled", True):
        _err().print("[red]Error:[/red] Teams are turned off ([teams] enabled).")
        raise SystemExit(1)


def _get_system():
    """Build an ALPSystem (engine, agent store and executor).

    Raises ``RuntimeError`` when no inference engine is available.
    """
    from alp.system import SystemBuilder

    return SystemBuilder().build()


@contextmanager
def _open_runtime(*, engine: str) -> Iterator[_Context]:
    """The team runtime for one command.

    With an engine the whole system is built, so plans and run scopes say
    whether each agent can take a task now, and runs can execute. Without one
    only the agent store is opened: every agent then reports that no engine
    is available. *engine* is :data:`STORE_ONLY`, :data:`ENGINE_PREFERRED`
    (falls back to the store with a note) or :data:`ENGINE_REQUIRED`.
    """
    from alp.core.config import load_config
    from alp.teams import build_team_runtime

    config = load_config()
    _check_enabled(config)
    system = None
    if engine != STORE_ONLY:
        try:
            system = _get_system()
        except RuntimeError as exc:
            if engine == ENGINE_REQUIRED:
                _err().print(f"[red]Error:[/red] {escape(str(exc))}")
                raise SystemExit(1) from None
            _err().print(
                f"[yellow]Note:[/yellow] {escape(str(exc))} Agents show as "
                "unable to take tasks until an engine runs."
            )

    if system is None:
        from alp.agents.executor import AgentExecutor
        from alp.agents.manager import AgentManager
        from alp.core.events import EventBus
        from alp.core.paths import get_config_dir

        db_path = config.agent_manager.db_path or str(get_config_dir() / "agents.db")
        manager = AgentManager(db_path=db_path)
        try:
            executor = AgentExecutor(manager=manager, event_bus=EventBus())
            yield _Context(build_team_runtime(manager, executor, config), config)
        finally:
            manager.close()
        return

    try:
        if system.agent_manager is None or system.agent_executor is None:
            _err().print("[red]Error:[/red] Agent management is not available.")
            raise SystemExit(1)
        runtime = build_team_runtime(
            system.agent_manager,
            system.agent_executor,
            system.config,
            audit=getattr(system, "audit_logger", None),
        )
        yield _Context(runtime, system.config)
    finally:
        system.close()


def _skill_lookup(config: Any) -> Callable[[str], bool] | None:
    """Whether a skill package is installed here, or ``None`` (unknown)."""
    if config is None:
        return None
    try:
        from alp.skills.packages import SkillPackageService, agent_store_assignments

        get = SkillPackageService.from_config(
            config, assignments=agent_store_assignments(config)
        ).get
    except Exception:
        return None
    return lambda skill_id: get(skill_id) is not None


# ── Output helpers ────────────────────────────────────────────────


def _out() -> Console:
    # Lines are not wrapped at the console width, so they stay whole when piped.
    return Console(soft_wrap=True)


def _err() -> Console:
    return Console(stderr=True, soft_wrap=True)


def _interactive() -> bool:
    """Whether a person can answer a confirmation on this terminal."""
    return sys.stdin.isatty()


@contextmanager
def _failures() -> Iterator[None]:
    """Turn refusals of the teams API into an error line and exit code 1."""
    from alp.teams import TeamRunError, TeamServiceError
    from alp.teams.portable import TemplateError

    try:
        yield
    except (TeamServiceError, TeamRunError) as exc:
        _err().print(f"[red]Error ({escape(exc.code)}):[/red] {escape(exc.message)}")
        raise SystemExit(1) from None
    except TemplateError as exc:
        _err().print(f"[red]Error (invalid_template):[/red] {escape(str(exc))}")
        raise SystemExit(1) from None


def _when(timestamp: Any) -> str:
    if not timestamp:
        return "-"
    return datetime.datetime.fromtimestamp(float(timestamp)).strftime("%Y-%m-%d %H:%M")


def _clip(text: Any, limit: int = 100) -> str:
    flat = " ".join(str(text or "").split())
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"


def _status_style(status: str) -> str:
    if status in {"ok", "completed", "active"}:
        return "green"
    if status in {"review_needed", "busy", "paused", "running"}:
        return "yellow"
    if status == "archived":
        return "dim"
    return "red"


def _styled(status: str) -> str:
    style = _status_style(status)
    return f"[{style}]{escape(status)}[/{style}]"


def _agent_namer(manager: Any) -> Callable[[str], str]:
    cache: dict[str, str] = {}

    def name(agent_id: str) -> str:
        if agent_id not in cache:
            agent = manager.get_agent(agent_id)
            cache[agent_id] = str(agent.get("name")) if agent else agent_id
        return cache[agent_id]

    return name


def _team_name(store: Any, team_id: str | None) -> str:
    if not team_id:
        return ""
    team = store.get(team_id)
    return str(team["name"]) if team else team_id


def _print_scope(
    console: Console,
    scope: Mapping[str, Any],
    store: Any,
    *,
    descriptions: Mapping[str, str] | None = None,
) -> None:
    """Each agent's tools, data, model and availability, and what stops a run."""
    console.print("[bold]Run scope[/bold]")
    for entry in scope.get("agents", []):
        model = entry.get("model") or "no model"
        where = (
            f"at {entry.get('provider')} (remote)" if entry.get("remote") else "local"
        )
        console.print(
            f"  [bold]{escape(str(entry['name']))}[/bold] ({escape(entry['role'])})"
            f" · {escape(model)}, {escape(where)}"
        )
        about = (descriptions or {}).get(entry["agent_id"], "")
        if about:
            console.print(f"      {escape(about)}")
        tools = ", ".join(entry.get("tools") or []) or "none"
        details = [
            f"tools: {tools}",
            f"receives: {', '.join(entry.get('data') or [])}",
        ]
        linked = _team_name(store, entry.get("leads_team_id"))
        if linked:
            details.append(f"leads team: {linked}")
        console.print(f"      {escape(' · '.join(details))}")
        if entry.get("expansion"):
            console.print(
                "      [yellow]beyond the lead:[/yellow] "
                + escape(", ".join(entry["expansion"]))
            )
        if not entry.get("available", True):
            console.print(
                f"      [red]cannot take tasks:[/red] {escape(str(entry['reason']))}"
            )
    providers = scope.get("remote_providers") or []
    if providers:
        allowed = "allowed" if scope.get("allow_remote_models") else "not allowed"
        console.print(f"  Remote providers: {escape(', '.join(providers))} ({allowed})")
    for problem in scope.get("problems") or []:
        console.print(f"  [red]![/red] {escape(problem)}")


def _print_plan(
    console: Console, plan: Any, store: Any, *, title: str | None = None
) -> None:
    data = plan.to_json()
    console.print(f"[bold]{escape(title or data['summary'])}[/bold]")
    for change in data["changes"]:
        console.print(f"  - {escape(change)}")
    for warning in data["warnings"]:
        console.print(f"  [yellow]![/yellow] {escape(warning)}")
    if data["scope"]:
        _print_scope(console, data["scope"], store)


def _confirm_and_apply(
    ctx: _Context,
    plan: Any,
    *,
    yes: bool,
    title: str | None = None,
    destructive: bool = False,
) -> dict[str, Any] | None:
    """Show *plan*, ask unless *yes*, and apply it. ``None`` when not applied."""
    console = _out()
    _print_plan(console, plan, ctx.service.store, title=title)
    if plan.is_empty():
        console.print("[dim]Nothing to change.[/dim]")
        return None
    if not yes:
        if not _interactive():
            _err().print(
                "[yellow]Not applied:[/yellow] confirm on a terminal, or pass --yes."
            )
            raise SystemExit(1)
        if not click.confirm("Apply this change?", default=not destructive):
            console.print("[dim]Cancelled.[/dim]")
            return None
    return ctx.service.apply(plan, actor=CLI_ACTOR)


def _tool_list(raw: str) -> list[str]:
    return [t.strip() for t in raw.split(",") if t.strip()]


def _pairs(values: tuple[str, ...], option: str, what: str) -> list[tuple[str, str]]:
    out = []
    for raw in values:
        key, sep, value = raw.partition("=")
        if not sep or not key.strip():
            raise click.UsageError(f"{option} takes {what}, not {raw!r}")
        out.append((key.strip(), value.strip()))
    return out


# ── Group ─────────────────────────────────────────────────────────


@click.group("team")
def team() -> None:
    """Teams: a lead agent that hands tasks to member agents."""


@team.command("list")
@click.option("--all", "show_all", is_flag=True, help="Include archived teams")
def list_teams(show_all: bool) -> None:
    """List teams."""
    with _failures(), _open_runtime(engine=STORE_ONLY) as ctx:
        teams = ctx.service.list(include_archived=show_all)
        console = _out()
        if not teams:
            console.print(
                "[dim]No teams. Create one with: alp team create NAME --lead "
                "AGENT --member AGENT[/dim]"
            )
            return
        name = _agent_namer(ctx.manager)
        table = Table(title="Teams")
        table.add_column("Name", style="green")
        table.add_column("Status")
        table.add_column("Lead")
        table.add_column("Agents", justify="right")
        table.add_column("Schedule")
        table.add_column("ID", style="cyan", no_wrap=True)
        for item in teams:
            schedule = item["schedule"]
            when = schedule["type"]
            if schedule["type"] != "manual":
                when += f" {schedule['value']}"
            table.add_row(
                escape(item["name"]),
                _styled(item["status"]),
                escape(name(item["lead_agent_id"])),
                str(len(item["members"])),
                escape(when),
                item["id"],
            )
        console.print(table)


@team.command("show")
@click.argument("team_ref", metavar="TEAM")
def show_team(team_ref: str) -> None:
    """Show a team: members, what a run may reach, limits and recent runs."""
    from alp.teams.limits import TEAM_OVERRIDABLE

    with _failures(), _open_runtime(engine=ENGINE_PREFERRED) as ctx:
        info = ctx.service.describe(team_ref)
        item = info["team"]
        store = ctx.service.store
        console = _out()
        console.print(
            f"[bold]{escape(item['name'])}[/bold] ({item['id']}) · "
            f"{_styled(item['status'])} · revision {item['revision']}"
        )
        if item["description"]:
            console.print(f"  {escape(item['description'])}")
        console.print(
            f"  Lead: {escape(info['agents'].get(item['lead_agent_id'], ''))}"
        )
        schedule = item["schedule"]
        if schedule["type"] == "manual":
            console.print("  Schedule: manual")
        else:
            console.print(
                f"  Schedule: {escape(schedule['type'])} {escape(schedule['value'])}"
                f" · task: {escape(_clip(schedule['task']))}"
            )
        instructions = item["settings"].get("instructions")
        if instructions:
            console.print(f"  Instructions: {escape(_clip(instructions, 200))}")
        _print_scope(
            console,
            info["scope"],
            store,
            descriptions={m["agent_id"]: m["description"] for m in item["members"]},
        )
        limits = info["limits"]
        parts = []
        for key, value in limits.items():
            mark = (
                " (team)" if key in TEAM_OVERRIDABLE and key in item["settings"] else ""
            )
            parts.append(f"{key} {value}{mark}")
        console.print("[bold]Limits[/bold]")
        console.print(f"  {escape(', '.join(parts))}")
        runs = store.list_runs(item["id"], limit=RECENT_RUNS)
        console.print("[bold]Recent runs[/bold]")
        if not runs:
            console.print(
                "  [dim]None yet. Start one with: alp team run TEAM TASK[/dim]"
            )
        for run in runs:
            console.print(
                f"  {run['id']}  {_when(run['started_at'])}  {_styled(run['status'])}"
                f"  {escape(_clip(run['task'], 60))}"
            )


@team.command("create")
@click.argument("name")
@click.option("--lead", required=True, help="The lead agent (name or ID)")
@click.option("--member", "members", multiple=True, help="A member agent (repeat)")
@click.option(
    "--tools",
    "tools",
    multiple=True,
    help="AGENT=tool1,tool2: the tools a member (or the lead) may use (repeat)",
)
@click.option(
    "--share-context",
    "share",
    multiple=True,
    help="AGENT that receives the lead's context with each task (repeat)",
)
@click.option(
    "--link",
    "links",
    multiple=True,
    help="AGENT=TEAM: a member that delegates on to the team it leads (repeat)",
)
@click.option("--description", default="", help="What the team is for")
@click.option(
    "--allow-remote-models",
    is_flag=True,
    help="Let members whose model runs at a remote provider take tasks",
)
@click.option("--yes", "-y", is_flag=True, help=_YES_HELP)
def create_team(
    name: str,
    lead: str,
    members: tuple[str, ...],
    tools: tuple[str, ...],
    share: tuple[str, ...],
    links: tuple[str, ...],
    description: str,
    allow_remote_models: bool,
    yes: bool,
) -> None:
    """Create a team led by one agent."""
    tool_pairs = _pairs(tools, "--tools", "AGENT=tool1,tool2")
    link_pairs = _pairs(links, "--link", "AGENT=TEAM")
    with _failures(), _open_runtime(engine=ENGINE_PREFERRED) as ctx:
        service = ctx.service

        def agent_id(ref: str) -> str:
            return str(service.resolve_agent(ref)["id"])

        lead_id = agent_id(lead)
        entries: dict[str, dict[str, Any]] = {}
        for ref in members:
            found = agent_id(ref)
            entries.setdefault(found, {"agent": found})

        def entry(ref: str, option: str) -> dict[str, Any]:
            found = agent_id(ref)
            if found == lead_id and found not in entries:
                entries[found] = {"agent": found}
            if found not in entries:
                raise click.UsageError(
                    f"{option} names {ref!r}, which is not the lead or a --member."
                )
            return entries[found]

        for ref, value in tool_pairs:
            entry(ref, "--tools")["tools"] = _tool_list(value)
        for ref in share:
            entry(ref, "--share-context")["share_context"] = True
        for ref, value in link_pairs:
            entry(ref, "--link")["leads_team"] = value
        plan = service.plan_create(
            name=name,
            lead=lead_id,
            members=list(entries.values()),
            description=description,
            settings={"allow_remote_models": True} if allow_remote_models else None,
        )
        created = _confirm_and_apply(ctx, plan, yes=yes)
        if created is not None:
            _out().print(
                f"[green]Created team:[/green] {escape(created['name'])} "
                f"({created['id']})"
            )


@team.command("edit")
@click.argument("team_ref", metavar="TEAM")
@click.option("--name", default=None, help="A new name")
@click.option("--description", default=None, help="A new description")
@click.option("--lead", default=None, help="A new lead agent (name or ID)")
@click.option(
    "--allow-remote-models/--no-allow-remote-models",
    default=None,
    help="Whether members whose model runs at a remote provider take tasks",
)
@click.option(
    "--setting",
    "settings",
    multiple=True,
    help="KEY=VALUE: instructions, or a limit the team lowers (max_depth, "
    "max_delegations, max_active_delegations, run_timeout_seconds, "
    "run_token_budget, delegation_token_reservation). KEY= clears it (repeat)",
)
@click.option(
    "--schedule",
    "schedule_type",
    type=click.Choice(["manual", "cron", "interval"]),
    default=None,
    help="How the team runs on its own",
)
@click.option(
    "--schedule-value",
    default=None,
    help="A cron expression, or an interval in seconds",
)
@click.option("--schedule-task", default=None, help="The task a scheduled run gets")
@click.option("--yes", "-y", is_flag=True, help=_YES_HELP)
def edit_team(
    team_ref: str,
    name: str | None,
    description: str | None,
    lead: str | None,
    allow_remote_models: bool | None,
    settings: tuple[str, ...],
    schedule_type: str | None,
    schedule_value: str | None,
    schedule_task: str | None,
    yes: bool,
) -> None:
    """Change a team's name, lead, settings or schedule."""
    from alp.teams.limits import TEAM_OVERRIDABLE

    changes: dict[str, Any] = {}
    for key, value in _pairs(settings, "--setting", "KEY=VALUE"):
        if key == "allow_remote_models":
            raise click.UsageError(
                "Use --allow-remote-models or --no-allow-remote-models."
            )
        if key in TEAM_OVERRIDABLE and value:
            try:
                changes[key] = int(value)
            except ValueError:
                raise click.UsageError(
                    f"{key} takes a whole number, not {value!r}"
                ) from None
        else:
            changes[key] = value or None
    if allow_remote_models is not None:
        changes["allow_remote_models"] = allow_remote_models
    schedule = {
        key: value
        for key, value in {
            "type": schedule_type,
            "value": schedule_value,
            "task": schedule_task,
        }.items()
        if value is not None
    }
    with _failures(), _open_runtime(engine=ENGINE_PREFERRED) as ctx:
        plan = ctx.service.plan_update(
            team_ref,
            expected_revision=None,
            name=name,
            lead=lead,
            description=description,
            settings=changes or None,
            schedule=schedule or None,
        )
        updated = _confirm_and_apply(ctx, plan, yes=yes)
        if updated is not None:
            _out().print(
                f"[green]Updated team:[/green] {escape(updated['name'])} "
                f"(revision {updated['revision']})"
            )


# ── Members ───────────────────────────────────────────────────────


@team.group("member")
def member() -> None:
    """Add, change or remove one member of a team."""


def _member_options(func: Callable[..., Any]) -> Callable[..., Any]:
    func = click.option("--yes", "-y", is_flag=True, help=_YES_HELP)(func)
    func = click.option(
        "--link",
        default=None,
        help='A team this member leads, to delegate on to ("" removes the link)',
    )(func)
    func = click.option(
        "--share-context/--no-share-context",
        default=None,
        help="Whether the member receives the lead's context with each task",
    )(func)
    func = click.option("--description", default=None, help="What the member does")(
        func
    )
    func = click.option(
        "--tools",
        default=None,
        help='Comma-separated tools the member may use ("" for none)',
    )(func)
    func = click.argument("agent")(func)
    return click.argument("team_ref", metavar="TEAM")(func)


def _change_member(
    team_ref: str,
    agent: str,
    *,
    adding: bool,
    tools: str | None,
    description: str | None,
    share_context: bool | None,
    link: str | None,
    yes: bool,
) -> None:
    with _failures(), _open_runtime(engine=ENGINE_PREFERRED) as ctx:
        service = ctx.service
        current = service.get(team_ref)
        target = service.resolve_agent(agent)
        on_team = any(m["agent_id"] == target["id"] for m in current["members"])
        if adding and on_team:
            _err().print(
                f"[red]Error:[/red] {escape(str(target['name']))} is already on the "
                "team. Change it with: alp team member update"
            )
            raise SystemExit(1)
        if not adding and not on_team:
            _err().print(
                f"[red]Error:[/red] {escape(str(target['name']))} is not on the "
                "team. Add it with: alp team member add"
            )
            raise SystemExit(1)
        plan = service.plan_member(
            current["id"],
            expected_revision=current["revision"],
            agent=str(target["id"]),
            tools=_tool_list(tools) if tools is not None else None,
            description=description,
            share_context=share_context,
            leads_team=link,
        )
        changed = _confirm_and_apply(ctx, plan, yes=yes)
        if changed is not None:
            verb = "Added" if adding else "Updated"
            _out().print(
                f"[green]{verb}:[/green] {escape(str(target['name']))} on "
                f"{escape(changed['name'])}"
            )


@member.command("add")
@_member_options
def member_add(
    team_ref: str,
    agent: str,
    tools: str | None,
    description: str | None,
    share_context: bool | None,
    link: str | None,
    yes: bool,
) -> None:
    """Add AGENT to TEAM."""
    _change_member(
        team_ref,
        agent,
        adding=True,
        tools=tools,
        description=description,
        share_context=share_context,
        link=link,
        yes=yes,
    )


@member.command("update")
@_member_options
def member_update(
    team_ref: str,
    agent: str,
    tools: str | None,
    description: str | None,
    share_context: bool | None,
    link: str | None,
    yes: bool,
) -> None:
    """Change what AGENT does on TEAM."""
    _change_member(
        team_ref,
        agent,
        adding=False,
        tools=tools,
        description=description,
        share_context=share_context,
        link=link,
        yes=yes,
    )


@member.command("remove")
@click.argument("team_ref", metavar="TEAM")
@click.argument("agent")
@click.option("--yes", "-y", is_flag=True, help=_YES_HELP)
def member_remove(team_ref: str, agent: str, yes: bool) -> None:
    """Take AGENT off TEAM (name a new lead first to remove the lead)."""
    with _failures(), _open_runtime(engine=ENGINE_PREFERRED) as ctx:
        plan = ctx.service.plan_member(
            team_ref, expected_revision=None, agent=agent, remove=True
        )
        changed = _confirm_and_apply(ctx, plan, yes=yes)
        if changed is not None:
            _out().print(f"[green]Removed:[/green] {escape(agent)}")


# ── Status ────────────────────────────────────────────────────────


def _set_status(team_ref: str, status: str, *, yes: bool) -> None:
    verbs = {"paused": "Pause", "active": "Resume", "archived": "Archive"}
    with _failures(), _open_runtime(engine=STORE_ONLY) as ctx:
        current = ctx.service.get(team_ref)
        plan = ctx.service.plan_status(current["id"], status, expected_revision=None)
        title = f"{verbs[status]} team '{current['name']}'"
        if status == "archived":
            title += " (an archived team cannot be resumed)"
        changed = _confirm_and_apply(
            ctx, plan, yes=yes, title=title, destructive=status == "archived"
        )
        if changed is not None:
            _out().print(
                f"[green]{escape(changed['name'])}[/green] is now "
                f"{_styled(changed['status'])}."
            )


@team.command("pause")
@click.argument("team_ref", metavar="TEAM")
@click.option("--yes", "-y", is_flag=True, help=_YES_HELP)
def pause_team(team_ref: str, yes: bool) -> None:
    """Pause a team: no new runs, and running ones dispatch nothing new."""
    _set_status(team_ref, "paused", yes=yes)


@team.command("resume")
@click.argument("team_ref", metavar="TEAM")
@click.option("--yes", "-y", is_flag=True, help=_YES_HELP)
def resume_team(team_ref: str, yes: bool) -> None:
    """Resume a paused team."""
    _set_status(team_ref, "active", yes=yes)


@team.command("archive")
@click.argument("team_ref", metavar="TEAM")
@click.option("--yes", "-y", is_flag=True, help=_YES_HELP)
def archive_team(team_ref: str, yes: bool) -> None:
    """Archive a team for good (its run history stays)."""
    _set_status(team_ref, "archived", yes=yes)


# ── Runs ──────────────────────────────────────────────────────────


def _live_sink(console: Console) -> Callable[[str, dict[str, Any]], None]:
    """Print delegations and approvals as they happen."""

    def sink(name: str, data: dict[str, Any]) -> None:
        if name == "delegation_start":
            indent = "  " * int(data.get("depth") or 1)
            console.print(
                f"{indent}[cyan]→[/cyan] {escape(str(data.get('agent_name', '')))}: "
                f"{escape(_clip(data.get('task')))}"
            )
        elif name == "delegation_end":
            indent = "  " * int(data.get("depth") or 1)
            reason = data.get("reason") or ""
            console.print(
                f"{indent}[cyan]←[/cyan] {escape(str(data.get('agent_name', '')))}: "
                f"{_styled(str(data.get('status', '')))}"
                + (f" ({escape(_clip(reason))})" if reason else "")
            )
        elif name == "approval_decision":
            console.print(
                f"  approval for {escape(str(data.get('tool', '')))}: "
                f"{escape(str(data.get('status', '')))}"
            )
        elif name == "approval_unavailable":
            console.print(
                f"  [yellow]![/yellow] {escape(str(data.get('tool', '')))} needs "
                "approval, and nobody can approve it here"
            )

    return sink


def _print_tree(
    console: Console,
    nodes: list[dict[str, Any]],
    name: Callable[[str], str],
    depth: int = 1,
) -> None:
    for node in nodes:
        indent = "  " * depth
        tokens = node.get("tokens_used") or 0
        console.print(
            f"{indent}{escape(name(node['agent_id']))} · {_styled(node['status'])}"
            + (f" · {tokens} tokens" if tokens else "")
        )
        console.print(f"{indent}  task: {escape(_clip(node['task']))}")
        if node.get("reason"):
            console.print(f"{indent}  reason: {escape(_clip(node['reason'], 200))}")
        if node.get("result"):
            console.print(f"{indent}  result: {escape(_clip(node['result'], 200))}")
        _print_tree(console, node.get("children") or [], name, depth + 1)


def _print_run(ctx: _Context, described: Mapping[str, Any]) -> None:
    console = _out()
    run = described["run"]
    name = _agent_namer(ctx.manager)
    team_name = _team_name(ctx.service.store, run["team_id"])
    console.print(
        f"[bold]Run {run['id']}[/bold] · team {escape(team_name)} · "
        f"{_styled(run['status'])}"
    )
    count = int(run["delegations"])
    console.print(
        f"  trigger {escape(str(run['trigger']))} · started {_when(run['started_at'])}"
        f" · ended {_when(run.get('ended_at'))}"
        f" · {count} delegation{'' if count == 1 else 's'}"
        f" · {run['tokens_used']} tokens"
    )
    console.print(f"  Task: {escape(_clip(run['task'], 300))}")
    if run.get("reason"):
        console.print(f"  Reason: {escape(run['reason'])}")
    if run.get("result"):
        console.print("[bold]Result[/bold]")
        console.print(escape(run["result"]))
    console.print("[bold]Delegations[/bold]")
    if not described["delegations"]:
        console.print("  [dim]None.[/dim]")
    _print_tree(console, described["delegations"], name)


@team.command("run")
@click.argument("team_ref", metavar="TEAM")
@click.argument("task")
@click.option("--yes", "-y", is_flag=True, help=_RUN_YES_HELP)
@click.option(
    "--idempotency-key",
    default=None,
    help="Run at most once per key: a repeat shows the run the key started",
)
def run_team(team_ref: str, task: str, yes: bool, idempotency_key: str | None) -> None:
    """Run TEAM on TASK here, showing each delegation as it happens."""
    from alp.cli._approvals import cli_run

    console = _out()
    with _failures(), _open_runtime(engine=ENGINE_REQUIRED) as ctx:
        runner = ctx.runner
        runner.recover()
        parent = cli_run(console=console, auto_approve=yes)
        parent.add_sink(_live_sink(console))
        ticket = runner.admit(
            team_ref,
            task,
            parent=parent,
            trigger="cli",
            idempotency_key=idempotency_key,
        )
        if ticket.existing:
            console.print(
                f"[dim]This idempotency key already started run "
                f"{ticket.record['id']}.[/dim]"
            )
        else:
            console.print(
                f"[bold]Running team "
                f"{escape(_team_name(ctx.service.store, ticket.record['team_id']))}"
                f"[/bold] (run {ticket.record['id']})"
            )
        described = _execute(runner, ticket, parent, console)
        _print_run(ctx, described)
        if described["run"]["status"] != "completed":
            raise SystemExit(1)


def _execute(runner: Any, ticket: Any, parent: Any, console: Console) -> Any:
    """Run *ticket* on a worker thread so Ctrl+C can cancel it cleanly."""
    outcome: dict[str, Any] = {}

    def work() -> None:
        try:
            outcome["result"] = runner.execute(ticket)
        except BaseException as exc:  # handed to the main thread
            outcome["error"] = exc

    worker = threading.Thread(target=work, name="team-run", daemon=True)
    try:
        # Started inside the try: Ctrl+C can land while start() returns.
        worker.start()
        while worker.is_alive():
            worker.join(0.2)
    except KeyboardInterrupt:
        console.print("[yellow]Cancelling the run…[/yellow]")
        parent.cancel("cancelled")
        if worker.is_alive():
            worker.join(_CANCEL_WAIT_SECONDS)
        if worker.is_alive() or not outcome:
            console.print(
                "[red]The run did not stop in time; it is marked interrupted "
                "the next time a team command runs.[/red]"
            )
            raise SystemExit(130) from None
    if "error" in outcome:
        raise outcome["error"]
    return outcome["result"]


@team.command("runs")
@click.argument("team_ref", metavar="TEAM")
@click.option("--limit", default=20, show_default=True, type=click.IntRange(1, 500))
def list_runs(team_ref: str, limit: int) -> None:
    """List a team's runs, newest first."""
    with _failures(), _open_runtime(engine=STORE_ONLY) as ctx:
        item = ctx.service.get(team_ref)
        runs = ctx.service.store.list_runs(item["id"], limit=limit)
        console = _out()
        if not runs:
            console.print(f"[dim]{escape(item['name'])} has no runs yet.[/dim]")
            return
        table = Table(title=f"Runs of {escape(item['name'])}")
        table.add_column("Run", style="cyan", no_wrap=True)
        table.add_column("Started")
        table.add_column("Status")
        table.add_column("Trigger")
        table.add_column("Delegations", justify="right")
        table.add_column("Tokens", justify="right")
        table.add_column("Task")
        for run in runs:
            table.add_row(
                run["id"],
                _when(run["started_at"]),
                _styled(run["status"]),
                escape(str(run["trigger"])),
                str(run["delegations"]),
                str(run["tokens_used"]),
                escape(_clip(run["task"], 60)),
            )
        console.print(table)


@team.command("run-show")
@click.argument("run_id")
def show_run(run_id: str) -> None:
    """Show a run: its record and delegation tree."""
    with _failures(), _open_runtime(engine=STORE_ONLY) as ctx:
        _print_run(ctx, ctx.runner.describe(run_id))


# ── Templates ─────────────────────────────────────────────────────


@team.command("export")
@click.argument("team_ref", metavar="TEAM")
@click.option(
    "--output",
    "-o",
    type=click.Path(dir_okay=False, writable=True),
    default=None,
    help="Write the template to a file instead of standard output",
)
def export_cmd(team_ref: str, output: str | None) -> None:
    """Export a team as a template (agent names, no IDs or credentials)."""
    from alp.teams.portable import export_team

    with _failures(), _open_runtime(engine=STORE_ONLY) as ctx:
        text = export_team(ctx.service, team_ref)
    if output is None:
        click.echo(text, nl=False)
        return
    Path(output).write_text(text, encoding="utf-8")
    _err().print(f"[green]Wrote[/green] {escape(output)}")


def _template_text(source: str) -> tuple[str, str]:
    """The template *source* names (a file or a built-in) and a label."""
    from alp.teams.portable import MAX_TEMPLATE_BYTES, builtin_templates

    path = Path(source).expanduser()
    if path.is_file():
        with path.open("rb") as handle:
            raw = handle.read(MAX_TEMPLATE_BYTES + 1)
        try:
            return raw.decode("utf-8"), str(path)
        except UnicodeDecodeError:
            _err().print(f"[red]Error:[/red] {escape(source)} is not UTF-8 text.")
            raise SystemExit(1) from None
    builtins = builtin_templates()
    if source in builtins:
        return builtins[source], f"built-in template {source}"
    names = ", ".join(sorted(builtins)) or "none"
    _err().print(
        f"[red]Error:[/red] No file or built-in template named {escape(source)!r}. "
        f"Built-in templates: {escape(names)}."
    )
    raise SystemExit(1)


@team.command("import")
@click.argument("source")
@click.option(
    "--map",
    "mapping",
    multiple=True,
    help="KEY=AGENT: the agent (name or ID) for a template member key (repeat)",
)
@click.option("--name", default=None, help="Name the team (to import it twice)")
@click.option("--yes", "-y", is_flag=True, help=_YES_HELP)
def import_cmd(
    source: str, mapping: tuple[str, ...], name: str | None, yes: bool
) -> None:
    """Import a team from a template file or a built-in template."""
    from alp.teams.portable import preview_import

    pairs = dict(_pairs(mapping, "--map", "KEY=AGENT"))
    text, label = _template_text(source)
    with _failures(), _open_runtime(engine=ENGINE_PREFERRED) as ctx:
        preview = preview_import(
            ctx.service,
            text,
            mapping=pairs,
            name=name,
            skill_installed=_skill_lookup(ctx.config),
        )
        console = _out()
        agent_name = _agent_namer(ctx.manager)
        console.print(
            f"[bold]Import {escape(name or preview.template.name)}[/bold] from "
            f"{escape(label)}"
        )
        missing = {m["key"]: m for m in preview.missing_agents}
        console.print("[bold]Agents[/bold]")
        for item in preview.template.members:
            if item.key in preview.mapping:
                agent_id = preview.mapping[item.key]
                console.print(
                    f"  {escape(item.key)} → {escape(agent_name(agent_id))} "
                    f"({agent_id})"
                )
            else:
                console.print(
                    f"  {escape(item.key)} → [red]missing[/red]: "
                    f"{escape(missing[item.key]['message'])} "
                    f"(type {escape(item.agent_type)})"
                )
        if preview.missing_skills or preview.missing_services:
            console.print(
                "[bold]To grant after the import[/bold] "
                "(alp agents grant AGENT --skill ID / --mcp ID / --connector ID)"
            )
        for item in preview.missing_skills:
            note = "" if item["installed"] else " (not installed)"
            console.print(
                f"  [yellow]![/yellow] {escape(agent_name(item['agent_id']))}: "
                f"skill {escape(item['skill'])}{note}"
            )
        for item in preview.missing_services:
            console.print(
                f"  [yellow]![/yellow] {escape(agent_name(item['agent_id']))}: "
                f"service {escape(item['service'])}"
            )
        if preview.missing_agents:
            _err().print(
                "[red]Not imported:[/red] create the missing agents, or map each "
                "key to an agent of yours with --map KEY=AGENT."
            )
            raise SystemExit(1)
        if preview.error is not None:
            _err().print(
                f"[red]Error ({escape(preview.error['code'])}):[/red] "
                f"{escape(preview.error['message'])}"
            )
            raise SystemExit(1)
        created = _confirm_and_apply(ctx, preview.plan, yes=yes)
        if created is not None:
            _out().print(
                f"[green]Imported team:[/green] {escape(created['name'])} "
                f"({created['id']})"
            )


@team.command("templates")
def list_templates() -> None:
    """List the team templates shipped with ALP."""
    from alp.teams.portable import TemplateError, builtin_templates, parse_template

    console = _out()
    templates = builtin_templates()
    if not templates:
        console.print("[dim]No built-in templates.[/dim]")
        return
    for key, text in sorted(templates.items()):
        try:
            template = parse_template(text)
        except TemplateError as exc:
            console.print(f"[red]{escape(key)}: invalid ({escape(str(exc))})[/red]")
            continue
        console.print(f"[bold]{escape(key)}[/bold] · {escape(template.name)}")
        if template.description:
            console.print(f"  {escape(template.description)}")
        members = ", ".join(f"{m.key} ({m.name})" for m in template.members)
        console.print(f"  Members: {escape(members)}")
        console.print(f"  Import: alp team import {escape(key)}")


__all__ = ["team"]

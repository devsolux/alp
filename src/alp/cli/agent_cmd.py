"""``alp agents`` — persistent agent lifecycle management."""

from __future__ import annotations

import threading
from typing import Any

import click
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from alp.channels._bindings import public_binding
from alp.cli.hints import hint_traces_off
from alp.core.formatting import format_tokens


def _get_manager():
    """Get or create the AgentManager singleton."""
    from alp.agents.manager import AgentManager
    from alp.core.config import load_config
    from alp.core.paths import get_config_dir

    config = load_config()
    db_path = config.agent_manager.db_path or str(get_config_dir() / "agents.db")
    return AgentManager(db_path=db_path)


def _resolve_agent_id(manager, agent_id_or_name: str) -> str:
    """Resolve an agent name or ID to the actual agent ID.

    Accepts either the hex ID or the agent name.  Raises SystemExit if
    no matching agent is found.
    """
    # Try direct ID lookup first
    agent = manager.get_agent(agent_id_or_name)
    if agent is not None:
        return agent["id"]

    # Fall back to name lookup
    for a in manager.list_agents(include_archived=True):
        if a["name"] == agent_id_or_name:
            return a["id"]

    click.echo(f"Agent not found: {agent_id_or_name}", err=True)
    raise SystemExit(1)


def _require_agent(manager, agent_id: str) -> dict:
    """Return the agent with *agent_id*. Raises SystemExit if there is none."""
    agent_data = manager.get_agent(agent_id)
    if not agent_data:
        click.echo(f"Agent {agent_id} not found", err=True)
        raise SystemExit(1)
    return agent_data


CLI_ACTOR = "cli"


def _get_service(manager=None):
    """An :class:`~alp.agents.service.AgentService` for this machine's config."""
    from alp.agents.service import AgentService
    from alp.core.config import load_config

    config = load_config()
    manager = manager or _get_manager()

    def config_servers() -> list[str]:
        from alp.mcp.loader import config_servers_from_config

        return [s.spec.name for s in config_servers_from_config(config.tools.mcp)]

    skill_lookup = None
    try:
        from alp.skills.packages import SkillPackageService, agent_store_assignments

        skill_lookup = SkillPackageService.from_config(
            config, assignments=agent_store_assignments(config)
        ).get
    except Exception:
        skill_lookup = None
    return AgentService(
        manager, skill_lookup=skill_lookup, config_servers=config_servers
    )


def _print_plan(console: Console, plan) -> None:
    """Show what *plan* changes, its warnings and slot suggestions."""
    data = plan.to_json()
    title = {"create": "Create", "update": "Change", "archive": "Archive"}[
        data["action"]
    ]
    console.print(f"[bold]{title} agent[/bold] {escape(data['name'])}")
    for key, value in (data["diff"] or {}).items():
        if key == "config" and data["action"] != "create":
            for field_name, change in value.items():
                console.print(
                    f"  {escape(field_name)}: {escape(repr(change['before']))}"
                    f" → {escape(repr(change['after']))}"
                )
        elif isinstance(value, dict) and "after" in value:
            console.print(f"  {escape(key)}: {escape(repr(value['after']))}")
    for grant in data["grants"]:
        mark = {"add": "+", "remove": "-", "update": "~"}[grant["op"]]
        extra = ", ".join(f"{k}={v!r}" for k, v in grant["after"].items())
        console.print(
            f"  {mark} {escape(grant['kind'])} {escape(grant['id'])}"
            + (f" ({escape(extra)})" if extra else "")
        )
    for skill_id, slots in (data["suggestions"] or {}).items():
        for slot, hint in slots.items():
            if "suggested" in hint:
                console.print(
                    f"  [cyan]hint[/cyan] {escape(skill_id)} slot {escape(slot)}:"
                    f" --slot {escape(slot)}={escape(hint['suggested'])}"
                )
            else:
                candidates = ", ".join(hint.get("candidates") or []) or "none"
                console.print(
                    f"  [cyan]hint[/cyan] {escape(skill_id)} slot {escape(slot)}"
                    f" needs a server: {escape(candidates)}"
                )
    for warning in data["warnings"]:
        console.print(f"  [yellow]![/yellow] {escape(warning)}")


def _service_failed(console: Console, exc: Exception) -> None:
    from alp.agents.service import AgentServiceError

    if isinstance(exc, AgentServiceError):
        console.print(f"[red]Error ({exc.code}):[/red] {escape(exc.message)}")
        candidates = (exc.details or {}).get("candidates")
        for c in candidates or ():
            console.print(f"  {escape(c['id'])}  {escape(c['name'])}")
    else:
        console.print(f"[red]Error:[/red] {escape(str(exc))}")
    raise SystemExit(1)


def _grant_request(
    *,
    skills: tuple[str, ...] = (),
    mcp: tuple[str, ...] = (),
    config_mcp: tuple[str, ...] = (),
    connectors: tuple[str, ...] = (),
    remove: bool = False,
    tools: str | None = None,
    slots: tuple[str, ...] = (),
    search: bool | None = None,
):
    """Build a :class:`GrantRequest` from CLI options.

    ``--tools`` and ``--slot`` apply to a single server/connector or skill, so
    the CLI refuses them when several are named.
    """
    from alp.agents.service import GrantRequest

    selected = len(mcp) + len(config_mcp) + len(connectors)
    if tools is not None and selected != 1:
        raise click.UsageError(
            "--tools applies to exactly one --mcp, --config-mcp or --connector"
        )
    if slots and len(skills) != 1:
        raise click.UsageError("--slot applies to exactly one --skill")
    if search is not None and len(connectors) != 1:
        raise click.UsageError("--search/--no-search applies to one --connector")
    slot_map: dict[str, str | None] = {}
    for raw in slots:
        slot, sep, server = raw.partition("=")
        if not sep or not slot.strip():
            raise click.UsageError(f"--slot takes SLOT=SERVER_ID, not {raw!r}")
        slot_map[slot.strip().lower()] = server.strip() or None

    def item(ident: str) -> dict:
        data: dict = {"id": ident}
        if remove:
            data["remove"] = True
        if tools is not None:
            data["tools"] = [t.strip() for t in tools.split(",") if t.strip()]
        return data

    raw: dict = {
        "skills": [
            {
                "id": s,
                **({"remove": True} if remove else {}),
                **({"slots": slot_map} if slot_map else {}),
            }
            for s in skills
        ],
        "mcp": [item(i) for i in mcp],
        "config_mcp": [item(i) for i in config_mcp],
        "connectors": [
            {**item(i), **({"search": search} if search is not None else {})}
            for i in connectors
        ],
    }
    return GrantRequest.from_json(raw)


def _confirm_and_apply(console: Console, service, plan, *, yes: bool, dry_run: bool):
    _print_plan(console, plan)
    if dry_run:
        console.print("[dim]Dry run: nothing changed.[/dim]")
        return None
    if plan.is_empty():
        console.print("[dim]Nothing to change.[/dim]")
        return None
    if not yes and not click.confirm("Apply this change?", default=True):
        console.print("[dim]Cancelled.[/dim]")
        return None
    return service.apply(plan, actor=CLI_ACTOR)


@click.group("agents")
def agent() -> None:
    """Manage persistent agents — create, inspect, chat, bind channels."""


@agent.command("list")
def list_agents() -> None:
    """List all managed agents."""
    console = Console(stderr=True)
    try:
        mgr = _get_manager()
        agents = mgr.list_agents()
        if not agents:
            console.print(
                "[dim]No agents found. Create one with: alp agents create[/dim]"
            )
            return
        table = Table(title="Managed Agents")
        table.add_column("ID", style="cyan", no_wrap=True)
        table.add_column("Name", style="green")
        table.add_column("Type", style="yellow")
        table.add_column("Status", style="bold")
        table.add_column("Tasks", justify="right")
        table.add_column("Channels", justify="right")
        for a in agents:
            tasks = mgr.list_tasks(a["id"])
            bindings = mgr.list_channel_bindings(a["id"])
            status_style = {
                "idle": "dim",
                "running": "green",
                "paused": "yellow",
                "error": "red",
                "archived": "dim strike",
            }.get(a["status"], "")
            # Statuses outside the map (budget_exceeded, needs_attention, ...)
            # have no style: "[]status[/]" is invalid Rich markup, so only
            # wrap the cell when there is a style to apply.
            status_text = escape(str(a["status"]))
            status_cell = (
                f"[{status_style}]{status_text}[/{status_style}]"
                if status_style
                else status_text
            )
            table.add_row(
                a["id"],
                a["name"],
                a["agent_type"],
                status_cell,
                str(len(tasks)),
                str(len(bindings)),
            )
        console.print(table)
    except Exception as exc:
        # Escape the dynamic exception text: Rich re-parses console.print
        # arguments as markup, so an exception message containing "[...]"
        # raises a secondary MarkupError (see #297). Keep the static
        # "Error:" label styled; render the message literally.
        console.print(f"[red]Error:[/red] {escape(str(exc))}")


@agent.command("create")
@click.option("--name", "-n", required=True, help="Agent name")
@click.option("--template", "-t", default=None, help="Template ID to use")
@click.option("--type", "agent_type", default="monitor_operative", help="Agent type")
@click.option("--instruction", "-i", default=None, help="What the agent works on")
@click.option("--model", default=None, help="Model for the agent")
@click.option("--skill", "skills", multiple=True, help="Skill ID to assign")
@click.option("--mcp", "mcp", multiple=True, help="Managed MCP server ID to grant")
@click.option(
    "--config-mcp", "config_mcp", multiple=True, help="[tools.mcp] server to grant"
)
@click.option("--connector", "connectors", multiple=True, help="Connector to grant")
@click.option("--dry-run", is_flag=True, help="Show the change without making it")
def create_agent(
    name: str,
    template: str | None,
    agent_type: str,
    instruction: str | None,
    model: str | None,
    skills: tuple[str, ...],
    mcp: tuple[str, ...],
    config_mcp: tuple[str, ...],
    connectors: tuple[str, ...],
    dry_run: bool,
) -> None:
    """Create a persistent agent, with the access it is granted."""
    console = Console(stderr=True)
    config = {
        k: v for k, v in {"instruction": instruction, "model": model}.items() if v
    }
    try:
        service = _get_service()
        plan = service.plan_create(
            name=name,
            agent_type=agent_type,
            config=config,
            template_id=template,
            grants=_grant_request(
                skills=skills, mcp=mcp, config_mcp=config_mcp, connectors=connectors
            ),
        )
        result = _confirm_and_apply(console, service, plan, yes=True, dry_run=dry_run)
    except click.UsageError:
        raise
    except Exception as exc:
        _service_failed(console, exc)
        return
    if result is not None:
        console.print(
            f"[green]Created agent:[/green] {result['id']} ({escape(result['name'])})"
        )


def _binding_config(binding: dict[str, Any]) -> str:
    """A binding's settings for the terminal, with its secrets only named."""
    shown = public_binding(binding)
    text = str(shown["config"])
    if shown["secrets_set"]:
        text += f" (secrets saved: {', '.join(shown['secrets_set'])})"
    return escape(text)


@agent.command("info")
@click.argument("agent_id")
def info(agent_id: str) -> None:
    """Show detailed info about a managed agent."""
    console = Console(stderr=True)
    try:
        mgr = _get_manager()
        a = _require_agent(mgr, agent_id)
        console.print(f"[bold]{a['name']}[/bold] ({a['id']})")
        console.print(f"  Type:   {a['agent_type']}")
        console.print(f"  Status: {a['status']}")
        if a.get("summary_memory"):
            console.print(f"  Memory: {a['summary_memory'][:100]}...")
        tasks = mgr.list_tasks(agent_id)
        if tasks:
            console.print(f"  Tasks:  {len(tasks)}")
            for t in tasks[:5]:
                console.print(f"    [{t['status']}] {t['description'][:60]}")
        bindings = mgr.list_channel_bindings(agent_id)
        if bindings:
            console.print(f"  Channels: {len(bindings)}")
            for b in bindings:
                console.print(f"    {b['channel_type']}: {_binding_config(b)}")
    except Exception as exc:
        _service_failed(console, exc)


@agent.command("tasks")
@click.argument("agent_id")
def tasks(agent_id: str) -> None:
    """List tasks for an agent."""
    console = Console(stderr=True)
    try:
        mgr = _get_manager()
        _require_agent(mgr, agent_id)
        task_list = mgr.list_tasks(agent_id)
        if not task_list:
            console.print("[dim]No tasks.[/dim]")
            return
        table = Table(title="Tasks")
        table.add_column("ID", style="cyan", no_wrap=True)
        table.add_column("Description", style="white")
        table.add_column("Status", style="bold")
        for t in task_list:
            table.add_row(t["id"], t["description"][:60], t["status"])
        console.print(table)
    except Exception as exc:
        _service_failed(console, exc)


@agent.command("pause")
@click.argument("agent_id")
def pause(agent_id: str) -> None:
    """Pause an agent."""
    console = Console(stderr=True)
    try:
        mgr = _get_manager()
        if mgr.pause_agent(agent_id)["pause_pending"]:
            console.print(
                f"[yellow]Agent {agent_id} pauses when its current run ends[/yellow]"
            )
        else:
            console.print(f"[yellow]Paused agent {agent_id}[/yellow]")
    except Exception as exc:
        _service_failed(console, exc)


@agent.command("resume")
@click.argument("agent_id")
def resume(agent_id: str) -> None:
    """Resume a paused agent."""
    console = Console(stderr=True)
    try:
        mgr = _get_manager()
        mgr.resume_agent(agent_id)
        console.print(f"[green]Resumed agent {agent_id}[/green]")
    except Exception as exc:
        _service_failed(console, exc)


@agent.command("delete")
@click.argument("agent_id")
@click.option("--yes", "-y", is_flag=True, help="Do not ask for confirmation")
@click.option("--dry-run", is_flag=True, help="Show what archiving changes")
def delete(agent_id: str, yes: bool, dry_run: bool) -> None:
    """Archive an agent: its schedule stops and its grants stop giving access."""
    console = Console(stderr=True)
    try:
        service = _get_service()
        agent_row = service.resolve(agent_id)
        plan = service.plan_archive(
            agent_row["id"], expected_revision=agent_row["revision"]
        )
        result = _confirm_and_apply(console, service, plan, yes=yes, dry_run=dry_run)
    except Exception as exc:
        _service_failed(console, exc)
        return
    if result is not None:
        console.print(f"[dim]Archived agent {result['id']}[/dim]")


@agent.command("access")
@click.argument("agent_id")
def access(agent_id: str) -> None:
    """Show what an agent may use: skills, MCP servers and connectors."""
    console = Console(stderr=True)
    try:
        service = _get_service()
        agent_row = service.resolve(agent_id)
        described = service.describe(agent_row["id"])
    except Exception as exc:
        _service_failed(console, exc)
        return
    grants = described["grants"]
    console.print(
        f"[bold]{escape(agent_row['name'])}[/bold] ({agent_row['id']}),"
        f" revision {agent_row['revision']}"
    )
    table = Table(title="Access")
    table.add_column("Kind", style="yellow")
    table.add_column("ID", style="cyan")
    table.add_column("Active")
    table.add_column("Details")

    def tools_of(grant: dict) -> str:
        selected = grant.get("tool_selection")
        if selected is None:
            return "all tools"
        return ", ".join(selected) if selected else "no tools"

    for g in grants["skills"]:
        slots = ", ".join(f"{k}={v}" for k, v in (g.get("slots") or {}).items())
        table.add_row("skill", g["skill_id"], str(g["active"]), slots)
    for g in grants["mcp"]:
        table.add_row("mcp", g["server_id"], str(g["active"]), tools_of(g))
    for g in grants["config_mcp"]:
        table.add_row("config mcp", g["server_name"], str(g["active"]), tools_of(g))
    for g in grants["connectors"]:
        details = tools_of(g) + (", search" if g.get("search") else "")
        table.add_row("connector", g["connector_id"], str(g["active"]), details)
    if table.row_count:
        console.print(table)
    else:
        console.print("[dim]No access granted.[/dim]")


@agent.command("grant")
@click.argument("agent_id")
@click.option("--skill", "skills", multiple=True, help="Skill ID to assign")
@click.option("--mcp", "mcp", multiple=True, help="Managed MCP server ID")
@click.option("--config-mcp", "config_mcp", multiple=True, help="[tools.mcp] server")
@click.option("--connector", "connectors", multiple=True, help="Connector ID")
@click.option("--tools", default=None, help="Comma-separated tool subset (one grant)")
@click.option("--slot", "slots", multiple=True, help="SLOT=SERVER_ID (one skill)")
@click.option(
    "--search/--no-search", default=None, help="Connector search (one connector)"
)
@click.option("--yes", "-y", is_flag=True, help="Do not ask for confirmation")
@click.option("--dry-run", is_flag=True, help="Show the change without making it")
def grant(
    agent_id: str,
    skills: tuple[str, ...],
    mcp: tuple[str, ...],
    config_mcp: tuple[str, ...],
    connectors: tuple[str, ...],
    tools: str | None,
    slots: tuple[str, ...],
    search: bool | None,
    yes: bool,
    dry_run: bool,
) -> None:
    """Grant an agent skills, MCP servers or connectors (or change a grant)."""
    _change_grants(
        agent_id,
        _grant_request(
            skills=skills,
            mcp=mcp,
            config_mcp=config_mcp,
            connectors=connectors,
            tools=tools,
            slots=slots,
            search=search,
        ),
        yes=yes,
        dry_run=dry_run,
    )


@agent.command("revoke")
@click.argument("agent_id")
@click.option("--skill", "skills", multiple=True, help="Skill ID to unassign")
@click.option("--mcp", "mcp", multiple=True, help="Managed MCP server ID")
@click.option("--config-mcp", "config_mcp", multiple=True, help="[tools.mcp] server")
@click.option("--connector", "connectors", multiple=True, help="Connector ID")
@click.option("--yes", "-y", is_flag=True, help="Do not ask for confirmation")
@click.option("--dry-run", is_flag=True, help="Show the change without making it")
def revoke(
    agent_id: str,
    skills: tuple[str, ...],
    mcp: tuple[str, ...],
    config_mcp: tuple[str, ...],
    connectors: tuple[str, ...],
    yes: bool,
    dry_run: bool,
) -> None:
    """Take skills, MCP servers or connectors away from an agent."""
    _change_grants(
        agent_id,
        _grant_request(
            skills=skills,
            mcp=mcp,
            config_mcp=config_mcp,
            connectors=connectors,
            remove=True,
        ),
        yes=yes,
        dry_run=dry_run,
    )


def _change_grants(agent_id: str, grants, *, yes: bool, dry_run: bool) -> None:
    console = Console(stderr=True)
    if grants.is_empty():
        raise click.UsageError(
            "Name at least one --skill, --mcp, --config-mcp or --connector"
        )
    try:
        service = _get_service()
        agent_row = service.resolve(agent_id)
        plan = service.plan_update(
            agent_row["id"], expected_revision=agent_row["revision"], grants=grants
        )
        result = _confirm_and_apply(console, service, plan, yes=yes, dry_run=dry_run)
    except Exception as exc:
        _service_failed(console, exc)
        return
    if result is not None:
        console.print(
            f"[green]Updated access of {escape(result['name'])}[/green]"
            f" (revision {result['revision']})"
        )


@agent.command("ungranted")
def ungranted() -> None:
    """List live agents that have no skill, MCP or connector access."""
    console = Console(stderr=True)
    try:
        rows = _get_manager().agents_without_grants()
    except Exception as exc:
        _service_failed(console, exc)
        return
    if not rows:
        console.print("[dim]Every live agent has at least one grant.[/dim]")
        return
    table = Table(title="Agents without access")
    table.add_column("ID", style="cyan", no_wrap=True)
    table.add_column("Name", style="green")
    table.add_column("Type", style="yellow")
    for row in rows:
        table.add_row(row["id"], row["name"], row["agent_type"])
    console.print(table)
    console.print("[dim]Grant access with: alp agents grant AGENT --mcp ...[/dim]")


@agent.command("bind")
@click.argument("agent_id")
@click.option("--slack", default=None, help="Slack channel (e.g. #research)")
@click.option("--telegram", default=None, help="Telegram chat ID")
@click.option("--whatsapp", default=None, help="WhatsApp phone number")
def bind(
    agent_id: str,
    slack: str | None,
    telegram: str | None,
    whatsapp: str | None,
) -> None:
    """Bind a channel to an agent."""
    if not (slack or telegram or whatsapp):
        raise click.UsageError("Specify a channel: --slack, --telegram, or --whatsapp")
    console = Console(stderr=True)
    try:
        mgr = _get_manager()
        _require_agent(mgr, agent_id)
        if slack:
            b = mgr.bind_channel(agent_id, "slack", {"channel": slack})
        elif telegram:
            b = mgr.bind_channel(agent_id, "telegram", {"chat_id": telegram})
        else:
            b = mgr.bind_channel(agent_id, "whatsapp", {"phone": whatsapp})
        console.print(f"[green]Bound channel:[/green] {b['id']} ({b['channel_type']})")
    except Exception as exc:
        _service_failed(console, exc)


@agent.command("channels")
@click.argument("agent_id")
def channels(agent_id: str) -> None:
    """List channel bindings for an agent."""
    console = Console(stderr=True)
    try:
        mgr = _get_manager()
        _require_agent(mgr, agent_id)
        bindings = mgr.list_channel_bindings(agent_id)
        if not bindings:
            console.print("[dim]No channel bindings.[/dim]")
            return
        table = Table(title="Channel Bindings")
        table.add_column("ID", style="cyan")
        table.add_column("Type", style="green")
        table.add_column("Config", style="white")
        table.add_column("Mode", style="yellow")
        for b in bindings:
            table.add_row(
                b["id"], b["channel_type"], _binding_config(b), b["routing_mode"]
            )
        console.print(table)
    except Exception as exc:
        _service_failed(console, exc)


@agent.command("search")
@click.argument("agent_id")
@click.argument("query")
@click.option("--limit", "-l", default=10, help="Max results")
def search(agent_id: str, query: str, limit: int) -> None:
    """Cross-session search across agent traces."""
    console = Console(stderr=True)
    try:
        from alp.core.config import load_config
        from alp.core.paths import get_config_dir
        from alp.traces.store import TraceStore

        config = load_config()
        _require_agent(_get_manager(), agent_id)
        store = TraceStore(config.traces.db_path or str(get_config_dir() / "traces.db"))
        results = store.search(query, agent=agent_id, limit=limit)
        if not results:
            console.print("[dim]No results.[/dim]")
            if hint := hint_traces_off(config):
                console.print(hint)
            return
        table = Table(title=f"Search: {query}")
        table.add_column("Trace", style="cyan", no_wrap=True)
        table.add_column("Query", style="white")
        table.add_column("Result", style="green")
        for r in results:
            table.add_row(r["trace_id"][:12], r["query"][:40], r["result"][:40])
        console.print(table)
    except Exception as exc:
        _service_failed(console, exc)


@agent.command("templates")
def templates() -> None:
    """List available agent templates."""
    console = Console(stderr=True)
    try:
        from alp.agents.manager import AgentManager

        tpls = AgentManager.list_templates()
        if not tpls:
            console.print("[dim]No templates found.[/dim]")
            return
        table = Table(title="Agent Templates")
        table.add_column("ID", style="cyan")
        table.add_column("Name", style="green")
        table.add_column("Source", style="yellow")
        table.add_column("Description", style="white")
        for t in tpls:
            table.add_row(
                t.get("id", ""),
                t.get("name", ""),
                t.get("source", ""),
                t.get("description", "")[:60],
            )
        console.print(table)
    except Exception as exc:
        console.print(f"[red]Error: {exc}[/red]")


def _get_system():
    """Build a ALPSystem for CLI commands that need scheduler/executor."""
    from alp.system import SystemBuilder

    try:
        return SystemBuilder().build()
    except RuntimeError as exc:
        click.echo(f"Error: {exc}", err=True)
        raise SystemExit(1)


def _get_scheduler_and_executor(system=None):
    """Get scheduler + executor from a ALPSystem instance."""
    if system is None:
        system = _get_system()
    return system.agent_scheduler, system.agent_executor, system


def _format_tool_args(args) -> str:
    """Compact one-line rendering of tool arguments for the live trace."""
    if not isinstance(args, dict) or not args:
        return ""
    # Surface the single most meaningful field for common tools; fall back to
    # the first couple of key=value pairs. Everything is truncated so a long
    # query or URL can't blow out the line.
    for key in ("query", "url", "path", "key", "thought", "content"):
        val = args.get(key)
        if val:
            return str(val).replace("\n", " ")[:80]
    return ", ".join(f"{k}={str(v)[:40]}" for k, v in list(args.items())[:2])


def _run_tick_with_live_trace(executor, agent_id: str, console: Console) -> None:
    """Run one tick synchronously, streaming progress to *console*.

    Mirrors the Deep Research live trace: subscribe to the executor's
    EventBus and print each inference / tool call as it happens. The bus
    dispatches subscribers inline on the publishing thread, and we run the
    tick on this same thread, so callbacks fire in real time. Subscriptions
    are always torn down in the ``finally`` so a second invocation in the
    same process doesn't double-print.
    """
    from alp.core.events import EventType

    bus = getattr(executor, "_bus", None)

    def on_tool_start(event) -> None:
        if event.data.get("agent") != agent_id:
            return
        tool = event.data.get("tool", "?")
        argstr = _format_tool_args(event.data.get("arguments", {}))
        suffix = f" [dim italic]{argstr}[/dim italic]" if argstr else ""
        console.print(f"  [cyan]↳[/cyan] [dim]{tool}[/dim]{suffix}")

    def on_tool_end(event) -> None:
        if event.data.get("agent") != agent_id:
            return
        mark = "[green]✓[/green]" if event.data.get("success", True) else "[red]✗[/red]"
        console.print(f"    {mark} [dim]{event.data.get('latency', 0.0):.1f}s[/dim]")

    def on_inference_start(_event) -> None:
        console.print("  [dim]· thinking…[/dim]")

    subs = [
        (EventType.TOOL_CALL_START, on_tool_start),
        (EventType.TOOL_CALL_END, on_tool_end),
        (EventType.INFERENCE_START, on_inference_start),
    ]
    if bus is not None:
        for et, cb in subs:
            bus.subscribe(et, cb)
    try:
        executor.execute_tick(agent_id)
    finally:
        if bus is not None:
            for et, cb in subs:
                bus.unsubscribe(et, cb)


@agent.command()
def launch():
    """Interactive agent launcher."""
    from alp.agents.manager import AgentManager as _AM

    templates = _AM.list_templates()
    click.echo("Available templates:")
    for i, t in enumerate(templates, 1):
        click.echo(f"  [{i}] {t['name']} — {t.get('description', '')}")
    click.echo(f"  [{len(templates) + 1}] Custom (from scratch)")
    choice = click.prompt("Select template", type=int, default=1)
    if choice <= len(templates):
        template = templates[choice - 1]
        name = click.prompt("Agent name", default=template["name"])
    else:
        template = None
        name = click.prompt("Agent name")

    # An agent with no instruction has nothing to work on — its ticks spin on
    # an empty prompt. Require a topic/instruction up front and store it so the
    # template's {instruction} placeholder is filled and `run` has real input.
    instruction = click.prompt(
        "What should this agent focus on? (research topic / instruction)"
    ).strip()
    while not instruction:
        click.echo("An instruction is required so the agent knows what to do.")
        instruction = click.prompt(
            "What should this agent focus on? (research topic / instruction)"
        ).strip()

    schedule_type = click.prompt(
        "Schedule type",
        type=click.Choice(["cron", "interval", "manual"]),
        default="manual",
    )
    schedule_value = ""
    if schedule_type == "cron":
        schedule_value = click.prompt("Cron expression", default="0 9 * * *")
    elif schedule_type == "interval":
        schedule_value = click.prompt("Interval (seconds)", type=int, default=3600)
    max_total_tokens = click.prompt(
        "Token budget (total tokens, 0=unlimited)",
        type=click.IntRange(min=0),
        default=0,
    )
    config = {
        "schedule_type": schedule_type,
        "schedule_value": schedule_value,
        "max_total_tokens": max_total_tokens,
    }
    config["instruction"] = instruction
    console = Console(stderr=True)
    try:
        service = _get_service()
        if template:
            plan = service.plan_create(
                name=name, config=config, template_id=template["id"]
            )
        else:
            agent_type = click.prompt("Agent type", default="monitor_operative")
            plan = service.plan_create(name=name, agent_type=agent_type, config=config)
        agent_data = service.apply(plan, actor=CLI_ACTOR)
    except Exception as exc:
        _service_failed(console, exc)
        return
    for warning in plan.warnings:
        console.print(f"[yellow]![/yellow] {escape(warning)}")
    click.echo(f'\nAgent "{agent_data["name"]}" created (ID: {agent_data["id"]})')
    click.echo(
        "It has no skills, MCP servers or connectors yet: "
        f"alp agents grant {agent_data['id']} --help"
    )


@agent.command("start")
@click.argument("agent_id")
def start_agent(agent_id):
    """Start scheduling an agent."""
    manager = _get_manager()
    agent_data = _require_agent(manager, agent_id)
    config = agent_data.get("config", {})
    if config.get("schedule_type") not in ("cron", "interval"):
        click.echo(
            f'Agent "{agent_data["name"]}" has no cron or interval schedule. Set one '
            f"in the web UI, or run it once with: alp agents run {agent_id}",
            err=True,
        )
        raise SystemExit(1)
    try:
        manager.resume_agent(agent_id)
    except Exception as exc:
        _service_failed(Console(stderr=True), exc)
    click.echo(
        f'Agent "{agent_data["name"]}" is scheduled. It runs while `alp serve` or '
        "`alp agents daemon` is running. If that process started before the agent "
        "was created, restart it."
    )


@agent.command("stop")
@click.argument("agent_id")
def stop_agent(agent_id):
    """Stop scheduling an agent."""
    manager = _get_manager()
    agent_data = _require_agent(manager, agent_id)
    try:
        agent_data = manager.pause_agent(agent_id)
    except Exception as exc:
        _service_failed(Console(stderr=True), exc)
    when = "pauses when its current run ends" if agent_data["pause_pending"] else ""
    click.echo(
        f'Agent "{agent_data["name"]}" {when or "is paused"}. Its schedule stays off '
        f"until: alp agents start {agent_id}"
    )


@agent.command("run")
@click.argument("agent_id")
def run_agent(agent_id):
    """Run one tick immediately for testing."""
    manager = _get_manager()
    agent_data = manager.get_agent(agent_id)
    if not agent_data:
        click.echo(f"Agent {agent_id} not found", err=True)
        raise SystemExit(1)
    if agent_data["status"] == "archived":
        click.echo(f"Agent {agent_id} is archived and cannot be run", err=True)
        raise SystemExit(1)

    # Refuse to run an agent with nothing to do: no standing instruction and
    # no queued message means every tick would spin on an empty prompt.
    instruction = (agent_data.get("config", {}).get("instruction") or "").strip()
    pending = manager.get_pending_messages(agent_id)
    if not instruction and not pending:
        click.echo(
            "Agent has no instruction set. Use "
            f"'alp agents ask {agent_id} <message>' to set one.",
            err=True,
        )
        raise SystemExit(1)

    console = Console()
    console.print(f'[bold]Running tick for "{agent_data["name"]}"…[/bold]')
    _, executor, _ = _get_scheduler_and_executor()
    if executor is None:
        click.echo("Executor not available", err=True)
        raise SystemExit(1)
    try:
        _run_tick_with_live_trace(executor, agent_id, console)
    except Exception as exc:
        click.echo(f"Tick failed: {exc}", err=True)
        raise SystemExit(1)
    updated = manager.get_agent(agent_id)
    runs = updated.get("total_runs", 0)
    console.print(
        f"[green]✓[/green] Tick complete. Status: {updated['status']}, runs: {runs}"
    )

    # Print the agent's actual output. summary_memory holds the latest tick's
    # findings (or an "ERROR: ..." detail on failure); render it as markdown so
    # the headers/bullets the agent produced come through formatted.
    findings = (updated.get("summary_memory") or "").strip()
    if findings:
        from rich.markdown import Markdown

        console.print("\n[bold]--- Findings ---[/bold]\n")
        console.print(Markdown(findings))
    else:
        console.print("[dim](No findings recorded for this tick.)[/dim]")


@agent.command("status")
def status():
    """Show all agents with schedule and run info."""
    import time as _time

    manager = _get_manager()
    agents = manager.list_agents()
    if not agents:
        click.echo("No agents found.")
        return
    header = (
        f"{'Agent':<20} {'Status':<16} {'Schedule':<12} "
        f"{'Runs':<5} {'Tokens':<14} {'Last Seen':<12}"
    )
    click.echo(header)
    click.echo("-" * 79)
    for a in agents:
        cfg = a.get("config", {})
        sched = cfg.get("schedule_type", "manual")
        if sched == "cron":
            sched = cfg.get("schedule_value", "?")
        elif sched == "interval":
            sched = f"every {cfg.get('schedule_value', '?')}s"
        # Tokens column: used, and the token budget when one is set
        used = a.get("total_tokens", 0) or 0
        max_total_tokens = cfg.get("max_total_tokens", 0) or 0
        if max_total_tokens > 0:
            pct = min(100, int(used / max_total_tokens * 100))
            budget = f"{format_tokens(used)}/{format_tokens(max_total_tokens)} ({pct}%)"
        else:
            budget = format_tokens(used)
        # Last seen column
        last_act = a.get("last_activity_at")
        if last_act:
            ago = int(_time.time() - last_act)
            if ago < 60:
                last_seen = f"{ago}s ago"
            elif ago < 3600:
                last_seen = f"{ago // 60}m ago"
            else:
                last_seen = f"{ago // 3600}h ago"
        else:
            last_seen = "-"
        runs = a.get("total_runs", 0)
        click.echo(
            f"{a['name']:<20} {a['status']:<16} {sched:<12} "
            f"{runs:<5} {budget:<14} {last_seen:<12}"
        )


@agent.command("learning")
@click.argument("agent_id")
@click.option("--run", "trigger_run", is_flag=True, hidden=True)
def learning(agent_id, trigger_run):
    """Show learning history."""
    import datetime

    manager = _get_manager()
    agent_data = manager.get_agent(agent_id)
    if not agent_data:
        click.echo(f"Agent {agent_id} not found", err=True)
        raise SystemExit(1)

    if trigger_run:
        click.echo(
            "Nothing was run: ALP has no learning job for a single agent. To "
            "optimize skills from recorded traces, use: alp optimize skills",
            err=True,
        )
        raise SystemExit(1)

    logs = manager.list_learning_log(agent_id)
    if not logs:
        click.echo(f'No learning history for "{agent_data["name"]}"')
        return
    click.echo(f'Learning history for "{agent_data["name"]}":')
    for entry in logs:
        ts = datetime.datetime.fromtimestamp(entry["created_at"]).strftime(
            "%Y-%m-%d %H:%M"
        )
        click.echo(
            f"  {ts}  [{entry['event_type']}] {entry.get('description', '')[:60]}"
        )


@agent.command("trace")
@click.argument("agent_id")
@click.option(
    "--run",
    "run_number",
    default=None,
    type=int,
    help="Specific run number",
)
@click.option("--limit", "-n", default=10, help="Number of traces to show")
def trace(agent_id, run_number, limit):
    """Show step-by-step trace of agent ticks."""
    import datetime

    from alp.core.config import load_config
    from alp.core.paths import get_config_dir
    from alp.traces.store import TraceStore

    manager = _get_manager()
    agent_data = manager.get_agent(agent_id)
    if not agent_data:
        click.echo(f"Agent {agent_id} not found", err=True)
        raise SystemExit(1)

    config = load_config()
    store = TraceStore(config.traces.db_path or str(get_config_dir() / "traces.db"))
    traces = store.list_traces(agent=agent_id, limit=limit)

    if not traces:
        click.echo(f'No traces for "{agent_data["name"]}"')
        if hint := hint_traces_off(config):
            click.echo(hint)
        return

    if run_number is not None and 1 <= run_number <= len(traces):
        t = traces[run_number - 1]
        click.echo(
            f"Trace #{run_number} — {t.outcome} ({t.total_latency_seconds:.1f}s)"
        )
        for i, step in enumerate(t.steps, 1):
            click.echo(
                f"  Step {i}: [{step.step_type.value}] {step.duration_seconds:.2f}s"
            )
            inp = str(step.input)[:80]
            out = str(step.output)[:80]
            click.echo(f"    In:  {inp}")
            click.echo(f"    Out: {out}")
    else:
        click.echo(f'Traces for "{agent_data["name"]}":')
        for i, t in enumerate(traces, 1):
            ts = datetime.datetime.fromtimestamp(t.started_at).strftime(
                "%Y-%m-%d %H:%M"
            )
            click.echo(
                f"  #{i}  {ts}  {t.outcome}  "
                f"{t.total_latency_seconds:.1f}s  "
                f"{len(t.steps)} steps"
            )


@agent.command("logs")
@click.argument("agent_id")
@click.option("--limit", "-n", default=10, help="Number of recent traces to show")
def logs(agent_id, limit):
    """Show recent execution traces for an agent."""
    import datetime

    manager = _get_manager()
    agent_data = manager.get_agent(agent_id)
    if not agent_data:
        click.echo(f"Agent {agent_id} not found", err=True)
        raise SystemExit(1)
    checkpoints = manager.list_checkpoints(agent_id)
    if not checkpoints:
        click.echo(f'No execution history for "{agent_data["name"]}"')
        return
    click.echo(f'Recent runs for "{agent_data["name"]}":')
    for cp in checkpoints[:limit]:
        ts = datetime.datetime.fromtimestamp(cp["created_at"]).strftime(
            "%Y-%m-%d %H:%M"
        )
        click.echo(f"  {cp['tick_id']}  {ts}")


@agent.command("daemon")
def daemon():
    """Run the agent scheduler as a standalone daemon."""
    import signal

    click.echo("Starting agent scheduler daemon...")
    system = _get_system()
    scheduler = system.agent_scheduler
    if scheduler is None:
        click.echo("Scheduler not available (agent_manager not configured)", err=True)
        raise SystemExit(1)
    manager = system.agent_manager
    for agent_data in manager.list_agents():
        cfg = agent_data.get("config", {})
        if cfg.get("schedule_type") in ("cron", "interval"):
            scheduler.register_agent(agent_data["id"])
    scheduler.start()
    n = len(scheduler.registered_agents)
    click.echo(f"Scheduler running ({n} agents). Ctrl+C to stop.")
    stop = threading.Event()
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    stop.wait()
    scheduler.stop()
    system.close()
    click.echo("Daemon stopped.")


@agent.command("watch")
@click.argument("agent_id", required=False)
def watch(agent_id):
    """Live feed of agent activity."""
    import signal

    from alp.core.events import EventType, get_event_bus

    click.echo("Watching agent events... (press Ctrl+C to stop)")
    bus = get_event_bus()
    agent_events = [
        EventType.AGENT_TICK_START,
        EventType.AGENT_TICK_END,
        EventType.AGENT_TICK_ERROR,
        EventType.AGENT_BUDGET_EXCEEDED,
    ]

    def _on_event(event):
        data = event.data or {}
        if agent_id and data.get("agent_id") != agent_id:
            return
        label = data.get("agent_name", data.get("agent_id", "?"))
        click.echo(f"  {label:<20} {event.event_type.value}")

    for et in agent_events:
        bus.subscribe(et, _on_event)
    stop = threading.Event()
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    stop.wait()


@agent.command("recover")
@click.argument("agent_id")
def recover(agent_id):
    """Recover an agent from its last checkpoint."""
    from alp.agents.grants import AgentStoreError

    manager = _get_manager()
    try:
        checkpoint = manager.recover_agent(agent_id)
    except AgentStoreError as exc:
        raise click.ClickException(exc.message) from None
    if checkpoint:
        click.echo(f"Recovered from checkpoint {checkpoint['tick_id']}")
    else:
        click.echo("No checkpoint found for this agent", err=True)


@agent.command("errors")
def errors():
    """Show all agents in error or needs_attention state."""
    manager = _get_manager()
    agents = manager.list_agents()
    error_agents = [a for a in agents if a["status"] in ("error", "needs_attention")]
    if not error_agents:
        click.echo("No agents with errors.")
        return
    for a in error_agents:
        click.echo(f"  {a['name']} ({a['id'][:8]}): {a['status']}")


@agent.command("ask")
@click.argument("agent_id")
@click.argument("message")
@click.option(
    "--yes",
    "auto_approve",
    is_flag=True,
    help="Approve every tool call that needs approval (commands, writes, sends) "
    "without asking. Each one is still recorded in the audit log. Without it, "
    "a terminal asks for each one; without a terminal they do not run.",
)
def ask(agent_id, message, auto_approve):
    """Ask an agent a question (immediate response)."""
    manager = _get_manager()
    agent_id = _resolve_agent_id(manager, agent_id)
    manager.send_message(agent_id, message, mode="immediate")
    console = Console()
    console.print("[bold]Asking agent…[/bold]")
    _, executor, system = _get_scheduler_and_executor()
    if executor is None:
        click.echo("Executor not available", err=True)
        raise SystemExit(1)
    # The tick runs as a child of this terminal run: guarded calls ask on
    # the TTY, or are approved up front by an explicit --yes (and audited).
    from alp.cli._approvals import cli_run
    from alp.core.run_context import use_run

    run = cli_run(console=console, auto_approve=auto_approve, agent_id=agent_id)
    # Run the tick with a live trace rather than blocking in silence — the
    # message we just queued is consumed as this tick's input, so the user
    # sees the agent's searches/tool calls instead of an apparent hang.
    with use_run(run):
        _run_tick_with_live_trace(executor, agent_id, console)
    msgs = manager.list_messages(agent_id)
    # list_messages returns newest-first, so responses[0] is this tick's reply.
    responses = [m for m in msgs if m["direction"] == "agent_to_user"]
    if responses:
        console.print(f"\n[bold cyan]Agent:[/bold cyan] {responses[0]['content']}")
    else:
        console.print("\n[dim](No response from agent)[/dim]")


@agent.command("instruct")
@click.argument("agent_id")
@click.argument("message")
def instruct(agent_id, message):
    """Queue an instruction for the agent's next tick."""
    manager = _get_manager()
    agent_id = _resolve_agent_id(manager, agent_id)
    msg = manager.send_message(agent_id, message, mode="queued")
    click.echo(f"Instruction queued (ID: {msg['id'][:8]})")


@agent.command("messages")
@click.argument("agent_id")
def messages(agent_id):
    """Show message history with an agent."""
    manager = _get_manager()
    msgs = manager.list_messages(agent_id)
    if not msgs:
        click.echo("No messages.")
        return
    for m in msgs:
        direction = "You" if m["direction"] == "user_to_agent" else "Agent"
        mode_badge = f" [{m['mode']}]" if m["direction"] == "user_to_agent" else ""
        click.echo(f"  {direction}{mode_badge}: {m['content'][:100]}")


__all__ = ["agent"]

"""``alp skill``: list, install, author, sync, validate, remove and run skills.

Package operations go through :class:`alp.skills.packages.SkillPackageService`,
the same code as ``/v1/skills`` and the ``skill_manage`` chat tool. Only
``alp skill refresh`` (or ``--refresh``) downloads anything, and only the CLI
can import a package's scripts (``--with-scripts``).
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import click
import yaml
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from alp.cli.hints import hint_traces_off
from alp.core.config import load_config
from alp.core.events import EventBus
from alp.core.paths import get_config_dir
from alp.skills.manager import SkillManager
from alp.skills.packages import (
    REFRESHED,
    STALE,
    SkillError,
    SkillPackage,
    SkillPackageService,
    agent_store_assignments,
    overlay_dir_for,
    skill_manager_for,
)

_NO_SOURCES = (
    "No skill sources are configured. Add [[skills.sources]] entries to config.toml."
)


def _get_trace_store():
    """Return a TraceStore instance from the user config (or None)."""
    try:
        from alp.traces.store import TraceStore

        cfg = load_config()
        return TraceStore(cfg.traces.db_path)
    except Exception:
        return None


def _get_overlay_dir() -> Path:
    """The folder ``[learning.skills] overlay_dir`` names, where the optimizer
    writes overlays."""
    return overlay_dir_for(load_config()) or get_config_dir() / "learning" / "skills"


def _get_service(config: Any) -> SkillPackageService:
    """The package service for *config*, with the agent store's assignments."""
    return SkillPackageService.from_config(
        config, assignments=agent_store_assignments(config)
    )


def _print(console: Console, text: str, style: str = "") -> None:
    """Print text that may come from a package or a catalog, never as markup."""
    console.print(text, style=style or None, markup=False, highlight=False)


def _fail(console: Console, error: SkillError | None, hint: str = "") -> None:
    message = error.message if error is not None else "The operation failed"
    _print(console, message, "red")
    problems = error.details.get("problems") if error is not None else None
    if isinstance(problems, list):
        for problem in problems[:10]:
            _print(console, f"  - {problem}", "red")
    if error is not None and error.code == "needs_refresh":
        source = error.details.get("source", "<source>")
        hint = hint or f"Run `alp skill refresh {source}` or pass --refresh."
    if hint:
        _print(console, hint, "yellow")
    raise SystemExit(1)


def _resolve(service: SkillPackageService, ref: str) -> SkillPackage:
    """A package by ID, or by name when exactly one package has that name."""
    if ":" in ref:
        package = service.get(ref)
        if package is None:
            raise click.ClickException(
                f"No installed skill package has the ID {ref!r}."
            )
        return package
    matches = [package for package in service.list() if package.name == ref]
    if not matches:
        raise click.ClickException(f"No installed skill package is named {ref!r}.")
    if len(matches) > 1:
        ids = ", ".join(package.id for package in matches)
        raise click.ClickException(
            f"Several packages are named {ref!r} ({ids}); use the package ID."
        )
    return matches[0]


def _status(package: SkillPackage) -> str:
    return "ok" if package.eligible else "problem"


@click.group()
def skill():
    """Manage skill packages."""


# ── Reading ──────────────────────────────────────────────────────


@skill.command("list")
@click.option("--json", "as_json", is_flag=True, help="Print JSON.")
def list_skills(as_json: bool):
    """List installed skill packages and whether chat uses them."""
    console = Console(emoji=False)
    cfg = load_config()
    service = _get_service(cfg)
    packages = service.list()
    active = set(service.select_active(cfg.skills.active).ids)
    if as_json:
        click.echo(
            json.dumps(
                {
                    "skills": [package.to_json() for package in packages],
                    "active": sorted(active),
                },
                indent=2,
            )
        )
        return
    if not packages:
        console.print("[dim]No skills installed.[/dim]")
        return
    table = Table(title="Skill packages")
    table.add_column("ID", style="cyan")
    table.add_column("Description", max_width=50)
    table.add_column("Status")
    table.add_column("Chat")
    for package in packages:
        description = package.description
        if len(description) > 50:
            description = description[:47] + "..."
        table.add_row(
            escape(package.id),
            escape(description),
            _status(package),
            "active" if package.id in active else "",
        )
    console.print(table)
    console.print(
        "[dim]Chat uses the packages listed in [skills] active "
        '(IDs, or "*" for every eligible one).[/dim]'
    )


@skill.command("info")
@click.argument("ref")
def info(ref: str):
    """Show a skill package: its ID, provenance, requirements and problems."""
    console = Console(emoji=False)
    cfg = load_config()
    service = _get_service(cfg)
    package = _resolve(service, ref)
    result = service.info(package.id)
    if not result.ok or result.package is None:
        _fail(console, result.error)
    package = result.package
    manifest = package.manifest
    _print(console, package.id, "bold")
    _print(console, f"Kind: {package.kind.value}")
    if package.source:
        _print(console, f"Source: {package.source}")
    _print(console, f"Path: {package.path}")
    _print(console, f"Digest: {package.digest}")
    if manifest is not None:
        _print(console, f"Version: {manifest.version}")
        if manifest.author:
            _print(console, f"Author: {manifest.author}")
        if manifest.description:
            _print(console, f"Description: {manifest.description}")
        if manifest.tags:
            _print(console, f"Tags: {', '.join(map(str, manifest.tags))}")
        if manifest.required_capabilities:
            _print(
                console,
                f"Capabilities: {', '.join(map(str, manifest.required_capabilities))}",
            )
        if manifest.allowed_tools:
            _print(console, f"Allowed tools: {', '.join(manifest.allowed_tools)}")
        if manifest.depends:
            _print(console, f"Dependencies: {', '.join(map(str, manifest.depends))}")
        if manifest.steps:
            _print(console, f"Steps: {len(manifest.steps)}")
        _print(console, f"Has instructions: {'yes' if result.instructions else 'no'}")
        _print(
            console,
            "Model invocation: "
            + ("disabled" if manifest.disable_model_invocation else "enabled"),
        )
    if not package.requirements.is_empty():
        _print(
            console,
            "Requirements: " + json.dumps(package.requirements.to_json(), indent=None),
        )
    if package.has_scripts:
        _print(console, "Scripts: yes (scripts/)", "yellow")
    for key, value in package.provenance.items():
        _print(console, f"Provenance {key}: {value}")
    if result.agents:
        names = ", ".join(agent["name"] or agent["id"] for agent in result.agents)
        _print(console, f"Assigned to: {names}")
    if package.problems:
        _print(console, "Problems:", "red")
        for problem in package.problems:
            _print(console, f"  - {problem}", "red")


@skill.command("validate")
@click.argument("ref")
def validate(ref: str):
    """Dry-run a package by ID or name, or a package folder by path."""
    console = Console(emoji=False)
    cfg = load_config()
    service = _get_service(cfg)
    path = Path(ref).expanduser()
    if ":" not in ref and (path.exists() or path.is_symlink()):
        result = service.validate(path)
    else:
        result = service.validate(_resolve(service, ref).id)
    label = result.package_id or result.name or ref
    if result.valid:
        _print(console, f"{label}: valid", "green")
    else:
        _print(console, f"{label}: not valid", "red")
    for problem in result.problems:
        _print(console, f"  problem: {problem}", "red")
    for warning in result.warnings:
        _print(console, f"  warning: {warning}", "yellow")
    if not result.valid:
        raise SystemExit(1)


# ── Running ──────────────────────────────────────────────────────


def _skill_tool_names(mgr: SkillManager, skill_name: str) -> list[str]:
    """Collect only the tools needed by this pipeline and its nested skills."""
    names: list[str] = []
    visited: set[str] = set()

    def visit(name: str) -> None:
        if name in visited:
            return
        visited.add(name)
        try:
            manifest = mgr.resolve(name)
        except KeyError:
            raise click.ClickException(f"Skill '{name}' not found.") from None
        if not manifest.steps:
            raise click.ClickException(
                f"Skill '{name}' has no executable steps. Instruction-only skills "
                "can be used by an agent, but cannot be run as a tool pipeline."
            )
        for step in manifest.steps:
            if step.skill_name:
                visit(step.skill_name)
            elif step.tool_name and step.tool_name not in names:
                names.append(step.tool_name)

    visit(skill_name)
    return names


def _run_manager(
    service: SkillPackageService, target: SkillPackage, bus: EventBus, cfg: Any
) -> SkillManager:
    """The target package plus every other eligible one, for nested steps."""
    if not target.eligible:
        raise click.ClickException(
            f"{target.id} cannot run: " + "; ".join(target.problems)
        )
    others = [
        package
        for package in service.list()
        if package.eligible and package.id != target.id
    ]
    return skill_manager_for([target, *others], bus, overlay_dir=overlay_dir_for(cfg))


@skill.command("run")
@click.argument("ref")
@click.option("--arg", "-a", multiple=True, help="Arguments as key=value pairs.")
def run(ref: str, arg: tuple):
    """Execute a stepped skill using configured security and tool permissions."""
    import alp.tools  # noqa: F401
    from alp.cli._tool_names import resolve_tool_names
    from alp.cli.ask import _build_tools
    from alp.core.registry import ToolRegistry
    from alp.security import setup_security
    from alp.tools._stubs import ToolExecutor

    console = Console(emoji=False)
    bus = EventBus()
    cfg = load_config()
    service = _get_service(cfg)
    target = _resolve(service, ref)
    mgr = _run_manager(service, target, bus, cfg)
    skill_name = target.name
    names = _skill_tool_names(mgr, skill_name)
    enabled = resolve_tool_names(None, cfg.tools.enabled)
    unavailable = [
        name
        for name in names
        if not ToolRegistry.contains(name) or (enabled and name not in enabled)
    ]
    if unavailable:
        raise click.ClickException(
            "Skill requires unavailable or disabled tools: " + ", ".join(unavailable)
        )
    context = {}
    for a in arg:
        if "=" in a:
            k, v = a.split("=", 1)
            context[k.strip()] = v.strip()
    sec = setup_security(cfg, None, bus)
    try:
        tools = _build_tools(names, cfg, None, "")
        mgr.set_tool_executor(
            ToolExecutor(
                tools,
                bus,
                capability_policy=sec.capability_policy,
                rate_limiter=sec.rate_limiter,
                agent_id="skill:cli",
            )
        )
        from alp.cli._approvals import cli_run
        from alp.core.run_context import use_run

        with use_run(cli_run(console=console, agent_id="skill:cli")):
            result = mgr.execute(skill_name, context)
    finally:
        if sec.audit_logger is not None:
            sec.audit_logger.close()
    if result.success:
        console.print("[green]Success[/green]")
    else:
        console.print("[red]Failed[/red]")
    if result.step_results:
        console.print(result.step_results[-1].content, markup=False)
    if not result.success:
        raise SystemExit(1)


# ── Catalog sources ──────────────────────────────────────────────


def _print_refresh(console: Console, service: SkillPackageService, source: str | None):
    result = service.refresh(source)
    if result.error is not None:
        _fail(console, result.error)
    failed = False
    for outcome in result.outcomes:
        if outcome.status == REFRESHED:
            _print(console, f"{outcome.source}: {outcome.message}", "green")
        elif outcome.status == STALE:
            _print(console, f"{outcome.source}: {outcome.message}", "yellow")
        else:
            failed = True
            _print(console, f"{outcome.source}: {outcome.message}", "red")
    return not failed


@skill.command("sources")
def sources():
    """List configured skill sources and their IDs."""
    console = Console(emoji=False)
    cfg = load_config()
    service = _get_service(cfg)
    for problem in service.source_problems:
        _print(console, problem, "yellow")
    listed = service.sources()
    if not listed:
        _print(console, _NO_SOURCES, "dim")
        return
    table = Table(title="Skill sources")
    table.add_column("ID", style="cyan")
    table.add_column("Kind")
    table.add_column("URL")
    table.add_column("Filter")
    for src in listed:
        filt = ", ".join(f"{k}={v}" for k, v in src["filter"].items()) or "-"
        table.add_row(
            escape(src["id"]),
            escape(src["kind"]),
            escape(src["url"] or "(default)"),
            escape(filt),
        )
    console.print(table)


@skill.command("refresh")
@click.argument("source", required=False)
def refresh(source: str | None):
    """Download the catalog of one or every configured source (network)."""
    console = Console(emoji=False)
    cfg = load_config()
    if not _print_refresh(console, _get_service(cfg), source):
        raise SystemExit(1)


@skill.command("search")
@click.argument("query")
@click.option("--source", "-s", default=None, help="Search one source only.")
def search(query: str, source: str | None):
    """Search the cached catalogs of the configured sources (no network)."""
    console = Console(emoji=False)
    cfg = load_config()
    service = _get_service(cfg)
    result = service.search_catalog(query, source)
    if result.error is not None:
        _fail(console, result.error)
    for status in result.sources:
        if status.error is not None:
            _print(console, f"{status.source}: {status.error.message}", "yellow")
        elif status.needs_refresh:
            _print(
                console,
                f"{status.source}: no cached catalog. Run `alp skill refresh "
                f"{status.source}`.",
                "yellow",
            )
    if not result.entries:
        _print(console, f"No skills matching {query!r}.", "dim")
        return
    table = Table(title=f"Catalog matches for {escape(query)!r}")
    table.add_column("Source", style="cyan")
    table.add_column("Name", style="bold")
    table.add_column("Category")
    table.add_column("Description", max_width=60)
    table.add_column("Installed")
    for entry in result.entries:
        table.add_row(
            escape(entry.source),
            escape(entry.name),
            escape(entry.category),
            escape(entry.description[:60]),
            "yes" if entry.installed else "",
        )
    console.print(table)
    more = " (more not shown)" if result.truncated else ""
    console.print(
        f"[dim]{len(result.entries)} match(es){more}. "
        "Install with: alp skill install <source>:<name>[/dim]"
    )


def _parse_query(query: str) -> tuple[str, str, str | None]:
    """``<source>:<name>`` or ``<source>:<category>/<name>``."""
    source, sep, rest = query.partition(":")
    if not sep or not source or not rest:
        raise click.BadParameter(
            f"Expected '<source>:<name>' (e.g. 'hermes:apple-notes'), got: {query!r}"
        )
    category, slash, name = rest.rpartition("/")
    return source, name, (category if slash else None)


@skill.command("install")
@click.argument("query")
@click.option(
    "--with-scripts",
    is_flag=True,
    help="Also import the package's scripts/ folder (executable code).",
)
@click.option(
    "--yes-dangerous",
    is_flag=True,
    help=(
        "Confirm an unreviewed skill that requests dangerous capabilities "
        "(code:execute, file:write, system:admin)."
    ),
)
@click.option("--replace", is_flag=True, help="Update an installed package.")
@click.option("--refresh", "do_refresh", is_flag=True, help="Refresh the source first.")
def install(
    query: str,
    with_scripts: bool,
    yes_dangerous: bool,
    replace: bool,
    do_refresh: bool,
):
    """Install a skill from a configured source's catalog.

    Example: ``alp skill install hermes:apple-notes``
    """
    console = Console(emoji=False)
    source, name, category = _parse_query(query)
    cfg = load_config()
    service = _get_service(cfg)
    if do_refresh:
        _print_refresh(console, service, source)
    preview = service.preview_install(source, name, category=category)
    if preview.error is not None:
        _fail(console, preview.error)
    _print(console, f"{preview.package_id} ({preview.action})", "bold")
    if preview.description:
        _print(console, f"  {preview.description}")
    _print(
        console,
        f"  {len(preview.files)} files, {preview.total_bytes} bytes, "
        f"commit {preview.commit[:12] or 'unknown'}",
    )
    if preview.required_capabilities:
        _print(console, f"  Capabilities: {', '.join(preview.required_capabilities)}")
    for problem in preview.problems:
        _print(console, f"  problem: {problem}", "red")
    if preview.has_scripts and with_scripts:
        _print(
            console,
            "  WARNING: --with-scripts imports this package's scripts/ folder. "
            "Scripts are executable code from an unreviewed source; review them "
            "before an agent runs them.",
            "bold red",
        )
    elif preview.has_scripts:
        _print(console, "  scripts/ will not be imported (see --with-scripts).", "dim")
    if preview.action == "unchanged" and not replace:
        _print(console, f"{preview.package_id} is installed and up to date.", "green")
        return
    if preview.action == "update" and not replace:
        _print(
            console,
            f"{preview.package_id} is installed; pass --replace to update it.",
            "yellow",
        )
        raise SystemExit(1)
    result = service.install(
        source,
        name,
        category=category,
        with_scripts=with_scripts,
        allow_scripts=True,
        confirm_dangerous=yes_dangerous,
        replace=replace,
        expected_digest=preview.source_digest,
    )
    if result.error is not None:
        hint = (
            "Re-run with --yes-dangerous only if you trust the source and have "
            "reviewed the skill."
            if result.error.code == "confirmation_required"
            else ""
        )
        _fail(console, result.error, hint)
    verb = "Updated" if result.action == "updated" else "Installed"
    path = result.package.path if result.package else ""
    _print(console, f"{verb}: {result.package_id} ({path})", "green")
    if result.translated_tools:
        _print(console, f"  Translated tools: {', '.join(result.translated_tools)}")
    if result.untranslated_tools:
        _print(
            console,
            f"  Untranslated tools: {', '.join(result.untranslated_tools)}",
            "yellow",
        )
    for warning in result.warnings:
        _print(console, f"  {warning}", "yellow")
    _print(
        console,
        f"Add {result.package_id} to [skills] active to use it in chat.",
        "dim",
    )


@skill.command("sync")
@click.argument("source", required=False)
@click.option("--category", multiple=True, help="Only these categories.")
@click.option("--search", default=None, help="Only names/descriptions matching this.")
@click.option("--with-scripts", is_flag=True, help="Import scripts/ folders too.")
@click.option(
    "--yes-dangerous",
    is_flag=True,
    help="Confirm skills that request dangerous capabilities.",
)
@click.option("--refresh", "do_refresh", is_flag=True, help="Refresh sources first.")
@click.option("--dry-run", is_flag=True, help="Show the plan without applying it.")
@click.option("--yes", "-y", is_flag=True, help="Apply without asking.")
def sync(
    source: str | None,
    category: tuple[str, ...],
    search: str | None,
    with_scripts: bool,
    yes_dangerous: bool,
    do_refresh: bool,
    dry_run: bool,
    yes: bool,
):
    """Install and update packages from a source's catalog (all sources if none)."""
    console = Console(emoji=False)
    cfg = load_config()
    service = _get_service(cfg)
    targets = [source] if source else list(service.source_ids)
    if not targets:
        _print(console, _NO_SOURCES, "yellow")
        return
    failed = False
    for target in targets:
        if do_refresh:
            _print_refresh(console, service, target)
        preview = service.preview_sync(
            target, categories=list(category) or None, search=search
        )
        if preview.error is not None or preview.snapshot is None:
            failed = True
            _print(console, f"{target}: {preview.error.message}", "red")
            continue
        snapshot = preview.snapshot
        counts = snapshot.counts()
        _print(
            console,
            f"{target}: {counts['added']} new, {counts['updated']} updated, "
            f"{counts['unchanged']} unchanged, {counts['invalid']} invalid "
            f"(commit {snapshot.commit[:12] or 'unknown'})",
            "cyan",
        )
        for warning in preview.warnings:
            _print(console, f"  {warning}", "yellow")
        for item in snapshot.items:
            if item.status in ("added", "updated"):
                _print(console, f"  {item.status}: {item.name}")
            elif item.status == "invalid":
                _print(console, f"  invalid: {item.name}: {item.reason}", "yellow")
        if dry_run or not (counts["added"] or counts["updated"]):
            continue
        if with_scripts:
            _print(
                console,
                "  WARNING: --with-scripts imports executable scripts from an "
                "unreviewed source.",
                "bold red",
            )
        if not yes and not click.confirm(
            f"Apply this plan for {target}?", default=False
        ):
            _print(console, "Skipped.", "dim")
            continue
        result = service.apply_sync(
            snapshot,
            with_scripts=with_scripts,
            allow_scripts=True,
            confirm_dangerous=yes_dangerous,
        )
        if result.error is not None:
            failed = True
            _print(console, f"{target}: {result.error.message}", "red")
            continue
        for outcome in result.outcomes:
            if outcome.status == "failed":
                failed = True
                message = outcome.error.message if outcome.error else "failed"
                _print(console, f"  failed: {outcome.name}: {message}", "red")
            elif outcome.status in ("installed", "updated"):
                _print(console, f"  {outcome.status}: {outcome.package_id}", "green")
    if failed:
        raise SystemExit(1)


# ── Local authoring ──────────────────────────────────────────────


@skill.command("new")
@click.argument("name")
@click.option("--description", "-d", required=True, help="When to use the skill.")
@click.option(
    "--body-file",
    type=click.File("r", encoding="utf-8", lazy=False),
    required=True,
    help="Markdown instructions ('-' reads stdin).",
)
@click.option("--allowed-tool", "allowed_tools", multiple=True, help="A tool it uses.")
@click.option(
    "--requirements-file",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    help="YAML or JSON with 'requires' and 'optional'.",
)
def new(
    name: str,
    description: str,
    body_file: Any,
    allowed_tools: tuple[str, ...],
    requirements_file: Path | None,
):
    """Write a new local skill package, local:<name>."""
    console = Console(emoji=False)
    try:
        body = body_file.read()
    except UnicodeDecodeError:
        raise click.ClickException("The body file is not UTF-8 text.") from None
    requirements = None
    if requirements_file is not None:
        try:
            requirements = yaml.safe_load(requirements_file.read_text(encoding="utf-8"))
        except yaml.YAMLError as exc:
            raise click.ClickException(f"Cannot read the requirements: {exc}") from None
    cfg = load_config()
    service = _get_service(cfg)
    result = service.create_local(
        name,
        description,
        body,
        requirements=requirements,
        allowed_tools=list(allowed_tools),
    )
    if result.error is not None:
        _fail(console, result.error)
    path = result.package.path if result.package else ""
    _print(console, f"Created {result.package_id} at {path}", "green")
    for warning in result.warnings:
        _print(console, warning, "yellow")
    _print(
        console,
        f"Add {result.package_id} to [skills] active to use it in chat.",
        "dim",
    )


# ── Removing ─────────────────────────────────────────────────────


@skill.command("remove")
@click.argument("ref")
@click.option("--yes", "-y", is_flag=True, help="Skip the confirmation prompt.")
def remove(ref: str, yes: bool):
    """Remove a local or imported skill package."""
    console = Console(emoji=False)
    cfg = load_config()
    service = _get_service(cfg)
    try:
        package = _resolve(service, ref)
    except click.ClickException as exc:
        _print(console, exc.message, "red")
        raise SystemExit(1) from None
    _print(console, f"Will remove {package.id} ({package.path})", "bold")
    if not yes and not click.confirm("Proceed?", default=False):
        _print(console, "Aborted.", "dim")
        return
    result = service.remove(package.id)
    if result.error is not None:
        _fail(console, result.error)
    _print(console, f"Removed: {package.id}", "green")


# ── Trace discovery and optimization overlays ───────────────────


def _discovered_name(raw: str) -> str:
    """The package name for a discovered tool sequence.

    ``web_search_calculator`` becomes ``web-search-calculator``: lowercase
    letters and digits joined by single hyphens, at most 64 characters.
    """
    name = re.sub(r"[^a-z0-9]+", "-", raw.lower()).strip("-")
    return name[:64].rstrip("-") or "discovered-skill"


@skill.command("discover")
@click.option(
    "--min-frequency",
    "-f",
    default=3,
    show_default=True,
    type=int,
    help="Minimum recurrence count to surface a tool sequence as a skill.",
)
@click.option(
    "--min-outcome",
    "-o",
    default=0.5,
    show_default=True,
    type=float,
    help="Minimum average outcome score (0.0-1.0) to qualify.",
)
@click.option(
    "--dry-run",
    is_flag=True,
    default=False,
    help="Print discovered patterns without creating packages.",
)
def discover(min_frequency: int, min_outcome: float, dry_run: bool) -> None:
    """Mine the trace store for recurring tool sequences and save them as
    local skill packages (local:<name>)."""
    from alp.learning.agents.skill_discovery import SkillDiscovery

    console = Console(emoji=False)
    config = load_config()
    store = _get_trace_store()
    if store is None:
        console.print("[red]Could not open the trace database.[/red]")
        raise SystemExit(1)

    discovered = SkillDiscovery(
        min_frequency=min_frequency, min_outcome=min_outcome
    ).analyze_traces(store.list_traces(limit=10000))
    service = None if dry_run else _get_service(config)
    rows: list[tuple[str, str]] = []
    for pattern in discovered:
        name = _discovered_name(pattern.name)
        if service is None:
            rows.append((name, "discovered"))
            continue
        description = pattern.description or f"Discovered skill: {name}"
        result = service.create_local(
            name,
            " ".join(description.split())[:1024],
            steps=[
                {"tool_name": tool, "arguments_template": "{}"}
                for tool in pattern.tool_sequence
            ],
        )
        rows.append(
            (
                result.package_id or name,
                "created" if result.ok else f"skipped: {result.error.message}",
            )
        )

    if not rows:
        console.print(
            "[dim]No recurring tool sequences found above the threshold.[/dim]"
        )
        if hint := hint_traces_off(config):
            console.print(hint)
        return

    table = Table(title="Discovered skills")
    table.add_column("Package", style="cyan")
    table.add_column("Result")
    for package_id, outcome in rows:
        table.add_row(escape(package_id), escape(outcome))
    console.print(table)
    if dry_run:
        console.print("[yellow]--dry-run: no packages were created.[/yellow]")


@skill.command("show-overlay")
@click.argument("skill_name")
def show_overlay(skill_name: str) -> None:
    """Show the optimization overlay for a skill, if one exists."""
    console = Console(emoji=False)
    from alp.skills.overlay import SkillOverlayLoader

    loader = SkillOverlayLoader(_get_overlay_dir())
    overlay = loader.load(skill_name)
    if overlay is None:
        console.print(f"[red]No overlay found for skill '{skill_name}'.[/red]")
        raise SystemExit(1)

    console.print(f"[bold]{overlay.skill_name}[/bold]")
    console.print(f"Optimizer: {overlay.optimizer}")
    console.print(f"Optimized at: {overlay.optimized_at}")
    console.print(f"Trace count: {overlay.trace_count}")
    console.print(f"Description: {overlay.description}")
    if overlay.few_shot:
        console.print(f"Few-shot examples ({len(overlay.few_shot)}):")
        for i, ex in enumerate(overlay.few_shot, start=1):
            inp = (ex.get("input", "") or "")[:100]
            out = (ex.get("output", "") or "")[:100]
            console.print(f"  {i}. input={inp!r}")
            console.print(f"     output={out!r}")


__all__ = ["skill"]

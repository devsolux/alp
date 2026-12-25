"""``alp add`` — add, list, update and remove external MCP servers.

Servers added here are operator configuration: they are stored in the JSON
file that ``[tools.mcp] servers`` points to (``mcp-servers.json`` in the ALP
home directory unless config.toml names another file), and every tool-using
agent can use them unless it sets ``mcp_tools = false``. The MCP Servers page
shows them read-only. Servers that only some agents may use are added on
that page instead and attached per agent.

Secrets never go on the command line: ``--env NAME`` copies a value from the
current environment, and a missing required secret is asked for with hidden
input. The servers file is written owner-only (0600).

``npx`` and ``uvx`` install without a lockfile, so every package is pinned to
an exact version. A template names its package and the release it was
tested with; ``alp add`` pins the newest release in that major line that is
at least ``[tools.mcp] update_min_age_days`` old (never an older one than the
tested release), and ``alp add --update`` moves existing pins the same way
(see :mod:`alp.mcp.packages`). ``--offline`` skips the registry lookup.
"""

from __future__ import annotations

import os
import shutil
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any

import click
from rich.console import Console
from rich.markup import escape

from alp.mcp.packages import (
    Ecosystem,
    PackageRef,
    RegistryError,
    Release,
    fetch_releases,
    now_utc,
    pick_release,
    registry_client,
)
from alp.mcp.servers_file import (
    ServersFile,
    ServersFileError,
    entry_name,
    find_entry,
    locate_servers_file,
    locked,
    read_entries,
    write_entries,
)
from alp.mcp.updates import PackageStatus


@dataclass(frozen=True)
class TemplatePackage:
    """The registry package a template runs."""

    ecosystem: Ecosystem
    name: str
    # The release this template was tested with. ``alp add`` never pins an
    # older release, nor one in a newer major line.
    tested: str
    # Arguments after the package.
    args: tuple[str, ...] = ()

    def launch(self, version: str) -> tuple[str, list[str]]:
        """The command and arguments that run *version* of the package."""
        if self.ecosystem == "npm":
            return "npx", ["-y", f"{self.name}@{version}", *self.args]
        return "uvx", [f"{self.name}@{version}", *self.args]


@dataclass(frozen=True)
class Template:
    """A ready-made server definition."""

    description: str
    package: TemplatePackage | None = None
    url: str = ""
    # Environment variables the server needs: name -> what it is.
    required_env: Mapping[str, str] = field(default_factory=dict)
    # Bearer token for an HTTP server: (environment variable, what it is).
    token: tuple[str, str] | None = None
    # Extra arguments the user must give, and how to describe them.
    needs_args: str = ""
    # Extra arguments are folders: resolve them to absolute paths.
    path_args: bool = False
    homepage: str = ""


TEMPLATES: dict[str, Template] = {
    "filesystem": Template(
        description="Read, write and search files in the folders you name",
        package=TemplatePackage(
            "npm", "@modelcontextprotocol/server-filesystem", "2.4.2"
        ),
        needs_args="one or more folders the server may use",
        path_args=True,
        homepage="https://github.com/modelcontextprotocol/servers/tree/main/src/filesystem",
    ),
    "memory": Template(
        description="Knowledge-graph memory kept in a local file",
        package=TemplatePackage("npm", "@modelcontextprotocol/server-memory", "2.2.3"),
        homepage="https://github.com/modelcontextprotocol/servers/tree/main/src/memory",
    ),
    "sequential-thinking": Template(
        description="Structured step-by-step problem solving",
        package=TemplatePackage(
            "npm", "@modelcontextprotocol/server-sequential-thinking", "2.2.1"
        ),
        homepage="https://github.com/modelcontextprotocol/servers/tree/main/src/sequentialthinking",
    ),
    "everything": Template(
        description="MCP reference test server (exercises every protocol feature)",
        package=TemplatePackage(
            "npm", "@modelcontextprotocol/server-everything", "2.4.1"
        ),
        homepage="https://github.com/modelcontextprotocol/servers/tree/main/src/everything",
    ),
    "fetch": Template(
        description="Fetch web pages and convert them to Markdown",
        package=TemplatePackage("pypi", "mcp-server-fetch", "2026.12.5"),
        homepage="https://github.com/modelcontextprotocol/servers/tree/main/src/fetch",
    ),
    "git": Template(
        description="Read and change local Git repositories",
        package=TemplatePackage("pypi", "mcp-server-git", "2026.12.5"),
        homepage="https://github.com/modelcontextprotocol/servers/tree/main/src/git",
    ),
    "time": Template(
        description="Current time and time-zone conversion",
        package=TemplatePackage("pypi", "mcp-server-time", "2026.12.5"),
        homepage="https://github.com/modelcontextprotocol/servers/tree/main/src/time",
    ),
    "playwright": Template(
        description="Browser automation with Playwright",
        package=TemplatePackage("npm", "@playwright/mcp", "0.0.86"),
        homepage="https://github.com/microsoft/playwright-mcp",
    ),
    "brave-search": Template(
        description="Brave web, news and image search",
        package=TemplatePackage(
            "npm",
            "@brave/brave-search-mcp-server",
            "2.2.0",
            args=("--transport", "stdio"),
        ),
        required_env={"BRAVE_API_KEY": "Brave Search API key"},
        homepage="https://github.com/brave/brave-search-mcp-server",
    ),
    "github": Template(
        description="GitHub's hosted MCP server (repositories, issues, pull requests)",
        url="https://api.githubcopilot.com/mcp/",
        token=("GITHUB_PERSONAL_ACCESS_TOKEN", "GitHub personal access token"),
        homepage="https://github.com/github/github-mcp-server",
    ),
}

_INSTALL_HINTS = {
    "npx": "Install Node.js 24 or newer (it provides npx).",
    "uvx": "Install uv (it provides uvx): https://docs.astral.sh/uv/",
}


class AddError(click.ClickException):
    """A user-facing failure; printed without a traceback."""


# ── Registry lookups ──────────────────────────────────────────────


def _lookup(ecosystem: Ecosystem, name: str) -> list[Release]:
    """Every release the npm or PyPI registry lists (tests replace this)."""
    with registry_client() as client:
        return fetch_releases(ecosystem, name, client=client)


def _min_age_days(config: Any) -> int:
    from alp.mcp.updates import min_age_days

    return min_age_days(config.tools.mcp)


def _servers_file(config: Any) -> ServersFile:
    try:
        return locate_servers_file(config)
    except ServersFileError as exc:
        raise AddError(str(exc)) from None


def _entries(path: Path) -> list[dict[str, Any]]:
    try:
        return read_entries(path)
    except ServersFileError as exc:
        raise AddError(str(exc)) from None


def _resolve_version(
    package: TemplatePackage, *, offline: bool, min_age_days: int, console: Console
) -> str:
    """The version ``alp add`` pins for a template's package."""
    if offline:
        console.print(
            f"Pinned {package.name}@{package.tested} (the template's tested "
            "release; --offline skipped the registry)."
        )
        return package.tested
    registry = "npm" if package.ecosystem == "npm" else "PyPI"
    registry_name = PackageRef(package.ecosystem, package.name, None, 0).registry_name
    try:
        releases = _lookup(package.ecosystem, registry_name)
    except RegistryError as exc:
        console.print(
            f"[yellow]Could not check the {registry} registry ({escape(str(exc))}); "
            f"pinning the tested release {package.tested}.[/yellow]"
        )
        return package.tested
    best = pick_release(
        releases,
        min_age=timedelta(days=min_age_days),
        now=now_utc(),
        same_line_as=package.tested,
        at_least=package.tested,
    )
    if best is None or best.version == package.tested:
        console.print(f"Pinned {package.name}@{package.tested} (the tested release).")
        return package.tested
    console.print(
        f"Pinned {package.name}@{best.version}, the newest {registry} release in "
        f"its major line that is at least {min_age_days} days old."
    )
    return best.version


# ── Building an entry ─────────────────────────────────────────────


def _parse_env_options(values: Sequence[str]) -> dict[str, str]:
    """``NAME=VALUE`` sets a value; ``NAME`` copies it from the environment."""
    from alp.mcp.specs import ServerSpecError, validate_env_key

    env: dict[str, str] = {}
    for item in values:
        name, sep, value = item.partition("=")
        try:
            name = validate_env_key(name.strip())
        except ServerSpecError as exc:
            raise AddError(f"--env {item.split('=', 1)[0]!r}: {exc.message}") from None
        if not sep:
            if name not in os.environ:
                raise AddError(
                    f"--env {name}: the variable is not set in your environment. "
                    f"Export it first or omit --env to be asked for it."
                )
            value = os.environ[name]
        env[name] = value
    return env


def _ask_secret(name: str, what: str, *, interactive: bool) -> str:
    if name in os.environ and os.environ[name]:
        click.echo(f"Using {name} from your environment.", err=True)
        return os.environ[name]
    if not interactive:
        raise AddError(
            f"{what} required: set {name} in your environment "
            f"(or pass --env {name} after exporting it)."
        )
    value = click.prompt(f"{what} ({name})", hide_input=True, err=True).strip()
    if not value:
        raise AddError(f"{what} is required.")
    return value


def _interactive() -> bool:
    return sys.stdin.isatty()


def _launcher(command: str, args: list[str]) -> tuple[str, list[str]]:
    """Windows starts ``npx`` (a .cmd script) through ``cmd /c``."""
    if os.name == "nt" and command == "npx":
        return "cmd", ["/c", "npx", *args]
    return command, args


def _build_entry(
    name: str,
    template: Template | None,
    *,
    version_for: Callable[[TemplatePackage], str],
    command: str | None,
    url: str | None,
    extra_args: Sequence[str],
    env_options: Sequence[str],
    token_env: str | None,
    cwd: str | None,
    include_tools: Sequence[str],
    exclude_tools: Sequence[str],
    interactive: bool,
) -> dict[str, Any]:
    entry: dict[str, Any] = {"name": name}
    env = _parse_env_options(env_options)

    if url or (template is not None and template.url):
        endpoint = url or (template.url if template else "")
        if extra_args or env_options or cwd:
            raise AddError(
                "Arguments, --env and --cwd only apply to command (stdio) servers."
            )
        entry["url"] = endpoint
        token_var, what = (
            template.token
            if template is not None and template.token
            else (token_env or "", "Bearer token")
        )
        if token_env:
            token_var = token_env
        if token_var:
            entry["token"] = _ask_secret(token_var, what, interactive=interactive)
    else:
        if token_env:
            raise AddError("--token-env only applies to URL (Streamable HTTP) servers.")
        program = command or ""
        args: list[str] = []
        user_args = list(extra_args)
        if template is not None and template.needs_args and not user_args:
            raise AddError(
                f"{name} needs {template.needs_args}, e.g. alp add {name} ~/Documents"
            )
        if template is not None and template.path_args:
            resolved = []
            for arg in user_args:
                folder = Path(arg).expanduser().resolve()
                if not folder.is_dir():
                    raise AddError(f"{arg} is not an existing folder.")
                resolved.append(str(folder))
            user_args = resolved
        if template is not None and template.package is not None:
            program, args = template.package.launch(version_for(template.package))
        program, args = _launcher(program, [*args, *user_args])
        entry["command"] = program
        entry["args"] = args
        if cwd:
            entry["cwd"] = str(Path(cwd).expanduser().resolve())
        for var, what in template.required_env.items() if template else ():
            if var not in env:
                env[var] = _ask_secret(var, what, interactive=interactive)
        if env:
            entry["env"] = env
    if include_tools:
        entry["include_tools"] = list(include_tools)
    if exclude_tools:
        entry["exclude_tools"] = list(exclude_tools)
    return entry


def _validate_entry(entry: Mapping[str, Any], index: int, base_dir: Path) -> Any:
    from alp.mcp.specs import ServerSpecError, spec_from_config_entry

    try:
        return spec_from_config_entry(entry, index=index, base_dir=base_dir)
    except ServerSpecError as exc:
        raise AddError(
            f"Invalid server definition ({exc.field}): {exc.message}"
        ) from None


def _test(spec: Any, secrets: Any, console: Console) -> bool:
    from alp.mcp.runtime import McpRuntime

    console.print("[dim]Connecting…[/dim]")
    runtime = McpRuntime()
    try:
        report = runtime.test(spec, secrets, enforce_policy=False, timeout=60)
    finally:
        runtime.close()
    if not report["ok"]:
        console.print(
            f"[red]Connection failed ({report['error_code']}):[/red] {report['error']}"
        )
        if report["error_code"] == "timeout":
            console.print(
                "[dim]The first start may still be downloading the package; "
                "run the test again in a minute.[/dim]"
            )
        return False
    info = report["server_info"] or {}
    label = " ".join(str(v) for v in (info.get("name"), info.get("version")) if v)
    console.print(
        f"[green]Connected[/green] to {label or 'the server'} "
        f"(MCP {report['protocol_version']}, {len(report['tools'])} tools)"
    )
    for tool in report["tools"][:50]:
        description = (tool.get("description") or "").splitlines()[0:1]
        console.print(
            f"  [cyan]{tool['name']}[/cyan] {description[0] if description else ''}"
        )
    if len(report["tools"]) > 50:
        console.print(f"  … and {len(report['tools']) - 50} more")
    return True


# ── Output ────────────────────────────────────────────────────────


def _print_templates(console: Console) -> None:
    console.print("[bold]Templates[/bold] (alp add <template>):")
    width = max(len(name) for name in TEMPLATES)
    for name, template in TEMPLATES.items():
        extra = (
            f" [dim](needs {template.needs_args})[/dim]" if template.needs_args else ""
        )
        console.print(
            f"  [cyan]{name.ljust(width)}[/cyan]  {template.description}{extra}"
        )
    console.print(
        "\nAny other server: [cyan]alp add NAME --command PROGRAM [ARGS]...[/cyan] "
        "or [cyan]alp add NAME --url https://…[/cyan]"
    )


def _print_servers(console: Console, servers_file: ServersFile, config: Any) -> None:
    from alp.mcp.packages import find_package

    entries = _entries(servers_file.path)
    console.print(f"\n[bold]Configured servers[/bold] ({servers_file.path}):")
    if not entries:
        console.print("  [dim]none yet[/dim]")
    for index, entry in enumerate(entries):
        name = entry_name(entry, index)
        if entry.get("url"):
            from alp.mcp.specs import display_url

            target = display_url(str(entry["url"]), origin_only=True)
        else:
            # Only the program and a recognized package are shown: other
            # arguments may hold credentials (connection strings).
            command = str(entry.get("command", "?"))
            args = entry.get("args") or []
            ref = (
                find_package(command, [str(a) for a in args])
                if isinstance(args, list)
                else None
            )
            package = ""
            if ref is not None:
                package = f"{ref.name}@{ref.version}" if ref.version else ref.name
            target = f"{Path(command).name} {package}".strip()
        console.print(f"  [cyan]{escape(name)}[/cyan]  {escape(target)}")
    if not config.tools.mcp.enabled:
        console.print(
            "[yellow]MCP is turned off ([tools.mcp] enabled = false).[/yellow]"
        )


# ── Updating ──────────────────────────────────────────────────────


def _update_target(status: PackageStatus, *, major: bool) -> str | None:
    """The version ``--update`` moves a server to, or ``None``."""
    check = status.check
    if check.status == "update_available":
        return check.newest if major and check.newest else check.latest
    if check.status == "major_update":
        return check.latest if major else None
    if check.status == "unpinned":
        return check.latest
    return None


def _describe(status: PackageStatus, target: str | None, *, major: bool) -> str:
    check = status.check
    if check.status == "error":
        return f"[red]{escape(check.error or 'check failed')}[/red]"
    if check.status == "unpinned":
        if target is None:
            return "[yellow]not pinned; no eligible release found[/yellow]"
        return f"[yellow]not pinned[/yellow] → pin {target}"
    if target is not None:
        return f"{check.current} → [green]{target}[/green]"
    if check.status == "major_update":
        return (
            f"{check.current} (major update {check.latest} available; "
            "read its release notes, then use --major)"
        )
    if check.newest and check.newest != check.current and not major:
        return f"{check.current} up to date in its major line"
    return f"{check.current} up to date"


def _update(
    console: Console,
    config: Any,
    servers_file: ServersFile,
    name: str | None,
    *,
    check_only: bool,
    major: bool,
    assume_yes: bool,
) -> None:
    from alp.mcp.updates import (
        UpdateError,
        check_servers,
        config_packages,
        update_config_entry,
    )

    entries = _entries(servers_file.path)
    if name is not None:
        index = find_entry(entries, name)
        if index is None:
            raise AddError(f"No MCP server named {name!r} in {servers_file.path}.")
        entries = [entries[index]]
    servers = config_packages(entries)
    if not servers:
        console.print(
            "No server in "
            f"{servers_file.path} runs an npm or PyPI package ALP can update."
        )
        return
    min_age_days = _min_age_days(config)
    console.print(
        f"Checking {len(servers)} package(s) on npm and PyPI "
        f"(releases at least {min_age_days} days old)…"
    )
    statuses = check_servers(servers, min_age_days=min_age_days, fetch=_lookup)
    plan: list[tuple[PackageStatus, str]] = []
    width = max(len(s.server.name) for s in statuses)
    for status in statuses:
        target = _update_target(status, major=major)
        console.print(
            f"  [cyan]{escape(status.server.name.ljust(width))}[/cyan]  "
            f"{escape(status.server.ref.name)}  "
            f"{_describe(status, target, major=major)}"
        )
        if target is not None:
            plan.append((status, target))
    if not plan or check_only:
        return
    if not assume_yes:
        if not _interactive():
            raise AddError("Pass --yes to apply the updates without a terminal.")
        if not click.confirm(f"Apply {len(plan)} update(s)?", default=True, err=True):
            return
    failed = False
    for status, target in plan:
        try:
            update_config_entry(
                servers_file.path,
                status.server.name,
                target,
                expected_args=status.server.args,
            )
        except UpdateError as exc:
            failed = True
            console.print(
                f"[red]{escape(status.server.name)}: {escape(exc.message)}[/red]"
            )
            continue
        console.print(
            f"[green]Updated {escape(status.server.name)} to "
            f"{escape(status.server.ref.name)}@{target}.[/green]"
        )
    console.print(
        "[dim]Restart `alp serve` if it is running to start the new versions.[/dim]"
    )
    if failed:
        sys.exit(1)


# ── Command ───────────────────────────────────────────────────────


@click.command(context_settings={"ignore_unknown_options": False})
@click.argument("name", required=False)
@click.argument("server_args", nargs=-1, type=click.UNPROCESSED)
@click.option(
    "--command",
    "command",
    default=None,
    help="Program that starts a custom stdio server.",
)
@click.option(
    "--url", default=None, help="Endpoint of a custom Streamable HTTP server."
)
@click.option(
    "--env",
    "env_options",
    multiple=True,
    metavar="NAME[=VALUE]",
    help=(
        "Environment variable for a stdio server. NAME alone copies it from "
        "your environment (use this for secrets)."
    ),
)
@click.option(
    "--token-env",
    default=None,
    metavar="NAME",
    help="Read the HTTP server's bearer token from this environment variable.",
)
@click.option(
    "--cwd",
    default=None,
    type=click.Path(file_okay=False),
    help="Working directory of a stdio server.",
)
@click.option(
    "--include-tool",
    "include_tools",
    multiple=True,
    help="Offer only these tools (repeatable).",
)
@click.option(
    "--exclude-tool",
    "exclude_tools",
    multiple=True,
    help="Never offer these tools (repeatable; wins over --include-tool).",
)
@click.option("--as", "alias", default=None, help="Save a template under another name.")
@click.option("--replace", is_flag=True, help="Replace a server with the same name.")
@click.option(
    "--offline",
    is_flag=True,
    help="Pin a template's tested release without asking the npm or PyPI registry.",
)
@click.option(
    "--test",
    "run_test",
    is_flag=True,
    help="Connect once after saving and list the server's tools.",
)
@click.option(
    "--list", "list_only", is_flag=True, help="List templates and configured servers."
)
@click.option("--remove", "remove", is_flag=True, help="Remove the named server.")
@click.option(
    "--update",
    "update",
    is_flag=True,
    help="Move pinned npm/PyPI packages (all servers, or NAME) to newer releases.",
)
@click.option(
    "--check", "check_only", is_flag=True, help="With --update: only show the updates."
)
@click.option("--major", is_flag=True, help="With --update: also apply major updates.")
@click.option(
    "--yes", "-y", "assume_yes", is_flag=True, help="With --update: do not ask."
)
def add(
    name: str | None,
    server_args: tuple[str, ...],
    command: str | None,
    url: str | None,
    env_options: tuple[str, ...],
    token_env: str | None,
    cwd: str | None,
    include_tools: tuple[str, ...],
    exclude_tools: tuple[str, ...],
    alias: str | None,
    replace: bool,
    offline: bool,
    run_test: bool,
    list_only: bool,
    remove: bool,
    update: bool,
    check_only: bool,
    major: bool,
    assume_yes: bool,
) -> None:
    """Add an external MCP server for every tool-using agent.

    \b
    Templates:
      alp add filesystem ~/Documents ~/Projects
      alp add fetch
      alp add brave-search            (asks for BRAVE_API_KEY)
      alp add github                  (asks for a personal access token)
    Custom servers:
      alp add tickets --command uvx -- tickets-mcp --readonly
      alp add docs --url https://mcp.example.com/mcp --token-env DOCS_TOKEN
    Manage:
      alp add --list
      alp add --update --check        (show newer package releases)
      alp add --update memory --major (also cross a major version)
      alp add filesystem --remove

    Templates pin the newest release of their package that is at least
    [tools.mcp] update_min_age_days old, in the major line the template was
    tested with (--offline pins the tested release). --update moves the
    pins of saved servers the same way; --major also crosses major versions.

    Secrets are never taken from the command line: export them and pass
    --env NAME / --token-env NAME, or answer the hidden prompt. Servers are
    saved to the file [tools.mcp] servers names (mcp-servers.json by
    default, owner-only). Restart `alp serve` to load changes there.
    """
    from alp.core.config import load_config, write_config_values

    console = Console(stderr=True)
    if (check_only or major or assume_yes) and not update:
        raise AddError("--check, --major and --yes only apply with --update.")
    if update and (list_only or remove or offline or command or url or server_args):
        raise AddError("--update takes at most a server name.")
    config = load_config()
    servers_file = _servers_file(config)

    if update:
        _update(
            console,
            config,
            servers_file,
            name,
            check_only=check_only,
            major=major,
            assume_yes=assume_yes,
        )
        return

    if list_only or name is None:
        _print_templates(console)
        _print_servers(console, servers_file, config)
        return

    if remove:
        with locked(servers_file.path):
            entries = _entries(servers_file.path)
            index = find_entry(entries, name)
            if index is None:
                raise AddError(f"No MCP server named {name!r} in {servers_file.path}.")
            removed = entry_name(entries.pop(index), index)
            write_entries(servers_file.path, entries)
        console.print(f"[green]Removed MCP server {escape(removed)}.[/green]")
        return

    template = TEMPLATES.get(name) if command is None and url is None else None
    if command is None and url is None and template is None:
        console.print(f"[red]Unknown template: {escape(name)}[/red]")
        _print_templates(console)
        sys.exit(1)
    if command and url:
        raise AddError("Use either --command or --url, not both.")

    server_name = alias or name
    from alp.mcp.specs import ServerSpecError, validate_name

    try:
        server_name = validate_name(server_name)
    except ServerSpecError as exc:
        raise AddError(f"Server name: {exc.message}") from None
    if find_entry(_entries(servers_file.path), server_name) is not None and not replace:
        raise AddError(
            f"An MCP server named {server_name!r} already exists; "
            "pass --replace to overwrite it or --as NAME to add another."
        )

    min_age_days = _min_age_days(config)
    entry = _build_entry(
        server_name,
        template,
        version_for=lambda package: _resolve_version(
            package, offline=offline, min_age_days=min_age_days, console=console
        ),
        command=command,
        url=url,
        extra_args=server_args,
        env_options=env_options,
        token_env=token_env,
        cwd=cwd,
        include_tools=include_tools,
        exclude_tools=exclude_tools,
        interactive=_interactive(),
    )

    # Re-read under the lock: another `alp add` or the server's auto-update
    # may have changed the file while a secret was being typed.
    with locked(servers_file.path):
        entries = _entries(servers_file.path)
        existing = find_entry(entries, server_name)
        if existing is not None and not replace:
            raise AddError(
                f"An MCP server named {server_name!r} already exists; "
                "pass --replace to overwrite it or --as NAME to add another."
            )
        position = existing if existing is not None else len(entries)
        spec, secrets = _validate_entry(entry, position, servers_file.config_dir)
        if existing is not None:
            entries[existing] = entry
        else:
            entries.append(entry)
        write_entries(servers_file.path, entries)
    if servers_file.needs_config_entry:
        write_config_values(
            servers_file.config_path, {"tools.mcp.servers": servers_file.path.name}
        )

    verb = "Replaced" if existing is not None else "Added"
    console.print(
        f"[green]{verb} MCP server {escape(server_name)}[/green] in {servers_file.path}"
    )
    if spec.transport == "stdio":
        program = (
            spec.args[1]
            if spec.command == "cmd" and len(spec.args) > 1
            else spec.command
        )
        if shutil.which(program) is None:
            hint = _INSTALL_HINTS.get(program, "Install it or give the full path.")
            console.print(f"[yellow]{program} was not found on PATH. {hint}[/yellow]")
    if not config.tools.mcp.enabled:
        console.print(
            "[yellow]MCP is turned off; set [tools.mcp] enabled = true "
            "to use it.[/yellow]"
        )
    console.print(
        "[dim]Every tool-using agent can use it (unless the agent sets "
        "mcp_tools = false). Restart `alp serve` if it is running.[/dim]"
    )
    if run_test and not _test(spec, secrets, console):
        sys.exit(1)


__all__ = ["TEMPLATES", "Template", "TemplatePackage", "add"]

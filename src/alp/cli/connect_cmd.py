"""``alp connect`` -- manage connections to connectors.

Every connect flow goes through the connector's own methods, the same ones the
server's ``POST /v1/connectors/{id}/connect`` calls, so the CLI validates and
stores credentials exactly like Connectors does:

- OAuth providers (Google, Microsoft, Spotify, Strava): browser consent on
  localhost.
- Email (gmail_imap, imap): ``connect_with_credentials``.
- Pasted credentials (notion, slack, granola, dropbox): ``handle_callback``.
- Folders (obsidian, whatsapp): ``set_path``, which saves the folder. When it
  replaces another folder, what ALP indexed from the old one is deleted.
- Token connectors: ``set_token``, or ``configure`` for weather.
- Local connectors (Apple apps, iMessage, iCloud Drive, Hacker News): the
  command is the opt-in. It is stored, then checked, and refused (exit 1) with
  what to fix when ALP can't read the connector.

``--disconnect`` deletes the credentials (a local connector's opt-in), then
the indexed data and sync checkpoint through
:func:`alp.connectors.purge.purge_connector_data`, the routine the server's
disconnect endpoint uses.

``--sync`` runs the sync the server's ``POST /v1/connectors/{id}/sync`` runs, in
the foreground, and exits 1 when a source fails. ``--list`` shows when each
source last synced, from the same checkpoints.

Secrets are read from a hidden prompt or, for scripts, from an environment
variable named with ``--token-env`` / ``--password-env``; they are never taken
from the command line.
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any

import click
from rich.console import Console
from rich.markup import escape
from rich.table import Table

if TYPE_CHECKING:
    from alp.connectors.oauth import OAuthProvider

# What each secret prompt asks for. Other connectors get a generic label.
_SECRET_LABELS: dict[str, str] = {
    "notion": "Notion internal integration secret (ntn_...)",
    "slack": "Slack user OAuth token (xoxp-...)",
    "granola": "Granola API key",
    "dropbox": "Dropbox access token",
    "github_notifications": "GitHub personal access token",
    "oura": "Oura personal access token",
    "weather": "OpenWeather API key",
}

# Where to create the credential, matching the Connectors setup steps.
_SETUP_HINTS: dict[str, str] = {
    "notion": "https://www.notion.so/profile/integrations",
    "slack": "https://api.slack.com/apps (install the app, copy the User OAuth Token)",
    "granola": "Granola desktop app: Settings > API",
    "dropbox": (
        "https://www.dropbox.com/developers/apps/create "
        "(Settings tab: Generated access token)"
    ),
    "gmail_imap": "https://myaccount.google.com/apppasswords",
    "github_notifications": "https://github.com/settings/tokens",
    "oura": "https://cloud.ouraring.com/personal-access-tokens",
    "weather": "https://openweathermap.org/api",
}

# Only the generic IMAP connector takes a user-chosen server: it checks the
# address against the public-network policy and pins DNS. Gmail always uses
# Google's host.
_USER_HOST_CONNECTORS = frozenset({"imap"})


@dataclass(frozen=True, slots=True)
class ConnectOptions:
    """Values given on the command line for ``alp connect <source>``."""

    path: str = ""
    email: str = ""
    host: str = ""
    port: int | None = None
    security: str = ""
    location: str = ""
    token_env: str = ""
    password_env: str = ""


_OPTION_FLAGS: dict[str, str] = {
    "path": "--path",
    "email": "--email",
    "host": "--host",
    "port": "--port",
    "security": "--security",
    "location": "--location",
    "token_env": "--token-env",
    "password_env": "--password-env",
}


def _interactive() -> bool:
    """Whether prompts can reach a person (stdin is a terminal)."""
    return sys.stdin.isatty()


def _reject_unused(source: str, options: ConnectOptions, accepted: set[str]) -> None:
    """Refuse options that the connector's connect flow does not use."""
    unused = [
        flag
        for name, flag in _OPTION_FLAGS.items()
        if name not in accepted and getattr(options, name) not in ("", None)
    ]
    if unused:
        verb = "does" if len(unused) == 1 else "do"
        raise click.UsageError(f"{', '.join(unused)} {verb} not apply to {source}.")


def _ask_value(label: str, given: str, flag: str) -> str:
    """Return the option value, or prompt for it when a person is present."""
    if given.strip():
        return given.strip()
    if not _interactive():
        raise click.UsageError(f"{label} is required: pass {flag}.")
    return click.prompt(label).strip()


def _ask_secret(label: str, env_name: str, env_flag: str) -> str:
    """Read a secret from the named environment variable or a hidden prompt."""
    if env_name:
        value = os.environ.get(env_name, "").strip()
        if not value:
            raise click.UsageError(f"{env_flag} {env_name}: the variable is not set.")
        return value
    if not _interactive():
        raise click.UsageError(
            f"{label} is required: export it and pass {env_flag} NAME."
        )
    return click.prompt(label, hide_input=True).strip()


def _connect_local(console: Console, source: str, instance: object) -> None:
    """Store the opt-in for a local connector, then check ALP can read it."""
    from alp.connectors._local_access import connect_local

    try:
        connect_local(source, instance)  # type: ignore[arg-type]
    except Exception as exc:  # noqa: BLE001
        # The problem is written for users (Full Disk Access, a missing app).
        raise click.ClickException(f"Could not connect {source}: {exc}") from None
    console.print(f"[green]{escape(source)} connected.[/green]")


def _print_hint(console: Console, source: str) -> None:
    hint = _SETUP_HINTS.get(source)
    if hint and _interactive():
        console.print(f"[dim]Get it at: {escape(hint)}[/dim]")


def _sync_checkpoints(names: list[str]) -> dict[str, dict[str, Any]]:
    """Return the saved sync checkpoint of each connector that has one."""
    from alp.connectors.pipeline import IngestionPipeline
    from alp.connectors.store import KnowledgeStore
    from alp.connectors.sync_engine import SyncEngine
    from alp.core.config import DEFAULT_CONFIG_DIR

    if not (DEFAULT_CONFIG_DIR / "sync_state.db").exists():
        return {}  # Nothing has synced; listing does not create the databases.
    with KnowledgeStore() as store:
        with SyncEngine(pipeline=IngestionPipeline(store=store)) as engine:
            found = {name: engine.get_checkpoint(name) for name in names}
    return {name: checkpoint for name, checkpoint in found.items() if checkpoint}


def _last_sync_text(checkpoint: dict[str, Any] | None) -> str:
    """When the last complete sync started, in local time."""
    if not checkpoint or not checkpoint["last_sync"]:
        return "never"
    started = datetime.fromisoformat(checkpoint["last_sync"])
    return started.astimezone().strftime("%Y-%m-%d %H:%M")


def _list_sources(registry: object) -> None:
    """Print a Rich table of registered connectors and their sync status.

    A source whose last sync failed, or could not read all of its data, is named
    below the table with the reason.
    """
    console = Console()
    items = registry.items()  # type: ignore[attr-defined]

    if not items:
        console.print("[yellow]No connectors registered.[/yellow]")
        return

    table = Table(title="Connected Sources")
    table.add_column("Source", style="cyan")
    table.add_column("Type", style="magenta")
    table.add_column("Status", style="green")
    table.add_column("Last sync")

    checkpoints = _sync_checkpoints([key for key, _ in items])
    problems: list[tuple[str, str]] = []
    local_waiting = False
    for key, connector_cls in items:
        # Try to instantiate with no args to check status (best-effort)
        try:
            instance = connector_cls()
            connected = instance.is_connected()
            status = "connected" if connected else "disconnected"
            auth_type = getattr(connector_cls, "auth_type", "unknown")
        except Exception:  # noqa: BLE001
            status = "unknown"
            auth_type = getattr(connector_cls, "auth_type", "unknown")

        last_sync = ""
        if status == "connected":
            checkpoint = checkpoints.get(key)
            # Some sources only give agents tools; they never sync.
            if getattr(connector_cls, "syncs", True):
                last_sync = _last_sync_text(checkpoint)
            if checkpoint and checkpoint["error"]:
                problems.append((key, checkpoint["error"]))
        table.add_row(key, auth_type, status, last_sync)
        local_waiting = local_waiting or (
            auth_type == "local" and status == "disconnected"
        )

    console.print(table)
    for key, error in problems:
        console.print(f"[red]Last sync of {escape(key)}: {escape(error)}[/red]")
    if local_waiting:
        console.print(
            "[dim]Local sources (Apple apps, iMessage, iCloud Drive, Hacker "
            "News) stay disconnected until you run `alp connect <source>`.[/dim]"
        )


def _sync_sources(registry: object, source: str | None) -> None:
    """Sync *source*, or every connected source when it is ``None``.

    Each source is synced on its own: one that fails is reported and the rest
    still run. Raises ``click.ClickException`` (exit 1) when a source failed, or
    when *source* is unknown, not connected or has nothing to sync.
    """
    from alp.connectors.pipeline import IngestionPipeline
    from alp.connectors.store import KnowledgeStore
    from alp.connectors.sync_engine import SyncEngine, sync_error_message
    from alp.tools.storage.embeddings import available_embedder

    console = Console()

    if source and not registry.contains(source):  # type: ignore[attr-defined]
        available = ", ".join(sorted(registry.keys()))  # type: ignore[attr-defined]
        raise click.ClickException(
            f"Unknown source: {source}. Available sources: {available}"
        )

    connected: list[tuple[str, Any]] = []
    failed: list[str] = []

    def report_failure(name: str, exc: Exception) -> None:
        failed.append(name)
        console.print(f"[red]{escape(name)}: {escape(sync_error_message(exc))}[/red]")

    for name in [source] if source else registry.keys():  # type: ignore[attr-defined]
        try:
            instance = registry.get(name)()  # type: ignore[attr-defined]
            if instance.is_connected():
                connected.append((name, instance))
        except Exception as exc:  # noqa: BLE001
            report_failure(name, exc)

    if source and not connected and not failed:
        raise click.ClickException(
            f"{source} is not connected. Run `alp connect {source}` first."
        )
    ready = [(name, c) for name, c in connected if getattr(c, "syncs", True)]
    if source and connected and not ready:
        raise click.ClickException(
            f"{source} only gives agents tools; it has nothing to sync."
        )

    if ready:
        with KnowledgeStore() as store:
            pipeline = IngestionPipeline(store=store, embedder=available_embedder())
            with SyncEngine(pipeline=pipeline) as engine:
                for name, instance in ready:
                    console.print(f"[dim]Syncing {escape(name)}...[/dim]")
                    try:
                        chunks = engine.sync(instance)
                        problem = (engine.get_checkpoint(name) or {}).get("error")
                    except Exception as exc:  # noqa: BLE001
                        report_failure(name, exc)
                        continue
                    noun = "chunk" if chunks == 1 else "chunks"
                    console.print(
                        f"[green]{escape(name)}: {chunks} new or changed {noun} "
                        "indexed[/green]"
                    )
                    if problem:  # Part of the source: one of several feeds.
                        console.print(f"[yellow]{escape(name)}: {escape(problem)}[/]")
    elif not failed:
        console.print(
            "No connected source to sync. Connect one with `alp connect <source>`.\n"
            "`alp connect --list` shows all sources."
        )

    if failed:
        raise click.ClickException(f"Sync failed for {', '.join(failed)}.")


def _disconnect_source(registry: object, source: str) -> None:
    """Disconnect *source*: delete its credentials, indexed data and checkpoint.

    Runs the purge that ``POST /v1/connectors/{id}/disconnect`` runs, so a
    source another connected connector also writes (Gmail's two connections)
    is kept. Raises ``click.ClickException`` (exit 1) for an unknown source or
    a step that fails.
    """
    from alp.connectors.purge import connector_sources, purge_connector_data

    console = Console()

    if not registry.contains(source):  # type: ignore[attr-defined]
        available = ", ".join(sorted(registry.keys()))  # type: ignore[attr-defined]
        raise click.ClickException(
            f"Unknown source: {source}. Available sources: {available}"
        )

    connector_cls = registry.get(source)  # type: ignore[attr-defined]
    try:
        instance = connector_cls()
        instance.disconnect()
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(f"Could not disconnect {source}: {exc}") from None

    try:
        purged = purge_connector_data(source, instance)
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(
            f"Disconnected {source}, but deleting its indexed data failed: {exc}"
        ) from None

    console.print(
        f"[green]Disconnected {escape(source)} and deleted its indexed data.[/green]"
    )
    kept = [s for s in connector_sources(source, instance) if s not in purged]
    if kept:
        console.print(
            f"[dim]Kept indexed {escape(', '.join(kept))} data: another connected "
            "source also uses it.[/dim]"
        )


def _accepted_options(source: str, connector_cls: type, instance: object) -> set[str]:
    """Return the options the connect flow for *source* reads."""
    from alp.connectors.oauth import get_provider_for_connector

    auth_type = getattr(connector_cls, "auth_type", "")
    if auth_type == "filesystem":
        return {"path"}
    if auth_type == "oauth":
        if get_provider_for_connector(source) is not None:
            return set()
        if hasattr(instance, "connect_with_credentials"):
            accepted = {"email", "password_env"}
            if source in _USER_HOST_CONNECTORS:
                accepted |= {"host", "port", "security"}
            return accepted
        return {"token_env"}
    if auth_type == "token":
        return {"token_env", "location"} if source == "weather" else {"token_env"}
    return set()


def _connect_filesystem(
    console: Console, connector_cls: type, source: str, path: str
) -> None:
    """Validate the folder with ``set_path``, which also saves it owner-only.

    A folder that replaces another one starts clean: the indexed content and
    the sync checkpoint of the old folder are deleted, as the server does.
    """
    from alp.connectors._folder_settings import folder_settings_path, load_folder
    from alp.connectors.purge import purge_connector_data

    if not path:
        raise click.UsageError(
            f"{source} requires a --path argument (e.g. --path ~/vault)."
        )
    try:
        instance = connector_cls()
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(f"Failed to create {source} connector: {exc}")
    if not hasattr(instance, "set_path"):
        raise click.ClickException(f"{source} cannot be connected from the CLI.")
    settings_path = folder_settings_path(source)
    old_folder = load_folder(settings_path)
    try:
        instance.set_path(path)
    except (ValueError, OSError) as exc:
        # set_path raises ValueError with a message written for the user.
        raise click.ClickException(f"Could not connect {source}: {exc}") from None
    console.print(f"[green]{escape(source)} connected at path: {escape(path)}[/green]")
    if not old_folder or load_folder(settings_path) == old_folder:
        return
    try:
        purge_connector_data(source, instance)
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(
            f"Deleting what was indexed from {old_folder} failed: {exc}. Run "
            f"`alp connect --disconnect {source}`, then connect it again."
        ) from None
    console.print(f"[dim]Deleted what was indexed from {escape(old_folder)}.[/dim]")


def _connect_oauth_provider(
    console: Console, source: str, provider: OAuthProvider
) -> None:
    """Run the browser consent flow for a connector with an OAuth provider."""
    from alp.connectors import oauth

    creds = oauth.get_client_credentials(provider)
    client_id, client_secret = creds if creds else ("", "")

    if not client_id or not client_secret:
        prefix = f"ALP_{provider.name.upper()}"
        if not _interactive():
            raise click.UsageError(
                f"No {provider.display_name} OAuth client is stored: set "
                f"{prefix}_CLIENT_ID and {prefix}_CLIENT_SECRET, or run "
                "`alp connect` in a terminal."
            )
        console.print(f"[cyan]First-time setup for {escape(source)}.[/cyan]")
        console.print(
            f"[yellow]Create an OAuth app at: {escape(provider.setup_url)}[/yellow]"
        )
        console.print(f"[dim]{escape(provider.setup_hint)}[/dim]")
        client_id = click.prompt("Client ID").strip()
        client_secret = click.prompt("Client Secret", hide_input=True).strip()
        oauth.save_client_credentials(provider, client_id, client_secret)

    oauth.run_connector_oauth(source, client_id, client_secret)


def _connect_email(
    console: Console, source: str, instance: object, options: ConnectOptions
) -> None:
    """Email address and app password, validated by an IMAP login."""
    _print_hint(console, source)
    email = _ask_value("Email address", options.email, "--email")
    password = _ask_secret("App password", options.password_env, "--password-env")
    connection: dict[str, object] = {}
    if source in _USER_HOST_CONNECTORS:
        if _interactive() and not options.host:
            console.print(
                "[dim]The server is detected for common providers; pass --host, "
                "--port and --security for others.[/dim]"
            )
        connection = {
            "imap_host": options.host,
            "imap_port": options.port,
            "imap_security": options.security,
        }
    instance.connect_with_credentials(email, password, **connection)  # type: ignore[attr-defined]


def _connect_pasted_credential(
    console: Console, source: str, instance: object, options: ConnectOptions
) -> None:
    """A token or API key the connector checks and stores in handle_callback."""
    _print_hint(console, source)
    label = _SECRET_LABELS.get(source, f"{source} token")
    token = _ask_secret(label, options.token_env, "--token-env")
    instance.handle_callback(token)  # type: ignore[attr-defined]


def _connect_token(
    console: Console, source: str, instance: object, options: ConnectOptions
) -> None:
    """Token connectors: ``configure`` for weather, ``set_token`` otherwise."""
    _print_hint(console, source)
    label = _SECRET_LABELS.get(source, f"{source} personal access token")
    if source == "weather":
        api_key = _ask_secret(label, options.token_env, "--token-env")
        location = _ask_value(
            "Location (e.g. San Francisco,CA,US)", options.location, "--location"
        )
        instance.configure(api_key=api_key, location=location)  # type: ignore[attr-defined]
        return
    if not hasattr(instance, "set_token"):
        raise click.ClickException(f"{source} cannot be connected from the CLI.")
    token = _ask_secret(label, options.token_env, "--token-env")
    instance.set_token(token)  # type: ignore[attr-defined]


def _connect_source(
    registry: object, source: str, options: ConnectOptions | None = None
) -> None:
    """Connect *source* with the flow its auth type needs.

    Raises ``click.UsageError`` for missing or inapplicable input and
    ``click.ClickException`` when the connector refuses the credentials, so a
    failed connect exits with a non-zero status.
    """
    console = Console()
    options = options or ConnectOptions()

    if not registry.contains(source):  # type: ignore[attr-defined]
        available = ", ".join(sorted(registry.keys()))  # type: ignore[attr-defined]
        raise click.ClickException(
            f"Unknown source: {source}. Available sources: {available}"
        )

    connector_cls = registry.get(source)  # type: ignore[attr-defined]
    auth_type = getattr(connector_cls, "auth_type", "")

    if auth_type == "filesystem":
        _reject_unused(source, options, {"path"})
        _connect_filesystem(console, connector_cls, source, options.path)
        return

    try:
        instance = connector_cls()
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(f"Failed to create {source} connector: {exc}")
    _reject_unused(source, options, _accepted_options(source, connector_cls, instance))

    if auth_type not in ("oauth", "token"):
        if auth_type == "local" and source != "news_rss":
            _connect_local(console, source, instance)
            return
        # RSS: its saved feed list is its opt-in; feeds are set in Connectors.
        status = "connected" if instance.is_connected() else "disconnected"
        console.print(f"{escape(source)} status: {status}")
        return

    if instance.is_connected():
        console.print(f"[green]{escape(source)} is already connected.[/green]")
        console.print(
            "[dim]To replace its credentials, run "
            f"`alp connect --disconnect {escape(source)}` first.[/dim]"
        )
        return

    from alp.connectors.oauth import get_provider_for_connector

    provider = get_provider_for_connector(source)
    try:
        if auth_type == "token":
            _connect_token(console, source, instance, options)
        elif provider is not None:
            _connect_oauth_provider(console, source, provider)
        elif hasattr(instance, "connect_with_credentials"):
            _connect_email(console, source, instance, options)
        else:
            _connect_pasted_credential(console, source, instance, options)
    except click.ClickException:
        raise
    except Exception as exc:  # noqa: BLE001
        # Connector errors are written for users and carry no secrets (the
        # Connectors API returns the same text).
        raise click.ClickException(f"Could not connect {source}: {exc}") from None

    console.print(f"[green]{escape(source)} connected.[/green]")


@click.command()
@click.argument("source", required=False)
@click.option(
    "--list",
    "list_sources",
    is_flag=True,
    help="List all sources: whether each is connected and when it last synced.",
)
@click.option(
    "--sync",
    "trigger_sync",
    is_flag=True,
    help="Sync SOURCE, or every connected source when none is given.",
)
@click.option(
    "--disconnect",
    "disconnect_source",
    default="",
    help="Disconnect a source and delete what ALP indexed from it.",
)
@click.option(
    "--path",
    default="",
    help=(
        "Folder for obsidian (the vault) or whatsapp (chat exports); "
        "absolute or starting with ~."
    ),
)
@click.option(
    "--email",
    default="",
    help="Email address for gmail_imap and imap.",
)
@click.option(
    "--host",
    default="",
    help="IMAP server for imap (detected for common providers).",
)
@click.option(
    "--port",
    type=click.IntRange(1, 65535),
    default=None,
    help="IMAP port for imap (default 993 for TLS, 143 for STARTTLS).",
)
@click.option(
    "--security",
    type=click.Choice(["tls", "starttls"]),
    default=None,
    help="IMAP connection security for imap (default tls).",
)
@click.option(
    "--location",
    default="",
    help='Weather location, e.g. "San Francisco,CA,US".',
)
@click.option(
    "--token-env",
    default="",
    metavar="NAME",
    help="Read the token or API key from this environment variable.",
)
@click.option(
    "--password-env",
    default="",
    metavar="NAME",
    help="Read the app password from this environment variable.",
)
@click.pass_context
def connect(
    ctx: click.Context,
    source: str | None,
    list_sources: bool,
    trigger_sync: bool,
    disconnect_source: str,
    path: str,
    email: str,
    host: str,
    port: int | None,
    security: str | None,
    location: str,
    token_env: str,
    password_env: str,
) -> None:
    """Manage connections to connectors (Gmail, Obsidian, etc.).

    \b
    Examples:
      alp connect gdrive                 (browser sign-in; one flow for Google)
      alp connect outlook                (browser sign-in with Microsoft)
      alp connect notion                 (asks for the integration secret)
      alp connect gmail_imap --email you@gmail.com
      alp connect imap --email me@example.com --host imap.example.com
      alp connect weather --location "Berlin,DE" --token-env OPENWEATHER_KEY
      alp connect obsidian --path ~/vault
      alp connect whatsapp --path ~/WhatsApp-exports
      alp connect apple_notes            (a Mac app: no credential)
      alp connect --sync                 (syncs every connected source)
      alp connect gmail_imap --sync      (syncs one source)

    Secrets are never taken from the command line: answer the hidden prompt,
    or export them and pass --token-env NAME / --password-env NAME.
    """
    # Lazy imports to avoid top-level side effects
    import alp.connectors  # noqa: F401 — registers all connectors
    from alp.core.registry import ConnectorRegistry

    options = ConnectOptions(
        path=path,
        email=email,
        host=host,
        port=port,
        security=security or "",
        location=location,
        token_env=token_env,
        password_env=password_env,
    )

    if list_sources:
        _list_sources(ConnectorRegistry)
        return

    if trigger_sync:
        # Connecting and syncing are two commands: a path given here would
        # otherwise be ignored and the old folder synced.
        _reject_unused("--sync", options, set())
        _sync_sources(ConnectorRegistry, source)
        return

    if disconnect_source:
        _disconnect_source(ConnectorRegistry, disconnect_source)
        return

    if source:
        _connect_source(ConnectorRegistry, source, options)
        return

    # No arguments — show help
    click.echo(ctx.get_help())

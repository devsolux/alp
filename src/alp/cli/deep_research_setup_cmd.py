"""``alp deep-research-setup`` — auto-detect local sources, ingest, and chat.

Walks the user through connecting local connectors (Apple Notes, iMessage,
Obsidian), ingesting them into a shared KnowledgeStore, and launching an
interactive Deep Research chat session with Qwen3.5 via Ollama.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import click
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from alp.connectors.oauth import stored_token
from alp.connectors.pipeline import IngestionPipeline
from alp.connectors.store import KnowledgeStore
from alp.connectors.sync_engine import SyncEngine
from alp.core.config import DEFAULT_CONFIG_DIR
from alp.tools.storage.embeddings import available_embedder, embedder_from_config

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_DEFAULT_NOTES_DB = (
    Path.home()
    / "Library"
    / "Group Containers"
    / "group.com.apple.notes"
    / "NoteStore.sqlite"
)

_DEFAULT_IMESSAGE_DB = Path.home() / "Library" / "Messages" / "chat.db"

_OLLAMA_MODEL = "qwen3.5:4b"

# ---------------------------------------------------------------------------
# Detection
# ---------------------------------------------------------------------------


def detect_local_sources(
    *,
    notes_db_path: Path | None = None,
    imessage_db_path: Path | None = None,
    obsidian_vault_path: Path | None = None,
) -> list[dict[str, Any]]:
    """Return a list of available local sources with their config.

    Each entry is a dict with keys: ``connector_id``, ``display_name``,
    ``config`` (kwargs for the connector constructor).
    """
    sources: list[dict[str, Any]] = []

    notes_path = notes_db_path or _DEFAULT_NOTES_DB
    if notes_path.exists():
        sources.append(
            {
                "connector_id": "apple_notes",
                "display_name": "Apple Notes",
                "config": {"db_path": str(notes_path)},
            }
        )

    imessage_path = imessage_db_path or _DEFAULT_IMESSAGE_DB
    if imessage_path.exists():
        sources.append(
            {
                "connector_id": "imessage",
                "display_name": "iMessage",
                "config": {"db_path": str(imessage_path)},
            }
        )

    if obsidian_vault_path and obsidian_vault_path.is_dir():
        sources.append(
            {
                "connector_id": "obsidian",
                "display_name": "Obsidian / Markdown",
                "config": {"vault_path": str(obsidian_vault_path)},
            }
        )

    return sources


# ---------------------------------------------------------------------------
# Token-based source detection
# ---------------------------------------------------------------------------

_TOKEN_SOURCES = [
    {
        "connector_id": "gmail_imap",
        "display_name": "Gmail (IMAP)",
        "creds_file": "gmail_imap.json",
        "secret_label": "Gmail app password",
        "asks_email": True,
    },
    {
        # Signs in through the browser (Microsoft OAuth), so it is detected
        # here but connected with ``alp connect outlook``.
        "connector_id": "outlook",
        "display_name": "Outlook / Microsoft 365",
        "creds_file": "outlook.json",
        "sign_in": "alp connect outlook",
    },
    {
        "connector_id": "slack",
        "display_name": "Slack",
        # Slack connectors read with a user token; bot tokens are refused.
        "creds_file": "slack.json",
        "secret_label": "Slack user token (xoxp-...)",
    },
    {
        "connector_id": "notion",
        "display_name": "Notion",
        "creds_file": "notion.json",
        "secret_label": "Notion integration token (ntn_...)",
    },
    {
        "connector_id": "granola",
        "display_name": "Granola",
        "creds_file": "granola.json",
        "secret_label": "Granola API key (grn_...)",
    },
]


def detect_token_sources(
    *,
    connectors_dir: Path | None = None,
) -> list[dict[str, Any]]:
    """Return token-based sources that already have valid credentials."""
    cdir = connectors_dir or (DEFAULT_CONFIG_DIR / "connectors")
    sources: list[dict[str, Any]] = []

    for ts in _TOKEN_SOURCES:
        creds_file = cdir / ts["creds_file"]
        if not creds_file.exists():
            continue
        try:
            data = json.loads(creds_file.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        if not data or not any(v for v in data.values() if v):
            continue
        if "sign_in" in ts and not stored_token(str(creds_file)):
            # App registration saved, but the sign-in never finished.
            continue
        sources.append(
            {
                "connector_id": ts["connector_id"],
                "display_name": ts["display_name"],
                "config": {},
            }
        )

    return sources


def _prompt_credential(source: dict[str, Any]) -> str:
    """Ask for *source*'s credential without echoing the secret part.

    Mail sources ask for the address first (shown) and return the
    ``email:app_password`` form their ``handle_callback`` expects.
    """
    email = click.prompt("Email address").strip() if source.get("asks_email") else ""
    secret = click.prompt(
        f"Paste your {source['secret_label']}", hide_input=True
    ).strip()
    return f"{email}:{secret}" if email else secret


def _prompt_connect_sources(console: Console) -> list[dict[str, Any]]:
    """Interactively prompt the user to connect token-based sources."""
    connected: list[dict[str, Any]] = []
    cdir = DEFAULT_CONFIG_DIR / "connectors"
    cdir.mkdir(parents=True, exist_ok=True)

    for ts in _TOKEN_SOURCES:
        if "sign_in" in ts and not stored_token(str(cdir / ts["creds_file"])):
            console.print(
                f"[dim]{escape(ts['display_name'])} signs in through the browser: "
                f"run `{escape(ts['sign_in'])}`.[/dim]"
            )

    while True:
        unconnected = [
            ts
            for ts in _TOKEN_SOURCES
            if "sign_in" not in ts and not (cdir / ts["creds_file"]).exists()
        ]
        if not unconnected:
            console.print("[dim]All token sources already connected.[/dim]")
            break

        if not click.confirm("Connect additional sources?", default=False):
            break

        names = [ts["connector_id"] for ts in unconnected]
        labels = [f"{ts['display_name']} ({ts['connector_id']})" for ts in unconnected]
        console.print("Available:")
        for label in labels:
            console.print(f"  {label}")

        choice = click.prompt(
            "Which source?",
            type=click.Choice(names, case_sensitive=False),
        )

        ts = next(t for t in unconnected if t["connector_id"] == choice)
        credential = _prompt_credential(ts)

        connector = _instantiate_connector(choice, {})
        try:
            connector.handle_callback(credential)
        except Exception as exc:  # noqa: BLE001 - report it and offer the list again
            message = str(exc).replace(credential, "***") if credential else str(exc)
            console.print(
                f"  [red]{escape(ts['display_name'])} is not connected: "
                f"{escape(message)}[/red]"
            )
            continue
        console.print(f"  [green]{escape(ts['display_name'])}: connected![/green]")

        connected.append(
            {
                "connector_id": choice,
                "display_name": ts["display_name"],
                "config": {},
            }
        )

    return connected


# ---------------------------------------------------------------------------
# Ingestion
# ---------------------------------------------------------------------------


def _instantiate_connector(connector_id: str, config: dict[str, Any]) -> Any:
    """Lazily import and instantiate a connector by ID."""
    if connector_id == "apple_notes":
        from alp.connectors.apple_notes import AppleNotesConnector

        return AppleNotesConnector(db_path=config.get("db_path", ""))
    elif connector_id == "imessage":
        from alp.connectors.imessage import IMessageConnector

        return IMessageConnector(db_path=config.get("db_path", ""))
    elif connector_id == "obsidian":
        from alp.connectors.obsidian import ObsidianConnector

        return ObsidianConnector(vault_path=config.get("vault_path", ""))
    elif connector_id == "gmail_imap":
        from alp.connectors.gmail_imap import GmailIMAPConnector

        return GmailIMAPConnector()
    elif connector_id == "outlook":
        from alp.connectors.outlook import OutlookConnector

        return OutlookConnector()
    elif connector_id == "slack":
        from alp.connectors.slack_connector import SlackConnector

        return SlackConnector()
    elif connector_id == "notion":
        from alp.connectors.notion import NotionConnector

        return NotionConnector()
    elif connector_id == "granola":
        from alp.connectors.granola import GranolaConnector

        return GranolaConnector()
    else:
        msg = f"Unknown connector: {connector_id}"
        raise ValueError(msg)


def ingest_sources(
    sources: list[dict[str, Any]],
    store: KnowledgeStore,
    *,
    state_db: str = "",
) -> int:
    """Connect and ingest all sources into the KnowledgeStore.

    Parameters
    ----------
    state_db:
        Path for the SyncEngine checkpoint database.  Defaults to
        ``~/.alp/sync_state.db`` when empty.

    Returns
    -------
    int
        Total chunks indexed across all sources.
    """
    pipeline = IngestionPipeline(store, embedder=available_embedder())
    engine = SyncEngine(pipeline, state_db=state_db)
    total = 0
    for src in sources:
        connector = _instantiate_connector(src["connector_id"], src["config"])
        chunks = engine.sync(connector)
        total += chunks
    return total


# ---------------------------------------------------------------------------
# Chat launch
# ---------------------------------------------------------------------------


def _launch_chat(store: KnowledgeStore, console: Console) -> None:
    """Start an interactive Deep Research chat session."""
    from alp.agents.deep_research import DeepResearchAgent
    from alp.connectors.retriever import TwoStageRetriever
    from alp.core.config import load_config
    from alp.core.events import EventBus
    from alp.engine.ollama import OllamaEngine
    from alp.security import setup_security
    from alp.tools.knowledge_search import KnowledgeSearchTool
    from alp.tools.knowledge_sql import KnowledgeSQLTool
    from alp.tools.scan_chunks import ScanChunksTool
    from alp.tools.think import ThinkTool

    console.print("\n[bold]Setting up Deep Research agent...[/bold]")

    # Engine
    config = load_config()
    bus = EventBus(record_history=False)
    security = setup_security(config, OllamaEngine(), bus)
    engine = security.engine
    if not engine.health():
        console.print(
            "[red]Ollama is not running.[/red] Start it with: [bold]ollama serve[/bold]"
        )
        return

    models = engine.list_models()
    if _OLLAMA_MODEL not in models and f"{_OLLAMA_MODEL}:latest" not in models:
        base_name = _OLLAMA_MODEL.split(":")[0]
        matching = [m for m in models if m.startswith(base_name)]
        if not matching:
            console.print(
                f"[yellow]Model {_OLLAMA_MODEL} not found.[/yellow] "
                f"Pull it with: [bold]ollama pull {_OLLAMA_MODEL}[/bold]"
            )
            return

    # Tools
    retriever = TwoStageRetriever(store)
    tools = [
        KnowledgeSearchTool(retriever=retriever),
        KnowledgeSQLTool(store=store),
        ScanChunksTool(store=store, engine=engine, model=_OLLAMA_MODEL),
        ThinkTool(),
    ]

    # Agent
    agent = DeepResearchAgent(
        engine=engine,
        model=_OLLAMA_MODEL,
        tools=tools,
        bus=bus,
        capability_policy=security.capability_policy,
        rate_limiter=security.rate_limiter,
        agent_id="cli:deep-research",
    )

    console.print(
        f"[green]Ready![/green] Using [bold]{_OLLAMA_MODEL}[/bold] via Ollama.\n"
        "Tools: knowledge_search, knowledge_sql, scan_chunks, think\n"
        "Type your research question. Type [bold]/quit[/bold] to exit.\n"
    )

    # REPL
    while True:
        try:
            query = console.input("[bold blue]research>[/bold blue] ").strip()
        except (EOFError, KeyboardInterrupt):
            break

        if not query:
            continue
        if query.lower() in ("/quit", "/exit", "quit", "exit"):
            break

        try:
            from alp.cli._approvals import cli_run
            from alp.core.run_context import use_run

            with use_run(cli_run(console=console, agent_id="cli:deep-research")):
                result = agent.run(query)
            console.print(f"\n{result.content}\n")
            if result.metadata and result.metadata.get("sources"):
                console.print("[dim]Sources:[/dim]")
                for s in result.metadata["sources"]:
                    console.print(f"  [dim]- {s}[/dim]")
                console.print()
        except Exception as exc:  # noqa: BLE001
            console.print(f"[red]Error: {exc}[/red]\n")


# ---------------------------------------------------------------------------
# CLI command
# ---------------------------------------------------------------------------


@click.command("deep-research-setup")
@click.option(
    "--obsidian-vault",
    type=click.Path(exists=True, file_okay=False),
    default=None,
    help="Path to an Obsidian vault directory.",
)
@click.option("--skip-chat", is_flag=True, help="Ingest only, don't launch chat.")
def deep_research_setup(obsidian_vault: str | None, skip_chat: bool) -> None:
    """Auto-detect local connectors, ingest, and launch Deep Research chat."""
    console = Console()
    console.print("\n[bold]Deep Research Setup[/bold]\n")

    # 1. Detect local sources
    vault_path = Path(obsidian_vault) if obsidian_vault else None
    local_sources = detect_local_sources(obsidian_vault_path=vault_path)

    # 2. Detect already-connected token sources
    token_sources = detect_token_sources()

    all_sources = local_sources + token_sources

    # 3. Show what we found
    if all_sources:
        table = Table(title="Detected Sources")
        table.add_column("Source", style="bold")
        table.add_column("Type", style="dim")
        table.add_column("Status", style="green")
        for src in local_sources:
            table.add_row(src["display_name"], "local", "ready")
        for src in token_sources:
            table.add_row(src["display_name"], "token", "connected")
        console.print(table)
        console.print()

    # 4. Offer to connect new token sources
    newly_connected = _prompt_connect_sources(console)
    all_sources.extend(newly_connected)

    if not all_sources:
        console.print(
            "[yellow]No connectors detected or connected.[/yellow]\n"
            "On macOS, ensure Full Disk Access is granted in "
            "System Settings > Privacy & Security."
        )
        sys.exit(1)

    # 5. Confirm and ingest
    if not click.confirm("Ingest these sources?", default=True):
        sys.exit(0)

    db_path = DEFAULT_CONFIG_DIR / "knowledge.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    store = KnowledgeStore(str(db_path))

    embedder = available_embedder()
    if embedder is None:
        wanted = embedder_from_config().model
        console.print(
            "[yellow]No embedding model reachable — indexing keyword-only "
            f"(BM25). Run `ollama pull {wanted}` and re-run to enable "
            "hybrid search.[/yellow]"
        )

    console.print("\n[bold]Ingesting...[/bold]")
    for src in all_sources:
        try:
            connector = _instantiate_connector(
                src["connector_id"],
                src["config"],
            )
            if getattr(connector, "auth_type", "") == "local":
                # Agreeing to ingest is the opt-in a Mac app needs; it also
                # turns the connector on in the app and for agents. A refusal
                # (Full Disk Access) is printed below with its reason.
                from alp.connectors._local_access import connect_local

                connect_local(src["connector_id"], connector)
            pipeline = IngestionPipeline(store, embedder=embedder)
            engine = SyncEngine(pipeline)
            chunks = engine.sync(connector)
            console.print(f"  {src['display_name']}: [green]{chunks} chunks[/green]")
        except Exception as exc:  # noqa: BLE001
            console.print(f"  {src['display_name']}: [red]error: {exc}[/red]")

    total = store.count()
    console.print(
        f"\n[bold green]Done![/bold green] {total} total chunks in {db_path}\n"
    )

    # 6. Chat
    if skip_chat:
        return

    _launch_chat(store, console)

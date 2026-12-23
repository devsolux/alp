"""``alp channels`` — manage messaging channels for the agent."""

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

import click
from rich.console import Console
from rich.table import Table

# How long a background daemon may take to load the agent and start polling.
_START_TIMEOUT_SECONDS = 60.0


def _start_background_daemon(chat_identifier: str, log_path: Path) -> int:
    """Start the iMessage daemon as its own process and return its PID.

    The child runs this command in the foreground. Raises
    :class:`click.ClickException` unless it is polling before the timeout.
    """
    from alp.channels.imessage_daemon import is_running

    log_path.parent.mkdir(parents=True, exist_ok=True)
    with open(log_path, "ab") as log_file:
        proc = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "alp.cli",
                "channels",
                "imessage-start",
                chat_identifier,
                "--foreground",
            ],
            stdin=subprocess.DEVNULL,
            stdout=log_file,
            stderr=log_file,
            start_new_session=True,
        )
    deadline = time.monotonic() + _START_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise click.ClickException(
                f"The iMessage daemon stopped during startup "
                f"(exit code {proc.returncode}). Log: {log_path}"
            )
        if is_running():
            return proc.pid
        time.sleep(0.2)
    proc.terminate()
    raise click.ClickException(
        f"The iMessage daemon did not start within "
        f"{_START_TIMEOUT_SECONDS:.0f} seconds. Log: {log_path}"
    )


@click.group("channels")
def channels() -> None:
    """Manage messaging channels (iMessage/SMS via SendBlue, Slack)."""


@channels.command("status")
def channels_status() -> None:
    """Show status of all configured channels."""
    from alp.channels.imessage_daemon import is_running

    console = Console()
    table = Table(title="Channel Status")
    table.add_column("Channel", style="bold")
    table.add_column("Status")
    table.add_column("Details", style="dim")

    if is_running():
        table.add_row(
            "iMessage",
            "[green]running[/green]",
            "Polling chat.db",
        )
    else:
        table.add_row(
            "iMessage",
            "[dim]stopped[/dim]",
            "alp channels imessage-start <contact>",
        )

    console.print(table)


@channels.command("imessage-start")
@click.argument("chat_identifier")
@click.option(
    "--background/--foreground",
    default=True,
    help="Run in background.",
)
def imessage_start(
    chat_identifier: str,
    background: bool,
) -> None:
    """Start the iMessage daemon for CHAT_IDENTIFIER.

    CHAT_IDENTIFIER is the phone number or email to monitor.
    """
    from alp.channels.imessage_daemon import (
        imessage_recipient,
        is_running,
        run_daemon,
    )
    from alp.core.paths import get_config_dir

    console = Console()

    if not imessage_recipient(chat_identifier):
        raise click.BadParameter(
            "must be a phone number or an email address",
            param_hint="CHAT_IDENTIFIER",
        )
    if is_running():
        console.print("[yellow]iMessage daemon already running.[/yellow]")
        return

    if background:
        log_path = get_config_dir() / "imessage-agent.log"
        pid = _start_background_daemon(chat_identifier, log_path)
        console.print(
            f"[green]iMessage daemon started[/green] "
            f"(PID {pid})\n"
            f"Monitoring: {chat_identifier}\n"
            f"Log: {log_path}\n"
            "Text this contact from your iPhone "
            "to chat with the agent."
        )
    else:
        console.print(
            f"[green]Starting iMessage daemon[/green] — monitoring {chat_identifier}"
        )
        console.print("Press Ctrl+C to stop.\n")

        from alp.agents.deep_research import (
            DeepResearchAgent,
        )
        from alp.connectors.retriever import (
            TwoStageRetriever,
        )
        from alp.connectors.store import KnowledgeStore
        from alp.core.config import load_config
        from alp.core.events import EventBus
        from alp.engine.ollama import OllamaEngine
        from alp.security import setup_security
        from alp.tools.knowledge_search import (
            KnowledgeSearchTool,
        )
        from alp.tools.knowledge_sql import (
            KnowledgeSQLTool,
        )
        from alp.tools.scan_chunks import ScanChunksTool
        from alp.tools.think import ThinkTool

        config = load_config()
        bus = EventBus(record_history=False)
        security = setup_security(config, OllamaEngine(), bus)
        engine = security.engine
        store = KnowledgeStore()
        retriever = TwoStageRetriever(store)
        tools = [
            KnowledgeSearchTool(retriever=retriever),
            KnowledgeSQLTool(store=store),
            ScanChunksTool(
                store=store,
                engine=engine,
                model="qwen3.5:4b",
            ),
            ThinkTool(),
        ]
        agent = DeepResearchAgent(
            engine=engine,
            model="qwen3.5:4b",
            tools=tools,
            bus=bus,
            capability_policy=security.capability_policy,
            rate_limiter=security.rate_limiter,
            agent_id="channel:imessage",
        )

        def handler(text: str) -> str:
            result = agent.run(text)
            return result.content or "No results found."

        try:
            run_daemon(
                chat_identifier=chat_identifier,
                handler=handler,
            )
        except RuntimeError as exc:
            raise click.ClickException(str(exc)) from exc


@channels.command("imessage-stop")
def imessage_stop() -> None:
    """Stop the iMessage daemon."""
    from alp.channels.imessage_daemon import stop_daemon

    console = Console()
    if stop_daemon():
        console.print("[green]iMessage daemon stopped.[/green]")
    else:
        console.print("[dim]iMessage daemon is not running.[/dim]")

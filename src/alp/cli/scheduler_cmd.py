"""``alp scheduler`` -- task scheduling commands."""

from __future__ import annotations

import signal
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime

import click
from rich.console import Console
from rich.table import Table


def _get_store() -> SchedulerStore:  # noqa: F821
    """Open the task database of the user's config."""
    from alp.scheduler.store import open_configured_store

    return open_configured_store()


def _get_scheduler(store: SchedulerStore) -> TaskScheduler:  # noqa: F821
    """Build a TaskScheduler from a store."""
    from alp.scheduler.scheduler import TaskScheduler

    return TaskScheduler(store)


@contextmanager
def _task_errors() -> Iterator[None]:
    """Report an unknown task ID or an unusable schedule and exit 1."""
    try:
        yield
    except (KeyError, ValueError) as exc:
        raise click.ClickException(str(exc.args[0] if exc.args else exc)) from exc


@click.group()
def scheduler() -> None:
    """Manage scheduled tasks."""


@scheduler.command("create")
@click.argument("prompt")
@click.option(
    "--type",
    "schedule_type",
    required=True,
    type=click.Choice(["cron", "interval", "once"]),
    help="Schedule type.",
)
@click.option(
    "--value",
    "schedule_value",
    required=True,
    help="Schedule value (cron expr, seconds, or ISO datetime).",
)
@click.option("--agent", default="simple", help="Agent to use for execution.")
@click.option("--tools", default="", help="Comma-separated tool names.")
def scheduler_create(
    prompt: str,
    schedule_type: str,
    schedule_value: str,
    agent: str,
    tools: str,
) -> None:
    """Create a new scheduled task."""
    console = Console()
    store = _get_store()
    try:
        sched = _get_scheduler(store)
        try:
            task = sched.create_task(
                prompt=prompt,
                schedule_type=schedule_type,
                schedule_value=schedule_value,
                agent=agent,
                tools=tools,
            )
        except ValueError as exc:
            raise click.BadParameter(str(exc), param_hint="--value") from exc
        console.print(f"[green]Created task {task.id}[/green]")
        console.print(f"  Type: {task.schedule_type}")
        console.print(f"  Value: {task.schedule_value}")
        console.print(f"  Next run: {task.next_run or 'N/A'}")
        console.print(f"  Agent: {task.agent}")
        if task.tools:
            console.print(f"  Tools: {task.tools}")
    finally:
        store.close()


@scheduler.command("list")
@click.option(
    "--status",
    default=None,
    type=click.Choice(["active", "paused", "completed", "cancelled", "failed"]),
    help="Filter by status.",
)
def scheduler_list(status: str | None) -> None:
    """List scheduled tasks."""
    console = Console()
    store = _get_store()
    try:
        sched = _get_scheduler(store)
        tasks = sched.list_tasks(status=status)

        if not tasks:
            console.print("[dim]No scheduled tasks found.[/dim]")
            return

        table = Table(title="Scheduled Tasks")
        table.add_column("ID", style="cyan")
        table.add_column("Prompt", max_width=40)
        table.add_column("Type", style="blue")
        table.add_column("Status", style="green")
        table.add_column("Next Run")
        table.add_column("Agent")

        for t in tasks:
            prompt_short = t.prompt[:37] + "..." if len(t.prompt) > 40 else t.prompt
            status_style = {
                "active": "green",
                "paused": "yellow",
                "completed": "dim",
                "cancelled": "red",
                "failed": "red",
            }.get(t.status, "white")
            table.add_row(
                t.id,
                prompt_short,
                t.schedule_type,
                f"[{status_style}]{t.status}[/{status_style}]",
                t.next_run or "N/A",
                t.agent,
            )
        console.print(table)
    finally:
        store.close()


@scheduler.command("pause")
@click.argument("task_id")
def scheduler_pause(task_id: str) -> None:
    """Pause a scheduled task."""
    console = Console()
    store = _get_store()
    try:
        with _task_errors():
            _get_scheduler(store).pause_task(task_id)
        console.print(f"[yellow]Task {task_id} paused[/yellow]")
    finally:
        store.close()


@scheduler.command("resume")
@click.argument("task_id")
def scheduler_resume(task_id: str) -> None:
    """Resume a paused task, or run a finished one-time task again."""
    console = Console()
    store = _get_store()
    try:
        with _task_errors():
            _get_scheduler(store).resume_task(task_id)
        console.print(f"[green]Task {task_id} resumed[/green]")
    finally:
        store.close()


@scheduler.command("cancel")
@click.argument("task_id")
def scheduler_cancel(task_id: str) -> None:
    """Cancel a scheduled task."""
    console = Console()
    store = _get_store()
    try:
        with _task_errors():
            _get_scheduler(store).cancel_task(task_id)
        console.print(f"[red]Task {task_id} cancelled[/red]")
    finally:
        store.close()


@scheduler.command("logs")
@click.argument("task_id")
@click.option("-n", "--limit", default=10, type=int, help="Number of logs to show.")
def scheduler_logs(task_id: str, limit: int) -> None:
    """Show run logs for a scheduled task."""
    console = Console()
    store = _get_store()
    try:
        logs = store.get_run_logs(task_id, limit=limit)
        if not logs:
            console.print(f"[dim]No run logs for task {task_id}[/dim]")
            return

        table = Table(title=f"Run Logs for {task_id}")
        table.add_column("ID", justify="right")
        table.add_column("Started")
        table.add_column("Finished")
        table.add_column("Success")
        table.add_column("Result", max_width=40)
        table.add_column("Error", max_width=30)

        for log in logs:
            success_str = "[green]yes[/green]" if log["success"] else "[red]no[/red]"
            if not log["finished_at"]:
                success_str = "[dim]unfinished[/dim]"
            result_text = log["result"]
            result_short = (
                (result_text[:37] + "...") if len(result_text) > 40 else result_text
            )
            table.add_row(
                str(log["id"]),
                log["started_at"],
                log.get("finished_at") or "N/A",
                success_str,
                result_short,
                log.get("error", ""),
            )
        console.print(table)
    finally:
        store.close()


@scheduler.command("run-task")
@click.argument("agent_name")
@click.option(
    "--dry-run",
    is_flag=True,
    default=False,
    help="Print what would run without executing.",
)
def scheduler_run_task(agent_name: str, dry_run: bool) -> None:
    """Immediately execute the active task for AGENT_NAME.

    Finds the first active scheduled task whose agent matches AGENT_NAME
    and runs it right now — useful for testing and for launchd invocation
    when ALP is not running as a persistent daemon.

    Example (launchd plist ProgramArguments):
        alp scheduler run-task proactive
    """
    console = Console()
    store = _get_store()
    try:
        sched = _get_scheduler(store)
        tasks = sched.list_tasks(status="active")
        match = next((t for t in tasks if t.agent == agent_name), None)

        if match is None:
            console.print(
                f"[yellow]No active task found for agent '{agent_name}'. "
                "Register it first with 'alp scheduler create'.[/yellow]"
            )
            return

        if dry_run:
            console.print("[dim]Dry run — would execute:[/dim]")
            console.print(f"  Task : {match.id}")
            console.print(f"  Agent: {match.agent}")
            console.print(f"  Prompt: {match.prompt[:80]}")
            return

        console.print(f"Running task [cyan]{match.id}[/cyan] (agent: {match.agent})…")

        from alp.core.config import load_config
        from alp.system import SystemBuilder

        started_at = datetime.now(UTC).isoformat()
        reply = error = ""
        with SystemBuilder(load_config()).sessions(True).build() as system:
            sched.set_system(system)
            try:
                reply = sched.ask(match)
            except Exception as exc:
                error = str(exc) or type(exc).__name__
        store.log_run(
            task_id=match.id,
            started_at=started_at,
            finished_at=datetime.now(UTC).isoformat(),
            success=not error,
            result=reply,
            error=error,
        )
        if error:
            raise click.ClickException(error)

        console.print("[green]Done.[/green]")
        if reply:
            console.print(reply, markup=False)
    except Exception as exc:
        raise click.ClickException(str(exc)) from exc
    finally:
        store.close()


@scheduler.command("start")
@click.option(
    "--poll-interval",
    default=None,
    type=click.IntRange(min=1),
    help="Seconds between poll cycles (default: [scheduler] poll_interval).",
)
def scheduler_start(poll_interval: int | None) -> None:
    """Run scheduled tasks in the foreground until stopped."""
    from alp.core.config import load_config
    from alp.system import SystemBuilder

    console = Console()
    config = load_config()
    if poll_interval is not None:
        config.scheduler.poll_interval = poll_interval
    try:
        # Operators keep their state between ticks in the session store.
        system = SystemBuilder(config).scheduler(True).sessions(True).build()
    except Exception as exc:
        raise click.ClickException(f"Cannot run scheduled tasks: {exc}") from exc
    sched = system.scheduler
    if sched is None:
        system.close()
        raise click.ClickException("Cannot run scheduled tasks without a task store.")

    stop = threading.Event()
    for signum in (signal.SIGINT, signal.SIGTERM):
        signal.signal(signum, lambda *_: stop.set())
    sched.start()
    console.print(
        f"[green]Scheduler running (poll every {config.scheduler.poll_interval}s). "
        "Press Ctrl+C to stop.[/green]"
    )
    # On Windows, Ctrl+C does not interrupt a wait that has no timeout.
    while not stop.wait(1.0):
        pass

    console.print("\n[dim]Stopping...[/dim]")
    if sched.stop():
        system.close()
    else:
        # The task's thread still uses the system. Both end with the process.
        console.print(
            "[yellow]The running task did not finish in time. Its run is logged "
            "as interrupted and is not repeated.[/yellow]"
        )
    console.print("[yellow]Scheduler stopped.[/yellow]")

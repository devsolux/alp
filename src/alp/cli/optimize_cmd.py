"""``alp optimize`` — LLM-driven configuration optimization CLI."""

from __future__ import annotations

import sys
from pathlib import Path

import click
from rich.console import Console
from rich.markup import escape
from rich.table import Table


def _get_trace_store():
    """Return a TraceStore from user config, or None on failure."""
    try:
        from alp.core.config import load_config
        from alp.traces.store import TraceStore

        cfg = load_config()
        return TraceStore(cfg.traces.db_path)
    except Exception:
        return None


@click.group("optimize")
def optimize_group() -> None:
    """LLM-driven configuration optimization."""


@optimize_group.command("run")
@click.option(
    "-c",
    "--config",
    "config_path",
    type=str,
    default=None,
    help="TOML config file for the optimization run.",
)
@click.option(
    "-b",
    "--benchmark",
    type=str,
    default=None,
    help="Benchmark name (e.g. supergpqa, mmlu-pro).",
)
@click.option(
    "-t",
    "--trials",
    type=int,
    default=None,
    help="Maximum number of trials (default: [optimize] max_trials).",
)
@click.option(
    "--optimizer-model",
    type=str,
    default=None,
    help="Model used by the LLM optimizer (default: [optimize] optimizer_model).",
)
@click.option(
    "--max-samples",
    type=int,
    default=None,
    help="Maximum samples per trial evaluation (default: [optimize] max_samples).",
)
@click.option(
    "--output-dir",
    type=str,
    default="results/optimize/",
    help="Directory for trial output files.",
)
def optimize_run(
    config_path: str | None,
    benchmark: str | None,
    trials: int | None,
    optimizer_model: str | None,
    max_samples: int | None,
    output_dir: str,
) -> None:
    """Run an optimization loop over ALP configuration."""
    from alp.core.config import load_config

    console = Console(stderr=True)
    settings = load_config().optimize
    trials = settings.max_trials if trials is None else trials
    optimizer_model = optimizer_model or settings.optimizer_model
    max_samples = settings.max_samples if max_samples is None else max_samples

    # Load config data if provided
    data = None
    if config_path is not None:
        try:
            from alp.learning.optimize.config import load_optimize_config
        except ImportError:
            console.print("[red]Optimization framework not available.[/red]")
            sys.exit(1)

        try:
            data = load_optimize_config(config_path)
        except Exception as exc:
            console.print(f"[red]Error loading config: {exc}[/red]")
            sys.exit(1)

        opt_section = data.get("optimize", {})
        benchmark = benchmark or opt_section.get("benchmark", "")
        trials = opt_section.get("max_trials", trials)
        optimizer_model = opt_section.get("optimizer_model", optimizer_model)
        max_samples = opt_section.get("max_samples", max_samples)
        output_dir = opt_section.get("output_dir", output_dir)
    benchmark = benchmark or settings.benchmark

    # Detect multi-benchmark mode
    benchmark_specs = None
    if data is not None:
        try:
            from alp.learning.optimize.config import load_benchmark_specs

            specs = load_benchmark_specs(data)
            if len(specs) > 1:
                benchmark_specs = specs
        except ImportError:
            pass

    if not benchmark and benchmark_specs is None:
        raise click.UsageError(
            "Provide --benchmark/-b or a config file with "
            "[optimize] benchmark = '...' or [[optimize.benchmarks]]."
        )

    if benchmark_specs:
        bench_names = [s.benchmark for s in benchmark_specs]
        console.print(
            f"[cyan]Starting multi-benchmark optimization:[/cyan] "
            f"benchmarks={bench_names}, max_trials={trials}"
        )
    else:
        console.print(
            f"[cyan]Starting optimization:[/cyan] "
            f"benchmark={benchmark}, max_trials={trials}"
        )
    console.print(f"[cyan]Optimizer model:[/cyan] {optimizer_model}")
    console.print(f"[cyan]Max samples/trial:[/cyan] {max_samples}")

    try:
        from alp.learning.optimize.config import load_objectives
        from alp.learning.optimize.llm_optimizer import LLMOptimizer
        from alp.learning.optimize.optimizer import OptimizationEngine
        from alp.learning.optimize.search_space import (
            DEFAULT_SEARCH_SPACE,
            build_search_space,
        )
        from alp.learning.optimize.store import OptimizationStore
        from alp.learning.optimize.trial_runner import (
            MultiBenchTrialRunner,
            TrialRunner,
        )

        # Build search space from config or use default
        search_space = DEFAULT_SEARCH_SPACE
        if data is not None:
            opt_section = data.get("optimize", {})
            if opt_section.get("search"):
                search_space = build_search_space(data)

        # Load objectives from config
        objectives = None
        if data is not None:
            objectives = load_objectives(data)

        # Build optimizer backend for cloud LLM
        optimizer_backend = None
        try:
            from alp.evals.cli import _build_judge_backend

            optimizer_backend = _build_judge_backend(optimizer_model)
        except Exception:
            pass

        Path(settings.db_path).parent.mkdir(parents=True, exist_ok=True)
        store = OptimizationStore(settings.db_path)
        llm_opt = LLMOptimizer(
            search_space=search_space,
            optimizer_model=optimizer_model,
            optimizer_backend=optimizer_backend,
        )

        # Build trial runner: multi-benchmark or single
        if benchmark_specs:
            runner = MultiBenchTrialRunner(
                benchmark_specs=benchmark_specs,
                judge_model=settings.judge_model,
                output_dir=output_dir,
            )
        else:
            runner = TrialRunner(
                benchmark=benchmark,
                max_samples=max_samples,
                judge_model=settings.judge_model,
                output_dir=output_dir,
            )

        early_stop = settings.early_stop_patience
        if data is not None:
            early_stop = data.get("optimize", {}).get(
                "early_stop_patience",
                early_stop,
            )

        engine = OptimizationEngine(
            search_space=search_space,
            llm_optimizer=llm_opt,
            trial_runner=runner,
            store=store,
            max_trials=trials,
            early_stop_patience=early_stop,
        )
        if objectives:
            # Pre-set objectives on the engine's run
            engine._default_objectives = objectives

        run = engine.run(
            progress_callback=lambda t, m: console.print(
                f"  [dim]Trial {t}/{m} complete[/dim]"
            ),
        )

        store.close()

        console.print("\n[green]Optimization complete.[/green]")
        console.print(f"  Run ID:   {run.run_id}")
        console.print(f"  Status:   {run.status}")
        console.print(f"  Trials:   {len(run.trials)}")
        if run.best_trial is not None:
            console.print(
                f"  Best trial: {run.best_trial.trial_id} "
                f"(accuracy={run.best_trial.accuracy:.4f})"
            )
    except ImportError as exc:
        console.print(f"[red]Missing dependency for optimization: {exc}[/red]")
        sys.exit(1)
    except Exception as exc:
        console.print(f"[red]Optimization failed: {exc}[/red]")
        sys.exit(1)


@optimize_group.command("status")
def optimize_status() -> None:
    """Show optimization run status."""
    console = Console()

    try:
        from alp.core.config import load_config
        from alp.learning.optimize.store import OptimizationStore

        db_path = Path(load_config().optimize.db_path)
        if not db_path.exists():
            console.print("[yellow]No optimization runs found.[/yellow]")
            return

        store = OptimizationStore(db_path)
        runs = store.list_runs()
        store.close()

        if not runs:
            console.print("[yellow]No optimization runs found.[/yellow]")
            return

        table = Table(
            title="[bold]Optimization Runs[/bold]",
            border_style="bright_blue",
            title_style="bold cyan",
        )
        table.add_column("Run ID", style="cyan", no_wrap=True)
        table.add_column("Benchmark", style="white")
        table.add_column("Status", style="green")
        table.add_column("Optimizer", style="dim")
        table.add_column("Best Trial", style="bold")

        for run in runs:
            table.add_row(
                run["run_id"],
                run.get("benchmark", ""),
                run.get("status", ""),
                run.get("optimizer_model", ""),
                run.get("best_trial_id", "") or "-",
            )

        console.print(table)
    except Exception as exc:
        console.print(f"[red]Error: {exc}[/red]")


@optimize_group.command("results")
@click.argument("run_id")
def optimize_results(run_id: str) -> None:
    """Show trial results for an optimization run."""
    console = Console()

    try:
        from alp.core.config import load_config
        from alp.core.formatting import format_tokens
        from alp.learning.optimize.store import OptimizationStore

        db_path = Path(load_config().optimize.db_path)
        if not db_path.exists():
            console.print("[red]No optimization data found.[/red]")
            return

        store = OptimizationStore(db_path)
        run = store.get_run(run_id)
        store.close()

        if run is None:
            console.print(f"[red]Run '{run_id}' not found.[/red]")
            return

        console.print(f"[bold cyan]Optimization Run: {run.run_id}[/bold cyan]")
        console.print(f"  Benchmark: {run.benchmark}")
        console.print(f"  Status:    {run.status}")
        console.print(f"  Trials:    {len(run.trials)}")

        if not run.trials:
            console.print("[yellow]No trials recorded.[/yellow]")
            return

        table = Table(
            title="[bold]Trial Results[/bold]",
            border_style="bright_blue",
        )
        table.add_column("Trial ID", style="cyan", no_wrap=True)
        table.add_column("Accuracy", justify="right", style="bold")
        table.add_column("Latency (s)", justify="right")
        table.add_column("Tokens", justify="right")
        table.add_column("Samples", justify="right", style="dim")

        for trial in run.trials:
            table.add_row(
                trial.trial_id,
                f"{trial.accuracy:.4f}",
                f"{trial.mean_latency_seconds:.4f}",
                format_tokens(trial.total_tokens),
                str(trial.samples_evaluated),
            )

        console.print(table)

        if run.best_trial is not None:
            console.print(
                f"\n[green]Best:[/green] {run.best_trial.trial_id} "
                f"(accuracy={run.best_trial.accuracy:.4f})"
            )
    except Exception as exc:
        console.print(f"[red]Error: {exc}[/red]")


@optimize_group.command("best")
@click.argument("run_id")
@click.option(
    "-o",
    "--output",
    type=str,
    default=None,
    help="Output recipe path (TOML).",
)
def optimize_best(run_id: str, output: str | None) -> None:
    """Export best recipe from an optimization run."""
    console = Console()

    try:
        from alp.core.config import load_config
        from alp.learning.optimize.optimizer import OptimizationEngine
        from alp.learning.optimize.store import OptimizationStore

        db_path = Path(load_config().optimize.db_path)
        if not db_path.exists():
            console.print("[red]No optimization data found.[/red]")
            return

        store = OptimizationStore(db_path)
        run = store.get_run(run_id)
        store.close()

        if run is None:
            console.print(f"[red]Run '{run_id}' not found.[/red]")
            return

        if run.best_trial is None:
            console.print("[yellow]No best trial found in this run.[/yellow]")
            return

        output_path = Path(output or f"results/optimize/best_{run_id}.toml")
        engine = OptimizationEngine.__new__(OptimizationEngine)
        engine.export_best_recipe(run, output_path)

        console.print(f"[green]Best recipe exported to:[/green] {output_path}")
        console.print(
            f"  Trial: {run.best_trial.trial_id} "
            f"(accuracy={run.best_trial.accuracy:.4f})"
        )
    except Exception as exc:
        console.print(f"[red]Error: {exc}[/red]")


@optimize_group.command("personal")
@click.argument("action", type=click.Choice(["synthesize", "run"]))
@click.option(
    "--workflow",
    type=str,
    default="default",
    help="Workflow ID for personal optimization.",
)
@click.option(
    "-t",
    "--trials",
    type=int,
    default=10,
    help="Maximum trials for personal optimization.",
)
def optimize_personal(action: str, workflow: str, trials: int) -> None:
    """Personal workflow optimization."""
    console = Console()

    if action == "synthesize":
        console.print(
            f"[cyan]Synthesizing personal benchmarks for "
            f"workflow '{workflow}'...[/cyan]"
        )
        console.print(
            "[yellow]Personal benchmark synthesis is not yet "
            "fully implemented.[/yellow]"
        )
    elif action == "run":
        console.print(
            f"[cyan]Running personal optimization for "
            f"workflow '{workflow}' (max {trials} trials)...[/cyan]"
        )
        console.print(
            "[yellow]Personal optimization is not yet fully implemented.[/yellow]"
        )


@optimize_group.command("skills")
@click.option(
    "--policy",
    "-p",
    type=click.Choice(["dspy", "gepa"]),
    default="dspy",
    show_default=True,
    help="Optimization policy to use.",
)
@click.option(
    "--min-traces",
    "-n",
    default=20,
    show_default=True,
    type=int,
    help="Minimum traces required per skill.",
)
@click.option(
    "--dry-run",
    is_flag=True,
    default=False,
    help="Show planned work without invoking the optimizer LM.",
)
def skills(policy: str, min_traces: int, dry_run: bool) -> None:
    """Optimize per-skill descriptions and few-shot examples from traces.

    Only installed skill packages without problems are optimized; traces of
    any other skill are reported and skipped.
    """
    from alp.cli.hints import hint_traces_off
    from alp.core.config import load_config
    from alp.learning.agents.skill_optimizer import SkillOptimizer
    from alp.skills.packages import installed_skill_names

    console = Console()
    config = load_config()
    traces_off = hint_traces_off(config)
    store = _get_trace_store()
    if store is None:
        console.print("[red]Could not open the trace database.[/red]")
        raise SystemExit(1)

    installed = installed_skill_names(config)
    optimizer = SkillOptimizer(min_traces_per_skill=min_traces, optimizer=policy)

    if dry_run:
        # Just bucket and report counts
        traces = store.list_traces(limit=10000)
        buckets = optimizer._bucket_traces_by_skill(traces)
        if not buckets:
            console.print("[dim]No skill-tagged traces found.[/dim]")
            if traces_off:
                console.print(traces_off)
            return
        table = Table(title="Optimization plan (dry run)")
        table.add_column("Skill", style="cyan")
        table.add_column("Trace count")
        table.add_column("Action")
        for name, bucket in buckets.items():
            if name not in installed:
                action = "skip (not installed)"
            elif len(bucket) < min_traces:
                action = f"skip (< {min_traces} traces)"
            else:
                action = "would optimize"
            table.add_row(escape(name), str(len(bucket)), action)
        console.print(table)
        return

    results = optimizer.optimize(store, installed)

    if not results:
        console.print("[dim]No skill-tagged traces found.[/dim]")
        if traces_off:
            console.print(traces_off)
        return

    table = Table(title=f"Skill optimization ({policy})")
    table.add_column("Skill", style="cyan")
    table.add_column("Status")
    table.add_column("Traces")
    table.add_column("Overlay path")
    for name, res in results.items():
        path_str = str(res.overlay_path) if res.overlay_path else "—"
        table.add_row(escape(name), res.status, str(res.trace_count), path_str)
    console.print(table)


__all__ = ["optimize_group"]

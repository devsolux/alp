"""``alp config`` — configuration inspection commands."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import get_args, get_origin

import click
import httpx
from rich.console import Console
from rich.markup import escape
from rich.panel import Panel
from rich.syntax import Syntax
from rich.table import Table


@click.group()
def config() -> None:
    """Inspect configuration — show loaded settings, hardware, and config files."""


def _get_config_path(path: str | None) -> Path:
    """Determine the config path from argument or environment."""
    from alp.core.paths import get_active_config_path

    if path:
        if not Path(path).exists():
            raise FileNotFoundError(f"Config file not found: {path}")
        return Path(path)
    return get_active_config_path()


def _show_hardware_info(console: Console, show_recommendations: bool = True) -> None:
    """Display detected hardware information."""
    from alp.core.config import detect_hardware, recommend_engine

    hardware = detect_hardware()

    console.print("\n[bold]Detected Hardware[/bold]")

    hardware_table = Table(show_header=True, header_style="cyan")
    hardware_table.add_column("Component", style="green")
    hardware_table.add_column("Value", style="white")

    # Platform
    hardware_table.add_row("Platform", str(hardware.platform))

    # CPU
    if hardware.cpu_brand:
        hardware_table.add_row("CPU", hardware.cpu_brand)
    hardware_table.add_row("CPU Count", str(hardware.cpu_count))
    hardware_table.add_row("RAM", f"{hardware.ram_gb:.1f} GB")

    # GPU
    if hardware.gpu:
        hardware_table.add_row("GPU Vendor", hardware.gpu.vendor)
        hardware_table.add_row("GPU Model", hardware.gpu.name)
        hardware_table.add_row("GPU VRAM", f"{hardware.gpu.vram_gb:.1f} GB")
        hardware_table.add_row("GPU Count", str(hardware.gpu.count))

    console.print(hardware_table)

    # Show recommended engine
    if show_recommendations:
        recommended = recommend_engine(hardware)
        console.print(f"\n[bold]Recommended Engine:[/bold] [cyan]{recommended}[/cyan]")


def _show_config_template(console: Console, config_path: Path) -> None:
    """Show default config template when config file doesn't exist."""
    from alp.core.config import (
        DEFAULT_CONFIG_DIR,
        detect_hardware,
        generate_default_toml,
    )

    console.print(f"[yellow]Config file not found: {config_path}[/yellow]")
    config_location = str(DEFAULT_CONFIG_DIR / "config.toml")
    msg = f"Create one at {config_location} or use --path to specify a location."
    console.print(f"[dim]{msg}[/dim]")

    console.print("\n[bold]Default Configuration Template:[/bold]")
    hw = detect_hardware()
    template = generate_default_toml(hw)
    syntax = Syntax(template, "toml", theme="monokai", line_numbers=True)
    console.print(Panel(syntax, border_style="dim"))


def _show_loaded_config(console: Console, config_path: Path, as_json: bool) -> None:
    """Show the loaded effective configuration from config.toml."""
    from alp.core.config import load_config

    console.print(f"[dim]Loading config from: {config_path}[/dim]")

    if config_path.exists():
        config = load_config(config_path)

        if as_json:
            # Convert the dataclass to a dict and output as JSON
            from dataclasses import fields, is_dataclass

            def convert(obj):
                if obj is None:
                    return None
                if isinstance(obj, (str, int, float, bool)):
                    return obj
                if isinstance(obj, (list, tuple)):
                    return [convert(item) for item in obj]
                if isinstance(obj, dict):
                    return {k: convert(v) for k, v in obj.items()}
                if is_dataclass(obj):
                    result = {}
                    for field in fields(obj):
                        field_value = getattr(obj, field.name)
                        if field_value and not field.repr:
                            result[field.name] = "***"  # the server's API key
                        elif field_value is not None:
                            result[field.name] = convert(field_value)
                    return result
                # Fallback for other types
                return str(obj)

            config_dict = convert(config)
            # Write JSON to stdout so it is pipeable
            stdout_console = Console()
            stdout_console.print_json(json.dumps(config_dict, indent=2, default=str))
        else:
            # Show as formatted table
            console.print("[bold]Engine Configuration[/bold]")
            console.print(f"  Default Engine: [cyan]{config.engine.default}[/cyan]")

            console.print("\n[bold]Intelligence Configuration[/bold]")
            console.print(
                f"  Default Model: [cyan]{config.intelligence.default_model}[/cyan]"
            )
            fallback = config.intelligence.fallback_model or "N/A"
            console.print(f"  Fallback Model: [cyan]{fallback}[/cyan]")
            console.print(
                f"  Temperature: [cyan]{config.intelligence.temperature}[/cyan]"
            )
            console.print(
                f"  Max Tokens: [cyan]{config.intelligence.max_tokens}[/cyan]"
            )

            console.print("\n[bold]Agent Configuration[/bold]")
            console.print(f"  Default Agent: [cyan]{config.agent.default_agent}[/cyan]")
            console.print(f"  Max Turns: [cyan]{config.agent.max_turns}[/cyan]")
            console.print(f"  Tools: [cyan]{config.agent.tools or 'none'}[/cyan]")
            ctx_mem = config.agent.context_from_memory
            console.print(f"  Context from Memory: [cyan]{ctx_mem}[/cyan]")

            # Show hardware info
            _show_hardware_info(console)

    else:
        _show_config_template(console, config_path)


def _show_toml_config(console: Console, config_path: Path) -> None:
    """Show the raw TOML configuration file content with syntax highlighting."""
    console.print(f"[dim]Loading config from: {config_path}[/dim]")

    if config_path.exists():
        config_content = config_path.read_text(encoding="utf-8")
        syntax = Syntax(config_content, "toml", theme="monokai", line_numbers=True)
        console.print(Panel(syntax, title="Config File", border_style="cyan"))
    else:
        _show_config_template(console, config_path)


def _show_json_config(console: Console, config_path: Path) -> None:
    """Show the parsed TOML configuration as JSON."""
    console.print(f"[dim]Loading config from: {config_path}[/dim]")

    if config_path.exists():
        config_content = config_path.read_text(encoding="utf-8")

        import tomllib

        config_dict = tomllib.loads(config_content)
        # Write JSON to stdout so it is pipeable
        stdout_console = Console()
        stdout_console.print_json(json.dumps(config_dict, indent=2))
    else:
        _show_config_template(console, config_path)


def _show_hardware(console: Console) -> None:
    """Show detected hardware information with recommended engine and model."""
    from alp.core.config import (
        detect_hardware,
        recommend_engine,
        recommend_model,
    )

    hardware = detect_hardware()
    _show_hardware_info(console, show_recommendations=False)

    # Show recommended engine
    recommended_engine = recommend_engine(hardware)
    console.print(
        f"\n[bold]Recommended Engine:[/bold] [cyan]{recommended_engine}[/cyan]"
    )

    # Show recommended model
    console.print("\n[bold]Model Recommendations[/bold]")
    recommended_model = recommend_model(hardware, recommended_engine)
    console.print(f"  Recommended Model: [cyan]{recommended_model}[/cyan]")


# Nested group for show sub-commands
@click.group(invoke_without_command=True)
@click.option("--path", "-p", default=None, help="Explicit config file path")
@click.option("--json", "as_json", is_flag=True, default=False, help="Output as JSON")
@click.pass_context
def show_group(ctx: click.Context, path: str | None, as_json: bool) -> None:
    """Show configuration details."""
    # Default to 'loaded' if no subcommand is invoked
    if ctx.invoked_subcommand is None:
        console = Console(stderr=True)
        try:
            config_path = _get_config_path(path)
            _show_loaded_config(console, config_path, as_json)
        except Exception as exc:
            console.print(f"[red]Error: {escape(str(exc))}[/red]")
            raise SystemExit(1)


@show_group.command()
@click.option("--path", "-p", default=None, help="Explicit config file path")
@click.option("--json", "as_json", is_flag=True, default=False, help="Output as JSON")
def loaded(path: str | None, as_json: bool) -> None:
    """Show the loaded effective configuration from config.toml."""
    console = Console(stderr=True)
    try:
        config_path = _get_config_path(path)
        _show_loaded_config(console, config_path, as_json)
    except Exception as exc:
        console.print(f"[red]Error: {escape(str(exc))}[/red]")
        raise SystemExit(1)


@show_group.command()
@click.option("--path", "-p", default=None, help="Explicit config file path")
def toml(path: str | None) -> None:
    """Show the raw TOML configuration file content with syntax highlighting."""
    console = Console(stderr=True)
    try:
        config_path = _get_config_path(path)
        _show_toml_config(console, config_path)
    except Exception as exc:
        console.print(f"[red]Error: {escape(str(exc))}[/red]")
        raise SystemExit(1)


@show_group.command("json")
@click.option("--path", "-p", default=None, help="Explicit config file path")
def as_json(path: str | None) -> None:
    """Show the parsed TOML configuration as JSON."""
    console = Console(stderr=True)
    try:
        config_path = _get_config_path(path)
        _show_json_config(console, config_path)
    except Exception as exc:
        console.print(f"[red]Error: {escape(str(exc))}[/red]")
        raise SystemExit(1)


@show_group.command()
def hardware() -> None:
    """Show detected hardware information with recommended engine and model."""
    console = Console(stderr=True)
    try:
        _show_hardware(console)
    except Exception as exc:
        console.print(f"[red]Error: {escape(str(exc))}[/red]")
        raise SystemExit(1)


# Register the show group under config
config.add_command(show_group, "show")


@config.command("path")
def show_path() -> None:
    """Print the resolved ALP directories (home, config, cache).

    All ALP state lives under a single root, resolved in priority
    order: ``$ALP_HOME`` > ``$XDG_DATA_HOME/alp`` >
    ``~/.alp``. Use this to confirm where your data is stored after
    setting an override.
    """
    from alp.core.paths import get_cache_dir, get_config_dir, get_config_path

    console = Console(stderr=True)
    home = get_config_dir()
    override = (
        "ALP_HOME"
        if os.environ.get("ALP_HOME")
        else "XDG_DATA_HOME"
        if os.environ.get("XDG_DATA_HOME")
        else "default (~/.alp)"
    )
    table = Table(show_header=True, header_style="bold")
    table.add_column("Directory")
    table.add_column("Path", style="cyan")
    table.add_row("Home (root)", str(home))
    table.add_row("Config file", str(get_config_path()))
    table.add_row("Cache", str(get_cache_dir()))
    console.print(table)
    console.print(f"[dim]Resolved via: {override}[/dim]")


def _probe_engine_host(url: str, console: Console) -> None:
    """Probe an engine host URL and print reachability status."""
    try:
        resp = httpx.get(url.rstrip("/") + "/", timeout=2.0)
        if resp.status_code < 500:
            console.print(f"  [green]Reachable[/green] ({url})")
        else:
            console.print(
                f"  [yellow]Warning:[/yellow] Host returned status "
                f"{resp.status_code} — config saved anyway."
            )
    except Exception:
        console.print(
            f"  [yellow]Warning:[/yellow] Host unreachable ({url}) "
            f"— config saved anyway."
        )


def _coerce_list(value: str, item_type: type) -> list:
    """Parse a TOML array or a comma-separated list of *item_type* items."""
    import tomlkit

    if not value.strip().startswith("["):
        return [
            _coerce_value(v.strip(), item_type) for v in value.split(",") if v.strip()
        ]
    items = tomlkit.value(value.strip()).unwrap()
    if not all(type(item) is item_type for item in items):
        raise ValueError(f"every item must be a {item_type.__name__}")
    return items


def _coerce_value(value: str, target_type: type) -> object:
    """Coerce a CLI string value to the target Python type."""
    if target_type is list or get_origin(target_type) is list:
        # A field annotated as a bare ``list`` holds strings.
        return _coerce_list(value, *(get_args(target_type) or (str,)))
    if target_type is bool:
        low = value.lower()
        if low in ("true", "1", "yes"):
            return True
        if low in ("false", "0", "no"):
            return False
        raise ValueError(
            f"Invalid boolean value: {value!r} (expected: true/false, yes/no, 1/0)"
        )
    if target_type is int:
        return int(value)
    if target_type is float:
        return float(value)
    return value


@click.command("set")
@click.argument("key")
@click.argument("value")
def set_config(key: str, value: str) -> None:
    """Set a configuration value (e.g. alp config set engine.ollama.host URL).

    A list setting takes a comma-separated list or a TOML array.
    """
    from alp.core.config import validate_config_key, write_config_values
    from alp.core.paths import get_active_config_path

    console = Console(stderr=True)

    # Validate key
    try:
        target_type = validate_config_key(key)
    except ValueError as exc:
        console.print(f"[red]Error:[/red] {exc}")
        raise SystemExit(1)

    # Coerce value
    try:
        typed_value = _coerce_value(value, target_type)
    except (ValueError, TypeError) as exc:
        console.print(
            f"[red]Error:[/red] Cannot convert {escape(repr(value))} to "
            f"{target_type.__name__}: {escape(str(exc))}"
        )
        raise SystemExit(1)

    write_config_values(get_active_config_path(), {key: typed_value})

    console.print(f"[green]Set[/green] {key} = {escape(repr(typed_value))}")

    # Probe engine host if applicable
    if re.match(r"^engine\.\w+\.host$", key):
        _probe_engine_host(value, console)


config.add_command(set_config, "set")


__all__ = ["config"]

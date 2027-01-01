"""CLI commands for Cloudflare Tunnel management."""

from __future__ import annotations

import shutil
import subprocess
import sys

import click


@click.group("tunnel", invoke_without_command=True)
@click.option("--port", default=8000, help="Local port to tunnel.")
@click.pass_context
def tunnel(ctx: click.Context, port: int) -> None:
    """Start a Cloudflare tunnel to the local server."""
    if ctx.invoked_subcommand is not None:
        return
    # Default behavior: start the tunnel
    if not shutil.which("cloudflared"):
        click.echo("Error: cloudflared is not installed.")
        click.echo(
            "Install it from: "
            "https://developers.cloudflare.com/"
            "cloudflare-one/connections/"
            "connect-networks/downloads/"
        )
        sys.exit(1)

    click.echo(f"Starting Cloudflare tunnel to localhost:{port}...")
    click.echo("Press Ctrl+C to stop.\n")

    try:
        subprocess.run(
            [
                "cloudflared",
                "tunnel",
                "--url",
                f"http://localhost:{port}",
            ],
            check=True,
        )
    except KeyboardInterrupt:
        click.echo("\nTunnel stopped.")
    except subprocess.CalledProcessError as e:
        click.echo(f"Tunnel failed: {e}")
        sys.exit(1)


@tunnel.command("status")
def status() -> None:
    """Show whether cloudflared, which ``alp tunnel`` runs, is installed."""
    if shutil.which("cloudflared"):
        click.echo("cloudflared: installed")
    else:
        click.echo("cloudflared: not installed")

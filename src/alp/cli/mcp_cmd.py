"""``alp mcp serve``: run ALP as an MCP server for another MCP client.

This is the inbound direction (an MCP host such as an editor or a coding
agent calls ALP's tools). Connecting ALP's own agents to external MCP
servers is ``alp add`` and the MCP Servers page; ``alp serve`` is the REST API
and web UI. The three are independent.
"""

from __future__ import annotations

import sys

import click

# The CLI imports every command module at start-up, so alp.mcp is imported
# only when this command runs. tests/cli/test_mcp_cmd.py keeps these equal to
# alp.mcp.http_server and alp.mcp.server.
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
DEFAULT_PATH = "/mcp"
DEFAULT_EXPOSED_TOOLS = ("calculator", "think")


@click.group("mcp")
def mcp() -> None:
    """Serve ALP's tools to other MCP clients (MCP 2026-07-28)."""


@mcp.command("serve")
@click.option(
    "--transport",
    type=click.Choice(["stdio", "streamable-http"]),
    default="stdio",
    show_default=True,
    help="stdio for a client that launches ALP; streamable-http to listen on loopback.",
)
@click.option(
    "--tool",
    "tool_names",
    multiple=True,
    metavar="NAME",
    help=(
        "A tool to serve; repeat for more. Default: "
        f"{', '.join(DEFAULT_EXPOSED_TOOLS)}. Only read-only tools that need no "
        "approval are served (over HTTP: no capability either)."
    ),
)
@click.option(
    "--host",
    default=DEFAULT_HOST,
    show_default=True,
    help="streamable-http: loopback address to listen on.",
)
@click.option(
    "--port",
    type=click.IntRange(0, 65535),
    default=DEFAULT_PORT,
    show_default=True,
    help="streamable-http: port to listen on (0 picks a free one).",
)
@click.option(
    "--path",
    default=DEFAULT_PATH,
    show_default=True,
    help="streamable-http: the MCP endpoint path.",
)
@click.option(
    "--allow-origin",
    "allowed_origins",
    multiple=True,
    metavar="ORIGIN",
    help="streamable-http: a browser Origin allowed to call the endpoint "
    "(default: none).",
)
def serve(
    transport: str,
    tool_names: tuple[str, ...],
    host: str,
    port: int,
    path: str,
    allowed_origins: tuple[str, ...],
) -> None:
    """Serve ALP's tools over MCP until the client disconnects or Ctrl+C."""
    writer = None
    if transport == "stdio":
        from alp.mcp.stdio_server import protect_stdout

        # Before anything else loads: only protocol messages may reach stdout.
        writer = protect_stdout()
    else:
        from alp.mcp.http_server import BindError, check_bind_host

        if not path.startswith("/"):
            raise click.BadParameter("must start with '/'", param_hint="--path")
        try:
            check_bind_host(host)
        except BindError as exc:
            raise click.BadParameter(str(exc), param_hint="--host") from exc

    server = _build_server(transport, tool_names)

    if writer is not None:
        from alp.mcp.stdio_server import serve_stdio

        sys.exit(serve_stdio(server, writer))

    from alp.mcp.http_server import serve_http
    from alp.mcp.protocol import PROTOCOL_VERSION

    def ready(url: str) -> None:
        click.echo(
            f"ALP MCP server (MCP {PROTOCOL_VERSION}, Streamable HTTP) at {url}\n"
            f"Tools: {', '.join(server.tool_names)}. Press Ctrl+C to stop.",
            err=True,
        )

    try:
        serve_http(
            server,
            host=host,
            port=port,
            path=path,
            allowed_origins=frozenset(allowed_origins),
            on_ready=ready,
        )
    except OSError as exc:
        raise click.ClickException(
            f"Could not listen on {host}:{port}: {exc.strerror or exc}"
        ) from exc


def _build_server(transport: str, tool_names: tuple[str, ...]):  # noqa: ANN202
    from alp.core.config import load_config
    from alp.core.events import EventBus
    from alp.mcp.server import MCPServer, select_tools
    from alp.security import setup_security
    from alp.security.effects import ExecutionPolicy
    from alp.tools._paths import validate_allowed_dirs
    from alp.tools.catalog import builtin_tools

    config = load_config()
    bus = EventBus()
    security = setup_security(config, None, bus)
    execution_policy = ExecutionPolicy.from_config(config)
    catalog = builtin_tools(
        allowed_dirs=validate_allowed_dirs(config.security.allowed_dirs)
    )
    names = list(dict.fromkeys(tool_names or DEFAULT_EXPOSED_TOOLS))
    tools, refused = select_tools(
        catalog,
        names,
        execution_policy=execution_policy,
        unauthenticated_network=transport == "streamable-http",
    )
    for name, reason in refused.items():
        click.echo(f"Not serving {name}: {reason}.", err=True)
    if not tools:
        raise click.ClickException("No requested tool can be served over MCP.")
    return MCPServer(
        tools,
        binding="stdio" if transport == "stdio" else "http",
        bus=bus,
        capability_policy=security.capability_policy,
        rate_limiter=security.rate_limiter,
        execution_policy=execution_policy,
    )


__all__ = ["mcp"]

"""Build MCP runtimes from configuration.

``[tools.mcp] servers`` (inline JSON or a JSON file) defines operator-managed
servers. :func:`config_servers_from_config` validates them,
:func:`create_config_runtime` connects them for CLI commands (``alp ask``,
``alp chat``), and :func:`create_mcp_runtime` builds the full runtime for a
process that also serves UI-managed servers (``alp serve``, the SDK and
managed-agent CLI commands).

A runtime owns its connections. Keep it alive while its tools are in use and
call ``close()`` when done.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from alp.mcp.policy import McpPolicy, resolve_policy
from alp.mcp.runtime import ConfigServer, McpRuntime
from alp.mcp.specs import ServerSpecError, spec_from_config_entry

logger = logging.getLogger(__name__)


def config_servers_from_config(
    mcp_cfg: Any, *, config_dir: Path | None = None
) -> list[ConfigServer]:
    """Validate ``[tools.mcp] servers``; invalid entries are logged and skipped.

    Returns ``[]`` when MCP is disabled or no servers are configured.
    Relative file paths (for ``servers`` and an entry's ``cwd``) resolve
    against *config_dir*, which defaults to the ALP home directory.
    """
    enabled = getattr(mcp_cfg, "enabled", False)
    servers_blob = getattr(mcp_cfg, "servers", None)
    if not enabled or not servers_blob:
        return []

    from alp.core.config import resolve_mcp_servers
    from alp.core.paths import get_config_dir

    base_dir = config_dir or get_config_dir()
    try:
        if isinstance(servers_blob, str):
            server_list = resolve_mcp_servers(servers_blob, base_dir)
        else:
            server_list = list(servers_blob)
    except (OSError, UnicodeError, ValueError, TypeError) as exc:
        logger.warning("Failed to parse MCP servers config: %s", exc)
        return []

    servers: list[ConfigServer] = []
    names: set[str] = set()
    for index, entry in enumerate(server_list):
        try:
            if isinstance(entry, str):
                import json

                entry = json.loads(entry)
            spec, secrets = spec_from_config_entry(
                entry, index=index, base_dir=base_dir
            )
        except (ServerSpecError, ValueError, TypeError) as exc:
            logger.warning("Skipping MCP server entry %d: %s", index + 1, exc)
            continue
        if spec.name.lower() in names:
            logger.warning(
                "Skipping MCP server entry %d: the name %r is used twice",
                index + 1,
                spec.name,
            )
            continue
        names.add(spec.name.lower())
        servers.append(
            ConfigServer(key=f"config-{index + 1}", spec=spec, secrets=secrets)
        )
    return servers


def create_config_runtime(
    mcp_cfg: Any, *, config_dir: Path | None = None, connect: bool = True
) -> McpRuntime:
    """Return a runtime holding only config-defined servers.

    With *connect*, each server is connected once now; a server that fails
    is skipped (and retried on later use after the backoff).
    """
    runtime = McpRuntime(
        policy=McpPolicy("local", reason="command-line process"),
        config_servers=config_servers_from_config(mcp_cfg, config_dir=config_dir),
    )
    if connect:
        runtime.start_config_servers()
    return runtime


def create_mcp_runtime(
    config: Any,
    *,
    manager: Any = None,
    bind_host: str | None = None,
    secret_store: Any = None,
    connect_config: bool = True,
    owner: bool = False,
) -> McpRuntime:
    """Return the runtime for a process with config and managed servers.

    *bind_host* is the API server's bind address (``None`` for CLI and SDK
    processes) and selects the management policy. The *owner* process (the
    API server) also removes orphaned secrets left by an interrupted write.
    """
    from alp.mcp.secrets import McpSecretStore

    mcp_cfg = config.tools.mcp
    runtime = McpRuntime(
        manager=manager,
        policy=resolve_policy(mcp_cfg, bind_host=bind_host),
        secret_store=secret_store or McpSecretStore(),
        config_servers=config_servers_from_config(
            mcp_cfg, config_dir=getattr(config, "_config_dir", None)
        ),
    )
    if owner:
        runtime.collect_secret_garbage()
    if connect_config:
        runtime.start_config_servers()
    return runtime


__all__ = [
    "config_servers_from_config",
    "create_config_runtime",
    "create_mcp_runtime",
]

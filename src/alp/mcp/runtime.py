"""The process-wide MCP runtime: connections, discovery, health and grants.

One :class:`McpRuntime` per process owns every connection to an external MCP
server. It knows two sources:

* **config** servers from ``[tools.mcp] servers`` (operator configuration,
  read-only in the UI). Their tools keep the upstream names and, as before,
  are offered to every tool-using agent unless the agent sets
  ``mcp_tools = false``.
* **managed** servers from the catalog in ``agents.db`` (the MCP Server
  page). Every active server gives every tool-using agent all the tools its
  include/exclude filters permit. An agent's own attachment row narrows
  that: an inactive row turns the server off for the agent, and a tool
  selection limits the tools. Their tools are advertised as
  ``mcp_<server id>_<tool>`` so two servers can both publish ``echo``;
  dispatch uses the upstream name.

Safety properties:

* Every managed tool call re-reads the grant from the database right before
  dispatch, so a tool resolved earlier (an already-running stream or tick)
  cannot start a call after its attachment, server or selection changed.
* A connection is tied to the server's catalog ``revision``. Discovery
  publishes its result only if the revision is still current when it ends,
  so a slow discovery cannot restore an edited, deactivated or deleted
  server. Superseded and failed clients are closed.
* A failed server is retried at most every ``RETRY_BACKOFF_SECONDS`` during
  normal resolution; an explicit refresh retries at once.
* Tool lists stay current without any server-sent notice: a list older than
  its freshness window (the server's ``ttlMs`` hint, at most
  ``TOOLS_TTL_SECONDS``) is re-listed in the background, one at a time per
  server, the next time the server's tools are resolved. Grants are never
  cached with it.
* Every connection speaks MCP ``2026-07-28`` only (:mod:`alp.mcp.protocol`).
  A server that does not is reported as ``unsupported_protocol`` and offers
  no tools; its saved definition, secrets and agent grants are kept, so it
  works again after the server is updated and tested.
* A tool call is never replayed automatically: the server may have run it.

The runtime is synchronous and thread-safe; async handlers offload to a
thread.
"""

from __future__ import annotations

import hashlib
import logging
import re
import threading
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from alp.core.types import ToolResult
from alp.mcp.client import DISCOVERY_TIMEOUT, MCPClient
from alp.mcp.policy import McpPolicy, PolicyError
from alp.mcp.protocol import MCPError, MCPTransportError
from alp.mcp.specs import (
    ServerSecrets,
    ServerSpec,
    ServerSpecError,
    join_url_query,
)
from alp.tools._stubs import BaseTool, ToolSpec
from alp.tools.mcp_adapter import render_tool_result

logger = logging.getLogger(__name__)

RETRY_BACKOFF_SECONDS = 30.0
TOOLS_TTL_SECONDS = 300.0
TEST_TIMEOUT_SECONDS = 20.0
MAX_ADVERTISED_NAME = 64
_UNSAFE_NAME_CHARS = re.compile(r"[^A-Za-z0-9_-]")
# Transport failures after which a connection is unusable.
_FATAL_CODES = frozenset({"process_exited", "closed", "connect_failed", "spawn_failed"})


def managed_tool_name(server_id: str, upstream: str) -> str:
    """Return the provider-safe advertised name of a managed server's tool.

    ``mcp_<server id>_<tool>``, limited to ``[A-Za-z0-9_-]`` and 64
    characters. When the upstream name had to be changed to fit, a short
    hash of it keeps distinct upstream names distinct.
    """
    base = _UNSAFE_NAME_CHARS.sub("_", upstream)
    name = f"mcp_{server_id}_{base}"
    if base != upstream or len(name) > MAX_ADVERTISED_NAME:
        digest = hashlib.sha256(upstream.encode("utf-8")).hexdigest()[:6]
        name = f"{name[: MAX_ADVERTISED_NAME - 7]}_{digest}"
    return name


def build_transport(
    spec: ServerSpec, secrets: ServerSecrets, *, policy: McpPolicy | None = None
) -> Any:
    """Create the client transport for *spec* (connects/spawns immediately).

    *policy* is the deployment policy for a managed server; it picks the
    HTTP transport (see :meth:`McpPolicy.http_transport`). Config servers are
    operator configuration and pass ``None``.
    """
    from alp.mcp.transport import StdioTransport, StreamableHTTPTransport

    if spec.transport == "stdio":
        env = {key: secrets.env[key] for key in spec.env_keys if key in secrets.env}
        return StdioTransport(
            [spec.command, *spec.args],
            env=env,
            cwd=spec.cwd,
        )
    return StreamableHTTPTransport(
        join_url_query(spec.url, secrets.query),
        token=secrets.token if spec.auth == "bearer" else None,
        http_transport=policy.http_transport(spec.url) if policy else None,
    )


def _error_fields(exc: BaseException) -> tuple[str, str]:
    """Return a stable code and a user-safe message for a failure."""
    if isinstance(exc, PolicyError):
        return exc.code, exc.message
    if isinstance(exc, MCPTransportError):
        return exc.code, str(exc)
    if isinstance(exc, MCPError):
        return "server_error", f"The server returned an error: {exc.message[:300]}"
    if isinstance(exc, ServerSpecError):
        return "invalid_config", str(exc)
    if isinstance(exc, TimeoutError):
        return "timeout", "The server did not answer in time"
    if isinstance(exc, ServerUnavailableError):
        return "unavailable", str(exc)
    return "error", f"Unexpected error ({type(exc).__name__})"


def _capability_summary(capabilities: Mapping[str, Any]) -> dict[str, bool]:
    return {
        key: key in capabilities
        for key in ("tools", "prompts", "resources", "logging", "completions")
    }


@dataclass
class ServerStatus:
    """Health of one server's last connection attempt in this process."""

    state: str = "unchecked"  # unchecked | connecting | connected | error | inactive
    checked_at: float | None = None
    error_code: str | None = None
    error: str | None = None
    tools: list[dict[str, Any]] | None = None
    skipped_tools: list[str] = field(default_factory=list)
    protocol_version: str | None = None
    server_info: dict[str, Any] = field(default_factory=dict)
    capabilities: dict[str, bool] = field(default_factory=dict)
    revision: int | None = None

    def to_json(self) -> dict[str, Any]:
        return {
            "state": self.state,
            "checked_at": self.checked_at,
            "error_code": self.error_code,
            "error": self.error,
            "tool_count": None if self.tools is None else len(self.tools),
            "tools": self.tools,
            "skipped_tools": list(self.skipped_tools),
            "protocol_version": self.protocol_version,
            "server_info": dict(self.server_info),
            "capabilities": dict(self.capabilities),
        }


@dataclass
class _Connection:
    client: MCPClient
    revision: int
    tools: list[ToolSpec]
    discovered_at: float


@dataclass
class ConfigServer:
    """A server defined in ``[tools.mcp] servers``."""

    key: str
    spec: ServerSpec
    secrets: ServerSecrets


class StaleServerError(RuntimeError):
    """The server changed while a connection attempt was in progress."""


class ServerUnavailableError(RuntimeError):
    """The server is in its retry backoff after a failed attempt."""


class ConfigMcpTool(BaseTool):
    """A config-defined server's tool, bound to the runtime's live connection.

    With *agent_id*, the tool is a managed agent's grant of the server: every
    call checks that grant first.
    """

    tool_id = "mcp_config"
    is_local = False

    def __init__(
        self,
        runtime: McpRuntime,
        key: str,
        spec: ToolSpec,
        *,
        agent_id: str = "",
        server_name: str = "",
    ) -> None:
        self._runtime = runtime
        self._key = key
        self._spec = spec
        self._agent_id = agent_id
        self._server_name = server_name

    @property
    def spec(self) -> ToolSpec:
        return self._spec

    @property
    def server_key(self) -> str:
        return self._key

    @property
    def server_id(self) -> str:
        """The stable ``config:<name>`` ID that grants, skill slots and
        ``[security] trusted_read_tools`` use (the key is only positional)."""
        from alp.agents.grants import config_server_id

        return config_server_id(self._server_name) if self._server_name else ""

    def recheck_access(self) -> str | None:
        """Why the agent may no longer call this tool, or ``None``."""
        if not self._agent_id:
            return None
        return self._runtime.config_access(
            agent_id=self._agent_id,
            server_name=self._server_name,
            upstream_name=self._spec.name,
        )

    def execute(self, **params: Any) -> ToolResult:
        problem = self.recheck_access()
        if problem:
            return ToolResult(tool_name=self._spec.name, content=problem, success=False)
        return self._runtime.call_config_tool(self._key, self._spec.name, params)


class ManagedMcpTool(BaseTool):
    """A managed server's tool as granted to one agent."""

    tool_id = "mcp_managed"
    is_local = False

    def __init__(
        self,
        runtime: McpRuntime,
        *,
        agent_id: str,
        server_id: str,
        upstream_name: str,
        spec: ToolSpec,
    ) -> None:
        self._runtime = runtime
        self._agent_id = agent_id
        self._server_id = server_id
        self._upstream = upstream_name
        self._spec = spec

    @property
    def spec(self) -> ToolSpec:
        return self._spec

    @property
    def server_id(self) -> str:
        return self._server_id

    @property
    def upstream_name(self) -> str:
        return self._upstream

    def recheck_access(self) -> str | None:
        """Why this agent may no longer call the tool, or ``None``.

        The executor asks right before an approved call dispatches, so access
        removed while the approval was pending stops the call.
        """
        grant, problem = self._runtime.managed_access(
            agent_id=self._agent_id,
            server_id=self._server_id,
            upstream_name=self._upstream,
        )
        return None if grant is not None else problem

    def execute(self, **params: Any) -> ToolResult:
        return self._runtime.call_managed_tool(
            agent_id=self._agent_id,
            server_id=self._server_id,
            upstream_name=self._upstream,
            advertised_name=self._spec.name,
            arguments=params,
        )


class McpRuntime:
    """Owns MCP connections for one process. See the module docstring."""

    def __init__(
        self,
        *,
        manager: Any = None,
        policy: McpPolicy | None = None,
        secret_store: Any = None,
        config_servers: Sequence[ConfigServer] = (),
        clock: Any = time.monotonic,
        wall_clock: Any = time.time,
    ) -> None:
        self._manager = manager
        self._policy = policy or McpPolicy()
        self._secrets = secret_store
        self._clock = clock
        self._wall_clock = wall_clock
        self._config: dict[str, ConfigServer] = {s.key: s for s in config_servers}
        # Bumped when a config server's definition is replaced (a package
        # update), so its old connection and discoveries become stale.
        self._config_revisions: dict[str, int] = {}
        self._state_lock = threading.RLock()
        self._key_locks: dict[str, threading.Lock] = {}
        self._connections: dict[str, _Connection] = {}
        self._connecting: dict[str, MCPClient] = {}
        self._status: dict[str, ServerStatus] = {}
        self._failed_at: dict[str, float] = {}
        # Keys with a background re-list running.
        self._relisting: set[str] = set()
        self._closed = False

    def attach_manager(self, manager: Any) -> None:
        """Give a runtime created before the agent store access to it."""
        self._manager = manager

    # ── Properties ────────────────────────────────────────────────

    @property
    def policy(self) -> McpPolicy:
        return self._policy

    @property
    def manager(self) -> Any:
        return self._manager

    @property
    def secret_store(self) -> Any:
        """The store holding managed servers' secrets (``None`` without one)."""
        return self._secrets

    @property
    def closed(self) -> bool:
        return self._closed

    def config_servers(self) -> list[ConfigServer]:
        return list(self._config.values())

    def config_server(self, key: str) -> ConfigServer | None:
        return self._config.get(key)

    def config_server_key(self, name: str) -> str | None:
        """Runtime key of the config server called *name* (case-insensitive)."""
        wanted = name.strip().lower()
        for key, server in list(self._config.items()):
            if server.spec.name.lower() == wanted:
                return key
        return None

    def replace_config_server(
        self, key: str, spec: ServerSpec, secrets: ServerSecrets
    ) -> None:
        """Swap a config server's definition; it reconnects on next use."""
        with self._state_lock:
            if key not in self._config:
                raise KeyError(key)
            self._config[key] = ConfigServer(key=key, spec=spec, secrets=secrets)
            self._config_revisions[key] = self._config_revisions.get(key, 0) + 1
        self._drop(key)
        self._failed_at.pop(key, None)
        self._set_status(key, ServerStatus(state="unchecked"))

    def live_clients(self) -> list[MCPClient]:
        with self._state_lock:
            return [conn.client for conn in self._connections.values()]

    # ── Status ────────────────────────────────────────────────────

    def status(self, key: str) -> ServerStatus:
        with self._state_lock:
            return self._status.get(key) or ServerStatus()

    def _set_status(self, key: str, status: ServerStatus) -> None:
        with self._state_lock:
            self._status[key] = status

    def _key_lock(self, key: str) -> threading.Lock:
        with self._state_lock:
            lock = self._key_locks.get(key)
            if lock is None:
                lock = self._key_locks[key] = threading.Lock()
            return lock

    def _drop(self, key: str) -> None:
        """Close and forget a key's connection (and any attempt in progress)."""
        with self._state_lock:
            conn = self._connections.pop(key, None)
            pending = self._connecting.pop(key, None)
        for client in (conn.client if conn else None, pending):
            if client is not None:
                try:
                    client.close()
                except Exception:
                    logger.debug("Failed to close MCP client %s", key, exc_info=True)

    # ── Managed catalog access ────────────────────────────────────

    def _server_row(self, server_id: str) -> dict[str, Any] | None:
        if self._manager is None:
            return None
        return self._manager.get_mcp_server(server_id)

    @staticmethod
    def spec_for_row(row: Mapping[str, Any]) -> ServerSpec:
        return ServerSpec.from_catalog(row["name"], row["transport"], row["config"])

    def _row_secrets(self, row: Mapping[str, Any]) -> ServerSecrets:
        if self._secrets is None or not row.get("secret_ref"):
            return ServerSecrets()
        return self._secrets.get(row["secret_ref"])

    def collect_secret_garbage(self) -> int:
        """Remove secrets no catalog row references (call once at startup)."""
        if self._manager is None or self._secrets is None:
            return 0
        try:
            return self._secrets.collect_garbage(self._manager.mcp_secret_refs())
        except Exception:
            logger.warning("MCP secret cleanup failed", exc_info=True)
            return 0

    # ── Connecting ────────────────────────────────────────────────

    def _discover(
        self,
        key: str,
        spec: ServerSpec,
        secrets: ServerSecrets,
        revision: int,
        *,
        still_current: Any,
        policy: McpPolicy | None = None,
    ) -> _Connection:
        """Connect, discover and list tools; publish only if still current.

        *policy* is passed for managed servers only (see
        :func:`build_transport`).
        """
        self._set_status(
            key,
            ServerStatus(
                state="connecting",
                checked_at=self._wall_clock(),
                revision=revision,
                tools=self.status(key).tools,
            ),
        )
        client: MCPClient | None = None
        try:
            client = MCPClient(build_transport(spec, secrets, policy=policy))
            with self._state_lock:
                self._connecting[key] = client
            client.discover()
            capabilities = client.capabilities
            tools = client.list_tools() if "tools" in capabilities else []
        except BaseException as exc:
            with self._state_lock:
                if self._connecting.get(key) is client:
                    self._connecting.pop(key, None)
            if client is not None:
                try:
                    client.close()
                except Exception:
                    logger.debug("Failed to close MCP client", exc_info=True)
            if still_current():
                code, message = _error_fields(exc)
                self._failed_at[key] = self._clock()
                self._set_status(
                    key,
                    ServerStatus(
                        state="error",
                        checked_at=self._wall_clock(),
                        error_code=code,
                        error=message,
                        revision=revision,
                    ),
                )
                logger.warning("MCP server %r unavailable: %s", spec.name, message)
            raise

        conn = _Connection(
            client=client,
            revision=revision,
            tools=tools,
            discovered_at=self._clock(),
        )
        with self._state_lock:
            if self._connecting.get(key) is client:
                self._connecting.pop(key, None)
            current = still_current() and not self._closed
            if current:
                self._connections[key] = conn
                self._failed_at.pop(key, None)
                self._status[key] = ServerStatus(
                    state="connected",
                    checked_at=self._wall_clock(),
                    tools=[
                        {
                            "name": t.name,
                            "title": t.metadata.get("title", ""),
                            "description": t.description,
                        }
                        for t in tools
                    ],
                    skipped_tools=client.skipped_tools,
                    protocol_version=client.protocol_version,
                    server_info=client.server_info,
                    capabilities=_capability_summary(capabilities),
                    revision=revision,
                )
        if not current:
            client.close()
            raise StaleServerError(f"MCP server {spec.name!r} changed during discovery")
        logger.info("MCP server %r: %d tools", spec.name, len(tools))
        return conn

    def _refresh_tools(self, key: str, conn: _Connection) -> _Connection:
        """Re-list tools on a live connection whose list went stale."""
        try:
            tools = (
                conn.client.list_tools() if "tools" in conn.client.capabilities else []
            )
        except Exception as exc:
            code, message = _error_fields(exc)
            fatal = code in _FATAL_CODES or conn.client.closed
            with self._state_lock:
                current = self._connections.get(key) is conn
                if current and fatal:
                    # Only this connection: a newer one or an attempt in
                    # progress is not touched.
                    self._connections.pop(key, None)
                    self._failed_at[key] = self._clock()
                    self._status[key] = ServerStatus(
                        state="error",
                        checked_at=self._wall_clock(),
                        error_code=code,
                        error=message,
                        revision=conn.revision,
                    )
                elif current:
                    # A slow or failing tools/list on a live connection: keep
                    # it and the tools it had, and list again after the
                    # backoff.
                    conn.discovered_at = (
                        self._clock()
                        - conn.client.tools_ttl_seconds
                        + RETRY_BACKOFF_SECONDS
                    )
            if current and fatal:
                try:
                    conn.client.close()
                except Exception:
                    logger.debug("Failed to close MCP client %s", key, exc_info=True)
            raise
        with self._state_lock:
            conn.tools = tools
            conn.discovered_at = self._clock()
            status = self._status.get(key)
            if (
                self._connections.get(key) is conn
                and status is not None
                and status.revision == conn.revision
            ):
                status.checked_at = self._wall_clock()
                status.tools = [
                    {
                        "name": t.name,
                        "title": t.metadata.get("title", ""),
                        "description": t.description,
                    }
                    for t in tools
                ]
                status.skipped_tools = conn.client.skipped_tools
        return conn

    def _tools_stale(self, conn: _Connection) -> bool:
        ttl = min(TOOLS_TTL_SECONDS, conn.client.tools_ttl_seconds)
        return self._clock() - conn.discovered_at > ttl

    def _schedule_relist(self, key: str, client: MCPClient) -> None:
        with self._state_lock:
            if self._closed or key in self._relisting:
                return
            self._relisting.add(key)
        threading.Thread(
            target=self._relist_worker,
            args=(key, client),
            name="alp-mcp-relist",
            daemon=True,
        ).start()

    def _relist_worker(self, key: str, client: MCPClient) -> None:
        """Re-list *client*'s tools while it is still the key's connection.

        Runs without the key lock: a long tool call holds the client's
        request lock, and the re-list waits for it in this thread instead
        of stalling tool resolution for other agents.
        """
        try:
            with self._state_lock:
                conn = self._connections.get(key)
            if conn is None or conn.client is not client or client.closed:
                return  # Not connected any more: discovery lists the tools.
            if self._tools_stale(conn):
                try:
                    self._refresh_tools(key, conn)
                except Exception as exc:
                    logger.info(
                        "MCP server %s: re-listing tools failed: %s",
                        key,
                        _error_fields(exc)[1],
                    )
        finally:
            with self._state_lock:
                self._relisting.discard(key)

    def _ensure(
        self,
        key: str,
        spec: ServerSpec,
        secrets_loader: Any,
        revision: int,
        *,
        still_current: Any,
        force: bool = False,
        policy: McpPolicy | None = None,
    ) -> _Connection:
        if self._closed:
            raise MCPTransportError("closed", "MCP runtime is shut down")
        with self._key_lock(key):
            with self._state_lock:
                conn = self._connections.get(key)
            if conn is not None and conn.revision == revision and not force:
                if conn.client.closed:
                    self._drop(key)
                else:
                    # Serve the current list and re-list in the background: a
                    # synchronous re-list would wait behind any long tool call
                    # holding the client.
                    if self._tools_stale(conn):
                        self._schedule_relist(key, conn.client)
                    return conn
            elif conn is not None:
                self._drop(key)
            failed_at = self._failed_at.get(key)
            if (
                not force
                and failed_at is not None
                and self._clock() - failed_at < RETRY_BACKOFF_SECONDS
            ):
                status = self.status(key)
                if status.revision == revision:
                    raise ServerUnavailableError(
                        status.error or "MCP server is unavailable"
                    )
            return self._discover(
                key,
                spec,
                secrets_loader(),
                revision,
                still_current=still_current,
                policy=policy,
            )

    def _ensure_managed(
        self, row: Mapping[str, Any], *, force: bool = False
    ) -> _Connection:
        server_id = row["id"]
        spec = self.spec_for_row(row)
        self._policy.check_spec(spec)
        revision = int(row["revision"])

        def still_current() -> bool:
            latest = self._server_row(server_id)
            return (
                latest is not None
                and latest["active"]
                and int(latest["revision"]) == revision
            )

        return self._ensure(
            server_id,
            spec,
            lambda: self._row_secrets(row),
            revision,
            still_current=still_current,
            force=force,
            policy=self._policy,
        )

    def _ensure_config(self, key: str, *, force: bool = False) -> _Connection:
        with self._state_lock:
            server = self._config.get(key)
            revision = self._config_revisions.get(key, 0)
        if server is None:
            raise KeyError(key)

        def still_current() -> bool:
            with self._state_lock:
                return (
                    self._config.get(key) is server
                    and self._config_revisions.get(key, 0) == revision
                )

        return self._ensure(
            key,
            server.spec,
            lambda: server.secrets,
            revision,
            still_current=still_current,
            force=force,
        )

    # ── Config servers ────────────────────────────────────────────

    def start_config_servers(self) -> None:
        """Connect every config-defined server once (failures are isolated)."""
        for key in list(self._config):
            try:
                self._ensure_config(key)
            except Exception:
                continue

    def config_tools(self, *, allowed_names: set[str] | None = None) -> list[BaseTool]:
        """Tools of connected config servers, upstream names, first wins."""
        tools: list[BaseTool] = []
        seen: set[str] = set()
        for key, server in list(self._config.items()):
            # Connects, reconnects a closed client, or schedules a re-list
            # once the list is older than its freshness window.
            try:
                conn = self._ensure_config(key)
            except Exception:
                continue
            server = self._config.get(key) or server
            for spec in conn.tools:
                if not server.spec.permits(spec.name):
                    continue
                if allowed_names and spec.name not in allowed_names:
                    continue
                if spec.name in seen:
                    continue
                seen.add(spec.name)
                tools.append(
                    ConfigMcpTool(self, key, spec, server_name=server.spec.name)
                )
        return tools

    def call_config_tool(
        self, key: str, name: str, arguments: dict[str, Any]
    ) -> ToolResult:
        server = self._config.get(key)
        if server is None or not server.spec.permits(name):
            return ToolResult(
                tool_name=name, content="MCP tool is not available", success=False
            )
        try:
            conn = self._ensure_config(key)
        except Exception as exc:
            return ToolResult(
                tool_name=name,
                content=f"MCP server unavailable: {_error_fields(exc)[1]}",
                success=False,
            )
        return self._call(key, conn, name, name, arguments)

    # ── Managed servers ───────────────────────────────────────────

    def agent_tools(self, agent: Mapping[str, Any]) -> list[BaseTool]:
        """Return exactly the MCP tools *agent* may use right now.

        Access is explicit: only servers the agent holds an active grant for,
        limited to the grant's tool selection (``None``: every tool the
        server's filters permit; ``[]``: none). ``[tools.mcp] servers``
        entries are granted by name, managed servers by ID. An archived agent
        and ``config["mcp_tools"] = false`` get nothing.
        """
        config = agent.get("config") or {}
        if isinstance(config, Mapping) and config.get("mcp_tools", True) is False:
            return []
        if agent.get("status") == "archived":
            return []
        agent_id = agent.get("id")
        if not agent_id or self._manager is None:
            return []
        try:
            grants = self._manager.grants(agent_id)
        except Exception:
            logger.warning("Failed to read MCP grants", exc_info=True)
            return []
        tools: list[BaseTool] = []
        seen: set[str] = set()
        for grant in grants.config_mcp:
            if not grant["active"]:
                continue
            key = self.config_server_key(grant["server_name"])
            if key is None:
                continue
            try:
                conn = self._ensure_config(key)
            except Exception:
                continue
            server = self._config.get(key)
            if server is None:
                continue
            selection = grant["tool_selection"]
            for spec in conn.tools:
                if not server.spec.permits(spec.name) or spec.name in seen:
                    continue
                if selection is not None and spec.name not in selection:
                    continue
                seen.add(spec.name)
                tools.append(
                    ConfigMcpTool(
                        self,
                        key,
                        spec,
                        agent_id=agent_id,
                        server_name=grant["server_name"],
                    )
                )
        if not self._policy.management_enabled or not grants.mcp:
            return tools
        try:
            rows = {row["id"]: row for row in self._manager.list_mcp_servers()}
        except Exception:
            logger.warning("Failed to read MCP servers", exc_info=True)
            return tools
        for binding in grants.mcp:
            row = rows.get(binding["server_id"])
            if row is None or not row["active"] or not binding["active"]:
                continue
            try:
                conn = self._ensure_managed(row)
            except Exception as exc:
                logger.info(
                    "Skipping MCP server %r for agent %s: %s",
                    row["name"],
                    agent_id,
                    _error_fields(exc)[1],
                )
                continue
            spec = self.spec_for_row(row)
            selection = binding["tool_selection"]
            for tool_spec in conn.tools:
                if not spec.permits(tool_spec.name):
                    continue
                if selection is not None and tool_spec.name not in selection:
                    continue
                tools.append(
                    ManagedMcpTool(
                        self,
                        agent_id=agent_id,
                        server_id=row["id"],
                        upstream_name=tool_spec.name,
                        spec=self._advertised_spec(row, tool_spec),
                    )
                )
        return tools

    def config_access(
        self, *, agent_id: str, server_name: str, upstream_name: str
    ) -> str | None:
        """Why *agent_id* may not call a config server's tool, or ``None``."""
        if self._manager is None:
            return "MCP server access is not available"
        try:
            grant = self._manager.config_mcp_grant(agent_id, server_name)
        except Exception:
            logger.warning("Failed to read MCP grant", exc_info=True)
            return "Could not verify access to the MCP server"
        if grant is None:
            return (
                "This agent no longer has access to the MCP server (it was "
                "revoked or turned off for this agent)."
            )
        key = self.config_server_key(server_name)
        server = self._config.get(key) if key else None
        selection = grant["tool_selection"]
        if server is None or not server.spec.permits(upstream_name):
            return "The MCP server no longer offers this tool"
        if selection is not None and upstream_name not in selection:
            return "This MCP tool is no longer allowed for this agent"
        return None

    @staticmethod
    def _advertised_spec(row: Mapping[str, Any], tool_spec: ToolSpec) -> ToolSpec:
        name = managed_tool_name(row["id"], tool_spec.name)
        description = tool_spec.description or tool_spec.metadata.get("title", "")
        label = f"[MCP server: {row['name']}]"
        return ToolSpec(
            name=name,
            description=f"{label} {description}".strip(),
            parameters=tool_spec.parameters,
            timeout_seconds=tool_spec.timeout_seconds,
            category="mcp",
            required_capabilities=["tool:invoke"],
            metadata={
                **tool_spec.metadata,
                "mcp_server_id": row["id"],
                "mcp_tool": tool_spec.name,
            },
        )

    def managed_access(
        self, *, agent_id: str, server_id: str, upstream_name: str
    ) -> tuple[dict[str, Any] | None, str]:
        """The live grant for one managed tool, or why the agent may not call it.

        Reads the grant only; it never connects to the server.
        """
        if self._manager is None or not self._policy.management_enabled:
            return None, "MCP server access is not available"
        try:
            grant = self._manager.mcp_grant_state(agent_id, server_id)
        except Exception:
            logger.warning("Failed to read MCP grant", exc_info=True)
            return None, "Could not verify access to the MCP server"
        if grant is None:
            return None, (
                "This agent no longer has access to the MCP server (it was "
                "turned off for this agent, deactivated or removed)."
            )
        try:
            spec = self.spec_for_row(grant)
        except ServerSpecError:
            return None, "The MCP server's saved configuration is invalid"
        selection = grant["tool_selection"]
        if not spec.permits(upstream_name) or (
            selection is not None and upstream_name not in selection
        ):
            return None, "This MCP tool is no longer allowed for this agent"
        return grant, ""

    def call_managed_tool(
        self,
        *,
        agent_id: str,
        server_id: str,
        upstream_name: str,
        advertised_name: str,
        arguments: dict[str, Any],
    ) -> ToolResult:
        """Check the live grant, then call the tool once."""

        def denied(message: str) -> ToolResult:
            return ToolResult(tool_name=advertised_name, content=message, success=False)

        grant, problem = self.managed_access(
            agent_id=agent_id, server_id=server_id, upstream_name=upstream_name
        )
        if grant is None:
            return denied(problem)
        try:
            conn = self._ensure_managed(grant)
        except Exception as exc:
            return denied(f"MCP server unavailable: {_error_fields(exc)[1]}")
        if not any(t.name == upstream_name for t in conn.tools):
            return denied("The MCP server no longer offers this tool")
        return self._call(server_id, conn, upstream_name, advertised_name, arguments)

    def _call(
        self,
        key: str,
        conn: _Connection,
        upstream_name: str,
        advertised_name: str,
        arguments: dict[str, Any],
    ) -> ToolResult:
        try:
            result = conn.client.call_tool(upstream_name, arguments)
        except MCPError as exc:
            return ToolResult(
                tool_name=advertised_name,
                content=f"MCP tool error: {exc.message[:500]}",
                success=False,
            )
        except Exception as exc:
            code, message = _error_fields(exc)
            if code in _FATAL_CODES:
                # The connection is gone. Do not retry: the server may have
                # executed the call before the failure.
                with self._state_lock:
                    current = self._connections.get(key)
                if current is conn:
                    self._drop(key)
                    self._failed_at[key] = self._clock()
                    self._set_status(
                        key,
                        ServerStatus(
                            state="error",
                            checked_at=self._wall_clock(),
                            error_code=code,
                            error=message,
                            revision=conn.revision,
                        ),
                    )
            return ToolResult(
                tool_name=advertised_name,
                content=f"MCP tool error: {message}. It was not retried "
                "automatically because the server may have run it.",
                success=False,
            )
        output_schema = next(
            (
                t.metadata.get("outputSchema")
                for t in conn.tools
                if t.name == upstream_name
            ),
            None,
        )
        text, is_error = render_tool_result(result, output_schema=output_schema)
        return ToolResult(
            tool_name=advertised_name,
            content=text,
            success=not is_error,
        )

    # ── Management operations ─────────────────────────────────────

    def invalidate(self, server_id: str, *, state: str = "unchecked") -> None:
        """Forget a managed server's connection after an edit or removal.

        Closing the client aborts calls still waiting on it; their side
        effects on the server, if any, cannot be undone.
        """
        self._drop(server_id)
        self._failed_at.pop(server_id, None)
        self._set_status(server_id, ServerStatus(state=state))

    def forget(self, server_id: str) -> None:
        """Drop all state of a deleted managed server."""
        self._drop(server_id)
        with self._state_lock:
            self._status.pop(server_id, None)
            self._failed_at.pop(server_id, None)
            self._key_locks.pop(server_id, None)

    def refresh(self, key: str) -> ServerStatus:
        """Reconnect and rediscover now (managed or config server)."""
        if key in self._config:
            try:
                self._ensure_config(key, force=True)
            except Exception:
                pass
            return self.status(key)
        row = self._server_row(key)
        if row is None:
            raise KeyError(key)
        if not row["active"]:
            raise ServerUnavailableError("Activate the MCP server first")
        try:
            self._ensure_managed(row, force=True)
        except PolicyError:
            raise
        except Exception:
            pass
        return self.status(key)

    def test(
        self,
        spec: ServerSpec,
        secrets: ServerSecrets,
        *,
        timeout: float = TEST_TIMEOUT_SECONDS,
        enforce_policy: bool = True,
    ) -> dict[str, Any]:
        """Discover the server and list its tools on a temporary connection.

        Nothing is persisted and no tool is called; the temporary connection
        is always closed. Config
        servers are operator configuration and pass ``enforce_policy=False``.
        """
        started = self._clock()
        report: dict[str, Any] = {
            "ok": False,
            "error_code": None,
            "error": None,
            "protocol_version": None,
            "server_info": {},
            "capabilities": {},
            "tools": [],
            "skipped_tools": [],
        }
        client: MCPClient | None = None
        try:
            if enforce_policy:
                self._policy.check_spec(spec)
            client = MCPClient(
                build_transport(
                    spec, secrets, policy=self._policy if enforce_policy else None
                )
            )
            client.discover(timeout=min(timeout, DISCOVERY_TIMEOUT))
            capabilities = client.capabilities
            tools = (
                client.list_tools(timeout=min(timeout, DISCOVERY_TIMEOUT))
                if "tools" in capabilities
                else []
            )
            report.update(
                ok=True,
                protocol_version=client.protocol_version,
                server_info=client.server_info,
                capabilities=_capability_summary(capabilities),
                tools=[
                    {
                        "name": t.name,
                        "title": t.metadata.get("title", ""),
                        "description": t.description,
                    }
                    for t in tools
                    if spec.permits(t.name)
                ],
                skipped_tools=client.skipped_tools,
            )
        except Exception as exc:
            code, message = _error_fields(exc)
            report.update(error_code=code, error=message)
        finally:
            if client is not None:
                try:
                    client.close()
                except Exception:
                    logger.debug("Failed to close test MCP client", exc_info=True)
        report["duration_ms"] = int((self._clock() - started) * 1000)
        return report

    def record_test(
        self, key: str, revision: int | None, report: Mapping[str, Any]
    ) -> None:
        """Store a saved server's test result as its health, unless stale."""
        if revision is not None:
            row = self._server_row(key)
            if row is None or int(row["revision"]) != revision:
                return
        with self._state_lock:
            if key in self._connections and report.get("ok"):
                return  # A live connection already reports its own health.
            self._status[key] = ServerStatus(
                state="connected" if report.get("ok") else "error",
                checked_at=self._wall_clock(),
                error_code=report.get("error_code"),
                error=report.get("error"),
                tools=list(report.get("tools") or []) if report.get("ok") else None,
                skipped_tools=list(report.get("skipped_tools") or []),
                protocol_version=report.get("protocol_version"),
                server_info=dict(report.get("server_info") or {}),
                capabilities=dict(report.get("capabilities") or {}),
                revision=revision,
            )
            if not report.get("ok"):
                self._failed_at[key] = self._clock()
            else:
                self._failed_at.pop(key, None)

    def close(self) -> None:
        """Close every connection this runtime owns. Idempotent."""
        with self._state_lock:
            self._closed = True
            keys = set(self._connections) | set(self._connecting)
        for key in keys:
            self._drop(key)


__all__ = [
    "ConfigMcpTool",
    "ConfigServer",
    "ManagedMcpTool",
    "McpRuntime",
    "RETRY_BACKOFF_SECONDS",
    "ServerStatus",
    "ServerUnavailableError",
    "StaleServerError",
    "build_transport",
    "managed_tool_name",
]

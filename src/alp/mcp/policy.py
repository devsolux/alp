"""Where managed MCP servers may run and connect.

ALP manages MCP servers from the web UI in two very different settings:

* **local** — the server process is bound to loopback (desktop app, ``alp
  serve`` on a laptop) or the CLI runs on the user's machine. Starting a
  stdio command the user picked is what they asked for, and local or LAN
  HTTP endpoints are intended targets.
* **restricted** — the API is reachable from other machines (``--host
  0.0.0.0``, a container or a hosted deployment). Anyone holding the API key
  could otherwise make the host start programs or probe its internal
  network. Command launch is unavailable, endpoints must be public HTTPS
  hosts, and ``[tools.mcp] allowed_hosts`` can narrow (or explicitly widen)
  the destinations. The connection itself goes through the SSRF guard's
  transport (:meth:`McpPolicy.http_transport`), so the host cannot resolve
  to a private address between the check and the connection.

``[tools.mcp] management`` selects the mode: ``auto`` (default) picks local
for a loopback bind and restricted otherwise; ``local`` and ``restricted``
force one; ``off`` turns UI management off and keeps managed servers
disconnected. Servers defined in ``config.toml`` are operator configuration
and are not subject to this policy.
"""

from __future__ import annotations

import ipaddress
import logging
from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import urlsplit

from alp.mcp.specs import ServerSpec

logger = logging.getLogger(__name__)

PolicyMode = Literal["local", "restricted", "off"]
MANAGEMENT_MODES = ("auto", "local", "restricted", "off")


class PolicyError(PermissionError):
    """The deployment policy forbids an MCP operation; *code* is stable."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _host_matches(host: str, pattern: str) -> bool:
    host = host.lower().rstrip(".")
    pattern = pattern.strip().lower().rstrip(".")
    if not pattern:
        return False
    if pattern.startswith("*."):
        suffix = pattern[1:]
        return host.endswith(suffix) and host != suffix[1:]
    return host == pattern


@dataclass(frozen=True, slots=True)
class McpPolicy:
    """The effective MCP management policy of one process."""

    mode: PolicyMode = "local"
    allowed_hosts: tuple[str, ...] = ()
    reason: str = ""

    @property
    def management_enabled(self) -> bool:
        return self.mode != "off"

    @property
    def allows_stdio(self) -> bool:
        return self.mode == "local"

    def describe(self) -> dict[str, Any]:
        """Public description for the UI (no secrets involved)."""
        return {
            "mode": self.mode,
            "management_enabled": self.management_enabled,
            "stdio_allowed": self.allows_stdio,
            "allowed_hosts": list(self.allowed_hosts),
            "reason": self.reason,
            "auth_methods": ["none", "bearer"],
        }

    def require_management(self) -> None:
        if not self.management_enabled:
            raise PolicyError(
                "management_disabled",
                'MCP server management is turned off ([tools.mcp] management = "off").',
            )

    def check_url(self, url: str) -> None:
        """Raise :class:`PolicyError` if *url* is not an allowed endpoint."""
        if self.mode == "local":
            return
        self.require_management()
        from alp.security.ssrf import check_ssrf, httpx_url

        # Judge the host httpx (the MCP transport) will connect to.
        try:
            url = httpx_url(url)
        except ValueError:
            raise PolicyError(
                "destination_not_allowed", "The server URL is not a valid URL."
            ) from None
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        if any(_host_matches(host, pattern) for pattern in self.allowed_hosts):
            return
        if self.allowed_hosts:
            raise PolicyError(
                "destination_not_allowed",
                f"{host} is not in [tools.mcp] allowed_hosts on this deployment.",
            )
        if parts.scheme.lower() != "https":
            raise PolicyError(
                "https_required",
                "This deployment only connects to MCP servers over HTTPS.",
            )
        try:
            literal = ipaddress.ip_address(host)
        except ValueError:
            literal = None
        if literal is not None and not literal.is_global:
            raise PolicyError(
                "destination_not_allowed",
                "This deployment does not connect to private or local addresses.",
            )
        problem = check_ssrf(url)
        if problem:
            raise PolicyError(
                "destination_not_allowed",
                "This deployment does not connect to private, local or "
                "metadata addresses.",
            )

    def http_transport(self, url: str) -> Any:
        """Return the httpx transport for a managed server at *url*, or None.

        In restricted mode the connection uses
        :class:`~alp.security.ssrf.SSRFGuardTransport`: it resolves the host
        once, refuses private and metadata answers and connects to the
        address it checked, without a proxy. :meth:`check_url` alone checks
        an earlier answer, which a DNS server can change before the connect.
        A host named in ``allowed_hosts`` is the operator's explicit choice
        and connects with httpx's own transport, as in local mode.
        """
        if self.mode != "restricted":
            return None
        from alp.security.ssrf import SSRFGuardTransport, httpx_url

        try:
            host = (urlsplit(httpx_url(url)).hostname or "").lower()
        except ValueError:
            host = ""
        if any(_host_matches(host, pattern) for pattern in self.allowed_hosts):
            return None
        return SSRFGuardTransport()

    def check_spec(self, spec: ServerSpec) -> None:
        """Raise :class:`PolicyError` if *spec* may not be saved or started."""
        self.require_management()
        if spec.transport == "stdio":
            if not self.allows_stdio:
                raise PolicyError(
                    "stdio_unavailable",
                    "Starting local commands (stdio servers) is only available "
                    "when ALP runs on your own computer. Use a Streamable HTTP "
                    "server here.",
                )
            return
        self.check_url(spec.url)


def resolve_policy(mcp_cfg: Any, *, bind_host: str | None) -> McpPolicy:
    """Return the policy for a process.

    *bind_host* is the API server's bind address, or ``None`` for CLI and SDK
    processes, which run on the user's own machine.
    """
    raw_mode = str(getattr(mcp_cfg, "management", "auto") or "auto").strip().lower()
    if raw_mode not in MANAGEMENT_MODES:
        logger.warning(
            "[tools.mcp] management = %r is not one of %s; using auto",
            raw_mode,
            ", ".join(MANAGEMENT_MODES),
        )
        raw_mode = "auto"
    allowed = tuple(
        str(host).strip()
        for host in (getattr(mcp_cfg, "allowed_hosts", None) or ())
        if str(host).strip()
    )
    if getattr(mcp_cfg, "enabled", True) is False:
        return McpPolicy("off", allowed, "MCP is disabled in config")
    if raw_mode == "off":
        return McpPolicy("off", allowed, "turned off in config")
    if raw_mode == "local":
        return McpPolicy("local", allowed, "set to local in config")
    if raw_mode == "restricted":
        return McpPolicy("restricted", allowed, "set to restricted in config")
    if bind_host is None:
        return McpPolicy("local", allowed, "command-line process")
    from alp.server.auth_middleware import is_loopback_bind_host

    if is_loopback_bind_host(bind_host):
        return McpPolicy("local", allowed, "server listens on loopback only")
    return McpPolicy("restricted", allowed, "server is reachable from the network")


__all__ = [
    "MANAGEMENT_MODES",
    "McpPolicy",
    "PolicyError",
    "PolicyMode",
    "resolve_policy",
]

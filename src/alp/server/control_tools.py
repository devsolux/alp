"""The operator chat's control tools for ``alp serve``.

``[server] control_tools = true`` gives the server agent the operator's
management tools: agents and their grants (:mod:`alp.tools.agent_control`),
skill packages (``skill_manage``), teams and team runs (``team_manage``) and,
with ``[tools.mcp] directory_search``, the MCP directory search. They are
built before the app exists, so they reach the app's agent store, scheduler,
MCP runtime, skill packages, directory client and team runtime through a
:class:`ControlToolBinding` that ``alp serve`` binds once the app is created.
The executor offers them only to runs an operator session started (see
:mod:`alp.server.operator`).
"""

from __future__ import annotations

import logging
import threading
from typing import Any

logger = logging.getLogger(__name__)


class ControlToolBinding:
    """Late binding from the control tools to the app's state."""

    def __init__(self) -> None:
        self._state: Any = None
        self._lock = threading.Lock()

    def bind(self, app_state: Any) -> None:
        with self._lock:
            self._state = app_state

    @property
    def state(self) -> Any:
        with self._lock:
            return self._state

    def agent_service(self) -> Any:
        """The app's :class:`~alp.agents.service.AgentService`, or ``None``."""
        state = self.state
        manager = getattr(state, "agent_manager", None)
        if manager is None:
            return None
        from alp.server.agent_manager_routes import agent_service

        return agent_service(state, manager)

    def skill_catalog(self) -> list[dict[str, Any]]:
        """Installed skill packages: ID, description and whether they can run."""
        state = self.state
        if state is None:
            return []
        from alp.agents.skill_access import skill_packages_for

        packages = skill_packages_for(state, getattr(state, "config", None))
        if packages is None:
            return []
        return [
            {
                "id": package.id,
                "description": package.description,
                "eligible": package.eligible,
            }
            for package in packages.list()
        ]

    def skill_packages(self) -> Any:
        """The app's :class:`~alp.skills.packages.SkillPackageService`."""
        state = self.state
        if state is None:
            return None
        from alp.agents.skill_access import skill_packages_for

        return skill_packages_for(state, getattr(state, "config", None))

    def mcp_directory(self) -> Any:
        """The app's MCP directory client (one cache and fetch limit)."""
        state = self.state
        if state is None:
            raise RuntimeError("The server is not ready yet.")
        from alp.server.mcp_directory_routes import get_mcp_directory

        return get_mcp_directory(state)

    def team_runtime(self) -> Any:
        """The app's :class:`~alp.teams.TeamRuntime`, or ``None``."""
        state = self.state
        if state is None or getattr(state, "agent_manager", None) is None:
            return None
        from alp.server.teams_routes import team_runtime

        return team_runtime(state)

    def connector_catalog(self) -> list[dict[str, Any]]:
        """Registered connectors and whether each is connected."""
        from concurrent.futures import ThreadPoolExecutor

        from alp.agents.service import registry_connector_status
        from alp.core.registry import ConnectorRegistry

        try:
            import alp.connectors  # noqa: F401 — registers the connectors
        except Exception:
            logger.debug("Connectors failed to import", exc_info=True)
        ids = sorted(ConnectorRegistry.keys())
        with ThreadPoolExecutor(max_workers=8) as pool:
            statuses = list(pool.map(registry_connector_status, ids))
        return [
            {"id": cid, "status": status}
            for cid, status in zip(ids, statuses, strict=True)
        ]


def build_control_tools(config: Any, binding: ControlToolBinding) -> list[Any]:
    """The control tools ``[server] control_tools`` turns on (else none)."""
    server = getattr(config, "server", None)
    if not getattr(server, "control_tools", False):
        return []
    from alp.tools.agent_control import (
        AgentConnectorManageTool,
        AgentManageTool,
        AgentMcpManageTool,
        AgentSkillManageTool,
    )
    from alp.tools.skill_manage import SkillManageTool

    tools: list[Any] = [
        AgentManageTool(binding.agent_service),
        AgentSkillManageTool(
            binding.agent_service, skill_catalog=binding.skill_catalog
        ),
        AgentMcpManageTool(binding.agent_service),
        AgentConnectorManageTool(
            binding.agent_service, connector_catalog=binding.connector_catalog
        ),
        SkillManageTool(binding.skill_packages),
    ]
    if getattr(getattr(config, "teams", None), "enabled", True):
        from alp.tools.team_control import TeamManageTool

        tools.append(TeamManageTool(binding.team_runtime))
    mcp = getattr(getattr(config, "tools", None), "mcp", None)
    if getattr(mcp, "directory_search", False) is True:
        from alp.tools.mcp_directory_search import McpDirectorySearchTool

        tools.append(McpDirectorySearchTool(binding.mcp_directory, enabled=True))
    return tools


__all__ = ["ControlToolBinding", "build_control_tools"]

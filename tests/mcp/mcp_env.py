"""Shared test environment: two managed stdio MCP servers and agents A, B, C.

Both servers publish ``echo`` (``alpha`` also publishes ``shout``). Every
active server is available to every agent by default. Agent A has its own
active rows for both, B turned ``alpha`` off (so it uses only ``beta``) and C
turned both off. Every tool call is
appended to ``calls.log`` as ``<server>:<tool>``.
"""

from __future__ import annotations

import sys
from pathlib import Path

from alp.agents.manager import AgentManager
from alp.mcp.policy import McpPolicy
from alp.mcp.runtime import McpRuntime, managed_tool_name
from alp.mcp.secrets import McpSecretStore
from alp.mcp.specs import ServerSecrets, build_spec

FAKE_SERVER = str(Path(__file__).with_name("fake_mcp_server.py"))

ALPHA_ECHO = managed_tool_name("alpha", "echo")
ALPHA_SHOUT = managed_tool_name("alpha", "shout")
BETA_ECHO = managed_tool_name("beta", "echo")


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class Env:
    """Two managed servers that both publish ``echo``; agents A, B and C.

    A is granted both servers, B only Beta (Alpha is turned off for it), C
    has both turned off.
    """

    def __init__(self, tmp_path: Path, *, policy: McpPolicy | None = None) -> None:
        self.tmp_path = tmp_path
        self.manager = AgentManager(str(tmp_path / "agents.db"))
        self.store = McpSecretStore(tmp_path / "secrets.json")
        self.clock = _Clock()
        self.runtime = McpRuntime(
            manager=self.manager,
            policy=policy or McpPolicy("local"),
            secret_store=self.store,
            clock=self.clock,
        )
        self.calls = tmp_path / "calls.log"
        self.alpha = self.add_server("alpha", "Alpha", tools="echo,shout")
        self.beta = self.add_server("beta", "Beta", tools="echo")
        self.a = self.manager.create_agent("A", "simple")
        self.b = self.manager.create_agent("B", "simple")
        self.c = self.manager.create_agent("C", "simple")
        self.manager.upsert_mcp_binding(self.a["id"], "alpha")
        self.manager.upsert_mcp_binding(self.a["id"], "beta")
        self.manager.upsert_mcp_binding(self.b["id"], "alpha", active=False)
        self.manager.upsert_mcp_binding(self.b["id"], "beta")
        self.manager.upsert_mcp_binding(self.c["id"], "alpha", active=False)
        self.manager.upsert_mcp_binding(self.c["id"], "beta", active=False)

    def add_server(self, server_id: str, name: str, *, tools: str = "echo", **env):
        values = {
            "FAKE_MCP_NAME": server_id,
            "FAKE_MCP_TOOLS": tools,
            "FAKE_MCP_CALLS": str(self.calls),
            **env,
        }
        spec = build_spec(
            name=name,
            transport="stdio",
            command=sys.executable,
            args=[FAKE_SERVER],
            env_keys=values.keys(),
        )
        ref = self.store.new_ref(server_id)
        self.store.put(ref, ServerSecrets(env=values))
        return self.manager.create_mcp_server(
            server_id=server_id,
            name=name,
            transport="stdio",
            config=spec.to_config(),
            secret_ref=ref,
        )

    def agent(self, agent: dict) -> dict:
        return self.manager.get_agent(agent["id"])

    def tools(self, agent: dict) -> dict:
        return {t.spec.name: t for t in self.runtime.agent_tools(self.agent(agent))}

    def call_log(self) -> list[str]:
        if not self.calls.exists():
            return []
        return self.calls.read_text().splitlines()

    def close(self) -> None:
        self.runtime.close()
        self.manager.close()

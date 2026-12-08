"""Effect classification and which calls ask for approval."""

from __future__ import annotations

import logging
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest

from alp.core.types import ToolResult
from alp.security.effects import (
    Effect,
    ExecutionPolicy,
    approval_reason,
    classify_effect,
)
from alp.tools._stubs import BaseTool, ToolSpec


class _Plugin(BaseTool):
    """A third-party tool (defined outside ``alp``)."""

    def __init__(self, name: str = "plugin_tool", caps: list[str] | None = None):
        self.tool_id = name
        self._caps = caps or []

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name=self.tool_id, description="x", required_capabilities=self._caps
        )

    def execute(self, **params: Any) -> ToolResult:
        return ToolResult(tool_name=self.tool_id, content="")


def _mcp_tool(*, read_only_hint: bool = False) -> BaseTool:
    from alp.tools.mcp_adapter import MCPToolAdapter

    return MCPToolAdapter(
        MagicMock(),
        ToolSpec(
            name="files_read",
            description="Read a file",
            metadata={"mcp_server_id": "files", "readOnlyHint": read_only_hint},
        ),
    )


@pytest.mark.parametrize(
    ("caps", "effect"),
    [
        ([], Effect.WRITE),  # unknown third-party code may change things
        (["file:read"], Effect.WRITE),
        (["file:write"], Effect.WRITE),
        (["channel:send"], Effect.SEND),
        (["system:admin"], Effect.ADMIN),
        (["code:execute"], Effect.PRIVILEGED),
    ],
)
def test_third_party_tools_follow_their_capabilities(caps, effect) -> None:
    assert classify_effect(_Plugin(caps=caps)).effect is effect


def test_a_plugin_borrowing_a_safe_builtin_name_is_an_unknown_write() -> None:
    info = classify_effect(_Plugin(name="calculator"))
    assert info.effect is Effect.WRITE
    assert approval_reason(_Plugin(name="calculator"), info) is None


def test_a_plugin_borrowing_a_privileged_name_stays_privileged() -> None:
    assert classify_effect(_Plugin(name="shell_exec")).effect is Effect.PRIVILEGED


def test_mcp_tools_are_writes_whatever_they_claim() -> None:
    tool = _mcp_tool(read_only_hint=True)
    info = classify_effect(tool)
    assert info.effect is Effect.WRITE
    assert info.advisory == "read-only"
    assert approval_reason(tool, info) == "changes data in a connected service"


def test_the_operator_can_trust_an_mcp_tool_as_a_read() -> None:
    tool = _mcp_tool()
    policy = ExecutionPolicy(trusted_read_tools=frozenset({"mcp:files/files_read"}))
    info = classify_effect(tool, {}, policy)
    assert info.effect is Effect.READ
    assert approval_reason(tool, info, policy) is None


def test_a_config_server_is_trusted_by_name_not_position() -> None:
    """Regression: the key was config-<n>, so reordering the list changed it."""
    from alp.mcp.runtime import ConfigMcpTool

    tool = ConfigMcpTool(
        object(),  # type: ignore[arg-type]
        "config-3",
        ToolSpec(name="search_issues", description="Search"),
        server_name="GitHub",
    )
    policy = ExecutionPolicy(
        trusted_read_tools=frozenset({"mcp:config:github/search_issues"})
    )
    info = classify_effect(tool, {}, policy)
    assert info.effect is Effect.READ
    assert info.qualified_name == "policy:config:github/search_issues"


@pytest.mark.parametrize(
    ("action", "effect"),
    [("list", Effect.READ), ("info", Effect.READ), ("create", Effect.ADMIN)],
)
def test_skill_manage_classifies_each_action(action, effect) -> None:
    from alp.tools.skill_manage import SkillManageTool

    assert classify_effect(SkillManageTool(), {"action": action}).effect is effect


@pytest.mark.parametrize(
    ("effect", "asks"),
    [
        (Effect.READ, False),
        (Effect.WRITE, False),
        (Effect.SEND, True),
        (Effect.ADMIN, True),
        (Effect.PRIVILEGED, True),
    ],
)
def test_which_effects_always_ask(effect, asks) -> None:
    caps = {
        Effect.READ: [],
        Effect.WRITE: [],
        Effect.SEND: ["channel:send"],
        Effect.ADMIN: ["system:admin"],
        Effect.PRIVILEGED: ["code:execute"],
    }[effect]
    tool = _Plugin(caps=caps)
    info = classify_effect(tool)
    assert (approval_reason(tool, info) is not None) is asks


def test_policy_limits_are_validated(caplog) -> None:
    config = SimpleNamespace(
        security=SimpleNamespace(
            enforce_tool_confirmation=True,
            trusted_read_tools=["mcp:a/b"],
            approval_timeout_seconds=5,
            max_approval_waiters=1000,
        )
    )
    with caplog.at_level(logging.WARNING):
        policy = ExecutionPolicy.from_config(config)
    assert policy.approval_timeout_seconds == 300
    assert policy.max_approval_waiters == 8
    assert policy.trusted_read_tools == frozenset({"mcp:a/b"})
    assert "approval_timeout_seconds" in caplog.text
    assert "max_approval_waiters" in caplog.text

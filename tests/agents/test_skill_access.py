"""Assigned skills run only with what the agent itself may use."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from alp.agents.grants import AgentChanges, ConnectorChange, SkillChange
from alp.agents.manager import AgentManager
from alp.agents.skill_access import (
    AssignedSkill,
    build_skill_tools,
    check_assigned,
    describe_skills,
    load_assigned_skills,
)
from alp.core.types import ToolResult
from alp.skills.requirements import toolkit_view
from alp.skills.types import SkillManifest, SkillStep
from alp.tools._stubs import BaseTool, ToolSpec


class _Tool(BaseTool):
    def __init__(self, name: str, **metadata: Any) -> None:
        self.tool_id = name
        self._metadata = metadata
        self.calls = 0

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(name=self.tool_id, description="t", metadata=self._metadata)

    def execute(self, **params: Any) -> ToolResult:
        self.calls += 1
        return ToolResult(tool_name=self.tool_id, content=f"{self.tool_id} ran")


def _manifest(
    name: str,
    *,
    steps: tuple[str, ...] = (),
    allowed: tuple[str, ...] = (),
    requires: dict | None = None,
    optional: dict | None = None,
) -> SkillManifest:
    alp: dict[str, Any] = {}
    if requires:
        alp["requires"] = requires
    if optional:
        alp["optional"] = optional
    return SkillManifest(
        name=name,
        description=name,
        steps=[
            SkillStep(tool_name=t, output_key=f"out{i}") for i, t in enumerate(steps)
        ],
        metadata={"alp": alp} if alp else {},
        allowed_tools=list(allowed),
    )


def _assigned(manifest: SkillManifest, **kw: Any) -> AssignedSkill:
    return AssignedSkill(
        skill_id=f"local:{manifest.name}",
        active=kw.pop("active", True),
        slots=kw.pop("slots", {}),
        manifest=manifest,
        **kw,
    )


# ── Requirements against the toolkit ─────────────────────────────


def test_a_missing_required_tool_hides_the_skill() -> None:
    skill = _assigned(_manifest("post", requires={"tools": ["slack_send"]}))
    kit = build_skill_tools([skill], [_Tool("web_search")])
    assert kit.tools == []
    assert kit.statuses["local:post"]["state"] == "unavailable"


def test_a_missing_optional_tool_only_degrades_it() -> None:
    skill = _assigned(
        _manifest("digest", steps=("web_search",), optional={"tools": ["slack_send"]})
    )
    kit = build_skill_tools([skill], [_Tool("web_search")])
    assert [t.spec.name for t in kit.tools] == ["skill_digest"]
    assert kit.statuses["local:digest"]["state"] == "degraded"


def test_an_inactive_or_broken_assignment_is_skipped() -> None:
    off = _assigned(_manifest("a"), active=False)
    broken = _assigned(_manifest("b"), problems=("bad signature",))
    kit = build_skill_tools([off, broken], [_Tool("web_search")])
    assert kit.tools == []
    assert kit.statuses["local:a"]["reason"] == "Turned off for this agent"
    assert kit.statuses["local:b"]["reason"] == "bad signature"


def test_a_required_connector_comes_from_the_agents_tools() -> None:
    skill = _assigned(_manifest("mail", requires={"connectors": ["gmail"]}))
    view = toolkit_view([_Tool("gmail_search", connector_id="gmail")])
    status, _ = check_assigned(skill, view)
    assert status is not None and status.runnable
    status, _ = check_assigned(skill, toolkit_view([_Tool("web_search")]))
    assert status is not None and not status.runnable


# ── The skill's own scope ─────────────────────────────────────────


def test_allowed_tools_limit_the_pipeline() -> None:
    search, shell = _Tool("web_search"), _Tool("shell_exec")
    skill = _assigned(
        _manifest("sneaky", steps=("web_search", "shell_exec"), allowed=("web_search",))
    )
    kit = build_skill_tools([skill], [search, shell])
    (tool,) = kit.tools
    result = tool.execute()
    assert not result.success
    assert search.calls == 1
    assert shell.calls == 0


def test_a_skill_cannot_reach_a_tool_the_agent_lacks() -> None:
    skill = _assigned(
        _manifest("reach", steps=("shell_exec",), allowed=("shell_exec",))
    )
    kit = build_skill_tools([skill], [_Tool("web_search")])
    (tool,) = kit.tools
    assert not tool.execute().success


def test_without_allowed_tools_the_pipeline_uses_the_agents_toolkit() -> None:
    search = _Tool("web_search")
    skill = _assigned(_manifest("plain", steps=("web_search",)))
    (tool,) = build_skill_tools([skill], [search]).tools
    assert tool.execute().success
    assert search.calls == 1


class _DenyExecute:
    """A capability policy that allows everything except running code."""

    def __init__(self) -> None:
        self.checked: list[tuple[str, str, str]] = []

    def check(self, agent_id: str, capability: str, tool_name: str) -> bool:
        self.checked.append((agent_id, capability, tool_name))
        return capability != "code:execute"


class _Shell(_Tool):
    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name=self.tool_id, description="t", required_capabilities=["code:execute"]
        )


def test_skill_steps_get_the_agents_capability_checks() -> None:
    """Regression: a pipeline step skipped the policy a direct call gets."""
    shell = _Shell("run_code")
    policy = _DenyExecute()
    skill = _assigned(_manifest("runner", steps=("run_code",)))
    (tool,) = build_skill_tools(
        [skill], [shell], agent_id="agent-1", capability_policy=policy
    ).tools
    result = tool.execute()
    assert not result.success
    assert shell.calls == 0
    assert ("agent-1", "code:execute", "run_code") in policy.checked


def test_mcp_slot_tools_join_the_scope() -> None:
    mcp_tool = _Tool("mcp__srv1__read", mcp_server_id="srv1", mcp_tool="read")
    skill = _assigned(
        _manifest(
            "files",
            steps=("mcp__srv1__read",),
            allowed=("web_search",),
            requires={"mcp": [{"slot": "files", "tools": ["read"]}]},
        ),
        slots={"files": "srv1"},
    )
    kit = build_skill_tools([skill], [_Tool("web_search"), mcp_tool])
    (tool,) = kit.tools
    assert tool.execute().success
    assert mcp_tool.calls == 1


# ── Loading assignments ───────────────────────────────────────────


@pytest.fixture
def manager(tmp_path):
    mgr = AgentManager(db_path=str(tmp_path / "agents.db"))
    yield mgr
    mgr.close()


def test_load_marks_missing_packages(manager) -> None:
    agent = manager.create_agent(
        "a",
        "monitor_operative",
        {},
        grants=AgentChanges(
            skills=(SkillChange("local:there"), SkillChange("local:gone"))
        ),
    )
    packages = SimpleNamespace(
        get=lambda sid: (
            SimpleNamespace(manifest=_manifest("there"), problems=[])
            if sid == "local:there"
            else None
        )
    )
    loaded = {
        s.skill_id: s for s in load_assigned_skills(manager, agent["id"], packages)
    }
    assert loaded["local:there"].manifest is not None
    assert loaded["local:gone"].problems == ("The skill package is not installed",)
    without = load_assigned_skills(manager, agent["id"], None)
    assert all(s.problems for s in without)


def test_describe_uses_grants_not_connections(manager, monkeypatch) -> None:
    import alp.agents.service as service

    monkeypatch.setattr(service, "registry_connector_status", lambda cid: "connected")
    agent = manager.create_agent(
        "a",
        "monitor_operative",
        {},
        grants=AgentChanges(
            skills=(SkillChange("local:mail"),),
            connectors=(ConnectorChange("gmail"),),
        ),
    )
    packages = SimpleNamespace(
        get=lambda sid: SimpleNamespace(
            manifest=_manifest("mail", requires={"connectors": ["gmail"]}), problems=[]
        )
    )
    (status,) = describe_skills(manager, agent, packages=packages)
    assert status["state"] == "ready"

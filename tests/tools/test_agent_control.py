"""Agent control tools: offered to operator runs only, changes bound to a plan."""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from typing import Any

import pytest

from alp.agents.manager import AgentManager
from alp.agents.service import AgentService
from alp.core.run_context import ACTOR_OPERATOR, Actor, RunContext, use_run
from alp.core.types import ToolCall
from alp.security.approvals import ApprovalBroker
from alp.tools._stubs import PREPARED_DIGEST_PARAM, ToolExecutor
from alp.tools.agent_control import (
    AgentConnectorManageTool,
    AgentManageTool,
    AgentMcpManageTool,
    AgentSkillManageTool,
)
from alp.tools.approval_store import ApprovalStore


class _Approver(ApprovalBroker):
    """Approves (or denies) every request and records what it was shown.

    *during* runs while the request waits, to change state under it.
    """

    def __init__(self, store: ApprovalStore, *, approve: bool = True) -> None:
        super().__init__(store, max_waiters=1)
        self.approve = approve
        self.shown: list[dict[str, Any]] = []
        self.during: Callable[[], None] | None = None

    def _await_decision(
        self, action: Any, run: Any, waiter: threading.Event, timeout: float
    ) -> None:
        self.shown.append(dict(action.preview or {}))
        if self.during is not None:
            self.during()
        self._store.decide(
            action.id,
            approved=self.approve,
            decided_by="test",
            operator_id=run.actor.operator_id,
        )


@pytest.fixture
def manager(tmp_path):
    mgr = AgentManager(db_path=str(tmp_path / "agents.db"))
    yield mgr
    mgr.close()


@pytest.fixture
def service(manager):
    return AgentService(
        manager,
        config_servers=lambda: ["github"],
        connector_status=lambda cid: {"gmail": "connected"}.get(cid, "unknown"),
        agent_type_known=lambda t: t in {"monitor_operative", "simple"},
        model_check=lambda _m: None,
    )


@pytest.fixture
def approver(tmp_path):
    store = ApprovalStore(str(tmp_path / "approvals.db"))
    yield _Approver(store)
    store.close()


def _run(approver: _Approver | None, *, control: bool = True) -> RunContext:
    return RunContext(
        actor=Actor(kind=ACTOR_OPERATOR, id="op_1", operator_id="op_1"),
        approver=approver,
        control_tools=control,
    )


def _executor(service: AgentService) -> ToolExecutor:
    return ToolExecutor(
        [
            AgentManageTool(service),
            AgentSkillManageTool(service),
            AgentMcpManageTool(service),
            AgentConnectorManageTool(service),
        ]
    )


def _call(executor: ToolExecutor, run: RunContext, tool: str, /, **args: Any):
    with use_run(run):
        result = executor.execute(
            ToolCall(id="c1", name=tool, arguments=json.dumps(args))
        )
    try:
        data = json.loads(result.content)
    except (TypeError, ValueError):
        data = None
    return result, data


# ── Offering and the control gate ─────────────────────────────────


def test_control_tools_are_hidden_from_runs_without_control(service) -> None:
    executor = _executor(service)
    with use_run(_run(None, control=False)):
        assert executor.get_openai_tools() == []
        assert executor.available_tools() == []
    with use_run(_run(None)):
        names = {t["function"]["name"] for t in executor.get_openai_tools()}
    assert names == {
        "agent_manage",
        "agent_skill_manage",
        "agent_mcp_manage",
        "agent_connector_manage",
    }


def test_a_run_without_control_cannot_call_them(service, approver) -> None:
    result, _ = _call(
        _executor(service), _run(approver, control=False), "agent_manage", action="list"
    )
    assert not result.success
    assert result.metadata["status"] == "control_disabled"
    assert approver.shown == []


def test_reads_run_without_approval(service, manager, approver) -> None:
    service.create(actor="test", name="scout")
    result, data = _call(
        _executor(service), _run(approver), "agent_manage", action="list"
    )
    assert result.success
    assert [a["name"] for a in data["agents"]] == ["scout"]
    assert approver.shown == []


# ── Changes: plan, approve, apply ─────────────────────────────────


def test_create_shows_the_plan_and_applies_it(service, manager, approver) -> None:
    result, data = _call(
        _executor(service),
        _run(approver),
        "agent_manage",
        action="create",
        name="scout",
        config={"instruction": "Watch arXiv for agent papers"},
    )
    assert result.success, result.content
    assert data["changed"] is True
    (agent,) = manager.list_agents()
    assert agent["name"] == "scout"
    assert agent["config"]["instruction"] == "Watch arXiv for agent papers"
    (card,) = approver.shown
    assert card["plan"]["summary"] == "Create agent 'scout'"
    assert any("instruction" in line for line in card["plan"]["changes"])
    revisions = manager.revisions(agent["id"])
    assert revisions[-1].actor == "chat:op_1"


def test_a_denied_change_changes_nothing(service, manager, approver) -> None:
    approver.approve = False
    result, _ = _call(
        _executor(service), _run(approver), "agent_manage", action="create", name="x"
    )
    assert not result.success
    assert manager.list_agents() == []


def test_a_run_without_an_approver_cannot_change(service, manager) -> None:
    result, _ = _call(
        _executor(service), _run(None), "agent_manage", action="create", name="x"
    )
    assert result.metadata["status"] == "approval_required"
    assert manager.list_agents() == []


def test_an_invalid_change_fails_before_asking(service, approver) -> None:
    result, data = _call(
        _executor(service),
        _run(approver),
        "agent_manage",
        action="create",
        name="x",
        config={"temperature": 9},
    )
    assert not result.success
    assert data["error"]["code"] == "invalid_config"
    assert approver.shown == []


def test_a_change_made_while_waiting_voids_the_approval(
    service, manager, approver
) -> None:
    agent = service.create(actor="test", name="scout")

    def edit_elsewhere() -> None:
        service.update(
            agent["id"],
            actor="ui",
            expected_revision=None,
            config={"instruction": "something else"},
        )

    approver.during = edit_elsewhere
    result, _ = _call(
        _executor(service),
        _run(approver),
        "agent_manage",
        action="update",
        agent="scout",
        config={"temperature": 0.2},
    )
    assert not result.success
    assert "changed" in result.content
    assert "temperature" not in manager.get_agent(agent["id"])["config"]


def test_nothing_to_change_does_not_ask(service, approver) -> None:
    service.create(actor="test", name="scout", config={"temperature": 0.2})
    result, data = _call(
        _executor(service),
        _run(approver),
        "agent_manage",
        action="update",
        agent="scout",
        config={"temperature": 0.2},
    )
    assert result.success
    assert data["changed"] is False
    assert approver.shown == []


def test_archive_by_name(service, manager, approver) -> None:
    agent = service.create(actor="test", name="scout")
    result, _ = _call(
        _executor(service),
        _run(approver),
        "agent_manage",
        action="archive",
        agent="Scout",
    )
    assert result.success, result.content
    assert manager.get_agent(agent["id"])["status"] == "archived"


def test_a_direct_execute_never_applies_a_change(service, manager) -> None:
    tool = AgentManageTool(service)
    result = tool.execute(action="create", name="x")
    assert not result.success
    assert json.loads(result.content)["error"]["code"] == "not_prepared"
    assert manager.list_agents() == []


def test_a_stale_digest_is_refused(service, manager) -> None:
    tool = AgentManageTool(service)
    result = tool.execute(
        action="create", name="x", **{PREPARED_DIGEST_PARAM: "0" * 64}
    )
    assert json.loads(result.content)["error"]["code"] == "plan_changed"
    assert manager.list_agents() == []


# ── Grants ────────────────────────────────────────────────────────


def test_grant_and_revoke_a_config_mcp_server(service, manager, approver) -> None:
    agent = service.create(actor="test", name="scout")
    executor = _executor(service)
    result, _ = _call(
        executor,
        _run(approver),
        "agent_mcp_manage",
        action="grant",
        agent="scout",
        server="config:github",
        tools=["search_issues"],
    )
    assert result.success, result.content
    grant = manager.config_mcp_grant(agent["id"], "github")
    assert grant["tool_selection"] == ["search_issues"]
    assert "Grant config_mcp github" in approver.shown[-1]["plan"]["changes"][0]

    result, _ = _call(
        executor,
        _run(approver),
        "agent_mcp_manage",
        action="revoke",
        agent="scout",
        server="config:github",
    )
    assert result.success, result.content
    assert manager.config_mcp_grant(agent["id"], "github") is None


def test_an_unknown_mcp_server_is_refused(service, approver) -> None:
    service.create(actor="test", name="scout")
    result, data = _call(
        _executor(service),
        _run(approver),
        "agent_mcp_manage",
        action="grant",
        agent="scout",
        server="nope",
    )
    assert data["error"]["code"] == "server_not_found"
    assert approver.shown == []


def test_a_managed_server_is_found_by_name(service, manager, approver) -> None:
    server = manager.create_mcp_server(
        server_id="srv_files",
        name="Files",
        transport="stdio",
        config={"command": "files-mcp"},
    )
    agent = service.create(actor="test", name="scout")
    result, _ = _call(
        _executor(service),
        _run(approver),
        "agent_mcp_manage",
        action="grant",
        agent="scout",
        server="files",
    )
    assert result.success, result.content
    assert manager.grants(agent["id"]).mcp[0]["server_id"] == server["id"]


def test_connectors_must_be_connected(service, manager, approver) -> None:
    agent = service.create(actor="test", name="scout")
    executor = _executor(service)
    result, data = _call(
        executor,
        _run(approver),
        "agent_connector_manage",
        action="grant",
        agent="scout",
        connector="notion",
    )
    assert data["error"]["code"] == "connector_not_found"
    result, _ = _call(
        executor,
        _run(approver),
        "agent_connector_manage",
        action="grant",
        agent="scout",
        connector="gmail",
        search=False,
    )
    assert result.success, result.content
    grant = manager.connector_grant(agent["id"], "gmail")
    assert grant["search"] is False


def test_assign_a_skill_without_a_catalog_warns(service, manager, approver) -> None:
    agent = service.create(actor="test", name="scout")
    result, _ = _call(
        _executor(service),
        _run(approver),
        "agent_skill_manage",
        action="assign",
        agent="scout",
        skill="builtin:email-draft",
    )
    assert result.success, result.content
    assert any(
        "could not be checked" in w for w in approver.shown[-1]["plan"]["warnings"]
    )
    (assigned,) = manager.grants(agent["id"]).skills
    assert assigned["skill_id"] == "builtin:email-draft"


def test_skill_list_reads_the_catalog(service, approver) -> None:
    service.create(actor="test", name="scout")
    tool = AgentSkillManageTool(
        service, skill_catalog=lambda: [{"id": "builtin:x", "eligible": True}]
    )
    executor = ToolExecutor([tool])
    result, data = _call(
        executor, _run(approver), "agent_skill_manage", action="list", agent="scout"
    )
    assert result.success
    assert data["installed"] == [{"id": "builtin:x", "eligible": True}]
    assert data["skills"] == []

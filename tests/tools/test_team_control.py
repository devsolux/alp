"""``team_manage``: reads run directly; changes and runs apply an approved plan."""

from __future__ import annotations

import json
from typing import Any

from alp.core.run_context import ACTOR_OPERATOR, Actor, RunContext, use_run
from alp.core.types import ToolCall
from alp.teams import TeamRuntime
from alp.teams.scheduler import TeamScheduler
from alp.tools._stubs import ToolExecutor
from alp.tools.team_control import TeamManageTool
from tests.teams.conftest import approvals, world  # noqa: F401
from tests.teams.fake_services import Approver, marketing_services
from tests.teams.team_engine import call, say


def _tool(world) -> ToolExecutor:  # noqa: F811
    runtime = TeamRuntime(world.service, world.runner, TeamScheduler(world.runner))
    return ToolExecutor([TeamManageTool(lambda: runtime)])


def _chat(approver: Any) -> RunContext:
    return RunContext(
        actor=Actor(kind=ACTOR_OPERATOR, id="op_1", operator_id="op_1"),
        approver=approver,
        control_tools=True,
    )


def _call(world, run: RunContext, **args: Any) -> tuple[Any, Any]:  # noqa: F811
    with use_run(run):
        result = _tool(world).execute(
            ToolCall(id="c1", name="team_manage", arguments=json.dumps(args))
        )
    try:
        return result, json.loads(result.content)
    except (TypeError, ValueError):
        return result, None


def _writer_team(world) -> dict[str, Any]:  # noqa: F811
    lead = world.agent("Lead")
    world.agent("Writer")
    return world.service.create(
        actor="test",
        name="Copy",
        lead=lead["id"],
        members=[{"agent": "Writer", "tools": ["instagram_draft_post"]}],
    )


def test_reads_need_no_approval(world, approvals) -> None:  # noqa: F811
    _writer_team(world)
    approver = Approver(approvals)
    result, data = _call(world, _chat(approver), action="list")
    assert result.success
    assert [t["name"] for t in data["teams"]] == ["Copy"]
    assert data["teams"][0]["lead"] == "Lead"
    assert approver.shown == []


def test_create_shows_the_plan_and_applies_it(world, approvals) -> None:  # noqa: F811
    lead = world.agent("Lead")
    world.agent("Writer")
    approver = Approver(approvals)
    result, data = _call(
        world,
        _chat(approver),
        action="create",
        name="Copy",
        lead=lead["id"],
        members=[{"agent": "Writer", "tools": ["web_search"]}],
    )
    assert result.success, result.content
    assert data["changed"] is True
    (shown,) = approver.shown
    assert shown["plan"]["summary"] == "Create team 'Copy'"
    assert any("Writer" in line for line in shown["plan"]["changes"])
    (team,) = world.service.list()
    (revision,) = world.service.store.get(team["id"], history=True)["revisions"]
    assert revision["actor"] == "chat:op_1"
    assert revision["changes"] == shown["plan"]["changes"]


def test_a_denied_change_does_nothing(world, approvals) -> None:  # noqa: F811
    team = _writer_team(world)
    result, _ = _call(
        world,
        _chat(Approver(approvals, deny=("*",))),
        action="pause",
        team=team["id"],
    )
    assert not result.success
    assert world.service.get(team["id"])["status"] == "active"


def test_a_team_that_changed_during_approval_is_not_changed(
    world,  # noqa: F811
    approvals,  # noqa: F811
) -> None:
    team = _writer_team(world)
    approver = Approver(approvals)
    approver.during = lambda: world.service.update(
        team["id"], actor="other", expected_revision=None, description="edited"
    )
    result, _ = _call(
        world, _chat(approver), action="update", team=team["id"], name="Renamed"
    )
    assert not result.success
    assert world.service.get(team["id"])["name"] == "Copy"


def test_member_errors_come_back_without_asking(world, approvals) -> None:  # noqa: F811
    team = _writer_team(world)
    approver = Approver(approvals)
    _, added = _call(
        world, _chat(approver), action="add_member", team=team["id"], agent="Writer"
    )
    assert added["error"]["code"] == "already_member"
    _, removed = _call(
        world, _chat(approver), action="remove_member", team=team["id"], agent="Lead"
    )
    assert removed["error"]["code"] == "lead_required"
    assert approver.shown == []


def test_a_run_is_previewed_and_its_members_ask_the_same_operator(
    world,  # noqa: F811
    approvals,  # noqa: F811
) -> None:
    services = marketing_services()
    instagram = services["instagram"]
    world.system.grants["Writer"] = [instagram]
    team = _writer_team(world)
    world.script(
        lead=[call("delegate", member="Writer", task="Draft"), say("Drafted")],
        Writer=[call("instagram_draft_post", text="hi"), say("Done")],
    )
    approver = Approver(approvals)
    chat = _chat(approver)
    events: list[str] = []
    chat.add_sink(lambda name, data: events.append(name))

    result, data = _call(world, chat, action="run", team=team["id"], task="Launch")

    assert result.success, result.content
    assert data["status"] == "completed"
    assert data["result"] == "Drafted"
    assert [d["status"] for d in data["delegations"]] == ["ok"]
    run_card, member_card = approver.shown
    lines = run_card["plan"]["changes"]
    assert any(
        line.startswith("member Writer") and "instagram_draft_post" in line
        for line in lines
    )
    assert member_card["tool"] == "instagram_draft_post"
    assert len(instagram.written("instagram_draft_post")) == 1
    assert "delegation_start" in events and "team_run_end" in events
    (run,) = world.runner.store.list_runs(team["id"])
    assert run["trigger"] == "chat"
    assert run["actor"] == "operator:op_1"


def test_a_run_of_a_team_that_cannot_run_is_refused(world, approvals) -> None:  # noqa: F811
    lead = world.agent("Lead", model="gpt-4o")
    team = world.service.create(actor="test", name="Cloud", lead=lead["id"])
    approver = Approver(approvals)
    _, data = _call(world, _chat(approver), action="run", team=team["id"], task="Go")
    assert data["error"]["code"] == "team_not_runnable"
    assert approver.shown == []


def test_without_an_approver_a_change_is_not_applied(world) -> None:  # noqa: F811
    team = _writer_team(world)
    result, _ = _call(world, _chat(None), action="archive", team=team["id"])
    assert not result.success
    assert world.service.get(team["id"])["status"] == "active"


def test_execute_alone_refuses_changes(world) -> None:  # noqa: F811
    team = _writer_team(world)
    runtime = TeamRuntime(world.service, world.runner, TeamScheduler(world.runner))
    result = TeamManageTool(lambda: runtime).execute(action="pause", team=team["id"])
    assert not result.success
    assert json.loads(result.content)["error"]["code"] == "not_prepared"

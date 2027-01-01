"""Team runs: delegation, limits, budgets, approvals, cancellation, recovery."""

from __future__ import annotations

import os
import socket
import time
from typing import Any

import pytest

from alp.teams.runner import RunBudget, TeamRunError, TeamRunner
from tests.teams.fake_services import Approver, marketing_services, operator_run
from tests.teams.team_engine import call, say, tool_results


def _agent(world, name: str) -> dict[str, Any]:
    return next(a for a in world.manager.list_agents() if a["name"] == name)


def _team(world, *members: Any, name: str = "Team", **kw: Any) -> dict[str, Any]:
    known = {a["name"] for a in world.manager.list_agents()}
    lead = _agent(world, "Lead") if "Lead" in known else world.agent("Lead")
    return world.service.create(
        actor="test", name=name, lead=lead["id"], members=list(members), **kw
    )


def _delegations(result: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []

    def walk(nodes: list[dict[str, Any]]) -> None:
        for node in nodes:
            out.append(node)
            walk(node["children"])

    walk(result["delegations"])
    return out


def _lead_saw(world) -> list[dict[str, Any]]:
    """What the delegate tool returned to the lead, in order."""
    return tool_results(world.engine.requests["lead"][-1])


# ── Delegation ────────────────────────────────────────────────────


def test_a_lead_delegates_and_the_run_is_recorded(world) -> None:
    world.agent("Writer")
    team = _team(world, {"agent": "Writer", "description": "writes copy"})
    world.script(
        lead=[call("delegate", member="Writer", task="Write a tagline"), say("Done")],
        Writer=[say("Fresh ideas, daily", tokens=40)],
    )
    events: list[str] = []
    parent = operator_run()
    parent.add_sink(lambda name, data: events.append(name))

    result = world.runner.run(team["id"], "Launch the product", parent=parent)

    run = result["run"]
    assert run["status"] == "completed"
    assert run["result"] == "Done"
    assert run["delegations"] == 1
    assert run["active"] is False
    # The lead's two turns and the member's one turn.
    assert run["tokens_used"] == 15 + 15 + 40
    (delegation,) = result["delegations"]
    assert delegation["status"] == "ok"
    assert delegation["result"] == "Fresh ideas, daily"
    assert delegation["depth"] == 1
    assert delegation["tokens_used"] == 40
    assert delegation["trace_id"]
    seen = _lead_saw(world)[0]
    assert seen["status"] == "ok"
    assert seen["content"] == "Fresh ideas, daily"
    for name in (
        "team_run_start",
        "delegation_start",
        "delegation_end",
        "team_run_end",
    ):
        assert name in events
    assert events.index("team_run_start") < events.index("delegation_start")
    assert events.index("delegation_end") < events.index("team_run_end")
    # The member's usage counts toward its own totals.
    assert _agent(world, "Writer")["total_tokens"] == 40


def test_context_is_shared_only_with_members_allowed_to_receive_it(world) -> None:
    world.agent("Open")
    world.agent("Closed")
    team = _team(
        world,
        {"agent": "Open", "share_context": True},
        {"agent": "Closed"},
    )
    world.script(
        lead=[
            call("delegate", member="Open", task="Task A", context="secret plan"),
            call(
                "delegate", "c2", member="Closed", task="Task B", context="secret plan"
            ),
            say("Done"),
        ],
    )
    world.runner.run(team["id"], "Go")

    def text(who: str) -> str:
        return "\n".join(str(m.content) for m in world.engine.requests[who][0])

    assert "secret plan" in text("Open")
    assert "secret plan" not in text("Closed")
    assert "Task B" in text("Closed")


def test_members_get_only_the_tools_their_membership_names(world) -> None:
    services = marketing_services()
    world.agent("Writer")
    world.system.grants["Writer"] = [services["instagram"]]
    team = _team(world, {"agent": "Writer", "tools": ["instagram_draft_post"]})
    world.script(lead=[call("delegate", member="Writer", task="Draft"), say("Done")])

    world.runner.run(team["id"], "Go")

    (writer_tools,) = world.engine.tools["Writer"]
    assert "instagram_draft_post" in writer_tools
    assert "instagram_publish_post" not in writer_tools
    assert "delegate" not in writer_tools
    assert "delegate" in world.engine.tools["lead"][0]
    # The lead holds no Instagram tool of its own.
    assert not any(t.startswith("instagram") for t in world.engine.tools["lead"][0])


def test_an_unknown_member_is_reported_to_the_lead(world) -> None:
    world.agent("Writer")
    team = _team(world, {"agent": "Writer"})
    world.script(lead=[call("delegate", member="Nobody", task="x"), say("Done")])

    result = world.runner.run(team["id"], "Go")

    assert result["run"]["status"] == "completed"
    assert result["delegations"] == []
    assert "Writer" not in world.engine.requests
    # The tool's schema names the members, so the call never reaches a member.
    refusal = str(world.engine.requests["lead"][-1][-1].content)
    assert "must be one of" in refusal
    assert "Writer" in refusal


def test_a_lead_cannot_delegate_to_itself(world) -> None:
    world.agent("Writer")
    team = _team(world, {"agent": "Writer"})
    world.script(lead=[call("delegate", member="Lead", task="x"), say("Done")])

    result = world.runner.run(team["id"], "Go")

    assert result["delegations"] == []
    assert world.engine.requests.keys() == {"lead"}


def test_a_failing_member_is_reported_and_the_run_goes_on(world) -> None:
    world.agent("Writer")
    team = _team(world, {"agent": "Writer"})
    world.script(
        lead=[call("delegate", member="Writer", task="x"), say("Reported")],
        Writer=[{"raise": RuntimeError("engine down")}],
    )

    result = world.runner.run(team["id"], "Go")

    assert result["run"]["status"] == "completed"
    (delegation,) = result["delegations"]
    assert delegation["status"] == "failed"
    assert _lead_saw(world)[0]["status"] == "failed"


# ── Nested teams and depth ────────────────────────────────────────


def _nested(world) -> dict[str, Any]:
    """Team "Top" (lead Lead) has member Sub, who leads team "Inner" with B."""
    sub = world.agent("Sub")
    world.agent("B")
    inner = world.service.create(
        actor="test", name="Inner", lead=sub["id"], members=["B"]
    )
    return _team(world, {"agent": "Sub", "leads_team": inner["id"]}, name="Top")


def test_a_member_that_leads_a_team_delegates_within_the_depth_limit(world) -> None:
    top = _nested(world)
    world.script(
        lead=[call("delegate", member="Sub", task="Plan"), say("Done")],
        Sub=[call("delegate", member="B", task="Detail"), say("Sub done")],
        B=[say("B done")],
    )

    result = world.runner.run(top["id"], "Go")

    (sub,) = result["delegations"]
    assert sub["status"] == "ok"
    (b,) = sub["children"]
    assert b["status"] == "ok"
    assert b["depth"] == 2
    assert b["parent_id"] == sub["id"]
    assert result["run"]["delegations"] == 2


def test_no_delegate_tool_past_the_depth_limit(world) -> None:
    top = _nested(world)
    world.with_limits(max_depth=1)
    world.script(lead=[call("delegate", member="Sub", task="Plan"), say("Done")])

    world.runner.run(top["id"], "Go")

    assert "delegate" not in world.engine.tools["Sub"][0]
    assert "B" not in world.engine.requests


def test_nested_delegation_shares_the_root_runs_active_slots(world) -> None:
    top = _nested(world)
    world.with_limits(max_active_delegations=1)
    world.script(
        lead=[call("delegate", member="Sub", task="Plan"), say("Done")],
        Sub=[call("delegate", member="B", task="Detail"), say("Sub done")],
    )

    result = world.runner.run(top["id"], "Go")

    (sub,) = result["delegations"]
    (b,) = sub["children"]
    assert b["status"] == "busy"
    # A delegation that never ran is not counted.
    assert result["run"]["delegations"] == 1
    assert "B" not in world.engine.requests


# ── Limits and budgets ────────────────────────────────────────────


def test_the_delegation_count_is_limited_per_run(world) -> None:
    world.with_limits(max_delegations=2)
    world.agent("Writer")
    team = _team(world, {"agent": "Writer"})
    world.script(
        lead=[
            call("delegate", member="Writer", task="one"),
            call("delegate", member="Writer", task="two"),
            call("delegate", member="Writer", task="three"),
            say("Done"),
        ],
    )

    result = world.runner.run(team["id"], "Go")

    statuses = [d["status"] for d in result["delegations"]]
    assert statuses == ["ok", "ok", "refused"]
    assert "all 2 delegations" in result["delegations"][2]["reason"]
    assert result["run"]["delegations"] == 2


def test_the_token_budget_stops_dispatch(world) -> None:
    world.with_limits(run_token_budget=4_010, delegation_token_reservation=4_000)
    world.agent("Writer")
    team = _team(world, {"agent": "Writer"})
    world.script(
        lead=[
            call("delegate", member="Writer", task="one"),
            call("delegate", member="Writer", task="two"),
            say("Done"),
        ],
    )

    result = world.runner.run(team["id"], "Go")

    first, second = result["delegations"]
    assert first["status"] == "ok"
    assert first["tokens_reserved"] == 4_000
    assert second["status"] == "refused"
    assert "token budget" in second["reason"]
    # The member's turn is capped by the reservation.
    assert world.engine.max_tokens["Writer"] == [4_000]


def test_a_member_without_budget_left_is_refused(world) -> None:
    world.agent("Writer", max_total_tokens=1_000)
    team = _team(world, {"agent": "Writer"})
    world.script(lead=[call("delegate", member="Writer", task="x"), say("Done")])

    result = world.runner.run(team["id"], "Go")

    (delegation,) = result["delegations"]
    assert delegation["status"] == "refused"
    assert "1000 tokens" in delegation["reason"]
    assert "Writer" not in world.engine.requests


def test_a_busy_member_is_reported_busy(world) -> None:
    writer = world.agent("Writer")
    team = _team(world, {"agent": "Writer"})
    world.script(lead=[call("delegate", member="Writer", task="x"), say("Done")])
    token = world.manager.start_tick(writer["id"])
    try:
        result = world.runner.run(team["id"], "Go")
    finally:
        world.manager.end_tick(writer["id"], token)

    (delegation,) = result["delegations"]
    assert delegation["status"] == "busy"
    assert result["run"]["delegations"] == 0


def test_run_budget_reserves_settles_and_stops_after_unknown_usage() -> None:
    budget = RunBudget(10_000)
    assert budget.reserve(4_000) is None
    assert budget.reserve(4_000) is None
    assert budget.reserve(4_000) is not None  # 2 000 free
    budget.settle(4_000, 100)
    budget.release(4_000)
    assert budget.to_json() == {
        "total": 10_000,
        "used": 100,
        "reserved": 0,
        "unknown": False,
    }
    assert budget.reserve(4_000) is None
    budget.settle(4_000, None)
    assert budget.to_json()["unknown"] is True
    assert "unknown" in (budget.reserve(1) or "")


# ── Remote models ─────────────────────────────────────────────────


def test_a_member_on_a_remote_model_needs_the_teams_opt_in(world) -> None:
    world.agent("Cloud", model="gpt-4o")
    team = _team(world, {"agent": "Cloud"})
    world.script(lead=[call("delegate", member="Cloud", task="x"), say("Done")])

    result = world.runner.run(team["id"], "Go")

    (delegation,) = result["delegations"]
    assert delegation["status"] == "unavailable"
    assert "remote models" in delegation["reason"]
    assert "Cloud" not in world.engine.requests


def test_a_lead_on_a_remote_model_blocks_the_run(world) -> None:
    lead = world.agent("Lead", model="gpt-4o")
    team = world.service.create(actor="test", name="T", lead=lead["id"])
    with pytest.raises(TeamRunError) as exc:
        world.runner.run(team["id"], "Go")
    assert exc.value.code == "team_not_runnable"
    assert world.runner.store.list_runs(team["id"]) == []


# ── Approvals ─────────────────────────────────────────────────────


def _publisher(world) -> tuple[dict[str, Any], Any]:
    services = marketing_services()
    instagram = services["instagram"]
    world.agent("Writer")
    world.system.grants["Writer"] = [instagram]
    team = _team(world, {"agent": "Writer", "tools": ["instagram_publish_post"]})
    world.script(
        lead=[call("delegate", member="Writer", task="Publish"), say("Done")],
        Writer=[call("instagram_publish_post", id="p1"), say("Handled")],
    )
    return team, instagram


def test_a_guarded_action_without_an_approver_needs_review(world) -> None:
    team, instagram = _publisher(world)

    result = world.runner.run(team["id"], "Go")

    assert instagram.written("instagram_publish_post") == []
    assert result["run"]["status"] == "review_needed"
    assert "instagram_publish_post" in result["run"]["reason"]
    (delegation,) = result["delegations"]
    assert delegation["status"] == "review_needed"
    assert _lead_saw(world)[0]["status"] == "review_needed"


def test_an_operator_approves_a_members_action(world, approvals) -> None:
    team, instagram = _publisher(world)
    approver = Approver(approvals)

    result = world.runner.run(team["id"], "Go", parent=operator_run(approver))

    assert instagram.written("instagram_publish_post") == [{"id": "p1"}]
    assert result["run"]["status"] == "completed"
    assert result["delegations"][0]["status"] == "ok"
    assert len(approver.shown) == 1


def test_an_operator_denies_a_members_action(world, approvals) -> None:
    team, instagram = _publisher(world)
    approver = Approver(approvals, deny=("*",))

    result = world.runner.run(team["id"], "Go", parent=operator_run(approver))

    assert instagram.written("instagram_publish_post") == []
    assert result["run"]["status"] == "completed"
    assert len(approver.shown) == 1


def _events(run: Any) -> list[tuple[str, dict[str, Any]]]:
    events: list[tuple[str, dict[str, Any]]] = []
    run.add_sink(lambda name, data: events.append((name, data)))
    return events


def _only(events: list[tuple[str, dict[str, Any]]], name: str) -> dict[str, Any]:
    (data,) = [data for seen, data in events if seen == name]
    return data


def test_a_members_approval_names_the_run_its_delegation_started(
    world, approvals
) -> None:
    team, _ = _publisher(world)
    parent = operator_run(Approver(approvals))
    events = _events(parent)

    world.runner.run(team["id"], "Go", parent=parent)

    start = _only(events, "delegation_start")
    end = _only(events, "delegation_end")
    asked = _only(events, "approval_required")
    member_run_id = start["member_run_id"]
    # The lead's run emits the delegation; the member's own run asks.
    assert member_run_id
    assert member_run_id != start["run_id"]
    assert end["member_run_id"] == member_run_id
    assert asked["run_id"] == member_run_id
    assert asked["parent_run_id"] == start["run_id"]
    assert _only(events, "approval_decision")["run_id"] == member_run_id


def test_a_nested_members_approval_names_its_own_delegation(world, approvals) -> None:
    services = marketing_services()
    sub = world.agent("Sub")
    world.agent("B")
    world.system.grants["B"] = [services["instagram"]]
    inner = world.service.create(
        actor="test",
        name="Inner",
        lead=sub["id"],
        members=[{"agent": "B", "tools": ["instagram_publish_post"]}],
    )
    top = _team(world, {"agent": "Sub", "leads_team": inner["id"]}, name="Top")
    world.script(
        lead=[call("delegate", member="Sub", task="Plan"), say("Done")],
        Sub=[call("delegate", member="B", task="Publish"), say("Sub done")],
        B=[call("instagram_publish_post", id="p1"), say("B done")],
    )
    parent = operator_run(Approver(approvals))
    events = _events(parent)

    world.runner.run(top["id"], "Go", parent=parent)

    starts = {d["agent_name"]: d for n, d in events if n == "delegation_start"}
    asked = _only(events, "approval_required")
    assert asked["run_id"] == starts["B"]["member_run_id"]
    assert asked["run_id"] != starts["Sub"]["member_run_id"]
    # B's delegation is emitted from Sub's run.
    assert starts["B"]["run_id"] == starts["Sub"]["member_run_id"]


def test_a_refused_delegation_names_no_member_run(world) -> None:
    world.agent("Writer", max_total_tokens=1_000)
    team = _team(world, {"agent": "Writer"})
    world.script(lead=[call("delegate", member="Writer", task="x"), say("Done")])
    parent = operator_run()
    events = _events(parent)

    world.runner.run(team["id"], "Go", parent=parent)

    assert _only(events, "delegation_start")["member_run_id"] == ""
    assert _only(events, "delegation_end")["member_run_id"] == ""


# ── Admission ─────────────────────────────────────────────────────


def test_an_idempotency_key_returns_the_same_run(world) -> None:
    world.agent("Writer")
    team = _team(world, {"agent": "Writer"})
    first = world.runner.run(team["id"], "Go", idempotency_key="k1")
    calls_before = len(world.engine.requests["lead"])

    again = world.runner.run(team["id"], "Go", idempotency_key="k1")

    assert again["run"]["id"] == first["run"]["id"]
    assert len(world.engine.requests["lead"]) == calls_before
    with pytest.raises(TeamRunError) as exc:
        world.runner.run(team["id"], "Something else", idempotency_key="k1")
    assert exc.value.code == "idempotency_conflict"


def test_root_runs_are_limited(world) -> None:
    world.with_limits(max_root_runs=1)
    team = _team(world)
    ticket = world.runner.admit(team["id"], "Go")
    with pytest.raises(TeamRunError) as exc:
        world.runner.admit(team["id"], "Again")
    assert exc.value.code == "busy"
    assert exc.value.status_code == 429
    world.runner.execute(ticket)
    # The slot is free again.
    world.runner.run(team["id"], "Again")


@pytest.mark.parametrize(
    ("task", "code"), [("", "task_required"), ("x" * 20_000, "task_too_long")]
)
def test_a_task_is_checked(world, task, code) -> None:
    team = _team(world)
    with pytest.raises(TeamRunError) as exc:
        world.runner.admit(team["id"], task)
    assert exc.value.code == code


def test_a_paused_team_does_not_run(world) -> None:
    team = _team(world)
    world.service.set_status(team["id"], "paused", actor="test")
    with pytest.raises(TeamRunError) as exc:
        world.runner.admit(team["id"], "Go")
    assert exc.value.code == "team_not_active"


def test_pausing_a_team_stops_new_delegations(world) -> None:
    world.agent("Writer")
    team = _team(world, {"agent": "Writer"})

    def pause_then_delegate(_messages):
        world.service.set_status(team["id"], "paused", actor="test")
        return call("delegate", member="Writer", task="x")

    world.script(lead=[pause_then_delegate, say("Stopped")])

    result = world.runner.run(team["id"], "Go")

    (delegation,) = result["delegations"]
    assert delegation["status"] == "cancelled"
    assert "paused" in delegation["reason"]
    assert "Writer" not in world.engine.requests


# ── Cancel, timeout, recovery ─────────────────────────────────────


def test_cancelling_a_run_stops_it(world) -> None:
    world.agent("Writer")
    team = _team(world, {"agent": "Writer"})

    def cancel_run(_messages):
        (run_id,) = world.runner.active_runs()
        assert world.runner.cancel(run_id) is True
        return say("partial")

    world.script(
        lead=[
            call("delegate", member="Writer", task="one"),
            call("delegate", member="Writer", task="two"),
            say("Done"),
        ],
        Writer=[cancel_run],
    )

    result = world.runner.run(team["id"], "Go")

    assert result["run"]["status"] == "cancelled"
    assert [d["status"] for d in result["delegations"]][0] == "cancelled"
    assert len(world.engine.requests["Writer"]) == 1
    assert world.runner.cancel(result["run"]["id"]) is False


def test_the_run_deadline_times_it_out(world) -> None:
    # The deadline leaves the lead's first turn time to delegate even on a
    # loaded machine (the full suite runs with -n auto); the member then
    # overruns it.
    world.with_limits(run_timeout_seconds=10)
    world.agent("Writer")
    team = _team(world, {"agent": "Writer"})

    def slow(_messages):
        time.sleep(10.5)
        return say("late")

    world.script(
        lead=[call("delegate", member="Writer", task="x"), say("Done")],
        Writer=[slow],
    )

    started = time.monotonic()
    result = world.runner.run(team["id"], "Go")

    assert result["run"]["status"] == "timeout"
    assert time.monotonic() - started < 30
    (delegation,) = result["delegations"]
    assert delegation["status"] == "timeout"


def test_recover_marks_runs_of_a_stopped_process_interrupted(world) -> None:
    team = _team(world)
    store = world.runner.store
    store.insert_run(
        run_id="tr_dead",
        team=team,
        actor="api:api",
        trigger="api",
        task="x",
        idempotency_key=None,
        request_digest="d",
    )
    dead = f"{socket.gethostname()}:{_unused_pid()}"
    with world.manager.transaction() as conn:
        conn.execute("UPDATE team_runs SET owner = ? WHERE id = 'tr_dead'", (dead,))

    assert world.runner.recover() == ["tr_dead"]
    assert store.get_run("tr_dead")["status"] == "interrupted"


def _unused_pid() -> int:
    pid = 4_000_000
    while True:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return pid
        except PermissionError:
            pass
        pid += 1


def test_a_run_is_audited(world, tmp_path) -> None:
    from alp.security.audit import AuditLogger
    from alp.security.types import SecurityEventType

    audit = AuditLogger(db_path=str(tmp_path / "audit.db"))
    team = _team(world)
    runner = TeamRunner(world.service, world.executor, audit=audit)
    result = runner.run(team["id"], "Go")

    (event,) = audit.query()
    audit.close()
    assert event.event_type == SecurityEventType.ACTION_OUTCOME
    assert event.action_taken == "completed"
    assert f"team_run={result['run']['id']}" in event.content_preview
    assert "actor=scheduler:team-scheduler" in event.content_preview

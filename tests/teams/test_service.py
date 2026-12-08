"""Team service: validation, plans, lead rules and the run scope."""

from __future__ import annotations

import pytest

from alp.agents.service import AgentService, AgentServiceError
from alp.teams.limits import TeamLimits, check_override
from alp.teams.service import TeamServiceError


def _create(world, **kw):
    lead = kw.pop("lead", None) or world.agent("Lead")["id"]
    return world.service.create(
        actor="test", name=kw.pop("name", "Team"), lead=lead, **kw
    )


# ── Validation ────────────────────────────────────────────────────


def test_create_plans_members_scope_and_expansion(world) -> None:
    lead = world.agent("Lead")
    world.agent("Writer")
    plan = world.service.plan_create(
        name="Marketing",
        lead=lead["id"],
        members=[
            {
                "agent": "Writer",
                "tools": ["web_search", "draft"],
                "share_context": True,
            },
            {"agent": "Lead", "tools": ["web_search"]},
        ],
    )
    data = plan.to_json()
    assert data["summary"] == "Create team 'Marketing'"
    assert data["spec"]["members"][0]["role"] == "lead"
    assert data["scope"]["expansion"] == ["draft"]
    writer = next(a for a in data["scope"]["agents"] if a["name"] == "Writer")
    assert writer["data"] == ["task", "lead context"]
    assert writer["tools"] == ["draft", "web_search"]
    assert any("tools the lead does not hold" in w for w in data["warnings"])
    team = world.service.apply(plan, actor="test")
    assert team["revision"] == 1
    assert [m["role"] for m in team["members"]] == ["lead", "member"]


@pytest.mark.parametrize(
    ("members", "code"),
    [
        ([{"agent": "Writer"}, {"agent": "writer"}], "duplicate_member"),
        ([{"agent": "Nobody"}], "agent_not_found"),
        ([{"agent": "Writer", "tools": ["*"]}], "invalid_scope"),
        ([{"agent": "Writer", "tools": ["bad name"]}], "invalid_scope"),
        ([{"agent": "Writer", "leads_team": "Nope"}], "team_not_found"),
    ],
)
def test_invalid_members_are_refused(world, members, code) -> None:
    lead = world.agent("Lead")
    world.agent("Writer")
    with pytest.raises(TeamServiceError) as exc:
        world.service.plan_create(name="T", lead=lead["id"], members=members)
    assert exc.value.code == code


def test_team_size_is_limited(world) -> None:
    world.with_limits(max_members=3)
    lead = world.agent("Lead")
    for name in ("A", "B", "C"):
        world.agent(name)
    with pytest.raises(TeamServiceError) as exc:
        world.service.plan_create(name="T", lead=lead["id"], members=["A", "B", "C"])
    assert exc.value.code == "too_many_members"


def test_agents_that_cannot_call_tools_are_refused(world) -> None:
    lead = world.agent("Lead")
    world.manager.create_agent("Coder", agent_type="claude_code", config={})
    with pytest.raises(TeamServiceError) as exc:
        world.service.plan_create(name="T", lead=lead["id"], members=["Coder"])
    assert exc.value.code in {"unsupported_agent", "agent_not_found"}


def test_archived_agents_cannot_join(world) -> None:
    lead = world.agent("Lead")
    gone = world.agent("Gone")
    world.manager.update_agent(gone["id"], status="archived")
    with pytest.raises(TeamServiceError) as exc:
        world.service.plan_create(name="T", lead=lead["id"], members=[gone["id"]])
    assert exc.value.code == "agent_archived"


def test_names_are_unique(world) -> None:
    _create(world, name="Ops")
    with pytest.raises(TeamServiceError) as exc:
        _create(world, name="ops", lead=world.agent("Other")["id"])
    assert exc.value.code == "name_taken"


@pytest.mark.parametrize(
    ("settings", "ok"),
    [
        ({"max_delegations": 4}, True),
        ({"max_delegations": 0}, False),
        ({"max_delegations": True}, False),
        ({"allow_remote_models": "yes"}, False),
        ({"surprise": 1}, False),
        ({"instructions": "Be brief."}, True),
    ],
)
def test_settings(world, settings, ok) -> None:
    lead = world.agent("Lead")
    if ok:
        world.service.plan_create(name="T", lead=lead["id"], settings=settings)
    else:
        with pytest.raises(TeamServiceError):
            world.service.plan_create(name="T", lead=lead["id"], settings=settings)


@pytest.mark.parametrize(
    ("schedule", "ok"),
    [
        ({"type": "interval", "value": "3600", "task": "Report"}, True),
        ({"type": "interval", "value": "5", "task": "Report"}, False),
        ({"type": "interval", "value": "3600"}, False),
        ({"type": "cron", "value": "0 9 * * 1", "task": "Weekly"}, True),
        ({"type": "cron", "value": "nope", "task": "Weekly"}, False),
        ({"type": "hourly"}, False),
    ],
)
def test_schedules(world, schedule, ok) -> None:
    lead = world.agent("Lead")
    if ok:
        world.service.plan_create(name="T", lead=lead["id"], schedule=schedule)
    else:
        with pytest.raises(TeamServiceError):
            world.service.plan_create(name="T", lead=lead["id"], schedule=schedule)


def test_limits_overrides_only_lower(world) -> None:
    limits = TeamLimits(max_delegations=12, run_timeout_seconds=600)
    lowered = limits.for_team({"max_delegations": 4, "run_timeout_seconds": 6000})
    assert lowered.max_delegations == 4
    assert lowered.run_timeout_seconds == 600
    assert check_override("max_depth", -1) is not None
    assert check_override("max_members", 2) is not None


def test_limits_from_config_reject_non_positive(world) -> None:
    from types import SimpleNamespace

    config = SimpleNamespace(teams=SimpleNamespace(max_delegations=0, max_depth=3))
    limits = TeamLimits.from_config(config)
    assert limits.max_delegations == 12
    assert limits.max_depth == 3


# ── Updates and the lead ──────────────────────────────────────────


def test_update_shows_a_diff_and_bumps_the_revision(world) -> None:
    world.agent("Writer")
    team = _create(world, members=["Writer"])
    plan = world.service.plan_update(
        team["id"],
        expected_revision=1,
        members=[{"agent": "Writer", "tools": ["draft"]}],
        settings={"max_delegations": 3},
    )
    assert any("tool_scope" in line for line in plan.changes)
    assert any("max_delegations" in line for line in plan.changes)
    updated = world.service.apply(plan, actor="t")
    assert updated["revision"] == 2
    assert updated["settings"] == {"max_delegations": 3}
    # Clearing a setting with null.
    updated = world.service.update(
        team["id"], actor="t", expected_revision=2, settings={"max_delegations": None}
    )
    assert updated["settings"] == {}


def test_an_unchanged_update_is_empty(world) -> None:
    team = _create(world)
    plan = world.service.plan_update(team["id"], expected_revision=1, name="Team")
    assert plan.is_empty()


def test_a_stale_revision_is_refused(world) -> None:
    team = _create(world)
    world.service.update(team["id"], actor="t", expected_revision=1, name="Renamed")
    with pytest.raises(TeamServiceError) as exc:
        world.service.plan_update(team["id"], expected_revision=1, name="Again")
    assert exc.value.code == "revision_conflict"
    assert exc.value.status_code == 409


def test_the_lead_is_replaced_not_removed(world) -> None:
    world.agent("Writer")
    team = _create(world, members=["Writer"])
    lead_id = team["lead_agent_id"]
    with pytest.raises(TeamServiceError) as exc:
        world.service.plan_member(
            team["id"], expected_revision=None, agent=lead_id, remove=True
        )
    assert exc.value.code == "lead_required"
    # Omitting the lead from the member list keeps it as the lead.
    kept = world.service.update(
        team["id"], actor="t", expected_revision=None, members=["Writer"]
    )
    assert kept["lead_agent_id"] == lead_id
    assert {m["agent_id"] for m in kept["members"]} >= {lead_id}
    # Naming a new lead moves the old one off the team.
    writer_id = next(m["agent_id"] for m in kept["members"] if m["role"] == "member")
    replaced = world.service.update(
        team["id"], actor="t", expected_revision=None, lead=writer_id, members=[]
    )
    assert replaced["lead_agent_id"] == writer_id
    assert [m["agent_id"] for m in replaced["members"]] == [writer_id]


def test_member_add_update_remove(world) -> None:
    world.agent("Writer")
    team = _create(world)
    added = world.service.apply(
        world.service.plan_member(
            team["id"], expected_revision=1, agent="Writer", tools=["draft"]
        ),
        actor="t",
    )
    writer = next(m for m in added["members"] if m["role"] == "member")
    assert writer["tool_scope"] == ["draft"]
    updated = world.service.apply(
        world.service.plan_member(
            team["id"], expected_revision=2, agent="Writer", share_context=True
        ),
        actor="t",
    )
    writer = next(m for m in updated["members"] if m["role"] == "member")
    assert writer["share_context"] is True and writer["tool_scope"] == ["draft"]
    removed = world.service.apply(
        world.service.plan_member(
            team["id"], expected_revision=3, agent="Writer", remove=True
        ),
        actor="t",
    )
    assert len(removed["members"]) == 1


def test_an_agent_can_lead_several_teams_and_join_others(world) -> None:
    lead = world.agent("Lead")
    shared = world.agent("Shared")
    one = _create(world, name="One", lead=lead["id"], members=["Shared"])
    two = _create(world, name="Two", lead=lead["id"], members=["Shared"])
    assert one["lead_agent_id"] == two["lead_agent_id"]
    assert len(world.service.store.memberships(shared["id"])) == 2


def test_nested_links_must_point_at_a_team_the_member_leads(world) -> None:
    sub_lead = world.agent("SubLead")
    world.agent("Other")
    sub = _create(world, name="Sub", lead=sub_lead["id"])
    lead = world.agent("Lead")
    with pytest.raises(TeamServiceError) as exc:
        world.service.plan_create(
            name="Top",
            lead=lead["id"],
            members=[{"agent": "Other", "leads_team": "Sub"}],
        )
    assert exc.value.code == "invalid_link"
    top = world.service.create(
        actor="t",
        name="Top",
        lead=lead["id"],
        members=[{"agent": "SubLead", "leads_team": "Sub"}],
    )
    link = next(m for m in top["members"] if m["agent_id"] == sub_lead["id"])
    assert link["leads_team_id"] == sub["id"]
    # Sub cannot link back into Top.
    with pytest.raises(TeamServiceError) as exc:
        world.service.update(
            sub["id"],
            actor="t",
            expected_revision=None,
            members=[{"agent": "Lead", "leads_team": "Top"}],
        )
    assert exc.value.code in {"team_cycle", "invalid_link"}


def test_pause_resume_archive(world) -> None:
    team = _create(world)
    assert (
        world.service.set_status(team["id"], "paused", actor="t")["status"] == "paused"
    )
    assert (
        world.service.set_status(team["id"], "active", actor="t")["status"] == "active"
    )
    archived = world.service.set_status(team["id"], "archived", actor="t")
    assert archived["status"] == "archived"
    with pytest.raises(TeamServiceError):
        world.service.plan_update(team["id"], expected_revision=None, name="x")
    assert world.service.list() == []
    assert len(world.service.list(include_archived=True)) == 1


# ── Run scope ─────────────────────────────────────────────────────


def test_remote_models_need_the_teams_opt_in(world) -> None:
    lead = world.agent("Lead")
    world.agent("Cloud", model="claude-sonnet-4-5")
    team = world.service.create(actor="t", name="T", lead=lead["id"], members=["Cloud"])
    scope = world.service.run_scope(team)
    cloud = next(a for a in scope["agents"] if a["name"] == "Cloud")
    assert cloud["remote"] is True and cloud["available"] is False
    assert scope["remote_providers"] == ["anthropic"]
    team = world.service.update(
        team["id"],
        actor="t",
        expected_revision=None,
        settings={"allow_remote_models": True},
    )
    cloud = next(
        a for a in world.service.run_scope(team)["agents"] if a["name"] == "Cloud"
    )
    assert cloud["available"] is True


def test_an_unavailable_lead_is_a_run_problem(world) -> None:
    team = _create(world)
    world.manager.update_agent(team["lead_agent_id"], status="paused")
    scope = world.service.run_scope(world.service.get(team["id"]))
    assert scope["problems"] and "lead cannot run" in scope["problems"][0]


# ── Agents that lead teams ────────────────────────────────────────


def test_an_active_lead_cannot_be_archived(world) -> None:
    team = _create(world)
    agents = AgentService(world.manager, model_check=lambda _m: None)
    with pytest.raises(AgentServiceError) as exc:
        agents.plan_archive(team["lead_agent_id"], expected_revision=None)
    assert exc.value.code == "leads_active_team"
    world.service.set_status(team["id"], "paused", actor="t")
    plan = agents.plan_archive(team["lead_agent_id"], expected_revision=None)
    assert plan.action == "archive"


def test_archiving_a_member_warns_about_its_teams(world) -> None:
    member = world.agent("Writer")
    _create(world, members=["Writer"])
    agents = AgentService(world.manager, model_check=lambda _m: None)
    plan = agents.plan_archive(member["id"], expected_revision=None)
    assert any("report it unavailable" in w for w in plan.warnings)


# ── Plans read by people ──────────────────────────────────────────


def test_a_member_link_can_be_removed(world) -> None:
    sub = world.agent("Sub")
    inner = world.service.create(actor="test", name="Inner", lead=sub["id"])
    team = _create(world, members=[{"agent": "Sub", "leads_team": inner["id"]}])
    plan = world.service.plan_member(
        team["id"], expected_revision=team["revision"], agent="Sub", leads_team=""
    )
    assert plan.changes == ["'Sub': delegates to 'Inner' -> no team"]
    team = world.service.apply(plan, actor="test")
    member = next(m for m in team["members"] if m["agent_id"] == sub["id"])
    assert member["leads_team_id"] is None
    # Leaving the field out keeps the link as it is.
    unchanged = world.service.plan_member(
        team["id"], expected_revision=team["revision"], agent="Sub", description="x"
    )
    assert all("delegates" not in c for c in unchanged.changes)


def test_plans_name_teams_not_ids(world) -> None:
    sub = world.agent("Sub")
    inner = world.service.create(actor="test", name="Inner", lead=sub["id"])
    plan = world.service.plan_create(
        name="Outer",
        lead=world.agent("Lead")["id"],
        members=[{"agent": "Sub", "leads_team": inner["id"]}],
    )
    assert any("delegates to team 'Inner'" in c for c in plan.changes)
    assert inner["id"] not in " ".join(plan.changes)
    pause = world.service.plan_status(inner["id"], "paused", expected_revision=None)
    assert pause.summary() == "Pause team 'Inner'"


def test_the_lead_never_receives_context(world) -> None:
    world.agent("Writer")
    team = _create(world, members=[{"agent": "Writer", "share_context": True}])
    # Promote the member that receives context to lead.
    team = world.service.update(
        team["id"], actor="test", expected_revision=team["revision"], lead="Writer"
    )
    lead = next(m for m in team["members"] if m["role"] == "lead")
    assert lead["share_context"] is False
    scope = world.service.run_scope(team)
    entry = next(a for a in scope["agents"] if a["role"] == "lead")
    assert entry["data"] == ["task"]


def test_the_same_create_plans_to_the_same_digest(world) -> None:
    lead = world.agent("Lead")
    first = world.service.plan_create(name="T", lead=lead["id"])
    second = world.service.plan_create(name="T", lead=lead["id"])
    assert first.team_id != second.team_id
    assert first.digest() == second.digest()
    assert world.service.plan_create(name="U", lead=lead["id"]).digest() != (
        first.digest()
    )

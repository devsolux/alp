"""Team store: history, revisions, cycles, runs and recovery."""

from __future__ import annotations

import os
import socket

import pytest

from alp.agents.grants import StoreConflict
from alp.teams.store import (
    MemberSpec,
    TeamSpec,
    TeamStore,
    find_cycle,
    owner_alive,
)


@pytest.fixture
def store(world):
    return world.service.store


def _spec(lead: str, *members: str, **kw) -> TeamSpec:
    return TeamSpec(
        name=kw.pop("name", "Team"),
        lead_agent_id=lead,
        members=[MemberSpec(agent_id=lead, role="lead")]
        + [MemberSpec(agent_id=m, tool_scope=("web_search",)) for m in members],
        **kw,
    )


def test_find_cycle() -> None:
    assert find_cycle("a", {"a": ["b"], "b": ["c"]}) is None
    assert find_cycle("a", {"a": ["b"], "b": ["a"]}) == ["a", "b", "a"]
    assert find_cycle("a", {"a": ["a"]}) == ["a", "a"]
    assert find_cycle("a", {"a": ["b", "c"], "c": ["d"], "d": ["a"]}) == [
        "a",
        "c",
        "d",
        "a",
    ]
    # A loop elsewhere does not involve "a".
    assert find_cycle("a", {"a": ["b"], "b": ["c"], "c": ["b"]}) is None


def test_removed_members_are_kept_as_history(world, store: TeamStore) -> None:
    lead, x, y = world.agent("L"), world.agent("X"), world.agent("Y")
    store.create("t1", _spec(lead["id"], x["id"], y["id"]), actor="t")
    team = store.replace(
        "t1", _spec(lead["id"], x["id"]), expected_revision=1, actor="t"
    )
    assert [m["agent_id"] for m in team["members"]] == [lead["id"], x["id"]]
    assert team["revision"] == 2
    history = store.get("t1", history=True)
    gone = next(m for m in history["members"] if m["agent_id"] == y["id"])
    assert gone["active"] is False
    # Adding the agent back reactivates its row.
    team = store.replace(
        "t1", _spec(lead["id"], x["id"], y["id"]), expected_revision=2, actor="t"
    )
    assert len(team["members"]) == 3


def test_a_stale_revision_is_refused(world, store: TeamStore) -> None:
    lead = world.agent("L")
    store.create("t1", _spec(lead["id"]), actor="t")
    store.replace("t1", _spec(lead["id"], name="Two"), expected_revision=1, actor="t")
    with pytest.raises(StoreConflict) as exc:
        store.replace("t1", _spec(lead["id"]), expected_revision=1, actor="t")
    assert exc.value.code == "revision_conflict"


def test_a_link_cycle_is_refused_and_rolled_back(world, store: TeamStore) -> None:
    a, b = world.agent("A"), world.agent("B")
    store.create("ta", _spec(a["id"], name="TA"), actor="t")
    store.create(
        "tb",
        TeamSpec(
            name="TB",
            lead_agent_id=b["id"],
            members=[
                MemberSpec(agent_id=b["id"], role="lead"),
                MemberSpec(agent_id=a["id"], leads_team_id="ta"),
            ],
        ),
        actor="t",
    )
    looped = TeamSpec(
        name="TA",
        lead_agent_id=a["id"],
        members=[
            MemberSpec(agent_id=a["id"], role="lead"),
            MemberSpec(agent_id=b["id"], leads_team_id="tb"),
        ],
    )
    with pytest.raises(StoreConflict) as exc:
        store.replace("ta", looped, expected_revision=None, actor="t")
    assert exc.value.code == "team_cycle"
    team = store.get("ta")
    assert team["revision"] == 1
    assert [m["agent_id"] for m in team["members"]] == [a["id"]]


def test_archiving_a_team_drops_links_into_it(world, store: TeamStore) -> None:
    a, b = world.agent("A"), world.agent("B")
    store.create("ta", _spec(a["id"], name="TA"), actor="t")
    store.create(
        "tb",
        TeamSpec(
            name="TB",
            lead_agent_id=b["id"],
            members=[
                MemberSpec(agent_id=b["id"], role="lead"),
                MemberSpec(agent_id=a["id"], leads_team_id="ta"),
            ],
        ),
        actor="t",
    )
    store.set_status("ta", "archived", expected_revision=None, actor="t")
    member = next(m for m in store.get("tb")["members"] if m["agent_id"] == a["id"])
    assert member["leads_team_id"] is None
    with pytest.raises(StoreConflict):
        store.set_status("ta", "active", expected_revision=None, actor="t")


def test_idempotency_keys_are_unique_per_actor(world, store: TeamStore) -> None:
    lead = world.agent("L")
    team = store.create("t1", _spec(lead["id"]), actor="t")
    store.insert_run(
        run_id="r1",
        team=team,
        actor="api:a",
        trigger="api",
        task="x",
        idempotency_key="k",
        request_digest="d",
    )
    # Another actor may use the same key.
    store.insert_run(
        run_id="r2",
        team=team,
        actor="api:b",
        trigger="api",
        task="x",
        idempotency_key="k",
        request_digest="d",
    )
    with pytest.raises(StoreConflict):
        store.insert_run(
            run_id="r3",
            team=team,
            actor="api:a",
            trigger="api",
            task="x",
            idempotency_key="k",
            request_digest="d",
        )
    assert store.run_by_key("api:a", "k")["id"] == "r1"


def test_orphaned_runs_are_marked_interrupted(world, store: TeamStore) -> None:
    lead = world.agent("L")
    team = store.create("t1", _spec(lead["id"]), actor="t")
    for run_id in ("dead", "alive"):
        store.insert_run(
            run_id=run_id,
            team=team,
            actor="api",
            trigger="api",
            task="x",
            idempotency_key=None,
            request_digest="d",
        )
        store.insert_delegation(
            delegation_id=f"d-{run_id}",
            run_id=run_id,
            parent_id=None,
            team_id="t1",
            from_agent_id=lead["id"],
            agent_id=lead["id"],
            depth=1,
            task="x",
            context="",
            status="running",
        )
    with world.manager.transaction() as conn:
        conn.execute("UPDATE team_runs SET owner = 'gone:1' WHERE id = 'dead'")
    assert store.interrupt_orphans(lambda owner: owner != "gone:1") == ["dead"]
    assert store.get_run("dead")["status"] == "interrupted"
    assert store.delegations("dead")[0]["status"] == "interrupted"
    assert store.get_run("alive")["status"] == "running"
    # A second pass changes nothing.
    assert store.interrupt_orphans(lambda owner: owner != "gone:1") == []


def test_owner_alive() -> None:
    host = socket.gethostname()
    assert owner_alive(f"{host}:{os.getpid()}") is True
    assert owner_alive("") is False
    assert owner_alive("other-host:1") is True  # cannot tell: leave it
    assert owner_alive(f"{host}:not-a-pid") is False


def test_every_change_is_logged_with_its_actor(world, store: TeamStore) -> None:
    lead = world.agent("L")
    store.create("t1", _spec(lead["id"]), actor="api", changes=["Create"])
    store.replace(
        "t1",
        _spec(lead["id"], name="Two"),
        expected_revision=1,
        actor="operator:op_1",
        changes=["Name: 'Team' -> 'Two'"],
    )
    store.set_status("t1", "paused", expected_revision=None, actor="chat:op_1")
    # No change, no revision.
    store.set_status("t1", "paused", expected_revision=None, actor="chat:op_1")
    revisions = store.get("t1", history=True)["revisions"]
    assert [(r["revision"], r["actor"]) for r in revisions] == [
        (3, "chat:op_1"),
        (2, "operator:op_1"),
        (1, "api"),
    ]
    assert revisions[0]["changes"] == ["Status: active -> paused"]
    assert "revisions" not in store.get("t1")

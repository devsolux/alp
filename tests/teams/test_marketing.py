"""A marketing team end to end, against fake video, Instagram and n8n services.

The team comes from the built-in template. An operator watches the first run
and approves every write except publishing the post; a scheduled run later
has nobody to ask, so its writes wait for review and nothing is written.
"""

from __future__ import annotations

from typing import Any

from alp.teams.portable import builtin_templates, preview_import
from alp.teams.scheduler import TeamScheduler
from tests.teams.fake_services import Approver, marketing_services, operator_run
from tests.teams.team_engine import call, say

_MEMBERS = ("Marketing Lead", "Video Producer", "Instagram Editor", "Automation")


def _marketing(world) -> tuple[dict[str, Any], dict[str, Any]]:
    services = marketing_services()
    for name in _MEMBERS:
        world.agent(name)
    world.system.grants.update(
        {
            "Video Producer": [services["video"]],
            "Instagram Editor": [services["instagram"]],
            "Automation": [services["n8n"]],
        }
    )
    preview = preview_import(world.service, builtin_templates()["marketing"])
    assert preview.ready, preview.to_json()
    team = world.service.apply(preview.plan, actor="test")
    return team, services


def _campaign(world) -> None:
    world.script(
        lead=[
            call(
                "delegate",
                member="Video Producer",
                task="Draft a 15 second launch video.",
                context="Spring launch of the X1 headphones.",
            ),
            call(
                "delegate",
                member="Instagram Editor",
                task="Draft the launch post and publish it.",
                context="Spring launch of the X1 headphones.",
            ),
            call(
                "delegate",
                member="Automation",
                task="Create a workflow that posts on Mondays at 9:00 and activate it.",
                context="Spring launch of the X1 headphones.",
            ),
            say("Video drafted; post drafted but not published; workflow active."),
        ],
        **{
            "Video Producer": [
                call("video_create_draft", text="X1 spring launch"),
                say("Video draft ready."),
            ],
            "Instagram Editor": [
                call("instagram_draft_post", text="Spring sounds better"),
                call("instagram_publish_post", "c2", id="post-draft-2"),
                say("Drafted; publishing was not approved."),
            ],
            "Automation": [
                call("n8n_create_workflow", text="Mondays 9:00"),
                call("n8n_activate_workflow", "c2", id="workflow-draft-3"),
                say("Workflow active."),
            ],
        },
    )


def test_an_operator_runs_the_campaign_and_denies_publishing(world, approvals) -> None:
    team, services = _marketing(world)
    assert team["settings"]["max_delegations"] == 6
    _campaign(world)
    approver = Approver(approvals, deny=("instagram_publish_post",))

    result = world.runner.run(
        team["id"], "Launch the X1 campaign", parent=operator_run(approver)
    )

    assert result["run"]["status"] == "completed"
    assert [d["status"] for d in result["delegations"]] == ["ok", "ok", "ok"]
    names = world.service.agent_names(team)
    assert [names[d["agent_id"]] for d in result["delegations"]] == list(_MEMBERS[1:])
    # Every write was put to the operator, in order.
    assert [p["tool"] for p in approver.shown] == [
        "video_create_draft",
        "instagram_draft_post",
        "instagram_publish_post",
        "n8n_create_workflow",
        "n8n_activate_workflow",
    ]
    video, instagram, n8n = (services[k] for k in ("video", "instagram", "n8n"))
    assert len(video.written("video_create_draft")) == 1
    assert len(instagram.written("instagram_draft_post")) == 1
    assert instagram.written("instagram_publish_post") == []
    assert n8n.written("n8n_activate_workflow") == [{"id": "workflow-draft-3"}]

    def seen(who: str) -> str:
        return "\n".join(str(m.content) for m in world.engine.requests[who][0])

    # Context goes only to members the template lets receive it.
    assert "X1 headphones" in seen("Video Producer")
    assert "X1 headphones" in seen("Instagram Editor")
    assert "X1 headphones" not in seen("Automation")
    # A member sees only its own service's tools.
    assert not any(t.startswith("n8n") for t in world.engine.tools["Video Producer"][0])


def test_a_scheduled_run_waits_for_review_and_writes_nothing(world) -> None:
    team, services = _marketing(world)
    team = world.service.update(
        team["id"],
        actor="test",
        expected_revision=team["revision"],
        schedule={"type": "interval", "value": "3600", "task": "Weekly post"},
    )
    _campaign(world)
    scheduler = TeamScheduler(world.runner)

    scheduler.tick(0.0)
    assert scheduler.tick(3_600.0) == [team["id"]]
    assert scheduler.wait_stopped(30)

    (run,) = world.runner.store.list_runs(team["id"])
    assert run["trigger"] == "schedule"
    assert run["status"] == "review_needed"
    for tool in ("video_create_draft", "instagram_draft_post", "n8n_create_workflow"):
        assert tool in run["reason"]
    for service in services.values():
        assert service.calls == []
    tree = world.runner.describe(run["id"])["delegations"]
    assert {d["status"] for d in tree} == {"review_needed"}

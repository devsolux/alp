"""``/v1/teams``: lifecycle, templates and runs over HTTP."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any

import pytest

fastapi = pytest.importorskip("fastapi")
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from alp.core.config import ALPConfig  # noqa: E402
from alp.server.operator import OPERATOR_HEADER, OperatorAuthority  # noqa: E402
from alp.server.teams_routes import router, stop_teams  # noqa: E402
from alp.teams import TeamRuntime  # noqa: E402
from alp.teams.scheduler import TeamScheduler  # noqa: E402
from tests.teams.conftest import approvals, world  # noqa: E402, F401
from tests.teams.fake_services import Approver, marketing_services  # noqa: E402
from tests.teams.team_engine import call, say  # noqa: E402

BOOTSTRAP = "team-routes-bootstrap-credential-0123"


@pytest.fixture
def api(world, approvals):  # noqa: F811
    app = FastAPI()
    app.include_router(router)
    app.state.config = ALPConfig()
    app.state.operator_authority = OperatorAuthority(bootstrap=BOOTSTRAP, local=True)
    app.state.approval_broker = Approver(approvals, deny=("instagram_publish_post",))
    app.state.team_runtime = TeamRuntime(
        world.service, world.runner, TeamScheduler(world.runner)
    )
    token, _ = app.state.operator_authority.exchange(BOOTSTRAP)
    operator = TestClient(app)
    operator.headers[OPERATOR_HEADER] = token
    yield SimpleNamespace(
        app=app, client=TestClient(app), operator=operator, world=world
    )
    stop_teams(app.state, 10)


def _wait_for_workers(app: FastAPI) -> None:
    for thread in list(getattr(app.state, "_managed_workers", set())):
        thread.join(10)


def _create(api, **extra: Any) -> dict[str, Any]:
    lead = api.world.agent("Lead")
    api.world.agent("Writer")
    payload = {
        "name": "Copy",
        "lead": lead["id"],
        "members": [{"agent": "Writer", "tools": ["web_search"]}],
        **extra,
    }
    response = api.operator.post("/v1/teams", json=payload)
    assert response.status_code == 200, response.text
    return response.json()["team"]


def _events(text: str) -> list[tuple[str, dict[str, Any]]]:
    out = []
    for block in text.strip().split("\n\n"):
        lines = dict(line.split(": ", 1) for line in block.splitlines() if ": " in line)
        if "event" in lines:
            out.append((lines["event"], json.loads(lines.get("data", "null"))))
    return out


# ── Lifecycle ─────────────────────────────────────────────────────


def test_create_list_get_update_and_archive(api) -> None:
    lead = api.world.agent("Lead")
    api.world.agent("Writer")
    payload = {"name": "Copy", "lead": lead["id"], "members": ["Writer"]}
    preview = api.client.post("/v1/teams", json={**payload, "dry_run": True})
    assert preview.status_code == 422  # members are objects
    payload["members"] = [{"agent": "Writer", "tools": ["web_search"]}]
    preview = api.client.post("/v1/teams", json={**payload, "dry_run": True}).json()
    assert preview["team"] is None
    assert preview["plan"]["summary"] == "Create team 'Copy'"
    assert api.client.get("/v1/teams").json()["teams"] == []

    team = api.operator.post("/v1/teams", json=payload).json()["team"]
    listed = api.client.get("/v1/teams").json()
    assert [t["id"] for t in listed["teams"]] == [team["id"]]
    assert listed["teams"][0]["agents"][lead["id"]] == "Lead"
    assert listed["limits"]["max_delegations"] == 12

    described = api.client.get(f"/v1/teams/{team['id']}").json()
    assert described["team"]["revision"] == 1
    [actor] = [r["actor"] for r in described["revisions"]]
    assert actor.startswith("operator:op_")
    assert {m["agent_id"] for m in described["history"]} == {
        m["agent_id"] for m in team["members"]
    }

    stale = api.operator.patch(
        f"/v1/teams/{team['id']}", json={"expected_revision": 9, "name": "New"}
    )
    assert stale.status_code == 409
    assert stale.json()["detail"]["code"] == "revision_conflict"
    renamed = api.operator.patch(
        f"/v1/teams/{team['id']}", json={"expected_revision": 1, "name": "New"}
    ).json()
    assert renamed["team"]["name"] == "New"
    assert renamed["plan"]["changes"] == ["Name: 'Copy' -> 'New'"]

    paused = api.operator.post(
        f"/v1/teams/{team['id']}/status", json={"status": "paused"}
    ).json()
    assert paused["team"]["status"] == "paused"
    assert paused["plan"]["summary"] == "Pause team 'New'"
    archived = api.operator.delete(f"/v1/teams/{team['id']}")
    assert archived.json()["team"]["status"] == "archived"
    assert api.client.get("/v1/teams").json()["teams"] == []
    assert len(api.client.get("/v1/teams?include_archived=true").json()["teams"]) == 1


def test_errors_carry_a_code(api) -> None:
    lead = api.world.agent("Lead")
    bad = api.operator.post(
        "/v1/teams",
        json={"name": "T", "lead": lead["id"], "members": [{"agent": "Nobody"}]},
    )
    assert bad.status_code == 422
    assert bad.json()["detail"]["code"] == "agent_not_found"
    extra = api.operator.post(
        "/v1/teams", json={"name": "T", "lead": lead["id"], "owner": "me"}
    )
    assert extra.status_code == 422
    assert api.client.get("/v1/teams/nope").status_code == 404


def test_teams_can_be_turned_off(api) -> None:
    api.app.state.config.teams.enabled = False
    assert api.client.get("/v1/teams").status_code == 404


# ── Operator session ──────────────────────────────────────────────


def _changes(api, team: dict[str, Any]) -> list[tuple[str, str, Any]]:
    lead = api.world.agent("Lead")
    path = f"/v1/teams/{team['id']}"
    return [
        ("POST", "/v1/teams", {"name": "Other", "lead": lead["id"]}),
        ("POST", "/v1/teams/import", {"template": "marketing", "dry_run": False}),
        ("PATCH", path, {"name": "Renamed"}),
        ("POST", f"{path}/status", {"status": "paused"}),
        ("DELETE", path, None),
    ]


def _send(client: TestClient, method: str, path: str, payload: Any, **params: Any):
    kwargs: dict[str, Any] = {"json": payload} if payload is not None else {}
    if params:
        kwargs["params"] = params
    return client.request(method, path, **kwargs)


def test_every_change_needs_an_operator_session(api) -> None:
    team = _create(api)
    templates = api.client.get("/v1/teams/templates").json()["templates"]
    marketing = next(t for t in templates if t["id"] == "marketing")
    for member in marketing["members"]:
        api.world.agent(member["name"])
    other = OperatorAuthority(bootstrap="o" * 40, local=True)
    foreign, _ = other.exchange("o" * 40)
    clients = [
        api.client,
        TestClient(api.app, headers={OPERATOR_HEADER: "alp_op_forged"}),
        # A session another server issued is not this server's operator.
        TestClient(api.app, headers={OPERATOR_HEADER: foreign}),
    ]
    for method, path, payload in _changes(api, team):
        for client in clients:
            refused = _send(client, method, path, payload)
            assert refused.status_code == 401, (method, path)
            assert "operator session" in refused.json()["detail"]
    teams = api.client.get("/v1/teams?include_archived=true").json()["teams"]
    assert [(t["id"], t["name"], t["status"]) for t in teams] == [
        (team["id"], "Copy", "active")
    ]

    for method, path, payload in _changes(api, team):
        done = _send(api.operator, method, path, payload)
        assert done.status_code == 200, (method, path, done.text)
    names = {
        t["name"]: t["status"]
        for t in api.client.get("/v1/teams?include_archived=true").json()["teams"]
    }
    assert names == {"Renamed": "archived", "Other": "active", "Marketing": "active"}


def test_dry_runs_need_no_operator_session(api) -> None:
    team = _create(api)
    for method, path, payload in _changes(api, team):
        if payload is None:
            preview = _send(api.client, method, path, None, dry_run="true")
        else:
            preview = _send(api.client, method, path, {**payload, "dry_run": True})
        assert preview.status_code == 200, (method, path, preview.text)
    teams = api.client.get("/v1/teams?include_archived=true").json()["teams"]
    assert [(t["name"], t["status"]) for t in teams] == [("Copy", "active")]


def test_changes_are_refused_without_an_operator_authority(api) -> None:
    lead = api.world.agent("Lead")
    api.app.state.operator_authority = OperatorAuthority(bootstrap=None, local=True)
    refused = api.operator.post("/v1/teams", json={"name": "T", "lead": lead["id"]})
    assert refused.status_code == 403
    assert "not available" in refused.json()["detail"]


def test_runs_need_no_operator_session(api) -> None:
    team = _create(api)
    api.world.script(lead=[say("Done")])
    started = api.client.post(f"/v1/teams/{team['id']}/runs", json={"task": "Go"})
    assert started.status_code == 202, started.text
    _wait_for_workers(api.app)
    run_id = started.json()["run"]["id"]
    assert api.client.get(f"/v1/teams/runs/{run_id}").status_code == 200
    assert api.client.get(f"/v1/teams/{team['id']}/runs").status_code == 200
    assert api.client.get(f"/v1/teams/{team['id']}/export").status_code == 200


# ── Templates ─────────────────────────────────────────────────────


def test_templates_import_and_export(api) -> None:
    templates = api.client.get("/v1/teams/templates").json()["templates"]
    marketing = next(t for t in templates if t["id"] == "marketing")
    assert [m["key"] for m in marketing["members"]] == [
        "lead",
        "video",
        "instagram",
        "automation",
    ]

    missing = api.operator.post(
        "/v1/teams/import", json={"template": "marketing", "dry_run": False}
    ).json()
    assert missing["team"] is None
    assert len(missing["preview"]["missing_agents"]) == 4

    for member in marketing["members"]:
        api.world.agent(member["name"])
    imported = api.operator.post(
        "/v1/teams/import", json={"template": "marketing", "dry_run": False}
    ).json()
    team = imported["team"]
    assert team["name"] == "Marketing"
    assert imported["preview"]["ready"] is True

    exported = api.client.get(f"/v1/teams/{team['id']}/export")
    assert exported.headers["content-type"].startswith("application/toml")
    again = api.client.post(
        "/v1/teams/import", json={"text": exported.text, "name": "Marketing 2"}
    ).json()
    assert again["preview"]["ready"] is True
    assert again["team"] is None  # dry_run is the default

    assert (
        api.client.post("/v1/teams/import", json={"template": "nope"}).status_code
        == 404
    )
    assert (
        api.client.post("/v1/teams/import", json={"text": "x = ["}).status_code == 422
    )
    assert api.client.post("/v1/teams/import", json={}).status_code == 422


def test_tool_options_list_the_agents_tools(api) -> None:
    services = marketing_services()
    writer = api.world.agent("Writer")
    api.world.system.grants["Writer"] = [services["instagram"]]
    tools = api.client.get(f"/v1/teams/tool-options/{writer['id']}").json()["tools"]
    names = {t["name"] for t in tools}
    assert {"instagram_draft_post", "instagram_publish_post"} <= names
    assert api.client.get("/v1/teams/tool-options/nope").status_code == 404


# ── Runs ──────────────────────────────────────────────────────────


def test_a_background_run_and_its_idempotency_key(api) -> None:
    team = _create(api)
    api.world.script(
        lead=[call("delegate", member="Writer", task="Write"), say("All done")]
    )

    started = api.client.post(
        f"/v1/teams/{team['id']}/runs",
        json={"task": "Write copy"},
        headers={"Idempotency-Key": "k1"},
    )
    assert started.status_code == 202
    run_id = started.json()["run"]["id"]
    _wait_for_workers(api.app)

    described = api.client.get(f"/v1/teams/runs/{run_id}").json()
    assert described["run"]["status"] == "completed"
    assert described["run"]["result"] == "All done"
    assert described["delegations"][0]["status"] == "ok"
    runs = api.client.get(f"/v1/teams/{team['id']}/runs").json()["runs"]
    assert [r["id"] for r in runs] == [run_id]

    again = api.client.post(
        f"/v1/teams/{team['id']}/runs",
        json={"task": "Write copy"},
        headers={"Idempotency-Key": "k1"},
    )
    assert again.status_code == 200
    assert again.json() == {"run": again.json()["run"], "existing": True}
    assert again.json()["run"]["id"] == run_id
    conflict = api.client.post(
        f"/v1/teams/{team['id']}/runs",
        json={"task": "Other", "idempotency_key": "k1"},
    )
    assert conflict.status_code == 409
    assert conflict.json()["detail"]["code"] == "idempotency_conflict"

    finished = api.client.post(f"/v1/teams/runs/{run_id}/cancel")
    assert finished.status_code == 409
    assert finished.json()["detail"]["code"] == "not_running"
    assert api.client.post("/v1/teams/runs/nope/cancel").status_code == 404
    assert api.client.get("/v1/teams/runs/nope").status_code == 404


def test_a_background_run_cannot_approve(api) -> None:
    services = marketing_services()
    lead = api.world.agent("Lead")
    api.world.agent("Writer")
    api.world.system.grants["Writer"] = [services["instagram"]]
    team = api.operator.post(
        "/v1/teams",
        json={
            "name": "Social",
            "lead": lead["id"],
            "members": [{"agent": "Writer", "tools": ["instagram_draft_post"]}],
        },
    ).json()["team"]
    api.world.script(
        lead=[call("delegate", member="Writer", task="Draft"), say("Done")],
        Writer=[call("instagram_draft_post", text="hi"), say("Drafted")],
    )

    started = api.operator.post(f"/v1/teams/{team['id']}/runs", json={"task": "Go"})
    _wait_for_workers(api.app)

    run = api.client.get(f"/v1/teams/runs/{started.json()['run']['id']}").json()
    assert run["run"]["status"] == "review_needed"
    assert services["instagram"].calls == []


def test_an_operator_streams_a_run_and_decides(api) -> None:
    services = marketing_services()
    instagram = services["instagram"]
    lead = api.world.agent("Lead")
    api.world.agent("Writer")
    api.world.system.grants["Writer"] = [instagram]
    team = api.operator.post(
        "/v1/teams",
        json={
            "name": "Social",
            "lead": lead["id"],
            "members": [
                {
                    "agent": "Writer",
                    "tools": ["instagram_draft_post", "instagram_publish_post"],
                }
            ],
        },
    ).json()["team"]
    api.world.script(
        lead=[call("delegate", member="Writer", task="Draft and publish"), say("Ok")],
        Writer=[
            call("instagram_draft_post", text="hi"),
            call("instagram_publish_post", "c2", id="post-draft-1"),
            say("Drafted; publishing was denied."),
        ],
    )

    response = api.operator.post(
        f"/v1/teams/{team['id']}/runs", json={"task": "Go", "stream": True}
    )

    assert response.status_code == 200
    events = _events(response.text)
    names = [name for name, _ in events]
    assert names[0] == "team_run"
    assert names[-1] == "done"
    for name in (
        "team_run_start",
        "delegation_start",
        "approval_required",
        "approval_decision",
        "delegation_end",
        "team_run_end",
    ):
        assert name in names
    decisions = [d["status"] for n, d in events if n == "approval_decision"]
    # An approved call is claimed for execution, exactly once.
    assert decisions == ["claimed", "denied"]
    done = events[-1][1]
    assert done["run"]["status"] == "completed"
    assert len(instagram.written("instagram_draft_post")) == 1
    assert instagram.written("instagram_publish_post") == []


def test_a_client_that_leaves_before_the_first_event_frees_its_slot(
    api, monkeypatch
) -> None:
    """Regression: the run was admitted but never started, so it kept its slot,
    and after two of them every later run was refused as busy."""
    team = _create(api)
    api.world.script(lead=[say("Ok")] * 4)
    path = f"/v1/teams/{team['id']}/runs"
    execute = api.world.runner.execute

    def execute_when_cancelled(ticket):
        assert ticket.state.root.wait_cancelled(10)
        return execute(ticket)

    async def start_and_leave() -> None:
        body = json.dumps({"task": "Go", "stream": True}).encode()
        incoming = [{"type": "http.request", "body": body}]

        async def receive() -> dict[str, Any]:
            return incoming.pop() if incoming else {"type": "http.disconnect"}

        async def send(message: dict[str, Any]) -> None:
            await asyncio.sleep(0)

        scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.3"},  # as uvicorn
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": path,
            "raw_path": path.encode(),
            "query_string": b"",
            "root_path": "",
            "headers": [(b"content-type", b"application/json")],
            "client": ("127.0.0.1", 1),
            "server": ("127.0.0.1", 2),
        }
        await api.app(scope, receive, send)

    with monkeypatch.context() as patched:
        patched.setattr(api.world.runner, "execute", execute_when_cancelled)
        for _ in range(3):
            asyncio.run(start_and_leave())

    runs = api.client.get(path).json()["runs"]
    assert [(run["status"], run["active"]) for run in runs] == [
        ("cancelled", False)
    ] * 3
    assert api.client.post(path, json={"task": "Go"}).status_code == 202
    _wait_for_workers(api.app)


def test_runs_of_a_paused_team_are_refused(api) -> None:
    team = _create(api)
    api.operator.post(f"/v1/teams/{team['id']}/status", json={"status": "paused"})
    refused = api.client.post(f"/v1/teams/{team['id']}/runs", json={"task": "Go"})
    assert refused.status_code == 409
    assert refused.json()["detail"]["code"] == "team_not_active"

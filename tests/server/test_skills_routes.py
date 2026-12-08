"""``/v1/skills``: typed routes over SkillPackageService."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

fastapi = pytest.importorskip("fastapi")
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from alp.core.config import ALPConfig  # noqa: E402
from alp.server.operator import OPERATOR_HEADER, OperatorAuthority  # noqa: E402
from alp.server.skills_routes import get_service, router  # noqa: E402
from tests.skills.fake_catalog import (  # noqa: E402
    make_service,
    resolver_for,
    write_upstream,
)

BOOTSTRAP = "b" * 40


@pytest.fixture
def setup(tmp_path: Path):
    """An app with an injected service; ``operator`` is a signed-in client."""
    assigned: dict[str, list[dict]] = {}
    service, _ = make_service(
        tmp_path,
        builtin_dir=tmp_path / "no-builtins",
        assignments=lambda package_id: assigned.get(package_id, []),
    )
    app = FastAPI()
    app.include_router(router)
    app.state.skill_packages = service
    app.state.config = ALPConfig()
    app.state.operator_authority = OperatorAuthority(bootstrap=BOOTSTRAP, local=True)
    token, _ = app.state.operator_authority.exchange(BOOTSTRAP)
    anonymous = TestClient(app)
    operator = TestClient(app)
    operator.headers[OPERATOR_HEADER] = token
    return SimpleNamespace(
        app=app,
        service=service,
        anonymous=anonymous,
        operator=operator,
        cache=tmp_path / "cache" / "hermes",
        assigned=assigned,
    )


def create(client: TestClient, name: str = "notes", **extra):
    payload = {"name": name, "description": "Take notes", "body": "Write it down."}
    payload.update(extra)
    return client.post("/v1/skills/local", json=payload)


MUTATIONS = [
    ("post", "/v1/skills/catalog/refresh", {}),
    ("post", "/v1/skills/install", {"source": "hermes", "name": "notes"}),
    (
        "post",
        "/v1/skills/sync/apply",
        {"snapshot": {"source": "hermes", "commit": "", "items": []}},
    ),
    ("post", "/v1/skills/local", {"name": "notes", "description": "d", "body": "b"}),
    ("put", "/v1/skills/local:notes", {"expected_digest": "sha256:x", "body": "b"}),
    ("delete", "/v1/skills/local:notes", None),
]


@pytest.mark.parametrize("method, path, payload", MUTATIONS)
def test_every_change_needs_an_operator_session(setup, method, path, payload) -> None:
    setup.service.create_local("notes", "Notes", "Body")
    kwargs = {"json": payload} if payload is not None else {}
    response = setup.anonymous.request(method.upper(), path, **kwargs)
    assert response.status_code == 401
    bad = TestClient(setup.app, headers={OPERATOR_HEADER: "forged"})
    assert bad.request(method.upper(), path, **kwargs).status_code == 401
    assert setup.service.get("local:notes").description == "Notes"
    assert setup.service.get("imported:hermes/notes") is None


def test_changes_are_refused_without_an_operator_authority(setup) -> None:
    setup.app.state.operator_authority = OperatorAuthority(bootstrap=None, local=True)
    assert create(setup.operator).status_code == 403


def test_reads_need_no_operator_session(setup) -> None:
    setup.service.create_local("notes", "Notes", "Body")
    write_upstream(setup.cache, "drafts")
    client = setup.anonymous
    assert client.get("/v1/skills").status_code == 200
    assert client.get("/v1/skills/local:notes").status_code == 200
    assert client.get("/v1/skills/sources").status_code == 200
    assert client.get("/v1/skills/catalog", params={"query": "x"}).status_code == 200
    assert (
        client.post("/v1/skills/validate", json={"id": "local:notes"}).status_code
        == 200
    )
    assert (
        client.post(
            "/v1/skills/install/preview", json={"source": "hermes", "name": "drafts"}
        ).status_code
        == 200
    )
    assert (
        client.post("/v1/skills/sync/preview", json={"source": "hermes"}).status_code
        == 200
    )


def test_list_reports_the_active_selection(setup) -> None:
    setup.service.create_local("notes", "Notes", "Body")
    setup.app.state.config.skills.active = "local:notes,local:missing"
    data = setup.anonymous.get("/v1/skills").json()
    assert [item["id"] for item in data["skills"]] == ["local:notes"]
    assert data["active"] == ["local:notes"]
    assert data["skipped"][0]["package_id"] == "local:missing"
    assert data["active_setting"] == "local:notes,local:missing"
    assert data["enabled"] is True
    package = data["skills"][0]
    assert package["editable"] and package["removable"] and package["eligible"]


def test_local_lifecycle(setup) -> None:
    client = setup.operator
    created = create(client, allowed_tools=["file_read"])
    assert created.status_code == 201, created.text
    assert created.json()["package"]["id"] == "local:notes"
    assert create(client).status_code == 409

    info = client.get("/v1/skills/local:notes").json()
    assert info["instructions"] == "Write it down."
    assert info["files"] == [{"path": "SKILL.md", "size": info["files"][0]["size"]}]
    digest = info["package"]["digest"]

    stale = client.put(
        "/v1/skills/local:notes",
        json={"expected_digest": "sha256:" + "0" * 64, "body": "Lost"},
    )
    assert stale.status_code == 409
    assert stale.json()["detail"]["code"] == "digest_mismatch"
    updated = client.put(
        "/v1/skills/local:notes", json={"expected_digest": digest, "body": "New"}
    )
    assert updated.status_code == 200, updated.text
    assert "New" in client.get("/v1/skills/local:notes").json()["instructions"]

    setup.assigned["local:notes"] = [{"id": "a1", "name": "Writer"}]
    assert client.get("/v1/skills/local:notes").json()["agents"] == [
        {"id": "a1", "name": "Writer"}
    ]
    refused = client.delete("/v1/skills/local:notes")
    assert refused.status_code == 409
    assert refused.json()["detail"]["code"] == "assigned"
    setup.assigned.clear()
    assert client.delete("/v1/skills/local:notes").status_code == 200
    assert client.get("/v1/skills/local:notes").status_code == 404


@pytest.mark.parametrize(
    "method, path, payload, status, code",
    [
        ("get", "/v1/skills/local:missing", None, 404, "not_found"),
        ("delete", "/v1/skills/builtin:email-draft", None, 403, "not_removable"),
        (
            "put",
            "/v1/skills/imported:hermes/x",
            {"expected_digest": "sha256:x", "body": "b"},
            403,
            "not_editable",
        ),
        ("delete", "/v1/skills/local:..%2Fetc", None, 400, "invalid_id"),
        (
            "post",
            "/v1/skills/local",
            {"name": "../evil", "description": "d", "body": "b"},
            400,
            "invalid_name",
        ),
        (
            "post",
            "/v1/skills/local",
            {
                "name": "runner",
                "description": "d",
                "body": "b",
                "required_capabilities": ["code:execute"],
            },
            409,
            "confirmation_required",
        ),
        (
            "post",
            "/v1/skills/install",
            {"source": "hermes", "name": "notes"},
            409,
            "needs_refresh",
        ),
        (
            "post",
            "/v1/skills/install",
            {"source": "nope", "name": "notes"},
            400,
            "unknown_source",
        ),
    ],
)
def test_errors_map_to_status_codes(setup, method, path, payload, status, code) -> None:
    kwargs = {"json": payload} if payload is not None else {}
    response = setup.operator.request(method.upper(), path, **kwargs)
    assert response.status_code == status, response.text
    assert response.json()["detail"]["code"] == code


def test_unknown_fields_and_scripts_are_rejected(setup) -> None:
    write_upstream(setup.cache, "runner", files={"scripts/run.sh": "echo hi"})
    for extra in ("with_scripts", "allow_scripts"):
        response = setup.operator.post(
            "/v1/skills/install",
            json={"source": "hermes", "name": "runner", extra: True},
        )
        assert response.status_code == 422
    installed = setup.operator.post(
        "/v1/skills/install", json={"source": "hermes", "name": "runner"}
    )
    assert installed.status_code == 200, installed.text
    assert installed.json()["scripts_imported"] is False
    assert any("--with-scripts" in w for w in installed.json()["warnings"])


def test_install_with_a_previewed_digest(setup) -> None:
    write_upstream(setup.cache, "notes")
    preview = setup.anonymous.post(
        "/v1/skills/install/preview", json={"source": "hermes", "name": "notes"}
    ).json()
    assert preview["action"] == "install" and preview["package_id"] == (
        "imported:hermes/notes"
    )
    write_upstream(setup.cache, "notes", body="Changed after the preview")
    changed = setup.operator.post(
        "/v1/skills/install",
        json={
            "source": "hermes",
            "name": "notes",
            "expected_digest": preview["source_digest"],
        },
    )
    assert changed.status_code == 409
    fresh = setup.anonymous.post(
        "/v1/skills/install/preview", json={"source": "hermes", "name": "notes"}
    ).json()
    ok = setup.operator.post(
        "/v1/skills/install",
        json={
            "source": "hermes",
            "name": "notes",
            "expected_digest": fresh["source_digest"],
        },
    )
    assert ok.status_code == 200, ok.text
    assert (
        ok.json()["package"]["provenance"]["source_digest"] == (fresh["source_digest"])
    )


def test_catalog_refresh_search_and_sync(setup) -> None:
    client = setup.operator
    search = client.get("/v1/skills/catalog", params={"query": "notes"}).json()
    assert search["needs_refresh"] is True
    write_upstream(setup.cache, "notes")
    refreshed = client.post("/v1/skills/catalog/refresh", json={"source": "hermes"})
    assert refreshed.status_code == 200
    assert refreshed.json()["outcomes"][0]["status"] == "refreshed"
    assert resolver_for(setup.service, "hermes").syncs == 1

    found = client.get("/v1/skills/catalog", params={"query": "notes"}).json()
    assert [entry["package_id"] for entry in found["entries"]] == [
        "imported:hermes/notes"
    ]
    preview = client.post("/v1/skills/sync/preview", json={"source": "hermes"})
    snapshot = preview.json()["snapshot"]
    assert snapshot["counts"]["added"] == 1
    applied = client.post("/v1/skills/sync/apply", json={"snapshot": snapshot})
    assert applied.status_code == 200, applied.text
    assert applied.json()["outcomes"][0]["status"] == "installed"
    bad = client.post(
        "/v1/skills/sync/apply",
        json={"snapshot": {"source": "../x", "commit": "", "items": []}},
    )
    assert bad.status_code == 422

    resolver_for(setup.service, "hermes").commit = "moved"
    moved = client.post("/v1/skills/sync/apply", json={"snapshot": snapshot})
    assert moved.status_code == 409
    assert moved.json()["detail"]["code"] == "changed"


def test_validate_needs_exactly_one_target(setup) -> None:
    client = setup.anonymous
    assert client.post("/v1/skills/validate", json={}).status_code == 422
    draft = {"name": "draft", "description": "Draft", "body": "Do it."}
    both = client.post("/v1/skills/validate", json={"id": "local:x", "draft": draft})
    assert both.status_code == 422
    ok = client.post("/v1/skills/validate", json={"draft": draft})
    assert ok.status_code == 200 and ok.json()["valid"] is True
    assert setup.service.get("local:draft") is None
    missing = client.post("/v1/skills/validate", json={"id": "local:x"})
    assert missing.status_code == 404


def test_service_is_built_from_config_and_rebuilt_on_reload(tmp_path: Path) -> None:
    app = FastAPI()
    manager = SimpleNamespace(
        list_skill_assignments=lambda *, skill_id: [
            {"agent_id": "a1", "agent_name": "Writer", "skill_id": skill_id}
        ]
    )
    config = ALPConfig()
    config.skills.skills_dir = str(tmp_path / "one")
    app.state.config = config
    app.state.agent_manager = manager
    request = SimpleNamespace(app=app)
    first = get_service(request)
    assert get_service(request) is first
    assert first.skills_dir == tmp_path / "one"
    first.create_local("notes", "Notes", "Body")
    assert first.info("local:notes").agents == ({"id": "a1", "name": "Writer"},)

    reloaded = ALPConfig()
    reloaded.skills.skills_dir = str(tmp_path / "two")
    app.state.config = reloaded
    second = get_service(request)
    assert second is not first and second.skills_dir == tmp_path / "two"


def test_an_injected_service_is_kept(setup) -> None:
    setup.app.state.config = ALPConfig()
    request = SimpleNamespace(app=setup.app)
    assert get_service(request) is setup.service

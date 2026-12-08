"""skill_manage: the chat front end of SkillPackageService."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from alp.security.effects import Effect, classify_effect
from alp.tools.skill_manage import (
    ACTIONS,
    ADMIN_ACTIONS,
    READ_ACTIONS,
    SkillManageTool,
)
from tests.skills.fake_catalog import make_service, write_upstream


@pytest.fixture
def setup(tmp_path: Path):
    service, _ = make_service(tmp_path, builtin_dir=tmp_path / "no-builtins")
    return SkillManageTool(service=service), service, tmp_path / "cache" / "hermes"


def run(tool: SkillManageTool, **params) -> tuple[bool, dict]:
    result = tool.execute(**params)
    return result.success, json.loads(result.content)


def test_is_a_control_tool_with_a_closed_schema() -> None:
    tool = SkillManageTool()
    assert tool.control_tool is True
    spec = tool.spec
    assert spec.name == "skill_manage"
    assert spec.parameters["additionalProperties"] is False
    assert spec.parameters["properties"]["action"]["enum"] == list(ACTIONS)
    assert READ_ACTIONS == {"list", "info", "search", "validate"}
    assert ADMIN_ACTIONS == {
        "refresh",
        "install",
        "sync_preview",
        "sync_apply",
        "create",
        "update",
        "remove",
    }


@pytest.mark.parametrize("action", sorted(READ_ACTIONS))
def test_reads_are_read_effects(action: str) -> None:
    assert classify_effect(SkillManageTool(), {"action": action}).effect is Effect.READ


@pytest.mark.parametrize("action", sorted(ADMIN_ACTIONS) + ["bogus", None])
def test_everything_else_is_an_admin_effect(action) -> None:
    tool = SkillManageTool()
    assert classify_effect(tool, {"action": action}).effect is Effect.ADMIN


def test_create_info_update_remove(setup) -> None:
    tool, service, _ = setup
    ok, created = run(
        tool,
        action="create",
        name="notes",
        description="Keep notes",
        body="Write things down.",
        allowed_tools=["file_read"],
    )
    assert ok, created
    assert created["package"]["id"] == "local:notes"

    ok, listed = run(tool, action="list")
    assert ok and [row["id"] for row in listed["packages"]] == ["local:notes"]

    ok, info = run(tool, action="info", id="local:notes")
    assert ok and "Write things down." in info["instructions"]
    digest = info["package"]["digest"]

    ok, stale = run(
        tool, action="update", id="local:notes", expected_digest="sha256:" + "0" * 64
    )
    assert not ok and stale["error"]["code"] == "digest_mismatch"
    ok, updated = run(
        tool, action="update", id="local:notes", expected_digest=digest, body="New"
    )
    assert ok, updated
    assert "New" in service.info("local:notes").instructions

    ok, removed = run(tool, action="remove", id="local:notes")
    assert ok and removed["action"] == "removed"
    assert service.get("local:notes") is None


def test_text_round_trips_in_utf8(setup) -> None:
    tool, service, _ = setup
    description = 'Vérifier l\'état 日本 "quoted" C:\\new'
    ok, _ = run(
        tool, action="create", name="cafe", description=description, body="Étape 1"
    )
    assert ok
    package = service.get("local:cafe")
    assert package.description == description
    text = (service.skills_dir / "local" / "cafe" / "SKILL.md").read_bytes()
    assert "Étape 1" in text.decode("utf-8")


def test_search_install_and_sync_from_the_cache(setup) -> None:
    tool, service, cache = setup
    ok, empty = run(tool, action="search", query="notes")
    assert ok and empty["needs_refresh"]
    write_upstream(cache, "notes")
    write_upstream(cache, "drafts")
    ok, found = run(tool, action="search", query="notes", source="hermes")
    assert ok and [e["package_id"] for e in found["entries"]] == [
        "imported:hermes/notes"
    ]
    ok, installed = run(tool, action="install", source="hermes", name="notes")
    assert ok, installed
    assert service.get("imported:hermes/notes").eligible

    ok, preview = run(tool, action="sync_preview", source="hermes")
    assert ok and preview["snapshot"]["counts"] == {
        "added": 1,
        "updated": 0,
        "unchanged": 1,
        "invalid": 0,
    }
    ok, applied = run(tool, action="sync_apply", snapshot=preview["snapshot"])
    assert ok, applied
    assert service.get("imported:hermes/drafts") is not None

    ok, refreshed = run(tool, action="refresh", source="hermes")
    assert ok and refreshed["outcomes"][0]["status"] == "refreshed"


def test_chat_never_imports_scripts_or_confirms_danger(setup) -> None:
    tool, service, cache = setup
    write_upstream(cache, "runner", files={"scripts/run.sh": "echo hi"})
    write_upstream(
        cache, "risky", frontmatter={"required_capabilities": ["code:execute"]}
    )
    ok, result = run(tool, action="install", source="hermes", name="runner")
    assert ok and result["scripts_imported"] is False
    assert not (service.skills_dir / "hermes" / "runner" / "scripts").exists()
    for extra in ("with_scripts", "allow_scripts", "confirm_dangerous"):
        ok, refused = run(
            tool, action="install", source="hermes", name="risky", **{extra: True}
        )
        assert not ok and refused["error"]["code"] == "invalid_argument"
    ok, risky = run(tool, action="install", source="hermes", name="risky")
    assert not ok and risky["error"]["code"] == "confirmation_required"
    ok, local = run(
        tool,
        action="create",
        name="runner2",
        description="x",
        body="y",
        required_capabilities=["code:execute"],
    )
    assert not ok and "required_capabilities" in local["error"]["message"]


@pytest.mark.parametrize(
    "params, message",
    [
        ({}, "'action' must be one of"),
        ({"action": "delete"}, "'action' must be one of"),
        ({"action": "list", "id": "x"}, "does not take: id"),
        ({"action": "info"}, "'id' is required"),
        ({"action": "info", "id": 5}, "'id' must be text"),
        ({"action": "info", "id": "x" * 200}, "'id' must be text"),
        ({"action": "create", "name": "a"}, "'description' is required"),
        (
            {"action": "create", "name": "a", "description": "d", "allowed_tools": "x"},
            "'allowed_tools' must be a list",
        ),
        (
            {"action": "create", "name": "a", "description": "d", "requirements": []},
            "'requirements' must be an object",
        ),
        ({"action": "update", "id": "local:a"}, "'expected_digest' is required"),
        ({"action": "sync_apply"}, "'snapshot' is required"),
        ({"action": "sync_apply", "snapshot": {"source": 1}}, "Invalid snapshot"),
        ({"action": "install", "source": "hermes"}, "'name' is required"),
        (
            {"action": "validate", "id": "local:a", "name": "a"},
            "either an id or a draft",
        ),
    ],
)
def test_arguments_are_validated(setup, params: dict, message: str) -> None:
    tool, _, _ = setup
    ok, data = run(tool, **params)
    assert not ok
    assert data["error"]["code"] == "invalid_argument"
    assert message in data["error"]["message"]


def test_service_errors_are_reported(setup) -> None:
    tool, _, _ = setup
    ok, data = run(tool, action="create", name="../x", description="d", body="b")
    assert not ok and data["error"]["code"] == "invalid_name"
    ok, data = run(tool, action="remove", id="builtin:email-draft")
    assert not ok and data["error"]["code"] == "not_removable"
    ok, data = run(tool, action="info", id="local:missing")
    assert not ok and data["error"]["code"] == "not_found"


def test_validate_an_id_or_a_draft(setup) -> None:
    tool, service, _ = setup
    service.create_local("notes", "Notes", "Body")
    ok, data = run(tool, action="validate", id="local:notes")
    assert ok and data["valid"] and data["package_id"] == "local:notes"
    ok, data = run(
        tool, action="validate", name="draft", description="Draft", body="Do it."
    )
    assert ok and data["valid"]
    assert service.get("local:draft") is None
    ok, data = run(tool, action="validate", name="draft", description="Draft")
    assert not ok and not data["valid"]


def test_long_instructions_are_truncated(setup) -> None:
    tool, service, _ = setup
    service.create_local("big", "Big", "x" * 50_000)
    ok, data = run(tool, action="info", id="local:big")
    assert ok and data["instructions_truncated"] is True
    assert len(data["instructions"]) == 20_000

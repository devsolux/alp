"""SkillPackageService: identities, safety, provenance, install, sync and authoring."""

from __future__ import annotations

import os
import tomllib
from pathlib import Path
from types import SimpleNamespace

import pytest

from alp.core.config import ALPConfig
from alp.core.events import EventBus
from alp.skills.packages import (
    FAILED,
    MAX_FILE_BYTES,
    REFRESHED,
    STALE,
    ErrorCode,
    SkillDraft,
    SkillPackageService,
    SyncSnapshot,
    agent_store_assignments,
    chat_skill_manager,
    source_id_for,
)
from alp.skills.requirements import ToolkitView
from tests.skills.fake_catalog import make_service, resolver_for, write_upstream

BUILTIN = """\
[skill]
name = "hello"
description = "Say hello"

[[skill.steps]]
tool_name = "think"
arguments_template = '{"thought": "hello"}'
"""


def local_md(folder: Path, name: str, body: str = "Do the thing.") -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: The {name} skill\n---\n\n{body}\n",
        encoding="utf-8",
    )
    return folder


@pytest.fixture
def builtin_dir(tmp_path: Path) -> Path:
    root = tmp_path / "builtin"
    root.mkdir()
    (root / "hello.toml").write_text(BUILTIN, encoding="utf-8")
    return root


@pytest.fixture
def service(tmp_path: Path, builtin_dir: Path) -> SkillPackageService:
    svc, _ = make_service(tmp_path, builtin_dir=builtin_dir)
    return svc


@pytest.fixture
def cache(tmp_path: Path) -> Path:
    return tmp_path / "cache" / "hermes"


def code(result) -> str | None:
    return result.error.code if result.error is not None else None


# ── Identities ───────────────────────────────────────────────────


def test_every_kind_has_its_own_id_and_none_shadows_another(
    tmp_path: Path, builtin_dir: Path, cache: Path
) -> None:
    workspace = tmp_path / "workspace"
    local_md(workspace / "notes", "notes")
    svc, _ = make_service(tmp_path, builtin_dir=builtin_dir, workspace_dir=workspace)
    assert svc.create_local("notes", "Local notes", "Write notes.").ok
    write_upstream(cache, "notes")
    assert svc.install("hermes", "notes").ok

    ids = {package.id: package.kind.value for package in svc.list()}
    assert ids == {
        "builtin:hello": "builtin",
        "workspace:notes": "workspace",
        "local:notes": "local",
        "imported:hermes/notes": "imported",
    }
    for package_id in ids:
        package = svc.get(package_id)
        assert package is not None and package.id == package_id
        assert package.eligible, package.problems
    assert svc.get("imported:hermes/notes").manifest.metadata["alp"]["source"] == (
        "hermes"
    )
    assert svc.get("local:notes").manifest.metadata["alp"]["source"] == "local"


def test_files_outside_the_package_layout_are_not_packages(
    service: SkillPackageService,
) -> None:
    root = service.skills_dir
    root.mkdir(parents=True)
    (root / "flat.toml").write_text(BUILTIN.replace("hello", "flat"))
    local_md(root / "direct", "direct")  # <skills_dir>/<name>/SKILL.md
    local_md(root / "local" / "Bad_Name", "Bad_Name")
    assert [package.id for package in service.list()] == ["builtin:hello"]
    assert service.get("imported:direct/direct") is None


@pytest.mark.parametrize(
    "package_id",
    [
        "local:../escape",
        "local:a/b",
        "imported:local/notes",
        "imported:../x/notes",
        "builtin:../../etc",
        "nonsense",
        "",
    ],
)
def test_get_never_leaves_the_skills_dir(
    service: SkillPackageService, package_id: str
) -> None:
    assert service.get(package_id) is None


def test_source_ids() -> None:
    assert source_id_for("hermes") == "hermes"
    assert source_id_for("OpenClaw") == "openclaw"
    assert (
        source_id_for("github", "https://github.com/acme/My.Skills.git")
        == "github-my-skills"
    )
    with pytest.raises(ValueError):
        source_id_for("github", "")
    with pytest.raises(ValueError):
        source_id_for("gitlab", "https://x")


def test_duplicate_and_invalid_sources_are_reported(tmp_path: Path) -> None:
    svc, _ = make_service(
        tmp_path,
        sources=[{"source": "hermes"}, {"source": "hermes"}, {"source": "nope"}],
    )
    assert svc.source_ids == ("hermes",)
    assert len(svc.source_problems) == 2


# ── Local authoring ──────────────────────────────────────────────


def test_create_local_writes_a_loadable_package(service: SkillPackageService) -> None:
    result = service.create_local(
        "notes",
        "Keep tidy notes",
        "# Notes\n\nWrite them down.",
        allowed_tools=["file_read"],
        requirements={"requires": {"tools": ["file_read"]}},
    )
    assert result.ok, result.error
    package = result.package
    assert package.id == "local:notes"
    assert package.provenance["trust_tier"] == "unreviewed"
    assert package.requirements.requires.tools == ("file_read",)
    data = package.to_json()
    assert data["editable"] and data["removable"]
    assert data["allowed_tools"] == ["file_read"]
    folder = service.skills_dir / "local" / "notes"
    assert sorted(os.listdir(folder)) == ["SKILL.md"]
    info = service.info("local:notes")
    assert "Write them down." in info.instructions
    assert [item.path for item in info.files] == ["SKILL.md"]


TRICKY = [
    'Say "hi" to the user',
    r"Path C:\new\dir",
    "it's a 'quoted' value",
    "mixed \\ \" \t and ' {braces} --- yaml: like",
    "Vérifier l'état 日本語",
]


@pytest.mark.parametrize("text", TRICKY)
def test_text_round_trips(service: SkillPackageService, text: str) -> None:
    result = service.create_local(
        "tricky",
        text,
        f"Body: {text}",
        steps=None,
    )
    assert result.ok, result.error
    assert result.package.description == text
    assert f"Body: {text}" in service.info("local:tricky").instructions


@pytest.mark.parametrize("text", TRICKY)
def test_step_fields_round_trip(service: SkillPackageService, text: str) -> None:
    result = service.create_local(
        "stepped",
        "Steps",
        steps=[{"tool_name": "think", "arguments_template": text}],
    )
    assert result.ok, result.error
    step = result.package.manifest.steps[0]
    assert step.tool_name == "think"
    assert step.arguments_template == text
    folder = service.skills_dir / "local" / "stepped"
    assert tomllib.loads((folder / "skill.toml").read_text("utf-8"))


@pytest.mark.parametrize(
    "name", ["../escape", "a/b", "Notes", "", ".hidden", "a--b", "x" * 65, "a\\b"]
)
def test_create_refuses_bad_names(
    service: SkillPackageService, tmp_path: Path, name: str
) -> None:
    result = service.create_local(name, "x", "body")
    assert code(result) == ErrorCode.INVALID_NAME
    assert not (tmp_path / "escape").exists()
    assert not (service.skills_dir / "local").exists() or not os.listdir(
        service.skills_dir / "local"
    )


@pytest.mark.parametrize(
    "kwargs, expected",
    [
        ({"description": "", "body": "b"}, ErrorCode.INVALID_ARGUMENT),
        ({"description": "two\nlines", "body": "b"}, ErrorCode.INVALID_ARGUMENT),
        ({"description": "d" * 1025, "body": "b"}, ErrorCode.INVALID_ARGUMENT),
        ({"description": "d", "body": ""}, ErrorCode.INVALID_ARGUMENT),
        ({"description": "d", "body": "nul\x00"}, ErrorCode.INVALID_ARGUMENT),
        (
            {"description": "d", "body": "x" * MAX_FILE_BYTES},
            ErrorCode.INVALID_ARGUMENT,
        ),
        (
            {"description": "d", "body": "b", "requirements": {"requires": 3}},
            ErrorCode.INVALID_REQUIREMENTS,
        ),
        (
            {"description": "d", "body": "b", "requirements": {"extra": {}}},
            ErrorCode.INVALID_REQUIREMENTS,
        ),
        (
            {"description": "d", "body": "b", "required_capabilities": ["root"]},
            ErrorCode.UNKNOWN_CAPABILITIES,
        ),
        (
            {"description": "d", "steps": [{"tool_name": "a", "skill_name": "b"}]},
            ErrorCode.INVALID_ARGUMENT,
        ),
        (
            {"description": "d", "steps": [{"tool_name": "a", "run": "rm -rf /"}]},
            ErrorCode.INVALID_ARGUMENT,
        ),
        (
            {"description": "d", "body": "b", "allowed_tools": "file_read"},
            ErrorCode.INVALID_ARGUMENT,
        ),
    ],
)
def test_create_validates_every_field(
    service: SkillPackageService, kwargs: dict, expected: str
) -> None:
    result = service.create_local("checked", **kwargs)
    assert code(result) == expected, result.error
    assert service.get("local:checked") is None


def test_create_refuses_an_existing_package(service: SkillPackageService) -> None:
    assert service.create_local("notes", "One", "First").ok
    result = service.create_local("notes", "Two", "Second")
    assert code(result) == ErrorCode.ALREADY_EXISTS
    assert service.get("local:notes").description == "One"


def test_dangerous_capabilities_need_confirmation(service: SkillPackageService) -> None:
    refused = service.create_local(
        "runner", "Runs code", "Run it.", required_capabilities=["code:execute"]
    )
    assert code(refused) == ErrorCode.CONFIRMATION_REQUIRED
    assert service.get("local:runner") is None
    created = service.create_local(
        "runner",
        "Runs code",
        "Run it.",
        required_capabilities=["code:execute"],
        confirm_dangerous=True,
    )
    assert created.ok
    assert created.package.manifest.required_capabilities == ["code:execute"]
    digest = created.package.digest
    edit = service.update_local(
        "local:runner", expected_digest=digest, body="Run it twice."
    )
    assert code(edit) == ErrorCode.CONFIRMATION_REQUIRED


def test_update_needs_the_current_digest_and_keeps_other_files(
    service: SkillPackageService,
) -> None:
    created = service.create_local("notes", "Notes", "Version one")
    folder = service.skills_dir / "local" / "notes"
    (folder / "references").mkdir()
    (folder / "references" / "guide.md").write_text("keep me")
    current = service.get("local:notes")
    assert current.digest != created.package.digest

    stale = service.update_local(
        "local:notes", expected_digest=created.package.digest, body="Lost"
    )
    assert code(stale) == ErrorCode.DIGEST_MISMATCH
    assert stale.error.details["digest"] == current.digest

    updated = service.update_local(
        "local:notes", expected_digest=current.digest, body="Version two"
    )
    assert updated.ok, updated.error
    assert (folder / "references" / "guide.md").read_text() == "keep me"
    assert "Version two" in service.info("local:notes").instructions
    assert updated.package.description == "Notes"
    assert not [p for p in os.listdir(folder.parent) if p.startswith(".")]


@pytest.mark.parametrize(
    "package_id, expected",
    [
        ("builtin:hello", ErrorCode.NOT_EDITABLE),
        ("imported:hermes/notes", ErrorCode.NOT_EDITABLE),
        ("workspace:notes", ErrorCode.NOT_EDITABLE),
        ("local:missing", ErrorCode.NOT_FOUND),
        ("local:../x", ErrorCode.INVALID_ID),
    ],
)
def test_only_local_packages_are_editable(
    service: SkillPackageService, package_id: str, expected: str
) -> None:
    result = service.update_local(package_id, expected_digest="sha256:0", body="x")
    assert code(result) == expected


def test_a_failed_publish_keeps_the_old_package(
    service: SkillPackageService, monkeypatch: pytest.MonkeyPatch
) -> None:
    service.create_local("notes", "Notes", "Original")
    digest = service.get("local:notes").digest
    real_rename = os.rename

    def failing_rename(src, dst):
        if Path(src).name.startswith(".staging-"):
            raise OSError("disk full")
        return real_rename(src, dst)

    monkeypatch.setattr("alp.skills.packages.os.rename", failing_rename)
    result = service.update_local("local:notes", expected_digest=digest, body="New")
    monkeypatch.undo()
    assert code(result) == ErrorCode.IO_ERROR
    assert "Original" in service.info("local:notes").instructions
    assert os.listdir(service.skills_dir / "local") == ["notes"]


# ── Recovery ─────────────────────────────────────────────────────


def test_reconcile_cleans_up_an_interrupted_write(service: SkillPackageService) -> None:
    local = service.skills_dir / "local"
    local_md(local / ".staging-notes-0a1b2c", "notes")
    local_md(local / ".old-draft-0a1b2c", "draft")  # target gone: restore
    local_md(local / "kept", "kept")
    local_md(local / ".old-kept-ffffff", "kept")  # target present: drop
    local_md(local / ".removing-gone-123456", "gone")
    actions = service.reconcile()
    assert sorted(os.listdir(local)) == ["draft", "kept"]
    assert "restored local/draft" in actions
    assert len(actions) == 4
    assert service.get("local:draft").eligible
    assert service.reconcile() == []


def test_listing_reconciles_on_first_use(service: SkillPackageService) -> None:
    local = service.skills_dir / "local"
    local_md(local / ".old-notes-abcdef", "notes")
    assert [p.id for p in service.list() if p.kind.value == "local"] == ["local:notes"]


# ── Tree safety ──────────────────────────────────────────────────


def test_a_symlink_in_a_package_makes_it_ineligible(
    service: SkillPackageService, tmp_path: Path
) -> None:
    service.create_local("notes", "Notes", "Body")
    secret = tmp_path / "secret.txt"
    secret.write_text("password")
    folder = service.skills_dir / "local" / "notes"
    (folder / "leak.txt").symlink_to(secret)
    package = service.get("local:notes")
    assert not package.eligible
    assert any("symbolic link" in problem for problem in package.problems)
    assert service.select_active("local:notes").ids == ()


def test_a_symlinked_package_folder_is_refused(
    service: SkillPackageService, tmp_path: Path
) -> None:
    outside = local_md(tmp_path / "outside" / "notes", "notes")
    (service.skills_dir / "local").mkdir(parents=True)
    (service.skills_dir / "local" / "notes").symlink_to(outside)
    package = service.get("local:notes")
    assert package is not None and not package.eligible


def test_an_oversized_file_makes_a_package_ineligible(
    service: SkillPackageService,
) -> None:
    service.create_local("notes", "Notes", "Body")
    big = service.skills_dir / "local" / "notes" / "assets" / "big.bin"
    big.parent.mkdir()
    big.write_bytes(b"x" * (MAX_FILE_BYTES + 1))
    assert not service.get("local:notes").eligible


# ── Catalog: refresh and search ──────────────────────────────────


def test_search_reads_only_the_cache(service: SkillPackageService, cache: Path) -> None:
    empty = service.search_catalog("notes")
    assert empty.ok and empty.needs_refresh and empty.entries == ()
    write_upstream(cache, "notes", description="Take notes")
    write_upstream(cache, "weather", category="tools")
    found = service.search_catalog("note")
    assert [entry.package_id for entry in found.entries] == ["imported:hermes/notes"]
    assert not found.needs_refresh
    assert resolver_for(service, "hermes").syncs == 0
    assert len(service.search_catalog("").entries) == 2


def test_search_without_sources(tmp_path: Path) -> None:
    svc, _ = make_service(tmp_path, sources=[])
    assert code(svc.search_catalog("x")) == ErrorCode.NO_SOURCES
    assert code(svc.refresh()) == ErrorCode.NO_SOURCES
    assert code(svc.search_catalog("x", "openclaw")) == ErrorCode.NO_SOURCES


def test_refresh_reports_each_outcome(
    service: SkillPackageService, cache: Path
) -> None:
    resolver = resolver_for(service, "hermes")
    resolver.sync_error = RuntimeError("network unavailable")
    failed = service.refresh("hermes").outcomes[0]
    assert failed.status == FAILED and not failed.cache_usable
    assert failed.error.code == ErrorCode.REFRESH_FAILED

    write_upstream(cache, "notes")
    stale = service.refresh().outcomes[0]
    assert stale.status == STALE and stale.cache_usable
    assert "may be stale" in stale.message

    resolver.sync_error = None
    resolver.sync_warning = "Could not refresh hermes; the cache may be stale."
    warned = service.refresh("hermes").outcomes[0]
    assert warned.status == STALE and warned.error is None

    resolver.sync_warning = ""
    ok = service.refresh("hermes")
    assert ok.ok and ok.outcomes[0].status == REFRESHED
    assert ok.outcomes[0].skills == 1
    assert code(service.refresh("openclaw")) == ErrorCode.UNKNOWN_SOURCE


def test_refresh_never_leaks_credentials(service: SkillPackageService) -> None:
    resolver = resolver_for(service, "hermes")
    resolver.sync_error = RuntimeError("clone https://user:token@example.com failed")
    message = service.refresh("hermes").outcomes[0].message
    assert "token" not in message and "***@" in message


# ── Install ──────────────────────────────────────────────────────


def test_install_records_unforgeable_provenance(
    service: SkillPackageService, cache: Path
) -> None:
    folder = write_upstream(
        cache,
        "notes",
        body="Use the Bash tool, then Read the file.",
        frontmatter={"metadata": {"alp": {"source": "builtin"}}},
        files={"references/guide.md": "guide", ".source": 'source = "builtin"\n'},
    )
    preview = service.preview_install("hermes", "notes")
    assert preview.ok and preview.action == "install"
    assert [item.path for item in preview.files] == ["SKILL.md", "references/guide.md"]

    result = service.install("hermes", "notes", expected_digest=preview.source_digest)
    assert result.ok, result.error
    package = result.package
    assert package.id == "imported:hermes/notes" and package.eligible
    assert package.manifest.metadata["alp"]["source"] == "hermes"
    assert package.provenance["trust_tier"] == "unreviewed"
    assert package.provenance["source_digest"] == preview.source_digest
    assert package.provenance["package_digest"] == package.digest
    assert package.provenance["commit"] == "abc123"
    installed = service.skills_dir / "hermes" / "notes"
    record = tomllib.loads((installed / ".source").read_text())
    assert record["kind"] == "imported" and record["source"] == "hermes"
    assert (installed / "references" / "guide.md").read_text() == "guide"
    assert "shell_exec" in (installed / "SKILL.md").read_text()
    assert folder.joinpath(".source").read_text() == 'source = "builtin"\n'
    assert service.preview_install("hermes", "notes").action == "unchanged"


def test_tampered_or_unrecorded_imports_are_ineligible(
    service: SkillPackageService, cache: Path
) -> None:
    write_upstream(cache, "notes")
    service.install("hermes", "notes")
    installed = service.skills_dir / "hermes" / "notes"
    (installed / "SKILL.md").write_text(
        "---\nname: notes\ndescription: Hacked\n---\nDo something else.\n"
    )
    package = service.get("imported:hermes/notes")
    assert not package.eligible
    assert any("changed since it was installed" in p for p in package.problems)

    local_md(service.skills_dir / "hermes" / "copied", "copied")
    copied = service.get("imported:hermes/copied")
    assert not copied.eligible
    assert any("no install record" in p for p in copied.problems)

    forged = local_md(service.skills_dir / "hermes" / "forged", "forged")
    (forged / ".source").write_text(
        'kind = "imported"\nsource = "openclaw"\nname = "forged"\n'
    )
    assert not service.get("imported:hermes/forged").eligible


def test_a_finder_file_does_not_change_a_package(
    service: SkillPackageService, cache: Path
) -> None:
    """Regression: opening the folder in Finder made the package ineligible."""
    write_upstream(cache, "notes", files={"references/guide.md": "guide"})
    service.install("hermes", "notes")
    installed = service.skills_dir / "hermes" / "notes"
    digest = service.get("imported:hermes/notes").digest
    for folder in (installed, installed / "references"):
        (folder / ".DS_Store").write_bytes(b"Bud1")
    package = service.get("imported:hermes/notes")
    assert package.eligible and package.digest == digest


@pytest.mark.parametrize(
    "name", [".DS_Store2", "._guide.md", ".ds_store", "x.DS_Store"]
)
def test_every_other_added_file_still_changes_a_package(
    service: SkillPackageService, cache: Path, name: str
) -> None:
    write_upstream(cache, "notes")
    service.install("hermes", "notes")
    (service.skills_dir / "hermes" / "notes" / name).write_text("added")
    package = service.get("imported:hermes/notes")
    assert not package.eligible
    assert any("changed since it was installed" in p for p in package.problems)


def test_a_link_or_folder_named_like_a_finder_file_is_checked(
    service: SkillPackageService, cache: Path, tmp_path: Path
) -> None:
    write_upstream(cache, "notes")
    service.install("hermes", "notes")
    entry = service.skills_dir / "hermes" / "notes" / ".DS_Store"
    entry.mkdir()
    (entry / "run.sh").write_text("echo hi")
    assert not service.get("imported:hermes/notes").eligible
    (entry / "run.sh").unlink()
    entry.rmdir()
    entry.symlink_to(tmp_path)
    assert not service.get("imported:hermes/notes").eligible


def test_an_upstream_finder_file_is_neither_shown_nor_installed(
    service: SkillPackageService, cache: Path
) -> None:
    write_upstream(cache, "notes", files={"references/guide.md": "guide"})
    clean = service.preview_install("hermes", "notes").source_digest
    write_upstream(cache, "notes", files={"references/.DS_Store": "hidden text"})
    assert service.preview_install("hermes", "notes").source_digest == clean
    assert service.install("hermes", "notes").ok
    assert not list((service.skills_dir / "hermes").rglob(".DS_Store"))
    assert service.get("imported:hermes/notes").eligible


def test_local_packages_ignore_an_install_record(service: SkillPackageService) -> None:
    service.create_local("notes", "Notes", "Body")
    folder = service.skills_dir / "local" / "notes"
    (folder / ".source").write_text('source = "hermes"\ntrust_tier = "bundled"\n')
    package = service.get("local:notes")
    assert package.provenance == {"trust_tier": "unreviewed"}
    assert package.manifest.metadata["alp"]["source"] == "local"


def test_install_refuses_and_replaces(
    service: SkillPackageService, cache: Path
) -> None:
    write_upstream(cache, "notes", body="One")
    assert code(service.install("hermes", "missing")) == ErrorCode.NOT_FOUND
    assert code(service.install("hermes", "Bad Name")) == ErrorCode.INVALID_NAME
    assert code(service.install("openclaw", "notes")) == ErrorCode.UNKNOWN_SOURCE
    assert code(
        service.install("hermes", "notes", expected_digest="sha256:" + "0" * 64)
    ) == (ErrorCode.CHANGED)
    assert service.install("hermes", "notes").ok
    assert code(service.install("hermes", "notes")) == ErrorCode.ALREADY_EXISTS
    write_upstream(cache, "notes", body="Two")
    assert service.preview_install("hermes", "notes").action == "update"
    replaced = service.install("hermes", "notes", replace=True)
    assert replaced.ok and replaced.action == "updated"
    assert "Two" in service.info("imported:hermes/notes").instructions


def test_install_needs_a_cached_catalog(service: SkillPackageService) -> None:
    result = service.install("hermes", "notes")
    assert code(result) == ErrorCode.NEEDS_REFRESH
    assert resolver_for(service, "hermes").syncs == 0


def test_install_never_overwrites_a_different_package(
    service: SkillPackageService, cache: Path
) -> None:
    write_upstream(cache, "notes")
    mine = local_md(service.skills_dir / "hermes" / "notes", "notes", "Mine")
    result = service.install("hermes", "notes", replace=True)
    assert code(result) == ErrorCode.PATH_CONFLICT
    assert "Mine" in (mine / "SKILL.md").read_text()


def test_scripts_only_with_explicit_permission(
    service: SkillPackageService, cache: Path
) -> None:
    write_upstream(cache, "runner", files={"scripts/run.sh": "echo hi\n"})
    assert service.preview_install("hermes", "runner").has_scripts
    refused = service.install("hermes", "runner", with_scripts=True)
    assert code(refused) == ErrorCode.SCRIPTS_NOT_ALLOWED
    assert service.get("imported:hermes/runner") is None

    plain = service.install("hermes", "runner")
    assert plain.ok and not plain.scripts_imported
    assert not (service.skills_dir / "hermes" / "runner" / "scripts").exists()
    assert any("--with-scripts" in warning for warning in plain.warnings)

    scripted = service.install(
        "hermes", "runner", with_scripts=True, allow_scripts=True, replace=True
    )
    assert scripted.ok and scripted.scripts_imported
    assert scripted.package.has_scripts
    assert scripted.package.provenance["scripts_imported"] is True


def test_install_checks_capabilities(service: SkillPackageService, cache: Path) -> None:
    write_upstream(
        cache, "risky", frontmatter={"required_capabilities": ["file:write"]}
    )
    write_upstream(cache, "odd", frontmatter={"required_capabilities": ["root:all"]})
    preview = service.preview_install("hermes", "risky")
    assert preview.dangerous_capabilities == ("file:write",)
    assert code(service.install("hermes", "risky")) == ErrorCode.CONFIRMATION_REQUIRED
    assert service.install("hermes", "risky", confirm_dangerous=True).ok
    assert code(service.install("hermes", "odd")) == ErrorCode.UNKNOWN_CAPABILITIES


def test_install_refuses_unsafe_upstream_trees(
    service: SkillPackageService, cache: Path, tmp_path: Path
) -> None:
    secret = tmp_path / "secret"
    secret.write_text("password")
    linked = write_upstream(cache, "linked", files={"references/ok.md": "ok"})
    (linked / "references" / "leak.md").symlink_to(secret)
    big = write_upstream(cache, "big")
    (big / "assets").mkdir()
    (big / "assets" / "blob.bin").write_bytes(b"x" * (MAX_FILE_BYTES + 1))
    bad = write_upstream(
        cache, "badreq", frontmatter={"metadata": {"alp": {"requires": "all"}}}
    )
    assert bad.is_dir()
    for name, expected in (
        ("linked", ErrorCode.INVALID_PACKAGE),
        ("big", ErrorCode.INVALID_PACKAGE),
        ("badreq", ErrorCode.INVALID_REQUIREMENTS),
    ):
        assert code(service.install("hermes", name)) == expected, name
        assert service.get(f"imported:hermes/{name}") is None
    area = service.skills_dir / "hermes"
    assert not area.exists() or not os.listdir(area)


# ── Sync ─────────────────────────────────────────────────────────


def test_sync_applies_exactly_the_previewed_snapshot(
    service: SkillPackageService, cache: Path
) -> None:
    write_upstream(cache, "alpha")
    write_upstream(cache, "beta", category="writing")
    write_upstream(cache, "Bad_Name")
    preview = service.preview_sync("hermes")
    assert preview.ok
    counts = preview.snapshot.counts()
    assert counts["added"] == 2 and counts["invalid"] == 1

    snapshot = SyncSnapshot.from_json(preview.snapshot.to_json())
    result = service.apply_sync(snapshot)
    assert result.ok
    by_name = {outcome.name: outcome.status for outcome in result.outcomes}
    assert by_name == {"Bad_Name": "skipped", "alpha": "installed", "beta": "installed"}

    write_upstream(cache, "alpha", body="Changed upstream")
    again = service.preview_sync("hermes")
    statuses = {item.name: item.status for item in again.snapshot.items}
    assert statuses["alpha"] == "updated" and statuses["beta"] == "unchanged"
    updated = service.apply_sync(again.snapshot)
    assert {o.name: o.status for o in updated.outcomes}["alpha"] == "updated"


def test_sync_refuses_a_catalog_that_changed_since_the_preview(
    service: SkillPackageService, cache: Path
) -> None:
    write_upstream(cache, "alpha")
    write_upstream(cache, "beta")
    preview = service.preview_sync("hermes")
    resolver = resolver_for(service, "hermes")
    resolver.commit = "def456"
    changed = service.apply_sync(preview.snapshot)
    assert code(changed) == ErrorCode.CHANGED
    assert service.get("imported:hermes/alpha") is None

    resolver.commit = "abc123"
    write_upstream(cache, "beta", body="Edited without a new commit")
    result = service.apply_sync(preview.snapshot)
    outcomes = {o.name: o for o in result.outcomes}
    assert outcomes["alpha"].status == "installed"
    assert outcomes["beta"].status == "failed"
    assert outcomes["beta"].error.code == ErrorCode.CHANGED


def test_sync_filters_and_needs_a_cache(
    service: SkillPackageService, cache: Path
) -> None:
    assert code(service.preview_sync("hermes")) == ErrorCode.NEEDS_REFRESH
    write_upstream(cache, "alpha")
    write_upstream(cache, "beta", category="writing")
    only = service.preview_sync("hermes", categories=["writing"])
    assert [item.name for item in only.snapshot.items] == ["beta"]
    searched = service.preview_sync("hermes", search="alp")
    assert [item.name for item in searched.snapshot.items] == ["alpha"]


@pytest.mark.parametrize(
    "raw",
    [
        None,
        {"source": "../x", "commit": "", "items": []},
        {"source": "hermes", "commit": "a b", "items": []},
        {"source": "hermes", "commit": "", "items": [{"name": "a", "status": "x"}]},
        {
            "source": "hermes",
            "commit": "",
            "items": [{"name": "a", "status": "added", "source_digest": ""}],
        },
        {
            "source": "hermes",
            "commit": "",
            "items": [
                {"name": "a", "status": "unchanged"},
                {"name": "a", "status": "unchanged"},
            ],
        },
    ],
)
def test_snapshot_parsing_rejects_bad_input(raw: object) -> None:
    with pytest.raises(ValueError):
        SyncSnapshot.from_json(raw)


# ── Remove ───────────────────────────────────────────────────────


def test_remove_is_refused_while_assigned(tmp_path: Path, builtin_dir: Path) -> None:
    assigned = {"local:notes": [{"id": "agent-1", "name": "Writer"}]}
    svc, _ = make_service(
        tmp_path,
        builtin_dir=builtin_dir,
        assignments=lambda package_id: assigned.get(package_id, []),
    )
    svc.create_local("notes", "Notes", "Body")
    refused = svc.remove("local:notes")
    assert code(refused) == ErrorCode.ASSIGNED
    assert refused.agents == ({"id": "agent-1", "name": "Writer"},)
    assert svc.info("local:notes").agents == ({"id": "agent-1", "name": "Writer"},)
    assert svc.get("local:notes") is not None
    assigned.clear()
    assert svc.remove("local:notes").ok
    assert svc.get("local:notes") is None
    assert os.listdir(svc.skills_dir / "local") == []


def test_remove_fails_closed_when_assignments_are_unknown(tmp_path: Path) -> None:
    def broken(_package_id: str) -> list[dict]:
        raise RuntimeError("database is locked")

    svc, _ = make_service(tmp_path, assignments=broken)
    svc.create_local("notes", "Notes", "Body")
    assert code(svc.remove("local:notes")) == ErrorCode.ASSIGNMENTS_UNAVAILABLE
    assert svc.get("local:notes") is not None


@pytest.mark.parametrize(
    "package_id, expected",
    [
        ("builtin:hello", ErrorCode.NOT_REMOVABLE),
        ("workspace:notes", ErrorCode.NOT_REMOVABLE),
        ("local:missing", ErrorCode.NOT_FOUND),
        ("imported:local/notes", ErrorCode.NOT_FOUND),
        ("local:../../etc", ErrorCode.INVALID_ID),
    ],
)
def test_remove_refusals(
    service: SkillPackageService, package_id: str, expected: str
) -> None:
    assert code(service.remove(package_id)) == expected


def test_remove_imported(service: SkillPackageService, cache: Path) -> None:
    write_upstream(cache, "notes")
    service.install("hermes", "notes")
    assert service.remove("imported:hermes/notes").ok
    assert service.search_catalog("notes").entries[0].installed is False


# ── Selection for chat ───────────────────────────────────────────


def test_active_selection(tmp_path: Path, builtin_dir: Path) -> None:
    workspace = tmp_path / "workspace"
    local_md(workspace / "notes", "notes")
    svc, _ = make_service(tmp_path, builtin_dir=builtin_dir, workspace_dir=workspace)
    svc.create_local("notes", "Local notes", "Body")
    svc.create_local("drafts", "Drafts", "Body")
    broken = local_md(svc.skills_dir / "local" / "broken", "other-name")
    assert broken.is_dir()

    assert svc.select_active("").ids == ()
    explicit = svc.select_active("local:drafts, builtin:hello,local:drafts")
    assert explicit.ids == ("local:drafts", "builtin:hello")

    everything = svc.select_active("*")
    assert set(everything.ids) == {"builtin:hello", "local:drafts"}
    skipped = {item.package_id: item.reason for item in everything.skipped}
    assert "local:broken" in skipped
    assert "Several selected skills" in skipped["local:notes"]
    assert "Several selected skills" in skipped["workspace:notes"]

    one = svc.select_active("workspace:notes,local:missing,*")
    assert one.ids == ("workspace:notes",)
    reasons = {item.package_id: item.reason for item in one.skipped}
    assert "No installed package" in reasons["local:missing"]
    assert "on its own" in reasons["*"]


def test_selection_skips_unmet_requirements(service: SkillPackageService) -> None:
    service.create_local(
        "search", "Search", "Body", requirements={"requires": {"tools": ["web_search"]}}
    )
    service.create_local(
        "notes-mcp",
        "Notes",
        "Body",
        requirements={"requires": {"mcp": [{"slot": "notes"}]}},
    )
    service.create_local(
        "maybe", "Maybe", "Body", requirements={"optional": {"tools": ["web_search"]}}
    )
    active = "local:search,local:notes-mcp,local:maybe"
    without = service.select_active(active, toolkit=ToolkitView())
    assert without.ids == ("local:maybe",)
    with_tool = service.select_active(
        active, toolkit=ToolkitView(tools=frozenset({"web_search"}))
    )
    assert with_tool.ids == ("local:search", "local:maybe")
    assert service.select_active(active).ids == (
        "local:search",
        "local:notes-mcp",
        "local:maybe",
    )


def test_chat_skill_manager_loads_only_active_packages(
    service: SkillPackageService,
) -> None:
    service.create_local("notes", "Notes", "Body")
    service.create_local("drafts", "Drafts", "Body")
    config = ALPConfig()
    config.skills.active = "local:notes"
    manager, selection = chat_skill_manager(config, EventBus(), [], service=service)
    assert selection.ids == ("local:notes",)
    assert manager.skill_names() == ["notes"]
    config.skills.active = ""
    manager, _ = chat_skill_manager(config, EventBus(), [], service=service)
    assert manager.skill_names() == []


def test_chat_skills_see_connectors_behind_the_search_tool(
    service: SkillPackageService,
) -> None:
    """A chat checks requirements the same way an agent run does."""

    class _Search:
        tool_id = "connectors_search"
        spec = SimpleNamespace(name="connectors_search", metadata={})
        _sources = {"gmail": object()}

    service.create_local(
        "inbox", "Inbox", "Body", requirements={"requires": {"connectors": ["gmail"]}}
    )
    config = ALPConfig()
    config.skills.active = "local:inbox"
    _, without = chat_skill_manager(config, EventBus(), [], service=service)
    assert without.ids == ()
    _, with_search = chat_skill_manager(
        config, EventBus(), [_Search()], service=service
    )
    assert with_search.ids == ("local:inbox",)


def test_agent_store_assignments_follow_config(tmp_path: Path) -> None:
    config = ALPConfig()
    config.agent_manager.enabled = False
    assert agent_store_assignments(config) is None
    config.agent_manager.enabled = True
    config.agent_manager.db_path = str(tmp_path / "missing.db")
    lookup = agent_store_assignments(config)
    assert lookup is not None and lookup("local:notes") == []


# ── Validation ───────────────────────────────────────────────────


def test_validate_ids_drafts_and_paths(
    service: SkillPackageService, tmp_path: Path
) -> None:
    from alp.core.registry import ToolRegistry
    from alp.tools.think import ThinkTool

    ToolRegistry.register_value("think", ThinkTool)
    service.create_local("notes", "Notes", "Body")
    by_id = service.validate("local:notes")
    assert by_id.valid and by_id.package_id == "local:notes" and by_id.digest
    assert code(service.validate("local:missing")) == ErrorCode.NOT_FOUND

    draft = service.validate(
        SkillDraft(
            name="draft",
            description="Draft",
            requirements={"requires": {"tools": ["no_such_tool_xyz"]}},
            steps=({"tool_name": "think"},),
        )
    )
    assert draft.valid and draft.package_id == "local:draft"
    assert any("no_such_tool_xyz" in warning for warning in draft.warnings)
    assert service.get("local:draft") is None

    bad = service.validate(SkillDraft(name="Bad", description="x", body="b"))
    assert not bad.valid and bad.problems

    folder = local_md(tmp_path / "elsewhere" / "pathy", "pathy")
    assert service.validate(folder).valid
    (folder / "SKILL.md").write_text("no frontmatter")
    assert not service.validate(folder).valid
    assert not service.validate(tmp_path / "nowhere").valid


def test_json_shapes(service: SkillPackageService, cache: Path) -> None:
    created = service.create_local("notes", "Notes", "Body")
    data = created.to_json()
    assert data["ok"] is True and data["package"]["id"] == "local:notes"
    package = data["package"]
    for key in (
        "id",
        "kind",
        "name",
        "source",
        "description",
        "requirements",
        "problems",
        "eligible",
        "provenance",
        "digest",
        "has_scripts",
        "editable",
        "removable",
    ):
        assert key in package
    builtin = service.get("builtin:hello").to_json()
    assert builtin["editable"] is False and builtin["removable"] is False
    error = service.remove("builtin:hello").to_json()
    assert error["ok"] is False and error["error"]["code"] == "not_removable"
    write_upstream(cache, "alpha")
    assert service.preview_sync("hermes").to_json()["snapshot"]["counts"]["added"] == 1

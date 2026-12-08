"""Tests for the ``alp skill`` CLI commands."""

from __future__ import annotations

import json
import subprocess
import textwrap
from pathlib import Path
from unittest.mock import patch

import pytest
from click.testing import CliRunner

from alp.cli import cli
from alp.core.config import ALPConfig
from alp.skills.packages import SkillPackageService
from tests.skills.fake_catalog import make_service, resolver_for, write_upstream


@pytest.fixture
def env(tmp_path: Path):
    """The CLI wired to a service over tmp_path with one fake 'hermes' source."""
    service, _ = make_service(tmp_path, builtin_dir=tmp_path / "no-builtins")
    cfg = ALPConfig()
    with (
        patch("alp.cli.skill_cmd._get_service", return_value=service),
        patch("alp.cli.skill_cmd.load_config", return_value=cfg),
    ):
        yield service, cfg, tmp_path / "cache" / "hermes"


def invoke(*args: str, input: str | None = None):
    return CliRunner().invoke(cli, ["skill", *args], input=input)


def write_toml(folder: Path, name: str, extra: str = "") -> None:
    folder.mkdir(parents=True)
    (folder / "skill.toml").write_text(
        textwrap.dedent(f"""\
        [skill]
        name = "{name}"
        description = "The {name} skill"
        {extra}

        [[skill.steps]]
        tool_name = "echo"
        output_key = "x"
        """)
    )


class TestHelp:
    @pytest.mark.parametrize(
        "command",
        [
            "list",
            "info",
            "validate",
            "run",
            "sources",
            "refresh",
            "search",
            "install",
            "sync",
            "new",
            "remove",
            "discover",
            "show-overlay",
        ],
    )
    def test_every_command_has_help(self, command: str) -> None:
        result = invoke(command, "--help")
        assert result.exit_code == 0, result.output

    def test_group_lists_the_commands(self) -> None:
        result = invoke("--help")
        for command in ("list", "install", "remove", "search", "refresh", "new"):
            assert command in result.output
        commands = [line.split()[0] for line in result.output.splitlines()[5:] if line]
        assert "update" not in commands and "refresh" in commands

    def test_with_scripts_is_explained(self) -> None:
        result = invoke("install", "--help")
        assert "--with-scripts" in result.output
        assert "executable code" in result.output


class TestReading:
    def test_list_shows_ids_and_chat_use(self, env) -> None:
        service, cfg, _ = env
        service.create_local("notes", "Take notes", "Body")
        service.create_local("drafts", "Drafts", "Body")
        cfg.skills.active = "local:notes"
        result = invoke("list")
        assert result.exit_code == 0, result.output
        assert "local:notes" in result.output and "local:drafts" in result.output
        assert "active" in result.output
        data = json.loads(invoke("list", "--json").output)
        assert data["active"] == ["local:notes"]
        assert {item["id"] for item in data["skills"]} == {
            "local:notes",
            "local:drafts",
        }

    def test_list_empty(self, env) -> None:
        assert "No skills installed" in invoke("list").output

    def test_info_shows_details(self, env) -> None:
        service, _, _ = env
        write_toml(
            service.skills_dir / "local" / "info-skill",
            "info-skill",
            'author = "test_author"\ntags = ["research"]\n'
            'required_capabilities = ["network:fetch"]',
        )
        result = invoke("info", "info-skill")
        assert result.exit_code == 0, result.output
        assert "local:info-skill" in result.output
        assert "test_author" in result.output
        assert "network:fetch" in result.output

    def test_info_needs_an_id_when_names_collide(self, env, tmp_path: Path) -> None:
        service, _, cache = env
        service.create_local("notes", "Notes", "Body")
        write_upstream(cache, "notes")
        service.install("hermes", "notes")
        result = invoke("info", "notes")
        assert result.exit_code != 0
        assert "local:notes" in result.output
        assert "imported:hermes/notes" in result.output
        assert invoke("info", "imported:hermes/notes").exit_code == 0

    def test_info_unknown(self, env) -> None:
        result = invoke("info", "ghost")
        assert result.exit_code != 0
        assert "No installed skill package is named 'ghost'" in result.output

    def test_validate_by_id_and_path(self, env, tmp_path: Path) -> None:
        service, _, _ = env
        service.create_local("notes", "Notes", "Body")
        ok = invoke("validate", "local:notes")
        assert ok.exit_code == 0 and "local:notes: valid" in ok.output
        folder = tmp_path / "draft"
        write_toml(folder, "Not_Valid")
        bad = invoke("validate", str(folder))
        assert bad.exit_code == 1
        assert "not valid" in bad.output


class TestAuthoring:
    def test_new_creates_a_local_package(self, env, tmp_path: Path) -> None:
        service, _, _ = env
        body = tmp_path / "body.md"
        body.write_text("# Notes\n\nWrite it down.", encoding="utf-8")
        requirements = tmp_path / "req.yaml"
        requirements.write_text("requires:\n  tools: [file_read]\n")
        result = invoke(
            "new",
            "notes",
            "-d",
            "Take notes",
            "--body-file",
            str(body),
            "--allowed-tool",
            "file_read",
            "--requirements-file",
            str(requirements),
        )
        assert result.exit_code == 0, result.output
        assert "Created local:notes" in result.output
        package = service.get("local:notes")
        assert package.eligible
        assert package.requirements.requires.tools == ("file_read",)
        assert package.manifest.allowed_tools == ["file_read"]

    def test_new_reads_stdin_and_refuses_bad_names(self, env) -> None:
        service, _, _ = env
        ok = invoke("new", "piped", "-d", "Piped", "--body-file", "-", input="Hello")
        assert ok.exit_code == 0, ok.output
        assert "Hello" in service.info("local:piped").instructions
        bad = invoke("new", "../evil", "-d", "x", "--body-file", "-", input="x")
        assert bad.exit_code == 1
        assert service.get("local:evil") is None

    def test_remove(self, env) -> None:
        service, _, _ = env
        service.create_local("notes", "Notes", "Body")
        missing = invoke("remove", "ghost", "--yes")
        assert missing.exit_code != 0
        assert "no installed skill" in missing.output.lower()
        aborted = invoke("remove", "notes", input="n\n")
        assert "Aborted" in aborted.output
        assert service.get("local:notes") is not None
        result = invoke("remove", "notes", "--yes")
        assert result.exit_code == 0, result.output
        assert "Removed: local:notes" in result.output
        assert not (service.skills_dir / "local" / "notes").exists()

    def test_remove_refused_while_assigned(self, tmp_path: Path) -> None:
        service, _ = make_service(
            tmp_path, assignments=lambda _id: [{"id": "a1", "name": "Writer"}]
        )
        service.create_local("notes", "Notes", "Body")
        with patch("alp.cli.skill_cmd._get_service", return_value=service):
            result = invoke("remove", "local:notes", "--yes")
        assert result.exit_code == 1
        assert "assigned to Writer" in result.output
        assert service.get("local:notes") is not None


class TestCatalog:
    def test_no_sources(self, tmp_path: Path) -> None:
        service = SkillPackageService(
            skills_dir=tmp_path / "skills", workspace_dir=None, cache_dir=tmp_path
        )
        with patch("alp.cli.skill_cmd._get_service", return_value=service):
            result = invoke("search", "anything")
            assert result.exit_code != 0
            assert "no skill sources" in result.output.lower()
            assert "[[skills.sources]]" in result.output
            assert "[[skills.sources]]" in invoke("sources").output
            assert "[[skills.sources]]" in invoke("sync").output

    def test_search_reads_the_cache_and_hints_at_refresh(self, env) -> None:
        service, _, cache = env
        empty = invoke("search", "notes")
        assert empty.exit_code == 0
        assert "alp skill refresh hermes" in empty.output
        write_upstream(cache, "apple-notes", description="Take notes on macOS")
        write_upstream(cache, "github-prs", category="dev")
        result = invoke("search", "notes")
        assert result.exit_code == 0, result.output
        assert "apple-notes" in result.output
        assert "github-prs" not in result.output
        assert resolver_for(service, "hermes").syncs == 0

    def test_sources_lists_ids(self, tmp_path: Path) -> None:
        service, _ = make_service(
            tmp_path,
            sources=[
                {"source": "hermes"},
                {"source": "github", "url": "https://github.com/acme/team-skills"},
            ],
        )
        with patch("alp.cli.skill_cmd._get_service", return_value=service):
            result = invoke("sources")
        assert result.exit_code == 0
        assert "hermes" in result.output
        assert "github-team-skills" in result.output

    def test_refresh_reports_stale_and_failed(self, env) -> None:
        service, _, cache = env
        resolver = resolver_for(service, "hermes")
        resolver.sync_error = RuntimeError("network unavailable")
        failed = invoke("refresh")
        assert failed.exit_code == 1
        assert "no cached catalog" in " ".join(failed.output.split())
        write_upstream(cache, "notes")
        stale = invoke("refresh", "hermes")
        assert stale.exit_code == 0
        assert "may be stale" in " ".join(stale.output.split())
        resolver.sync_error = None
        ok = invoke("refresh")
        assert ok.exit_code == 0 and "1 skills in the catalog" in ok.output


class TestInstall:
    def test_invalid_query(self, env) -> None:
        result = invoke("install", "invalid")
        assert result.exit_code != 0
        assert "<source>:<name>" in result.output

    def test_install_from_the_cache(self, env) -> None:
        service, _, cache = env
        write_upstream(cache, "notes", body="Use the Bash tool.")
        result = invoke("install", "hermes:research/notes")
        assert result.exit_code == 0, result.output
        assert "Installed: imported:hermes/notes" in result.output
        assert "[skills] active" in result.output
        package = service.get("imported:hermes/notes")
        assert package.eligible
        again = invoke("install", "hermes:notes")
        assert again.exit_code == 0 and "up to date" in again.output
        write_upstream(cache, "notes", body="Changed")
        needs = invoke("install", "hermes:notes")
        assert needs.exit_code == 1 and "--replace" in needs.output
        assert invoke("install", "hermes:notes", "--replace").exit_code == 0
        assert "Changed" in service.info("imported:hermes/notes").instructions

    def test_install_without_a_cache_points_at_refresh(self, env) -> None:
        service, _, cache = env
        result = invoke("install", "hermes:notes")
        assert result.exit_code == 1
        assert "alp skill refresh hermes" in result.output
        resolver = resolver_for(service, "hermes")

        def sync():
            resolver.syncs += 1
            write_upstream(cache, "notes")

        resolver.sync = sync
        refreshed = invoke("install", "hermes:notes", "--refresh")
        assert refreshed.exit_code == 0, refreshed.output
        assert resolver.syncs == 1

    def test_scripts_need_the_flag_and_carry_a_warning(self, env) -> None:
        service, _, cache = env
        write_upstream(cache, "runner", files={"scripts/run.sh": "echo hi"})
        plain = invoke("install", "hermes:runner")
        assert plain.exit_code == 0, plain.output
        assert "will not be imported" in plain.output
        assert not service.get("imported:hermes/runner").has_scripts
        scripted = invoke("install", "hermes:runner", "--with-scripts", "--replace")
        assert scripted.exit_code == 0, scripted.output
        assert "WARNING: --with-scripts" in scripted.output
        assert service.get("imported:hermes/runner").has_scripts

    def test_dangerous_skills_need_confirmation(self, env) -> None:
        service, _, cache = env
        write_upstream(
            cache, "risky", frontmatter={"required_capabilities": ["code:execute"]}
        )
        refused = invoke("install", "hermes:risky")
        assert refused.exit_code == 1
        assert "--yes-dangerous" in refused.output
        assert service.get("imported:hermes/risky") is None
        assert invoke("install", "hermes:risky", "--yes-dangerous").exit_code == 0


class TestSync:
    def test_dry_run_then_apply(self, env) -> None:
        service, _, cache = env
        write_upstream(cache, "alpha")
        write_upstream(cache, "beta", category="writing")
        dry = invoke("sync", "hermes", "--dry-run")
        assert dry.exit_code == 0, dry.output
        assert "2 new" in dry.output
        assert service.get("imported:hermes/alpha") is None
        declined = invoke("sync", "hermes", input="n\n")
        assert "Skipped" in declined.output
        applied = invoke("sync", "--category", "writing", "--yes")
        assert applied.exit_code == 0, applied.output
        assert "installed: imported:hermes/beta" in applied.output
        assert service.get("imported:hermes/alpha") is None
        everything = invoke("sync", "--yes")
        assert "1 new, 0 updated, 1 unchanged" in everything.output
        assert service.get("imported:hermes/alpha") is not None

    def test_sync_without_a_cache_fails(self, env) -> None:
        result = invoke("sync", "--yes")
        assert result.exit_code == 1
        assert "not cached yet" in result.output


class TestDiscover:
    def test_dry_run_no_traces(self) -> None:
        class _EmptyStore:
            def list_traces(self, *, limit: int = 100, **kwargs):
                return []

        with patch("alp.cli.skill_cmd._get_trace_store", return_value=_EmptyStore()):
            result = invoke("discover", "--dry-run")
        assert result.exit_code == 0

    def test_discover_creates_local_packages(self, env) -> None:
        from alp.core.types import StepType, Trace, TraceStep

        service, _, _ = env

        def _trace():
            return Trace(
                query="q",
                steps=[
                    TraceStep(
                        step_type=StepType.TOOL_CALL,
                        timestamp=0.0,
                        input={"tool": tool, "arguments": {}},
                        output={"success": True, "result": "ok"},
                        metadata={},
                    )
                    for tool in ("web_search", "calculator")
                ],
                outcome="success",
                feedback=1.0,
            )

        class _Store:
            def list_traces(self, *, limit: int = 100, **kwargs):
                return [_trace() for _ in range(5)]

        with patch("alp.cli.skill_cmd._get_trace_store", return_value=_Store()):
            dry = invoke("discover", "--min-frequency", "3", "--dry-run")
            assert dry.exit_code == 0, dry.output
            assert not [p for p in service.list() if p.kind.value == "local"]
            result = invoke("discover", "--min-frequency", "3")
        assert result.exit_code == 0, result.output
        created = [p for p in service.list() if p.kind.value == "local"]
        assert [package.id for package in created] == ["local:web-search-calculator"]
        assert all(package.eligible for package in created)
        tools = [step.tool_name for step in created[0].manifest.steps]
        assert tools == ["web_search", "calculator"]
        assert not (service.skills_dir / "discovered").exists()
        assert "created" in result.output

    def test_discover_below_the_threshold_creates_nothing(self, env) -> None:
        from alp.core.types import StepType, Trace, TraceStep

        service, _, _ = env
        trace = Trace(
            query="q",
            steps=[
                TraceStep(
                    step_type=StepType.TOOL_CALL,
                    timestamp=0.0,
                    input={"tool": tool, "arguments": {}},
                    output={"success": True, "result": "ok"},
                    metadata={},
                )
                for tool in ("web_search", "calculator")
            ],
            outcome="success",
        )

        class _Store:
            def list_traces(self, *, limit: int = 100, **kwargs):
                return [trace, trace]

        with patch("alp.cli.skill_cmd._get_trace_store", return_value=_Store()):
            result = invoke("discover", "--min-frequency", "3")
        assert result.exit_code == 0, result.output
        assert "No recurring tool sequences" in result.output
        assert not [p for p in service.list() if p.kind.value == "local"]

    @pytest.mark.parametrize(
        ("raw", "name"),
        [
            ("web_search_calculator", "web-search-calculator"),
            ("File_Read__calculator", "file-read-calculator"),
            ("mcp:notes.search_file_write", "mcp-notes-search-file-write"),
            ("___", "discovered-skill"),
            ("a" * 70, "a" * 64),
        ],
    )
    def test_discovered_names_are_package_names(self, raw: str, name: str) -> None:
        from alp.cli.skill_cmd import _discovered_name
        from alp.skills.requirements import is_skill_name

        assert _discovered_name(raw) == name
        assert is_skill_name(_discovered_name(raw))


class TestShowOverlay:
    def test_show_overlay_missing(self, tmp_path: Path) -> None:
        with patch(
            "alp.cli.skill_cmd._get_overlay_dir", return_value=tmp_path / "no-such"
        ):
            result = invoke("show-overlay", "nonexistent")
        assert result.exit_code != 0

    def test_show_overlay_displays_optimized(self, tmp_path: Path) -> None:
        from alp.skills.overlay import SkillOverlay, write_overlay

        write_overlay(
            SkillOverlay(
                skill_name="research-skill",
                optimizer="dspy",
                optimized_at="2026-04-08T14:30:00Z",
                trace_count=42,
                description="Better description",
                few_shot=[{"input": "q", "output": "a"}],
            ),
            tmp_path,
        )
        with patch("alp.cli.skill_cmd._get_overlay_dir", return_value=tmp_path):
            result = invoke("show-overlay", "research-skill")
        assert result.exit_code == 0
        assert "research-skill" in result.output
        assert "Better description" in result.output
        assert "42" in result.output
        assert "dspy" in result.output

    def test_show_overlay_reads_the_configured_folder(self, tmp_path: Path) -> None:
        """Regression: show-overlay ignored [learning.skills] overlay_dir."""
        from alp.skills.overlay import SkillOverlay, write_overlay

        folder = tmp_path / "custom-overlays"
        write_overlay(
            SkillOverlay(
                skill_name="tuned",
                optimizer="gepa",
                optimized_at="2026-04-08T14:30:00Z",
                trace_count=7,
                description="Tuned description",
            ),
            folder,
        )
        cfg = ALPConfig()
        cfg.learning.skills.overlay_dir = str(folder)
        with patch("alp.cli.skill_cmd.load_config", return_value=cfg):
            result = invoke("show-overlay", "tuned")
        assert result.exit_code == 0, result.output
        assert "Tuned description" in result.output


def test_failed_git_refresh_is_reported_as_stale(env) -> None:
    """A real resolver's failed pull keeps the cached catalog usable."""
    from alp.skills.sources.hermes import HermesResolver

    service, _, cache = env
    resolver = HermesResolver(cache)
    service._resolvers["hermes"] = resolver
    write_upstream(cache, "notes")
    (cache / ".git").mkdir()

    def failed_pull(command, **kwargs):
        if "pull" in command:
            raise subprocess.CalledProcessError(1, command, stderr="offline")
        return subprocess.CompletedProcess(command, 0, stdout="cafe01\n")

    with patch("subprocess.run", side_effect=failed_pull):
        result = invoke("refresh", "hermes")
    assert result.exit_code == 0
    assert "may be stale" in result.output

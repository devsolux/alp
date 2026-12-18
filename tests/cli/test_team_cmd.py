"""Tests for ``alp team``: real agent store, team service and runner."""

from __future__ import annotations

import _thread
import re
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner, Result

from alp.agents.executor import AgentExecutor
from alp.agents.manager import AgentManager
from alp.cli import cli, team_cmd
from alp.cli.team_cmd import team
from alp.core.config import ALPConfig
from alp.core.events import EventBus
from alp.core.run_context import RunContext
from alp.teams import TeamRuntime, build_team_runtime
from tests.agents.scenario_harness import FakeSystem
from tests.teams.team_engine import TeamEngine, call, say


@dataclass
class World:
    manager: AgentManager
    runtime: TeamRuntime
    engine: TeamEngine

    def agent(self, name: str, model: str = "fake-model") -> dict[str, Any]:
        return self.manager.create_agent(
            name,
            agent_type="monitor_operative",
            config={"model": model, "instruction": f"{name} works"},
        )

    def team(self, ref: str) -> dict[str, Any]:
        return self.runtime.service.get(ref)

    def names(self, team: dict[str, Any]) -> dict[str, dict[str, Any]]:
        """Members by agent name."""
        names = self.runtime.service.agent_names(team)
        return {names[m["agent_id"]]: m for m in team["members"]}


def _world(db_path: Path) -> World:
    manager = AgentManager(db_path=str(db_path))
    engine = TeamEngine({})
    executor = AgentExecutor(manager=manager, event_bus=EventBus())
    executor.set_system(FakeSystem(engine=engine))
    return World(manager, build_team_runtime(manager, executor, None), engine)


def _use(monkeypatch: pytest.MonkeyPatch, world: World) -> None:
    @contextmanager
    def runtime(*, engine: str) -> Iterator[team_cmd._Context]:  # noqa: ARG001
        yield team_cmd._Context(world.runtime, None)

    monkeypatch.setattr(team_cmd, "_open_runtime", runtime)


@pytest.fixture
def world(tmp_path, builtin_agent_types, monkeypatch):  # noqa: ARG001
    w = _world(tmp_path / "agents.db")
    _use(monkeypatch, w)
    yield w
    w.manager.close()


def invoke(*args: str, input: str | None = None) -> Result:
    return CliRunner().invoke(
        team, list(args), input=input, env={"COLUMNS": "200"}, catch_exceptions=False
    )


def _growth(world: World) -> dict[str, Any]:
    """Lead + Writer (two tools, gets context) + Researcher."""
    for name in ("Lead", "Writer", "Researcher"):
        world.agent(name)
    result = invoke(
        "create",
        "Growth",
        "--lead",
        "Lead",
        "--member",
        "Writer",
        "--member",
        "Researcher",
        "--tools",
        "Writer=web_search,write_file",
        "--share-context",
        "Writer",
        "--description",
        "Grows things",
        "--yes",
    )
    assert result.exit_code == 0, result.output
    return world.team("Growth")


# ── Registration and templates ────────────────────────────────────


def test_team_group_is_registered() -> None:
    result = CliRunner().invoke(cli, ["team", "--help"])
    assert result.exit_code == 0, result.output
    for command in ("create", "member", "run", "import", "templates"):
        assert command in result.output


def test_templates_lists_the_builtin_marketing_template() -> None:
    result = invoke("templates")
    assert result.exit_code == 0, result.output
    assert "marketing · Marketing" in result.output
    assert "video (Video Producer)" in result.output
    assert "alp team import marketing" in result.output


# ── Runtime ───────────────────────────────────────────────────────


@pytest.fixture
def no_engine(tmp_path, builtin_agent_types, monkeypatch):  # noqa: ARG001
    """The real runtime factory on a tmp store, with no inference engine."""
    config = ALPConfig()
    config.agent_manager.db_path = str(tmp_path / "agents.db")
    monkeypatch.setattr("alp.core.config.load_config", lambda *a, **k: config)

    def build():
        raise RuntimeError("No inference engine available.")

    monkeypatch.setattr(team_cmd, "_get_system", build)
    return config


def test_plans_without_an_engine_fall_back_to_the_store(no_engine) -> None:
    manager = AgentManager(db_path=no_engine.agent_manager.db_path)
    try:
        for name in ("Lead", "Writer"):
            manager.create_agent(name, agent_type="monitor_operative")
    finally:
        manager.close()
    result = invoke("create", "Growth", "--lead", "Lead", "--member", "Writer")
    assert result.exit_code == 1  # no terminal, no --yes
    assert "Note: No inference engine available." in result.output
    assert "cannot take tasks: No engine is available" in result.output

    listed = invoke("list")
    assert listed.exit_code == 0, listed.output
    assert "Note:" not in listed.output


def test_a_run_needs_an_engine(no_engine) -> None:
    result = invoke("run", "Growth", "Launch")
    assert result.exit_code == 1
    assert "Error: No inference engine available." in result.output
    assert "team_not_found" not in result.output


def test_teams_turned_off(no_engine) -> None:
    no_engine.teams.enabled = False
    result = invoke("list")
    assert result.exit_code == 1
    assert "Teams are turned off" in result.output


# ── Create ────────────────────────────────────────────────────────


def test_create_prints_the_plan_and_scope_and_applies_with_yes(world) -> None:
    for name in ("Lead", "Writer", "Researcher"):
        world.agent(name)
    result = invoke(
        "create",
        "Growth",
        "--lead",
        "Lead",
        "--member",
        "Writer",
        "--member",
        "Researcher",
        "--tools",
        "Writer=web_search,write_file",
        "--share-context",
        "Writer",
        "--yes",
    )
    assert result.exit_code == 0, result.output
    out = result.output
    assert "Create team 'Growth'" in out
    assert "Add member 'Writer' (web_search, write_file)" in out
    assert "receives the lead's context" in out
    assert "Run scope" in out
    assert "tools: web_search, write_file · receives: task, lead context" in out
    assert "beyond the lead: web_search, write_file" in out
    assert "fake-model, local" in out
    assert "Created team: Growth" in out

    created = world.team("Growth")
    members = world.names(created)
    assert set(members) == {"Lead", "Writer", "Researcher"}
    assert members["Lead"]["role"] == "lead"
    assert members["Writer"]["tool_scope"] == ["web_search", "write_file"]
    assert members["Writer"]["share_context"] is True
    assert members["Researcher"]["tool_scope"] == []


def test_create_without_yes_and_without_a_terminal_changes_nothing(world) -> None:
    world.agent("Lead")
    world.agent("Writer")
    result = invoke("create", "Growth", "--lead", "Lead", "--member", "Writer")
    assert result.exit_code == 1
    assert "Create team 'Growth'" in result.output
    assert "Not applied" in result.output
    assert world.runtime.service.list() == []


def test_create_asks_on_a_terminal(world, monkeypatch) -> None:
    world.agent("Lead")
    world.agent("Writer")
    monkeypatch.setattr(team_cmd, "_interactive", lambda: True)

    declined = invoke(
        "create", "Growth", "--lead", "Lead", "--member", "Writer", input="n\n"
    )
    assert declined.exit_code == 0, declined.output
    assert "Cancelled." in declined.output
    assert world.runtime.service.list() == []

    accepted = invoke(
        "create", "Growth", "--lead", "Lead", "--member", "Writer", input="y\n"
    )
    assert accepted.exit_code == 0, accepted.output
    assert world.team("Growth")["status"] == "active"


def test_create_refuses_tools_for_an_agent_not_on_the_team(world) -> None:
    world.agent("Lead")
    world.agent("Writer")
    result = CliRunner().invoke(
        team,
        ["create", "Growth", "--lead", "Lead", "--tools", "Writer=web_search"],
    )
    assert result.exit_code == 2
    assert "not the lead or a --member" in result.output
    assert world.runtime.service.list() == []


def test_create_with_an_unknown_agent_fails(world) -> None:
    world.agent("Lead")
    result = invoke("create", "Growth", "--lead", "Lead", "--member", "Nobody")
    assert result.exit_code == 1
    assert "agent_not_found" in result.output


def test_create_shows_remote_providers_and_the_opt_in(world) -> None:
    world.agent("Lead")
    world.agent("Cloud", model="gpt-4o")
    blocked = invoke("create", "Growth", "--lead", "Lead", "--member", "Cloud")
    assert blocked.exit_code == 1
    assert "Cloud (member) · gpt-4o, at openai (remote)" in blocked.output
    assert "Remote providers: openai (not allowed)" in blocked.output
    assert "cannot take tasks: Its model runs at openai" in blocked.output
    assert "They cannot take tasks until the team allows remote models" in (
        blocked.output
    )

    allowed = invoke(
        "create",
        "Growth",
        "--lead",
        "Lead",
        "--member",
        "Cloud",
        "--allow-remote-models",
        "--yes",
    )
    assert allowed.exit_code == 0, allowed.output
    assert "Remote providers: openai (allowed)" in allowed.output
    assert "Delegated tasks and shared context go to openai." in allowed.output
    assert world.team("Growth")["settings"] == {"allow_remote_models": True}

    off = invoke("edit", "Growth", "--no-allow-remote-models", "--yes")
    assert off.exit_code == 0, off.output
    assert "Setting allow_remote_models: True -> False" in off.output


# ── Show, list and edit ───────────────────────────────────────────


def test_show_and_list(world) -> None:
    created = _growth(world)
    shown = invoke("show", "Growth")
    assert shown.exit_code == 0, shown.output
    assert f"Growth ({created['id']})" in shown.output
    assert "Lead: Lead" in shown.output
    assert "Grows things" in shown.output
    assert "receives: task, lead context" in shown.output
    assert "max_delegations 12" in shown.output
    assert "None yet" in shown.output

    listed = invoke("list")
    assert listed.exit_code == 0, listed.output
    assert "Growth" in listed.output
    assert created["id"] in listed.output

    missing = invoke("show", "Nope")
    assert missing.exit_code == 1
    assert "team_not_found" in missing.output


def test_show_says_who_cannot_run(world) -> None:
    created = _growth(world)
    names = world.names(created)
    world.manager.update_agent(names["Researcher"]["agent_id"], status="paused")
    world.manager.update_agent(names["Lead"]["agent_id"], status="paused")
    shown = invoke("show", "Growth")
    assert shown.exit_code == 0, shown.output
    assert "cannot take tasks: The agent is paused." in shown.output
    assert "! The lead cannot run: The agent is paused." in shown.output

    run = invoke("run", "Growth", "Launch")
    assert run.exit_code == 1
    assert "team_not_runnable" in run.output


def test_edit_changes_name_settings_and_schedule(world) -> None:
    _growth(world)
    result = invoke(
        "edit",
        "Growth",
        "--name",
        "Growth Team",
        "--setting",
        "max_delegations=4",
        "--setting",
        "instructions=Be brief.",
        "--schedule",
        "interval",
        "--schedule-value",
        "3600",
        "--schedule-task",
        "Report",
        "--yes",
    )
    assert result.exit_code == 0, result.output
    assert "Name: 'Growth' -> 'Growth Team'" in result.output
    assert "Setting max_delegations: None -> 4" in result.output
    assert "Updated team: Growth Team (revision 2)" in result.output
    edited = world.team("Growth Team")
    assert edited["settings"] == {"max_delegations": 4, "instructions": "Be brief."}
    assert edited["schedule"] == {"type": "interval", "value": "3600", "task": "Report"}

    cleared = invoke("edit", "Growth Team", "--setting", "max_delegations=", "--yes")
    assert cleared.exit_code == 0, cleared.output
    assert world.team("Growth Team")["settings"] == {"instructions": "Be brief."}

    nothing = invoke("edit", "Growth Team", "--yes")
    assert nothing.exit_code == 0
    assert "Nothing to change." in nothing.output


def test_edit_rejects_bad_settings(world) -> None:
    _growth(world)
    unknown = invoke("edit", "Growth", "--setting", "colour=blue", "--yes")
    assert unknown.exit_code == 1
    assert "invalid_settings" in unknown.output

    not_a_number = CliRunner().invoke(
        team, ["edit", "Growth", "--setting", "max_depth=deep", "--yes"]
    )
    assert not_a_number.exit_code == 2
    assert "whole number" in not_a_number.output


# ── Members ───────────────────────────────────────────────────────


def test_member_add_update_and_remove(world) -> None:
    _growth(world)
    world.agent("Editor")

    added = invoke("member", "add", "Growth", "Editor", "--tools", "read_file", "--yes")
    assert added.exit_code == 0, added.output
    assert "Add member 'Editor' (read_file)" in added.output
    assert world.names(world.team("Growth"))["Editor"]["tool_scope"] == ["read_file"]

    again = invoke("member", "add", "Growth", "Editor", "--yes")
    assert again.exit_code == 1
    assert "already on the team" in again.output

    updated = invoke(
        "member",
        "update",
        "Growth",
        "Editor",
        "--tools",
        "",
        "--description",
        "Edits drafts",
        "--share-context",
        "--yes",
    )
    assert updated.exit_code == 0, updated.output
    editor = world.names(world.team("Growth"))["Editor"]
    assert editor["tool_scope"] == []
    assert editor["description"] == "Edits drafts"
    assert editor["share_context"] is True

    removed = invoke("member", "remove", "Growth", "Editor", "--yes")
    assert removed.exit_code == 0, removed.output
    assert "Remove 'Editor'" in removed.output
    assert "Editor" not in world.names(world.team("Growth"))

    gone = invoke("member", "update", "Growth", "Editor", "--yes")
    assert gone.exit_code == 1
    assert "not on the team" in gone.output


def test_removing_the_lead_shows_lead_required(world) -> None:
    _growth(world)
    result = invoke("member", "remove", "Growth", "Lead", "--yes")
    assert result.exit_code == 1
    assert "lead_required" in result.output
    assert (
        world.team("Growth")["lead_agent_id"]
        == world.names(world.team("Growth"))["Lead"]["agent_id"]
    )


def test_linking_a_member_to_the_team_it_leads(world) -> None:
    _growth(world)
    world.agent("Helper")
    sub = invoke(
        "create", "Research", "--lead", "Researcher", "--member", "Helper", "--yes"
    )
    assert sub.exit_code == 0, sub.output
    linked = invoke(
        "member", "update", "Growth", "Researcher", "--link", "Research", "--yes"
    )
    assert linked.exit_code == 0, linked.output
    research = world.team("Research")
    member = world.names(world.team("Growth"))["Researcher"]
    assert member["leads_team_id"] == research["id"]
    shown = invoke("show", "Growth")
    assert "leads team: Research" in shown.output


# ── Status ────────────────────────────────────────────────────────


def test_pause_resume_archive(world) -> None:
    _growth(world)
    paused = invoke("pause", "Growth", "--yes")
    assert paused.exit_code == 0, paused.output
    assert "Pause team 'Growth'" in paused.output
    assert "Status: active -> paused" in paused.output
    assert world.team("Growth")["status"] == "paused"

    resumed = invoke("resume", "Growth", "--yes")
    assert resumed.exit_code == 0, resumed.output
    assert world.team("Growth")["status"] == "active"

    refused = invoke("archive", "Growth")
    assert refused.exit_code == 1
    assert "cannot be resumed" in refused.output
    assert world.team("Growth")["status"] == "active"

    team_id = world.team("Growth")["id"]
    archived = invoke("archive", "Growth", "--yes")
    assert archived.exit_code == 0, archived.output
    assert world.runtime.service.get(team_id)["status"] == "archived"
    assert "Growth" not in invoke("list").output
    assert "Growth" in invoke("list", "--all").output

    again = invoke("resume", team_id, "--yes")
    assert again.exit_code == 1
    assert "team_archived" in again.output


# ── Runs ──────────────────────────────────────────────────────────


def test_run_streams_delegations_and_prints_the_tree(world) -> None:
    _growth(world)
    world.engine._scripts.update(
        {
            "lead": [
                call("delegate", member="Writer", task="Draft the launch post"),
                say("All done: the draft is ready."),
            ],
            "Writer": [say("Here is the draft.")],
        }
    )
    result = invoke("run", "Growth", "Launch the product")
    assert result.exit_code == 0, result.output
    out = result.output
    assert "Running team Growth" in out
    assert "  → Writer: Draft the launch post" in out
    assert "  ← Writer: ok" in out
    # Live lines come before the summary.
    assert out.index("→ Writer") < out.index("← Writer") < out.index("Delegations")
    assert re.search(r"Run tr\S* · team Growth · completed", out)
    assert "All done: the draft is ready." in out
    assert "Writer · ok" in out
    assert "result: Here is the draft." in out

    run_id = re.search(r"Run (\S+) · team", out).group(1)
    runs = invoke("runs", "Growth")
    assert runs.exit_code == 0, runs.output
    assert run_id in runs.output
    assert "completed" in runs.output

    shown = invoke("run-show", run_id)
    assert shown.exit_code == 0, shown.output
    assert "task: Draft the launch post" in shown.output
    assert "Writer · ok" in shown.output

    recent = invoke("show", "Growth")
    assert run_id in recent.output


def test_run_with_an_idempotency_key_runs_once(world) -> None:
    _growth(world)
    first = invoke("run", "Growth", "Launch", "--idempotency-key", "k1")
    assert first.exit_code == 0, first.output
    second = invoke("run", "Growth", "Launch", "--idempotency-key", "k1")
    assert second.exit_code == 0, second.output
    assert "already started run" in second.output
    team_id = world.team("Growth")["id"]
    assert len(world.runtime.service.store.list_runs(team_id)) == 1


def test_run_that_does_not_complete_exits_1(world) -> None:
    _growth(world)
    world.engine._scripts["lead"] = [{"raise": RuntimeError("engine down")}]
    result = invoke("run", "Growth", "Launch")
    assert result.exit_code == 1
    assert "completed" not in result.output.split("Running team")[1].split("\n")[0]
    assert re.search(r"Run \S+ · team Growth · (failed|cancelled)", result.output)


def test_ctrl_c_cancels_the_run() -> None:
    parent = RunContext()
    waiting = threading.Event()

    class SlowRunner:
        def execute(self, ticket: Any) -> dict[str, Any]:
            waiting.set()
            stopped = parent.wait_cancelled(5)
            return {"run": {"status": "cancelled" if stopped else "completed"}}

    def interrupt() -> None:
        waiting.wait(5)
        _thread.interrupt_main()

    threading.Thread(target=interrupt, daemon=True).start()
    console = team_cmd._out()
    described = team_cmd._execute(SlowRunner(), object(), parent, console)
    assert parent.cancelled
    assert described["run"]["status"] == "cancelled"


def test_ctrl_c_while_the_worker_starts_still_cancels_the_run(monkeypatch) -> None:
    """Ctrl+C that lands as start() returns must reach the cancel handler."""
    parent = RunContext()
    waiting = threading.Event()

    class SlowRunner:
        def execute(self, ticket: Any) -> dict[str, Any]:
            waiting.set()
            stopped = parent.wait_cancelled(5)
            return {"run": {"status": "cancelled" if stopped else "completed"}}

    class InterruptedOnStart(threading.Thread):
        def start(self) -> None:
            super().start()
            waiting.wait(5)
            raise KeyboardInterrupt

    monkeypatch.setattr(
        team_cmd, "threading", type("T", (), {"Thread": InterruptedOnStart})
    )
    described = team_cmd._execute(SlowRunner(), object(), parent, team_cmd._out())
    assert parent.cancelled
    assert described["run"]["status"] == "cancelled"


def test_run_of_a_paused_team_fails(world) -> None:
    _growth(world)
    assert invoke("pause", "Growth", "--yes").exit_code == 0
    result = invoke("run", "Growth", "Launch")
    assert result.exit_code == 1
    assert "team_not_active" in result.output
    assert "The team is paused." in result.output
    team_id = world.team("Growth")["id"]
    assert world.runtime.service.store.list_runs(team_id) == []


def test_run_show_of_an_unknown_run(world) -> None:
    result = invoke("run-show", "tr_missing")
    assert result.exit_code == 1
    assert "run_not_found" in result.output


# ── Export and import ─────────────────────────────────────────────


def test_export_import_round_trip_on_a_fresh_install(
    world, tmp_path, builtin_agent_types, monkeypatch
) -> None:
    created = _growth(world)
    agent_ids = [m["agent_id"] for m in created["members"]]

    stdout = invoke("export", "Growth")
    assert stdout.exit_code == 0, stdout.output
    assert stdout.output.startswith("# ALP team template")

    path = tmp_path / "growth.toml"
    written = invoke("export", "Growth", "-o", str(path))
    assert written.exit_code == 0, written.output
    text = path.read_text(encoding="utf-8")
    assert text == stdout.output
    for ident in (created["id"], *agent_ids):
        assert ident not in text

    fresh = _world(tmp_path / "fresh.db")
    try:
        for name in ("Lead", "Writer", "Researcher"):
            fresh.agent(name)
        _use(monkeypatch, fresh)
        imported = invoke("import", str(path), "--yes")
        assert imported.exit_code == 0, imported.output
        assert "Imported team: Growth" in imported.output
        copy = fresh.team("Growth")
        assert copy["id"] != created["id"]
        assert copy["description"] == "Grows things"
        members = fresh.names(copy)
        assert set(members) == {"Lead", "Writer", "Researcher"}
        assert members["Lead"]["role"] == "lead"
        assert members["Writer"]["tool_scope"] == ["web_search", "write_file"]
        assert members["Writer"]["share_context"] is True
    finally:
        fresh.manager.close()


def test_import_with_a_missing_agent_is_refused(world) -> None:
    world.agent("Marketing Lead")
    result = invoke("import", "marketing", "--yes")
    assert result.exit_code == 1
    assert "lead → Marketing Lead" in result.output
    assert "video → missing" in result.output
    assert "Not imported" in result.output
    assert world.runtime.service.list() == []


def test_import_maps_agents_and_lists_what_to_grant(world) -> None:
    for name in ("Boss", "Clips", "Posts", "Flows"):
        world.agent(name)
    result = invoke(
        "import",
        "marketing",
        "--map",
        "lead=Boss",
        "--map",
        "video=Clips",
        "--map",
        "instagram=Posts",
        "--map",
        "automation=Flows",
        "--name",
        "Spring Campaign",
        "--yes",
    )
    assert result.exit_code == 0, result.output
    assert "To grant after the import" in result.output
    assert "Clips: skill local:video-brief" in result.output
    assert "Clips: service mcp:video" in result.output
    assert "Imported team: Spring Campaign" in result.output
    members = world.names(world.team("Spring Campaign"))
    assert members["Boss"]["role"] == "lead"
    assert members["Posts"]["tool_scope"] == [
        "instagram_draft_post",
        "instagram_publish_post",
    ]


def test_import_of_an_unknown_source(world) -> None:
    result = invoke("import", "no-such-template")
    assert result.exit_code == 1
    assert "Built-in templates: marketing" in result.output


def test_import_under_a_taken_name_is_an_error(world, tmp_path) -> None:
    _growth(world)
    path = tmp_path / "growth.toml"
    path.write_text(invoke("export", "Growth").output, encoding="utf-8")

    clash = invoke("import", str(path), "--yes")
    assert clash.exit_code == 1
    assert "name_taken" in clash.output
    assert len(world.runtime.service.list()) == 1

    renamed = invoke("import", str(path), "--name", "Growth Copy", "--yes")
    assert renamed.exit_code == 0, renamed.output
    assert (
        world.team("Growth Copy")["lead_agent_id"]
        == world.team("Growth")["lead_agent_id"]
    )

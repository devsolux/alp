"""AgentService: validated plans, explicit grants and revision checks."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from alp.agents.manager import AgentManager
from alp.agents.service import (
    AgentService,
    AgentServiceError,
    GrantRequest,
    merge_config,
)


@pytest.fixture
def manager(tmp_path):
    mgr = AgentManager(db_path=str(tmp_path / "agents.db"))
    yield mgr
    mgr.close()


class _Scheduler:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def register_agent(self, agent_id: str) -> None:
        self.calls.append(("register", agent_id))

    def deregister_agent(self, agent_id: str) -> None:
        self.calls.append(("deregister", agent_id))


def _skill(problems=(), requires=None):
    metadata = {"alp": {"requires": requires}} if requires else {}
    return SimpleNamespace(
        problems=list(problems),
        manifest=SimpleNamespace(metadata=metadata, name="x"),
    )


@pytest.fixture
def skills():
    return {
        "builtin:ok": _skill(),
        "builtin:broken": _skill(problems=["missing SKILL.md"]),
        "local:files": _skill(requires={"mcp": [{"slot": "files"}]}),
    }


@pytest.fixture
def scheduler():
    return _Scheduler()


@pytest.fixture
def service(manager, skills, scheduler):
    return AgentService(
        manager,
        skill_lookup=skills.get,
        config_servers=lambda: ["GitHub"],
        connector_status=lambda cid: {
            "gmail": "connected",
            "notion": "disconnected",
        }.get(cid, "unknown"),
        scheduler=scheduler,
        agent_type_known=lambda t: t in {"monitor_operative", "simple"},
        model_check=lambda m: "embedding model" if m == "nomic-embed" else None,
    )


def _code(exc_info) -> str:
    return exc_info.value.code


# ── Config merge ──────────────────────────────────────────────────


def test_merge_refuses_unknown_fields() -> None:
    with pytest.raises(AgentServiceError) as exc:
        merge_config({}, {"temprature": 0.2})
    assert _code(exc) == "unknown_config_field"
    assert exc.value.details["fields"] == ["temprature"]


def test_every_sampler_setting_the_stream_reads_can_be_set() -> None:
    """Regression: the stream forwarded sampler settings no edit could set."""
    from alp.agents.service import CONFIG_FIELDS
    from alp.server.agent_manager_routes import _SAMPLER_PARAM_KEYS

    assert set(_SAMPLER_PARAM_KEYS) <= CONFIG_FIELDS.keys()
    merged = merge_config({}, {"top_p": 0.9, "top_k": 40, "presence_penalty": -0.5})
    assert merged == {"top_p": 0.9, "top_k": 40, "presence_penalty": -0.5}
    assert merge_config({}, {"stop": ["END", "\n\n"]}) == {"stop": ["END", "\n\n"]}
    assert merge_config({"stop": ["END"]}, {"stop": None}) == {}
    with pytest.raises(AgentServiceError) as exc:
        merge_config({}, {"top_p": 1.5})
    assert _code(exc) == "invalid_config"


def test_the_web_ui_names_the_same_config_fields() -> None:
    """``AGENT_CONFIG_FIELDS`` in the web UI's api.ts mirrors CONFIG_FIELDS."""
    import re
    from pathlib import Path

    from alp.agents.service import CONFIG_FIELDS

    api = Path(__file__).parents[2] / "frontend" / "src" / "lib" / "api.ts"
    if not api.is_file():
        pytest.skip("no frontend checkout")
    block = re.search(
        r"export const AGENT_CONFIG_FIELDS = \[(.*?)\] as const;",
        api.read_text(encoding="utf-8"),
        re.DOTALL,
    )
    assert block is not None
    assert set(re.findall(r"'([a-z_]+)'", block.group(1))) == set(CONFIG_FIELDS)


@pytest.mark.parametrize(
    ("setting", "field"),
    [
        ("memory_extraction", "memoryExtraction"),
        ("observation_compression", "observationCompression"),
        ("retrieval_strategy", "retrievalStrategy"),
        ("task_decomposition", "taskDecomposition"),
    ],
)
def test_the_wizard_offers_only_strategies_the_agent_knows(setting, field) -> None:
    """Regression: it saved ``sqlite``, which the agent ignored with a warning."""
    import re
    from pathlib import Path

    from alp.agents.monitor_operative import MonitorOperativeAgent

    frontend = Path(__file__).parents[2] / "frontend"
    page = frontend / "src" / "pages" / "AgentsPage.tsx"
    if not page.is_file():
        pytest.skip("no frontend checkout")
    source = page.read_text(encoding="utf-8")
    select = re.search(
        rf"<select [^\n]*value={{wizard\.{field}}}.*?</select>", source, re.DOTALL
    )
    default = re.search(rf"{field}: '(\w+)'", source)
    assert select is not None and default is not None
    offered = set(re.findall(r'<option value="(\w+)"', select.group()))
    assert offered == MonitorOperativeAgent.strategy_choices[setting]
    assert default.group(1) in offered


def test_merge_null_clears_only_clearable_fields() -> None:
    assert merge_config({"model": "m", "x": 1}, {"model": None}) == {"x": 1}
    with pytest.raises(AgentServiceError):
        merge_config({"schedule_type": "cron"}, {"schedule_type": None})


@pytest.mark.parametrize(
    ("patch", "code"),
    [
        ({"temperature": 3}, "invalid_config"),
        ({"stop": "END"}, "invalid_config"),
        ({"stop": [""]}, "invalid_config"),
        ({"stop": ["x"] * 17}, "invalid_config"),
        ({"max_turns": True}, "invalid_config"),
        ({"schedule_type": "hourly"}, "invalid_config"),
        ({"tools": "web_search"}, "invalid_config"),
        ({"mcp_tools": "no"}, "invalid_config"),
    ],
)
def test_merge_validates_values(patch, code) -> None:
    with pytest.raises(AgentServiceError) as exc:
        merge_config({}, patch)
    assert _code(exc) == code
    assert exc.value.status_code == 422


# ── Create ────────────────────────────────────────────────────────


def test_create_defaults_to_a_manual_schedule(service) -> None:
    agent = service.create(actor="t", name="scout")
    assert agent["config"]["schedule_type"] == "manual"
    assert agent["revision"] == 1


def test_create_refuses_bad_names_and_types(service) -> None:
    with pytest.raises(AgentServiceError) as exc:
        service.plan_create(name="  ")
    assert _code(exc) == "invalid_name"
    with pytest.raises(AgentServiceError) as exc:
        service.plan_create(name="x", agent_type="nope")
    assert _code(exc) == "unknown_agent_type"


def test_create_warns_about_an_embedding_model(service) -> None:
    plan = service.plan_create(name="x", config={"model": "nomic-embed"})
    assert any("embedding" in w for w in plan.warnings)


def test_an_unknown_template_is_not_found(service) -> None:
    with pytest.raises(AgentServiceError) as exc:
        service.plan_create(name="x", template_id="missing")
    assert exc.value.status_code == 404


def test_a_scheduled_agent_is_registered(service, scheduler) -> None:
    agent = service.create(
        actor="t",
        name="x",
        config={"schedule_type": "interval", "schedule_value": 3600},
    )
    assert scheduler.calls == [("register", agent["id"])]
    service.archive(agent["id"], actor="t")
    assert scheduler.calls[-1] == ("deregister", agent["id"])


# ── Update and archive ────────────────────────────────────────────


def test_update_needs_the_current_revision(service) -> None:
    agent = service.create(actor="t", name="x")
    with pytest.raises(AgentServiceError) as exc:
        service.plan_update(agent["id"], expected_revision=7, config={"model": "m"})
    assert _code(exc) == "revision_conflict"
    assert exc.value.status_code == 409
    assert exc.value.details["current_revision"] == 1


def test_update_diff_shows_only_changed_fields(service) -> None:
    agent = service.create(actor="t", name="x", config={"temperature": 0.1})
    plan = service.plan_update(
        agent["id"], expected_revision=1, config={"temperature": 0.1, "model": "m"}
    )
    assert set(plan.diff["config"]) == {"model"}
    updated = service.apply(plan, actor="t")
    assert updated["revision"] == 2
    assert updated["config"]["model"] == "m"


def test_an_empty_update_is_empty(service) -> None:
    agent = service.create(actor="t", name="x")
    assert service.plan_update(agent["id"], expected_revision=1).is_empty()


def test_archived_agents_cannot_change(service) -> None:
    agent = service.create(actor="t", name="x")
    service.archive(agent["id"], actor="t")
    with pytest.raises(AgentServiceError) as exc:
        service.plan_update(agent["id"], expected_revision=None, name="y")
    assert _code(exc) == "agent_archived"


def test_archive_warns_about_grants(service) -> None:
    agent = service.create(
        actor="t",
        name="x",
        grants=GrantRequest.from_json({"connectors": [{"id": "gmail"}]}),
    )
    plan = service.plan_archive(agent["id"], expected_revision=None)
    assert any("grants" in w for w in plan.warnings)
    assert plan.affected["grants"]["connectors"] == 1


def test_the_digest_binds_the_revision(service) -> None:
    agent = service.create(actor="t", name="x")
    first = service.plan_update(agent["id"], expected_revision=None, name="y")
    same = service.plan_update(agent["id"], expected_revision=None, name="y")
    assert first.digest() == same.digest()
    service.update(
        agent["id"], actor="t", expected_revision=None, config={"model": "m"}
    )
    later = service.plan_update(agent["id"], expected_revision=None, name="y")
    assert later.digest() != first.digest()


def test_resolve_by_name_and_ambiguity(service) -> None:
    a = service.create(actor="t", name="Scout")
    assert service.resolve("scout")["id"] == a["id"]
    service.create(actor="t", name="scout")
    with pytest.raises(AgentServiceError) as exc:
        service.resolve("SCOUT")
    assert _code(exc) == "agent_ambiguous"
    assert len(exc.value.details["candidates"]) == 2


# ── Grants ────────────────────────────────────────────────────────


def _grants(**raw) -> GrantRequest:
    return GrantRequest.from_json(raw)


def test_grant_request_refuses_unknown_kinds() -> None:
    with pytest.raises(AgentServiceError) as exc:
        GrantRequest.from_json({"plugins": []})
    assert _code(exc) == "invalid_grants"


def test_config_servers_are_matched_case_insensitively(service, manager) -> None:
    agent = service.create(
        actor="t", name="x", grants=_grants(config_mcp=[{"id": "github"}])
    )
    assert manager.config_mcp_grant(agent["id"], "github") is not None


@pytest.mark.parametrize(
    ("raw", "code"),
    [
        ({"mcp": [{"id": "srv_missing"}]}, "server_not_found"),
        ({"config_mcp": [{"id": "gitlab"}]}, "server_not_found"),
        ({"connectors": [{"id": "dropbox"}]}, "connector_not_found"),
        ({"connectors": [{"id": "notion"}]}, "connector_not_connected"),
        ({"skills": [{"id": "builtin:missing"}]}, "skill_not_found"),
        ({"skills": [{"id": "not-an-id"}]}, "invalid_skill"),
    ],
)
def test_grants_name_real_things(service, manager, raw, code) -> None:
    with pytest.raises(AgentServiceError) as exc:
        service.plan_create(name="x", grants=GrantRequest.from_json(raw))
    assert _code(exc) == code
    assert manager.list_agents() == []


def test_an_unconnected_connector_points_to_settings(service) -> None:
    with pytest.raises(AgentServiceError) as exc:
        service.plan_create(name="x", grants=_grants(connectors=[{"id": "notion"}]))
    assert exc.value.details["settings"] == "/connectors#notion"


def test_removing_a_missing_grant_is_not_found(service) -> None:
    agent = service.create(actor="t", name="x")
    with pytest.raises(AgentServiceError) as exc:
        service.plan_update(
            agent["id"],
            expected_revision=None,
            grants=_grants(connectors=[{"id": "gmail", "remove": True}]),
        )
    assert _code(exc) == "grant_not_found"


def test_a_skill_with_problems_is_assigned_with_a_warning(service) -> None:
    plan = service.plan_create(
        name="x", grants=_grants(skills=[{"id": "builtin:broken"}])
    )
    assert any("missing SKILL.md" in w for w in plan.warnings)


def test_slot_suggestions(service, manager) -> None:
    plan = service.plan_create(name="x", grants=_grants(skills=[{"id": "local:files"}]))
    hint = plan.suggestions["local:files"]["files"]
    assert hint["needs_selection"] is True
    assert hint["candidates"] == ["config:github"]

    manager.create_mcp_server(
        server_id="srv_files", name="files", transport="stdio", config={"command": "f"}
    )
    plan = service.plan_create(name="x", grants=_grants(skills=[{"id": "local:files"}]))
    assert plan.suggestions["local:files"]["files"] == {"suggested": "srv_files"}

    bound = service.plan_create(
        name="x",
        grants=_grants(skills=[{"id": "local:files", "slots": {"files": "srv_files"}}]),
    )
    assert bound.suggestions == {}


def test_a_slot_must_name_a_real_server(service) -> None:
    with pytest.raises(AgentServiceError) as exc:
        service.plan_create(
            name="x",
            grants=_grants(
                skills=[{"id": "builtin:ok", "slots": {"files": "config:nope"}}]
            ),
        )
    assert _code(exc) == "server_not_found"


def test_grant_diff_describes_each_change(service) -> None:
    agent = service.create(
        actor="t", name="x", grants=_grants(connectors=[{"id": "gmail"}])
    )
    plan = service.plan_update(
        agent["id"],
        expected_revision=None,
        grants=_grants(
            connectors=[{"id": "gmail", "tools": ["gmail_search"], "search": False}],
            config_mcp=[{"id": "github"}],
        ),
    )
    ops = {(g["kind"], g["op"]) for g in plan.grant_diff}
    assert ops == {("connectors", "update"), ("config_mcp", "add")}
    (gmail,) = [g for g in plan.grant_diff if g["kind"] == "connectors"]
    assert gmail["after"] == {"tools": ["gmail_search"], "search": False}

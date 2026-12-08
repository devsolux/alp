"""Team templates: parse, export, import preview and the built-in templates."""

from __future__ import annotations

import pytest

from alp.teams.portable import (
    MAX_TEMPLATE_BYTES,
    TemplateError,
    builtin_templates,
    export_team,
    parse_template,
    preview_import,
)

_MINIMAL = """
format = "alp-team"
version = 1

[team]
name = "Pair"
lead = "a"

[[members]]
key = "a"
name = "Alpha"

[[members]]
key = "b"
name = "Beta"
tools = ["web_search"]
share_context = true
"""


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("not = [toml", "TOML"),
        ('format = "other"\nversion = 1', "format"),
        ('format = "alp-team"\nversion = 2', "version"),
        (_MINIMAL.replace('lead = "a"', 'lead = "z"'), "lead"),
        (_MINIMAL.replace('key = "b"', 'key = "a"'), "key"),
        (_MINIMAL.replace('tools = ["web_search"]', "tools = 3"), "tools"),
        (
            _MINIMAL + '\n[[members]]\nkey = "c"\nname = "C"\npassword = "x"\n',
            "password",
        ),
        ("#" * (MAX_TEMPLATE_BYTES + 1), "KiB"),
    ],
)
def test_malformed_templates_are_refused(text: str, message: str) -> None:
    with pytest.raises(TemplateError) as exc:
        parse_template(text)
    assert message.lower() in str(exc.value).lower()


def test_parse_a_minimal_template() -> None:
    template = parse_template(_MINIMAL)
    assert template.name == "Pair"
    assert template.lead == "a"
    beta = template.members[1]
    assert beta.tools == ("web_search",)
    assert beta.share_context is True
    assert beta.agent_type == "monitor_operative"


def test_import_reports_missing_agents_then_plans(world) -> None:
    preview = preview_import(world.service, _MINIMAL)
    assert not preview.ready
    assert [m["key"] for m in preview.missing_agents] == ["a", "b"]
    assert preview.plan is None

    world.agent("Alpha")
    other = world.agent("Someone")
    preview = preview_import(world.service, _MINIMAL, mapping={"b": "Someone"})
    assert preview.ready
    assert preview.mapping["b"] == other["id"]
    spec = preview.plan.to_json()["spec"]
    assert spec["name"] == "Pair"
    assert [m["agent_id"] for m in spec["members"]][1] == other["id"]

    with pytest.raises(TemplateError):
        preview_import(world.service, _MINIMAL, mapping={"nobody": "x"})


def test_import_reports_a_plan_error(world) -> None:
    world.agent("Alpha")
    world.agent("Beta")
    team = world.service.apply(
        preview_import(world.service, _MINIMAL).plan, actor="test"
    )
    assert team["name"] == "Pair"
    # The same name again is refused, and a new name works.
    again = preview_import(world.service, _MINIMAL)
    assert again.plan is None
    assert again.error["code"] == "name_taken"
    renamed = preview_import(world.service, _MINIMAL, name="Pair 2")
    assert renamed.ready


def test_export_round_trips(world) -> None:
    lead = world.agent("Lead Agent")
    world.agent("Writer")
    team = world.service.create(
        actor="test",
        name="Copy",
        lead=lead["id"],
        description="Writes copy",
        settings={"max_delegations": 4},
        members=[
            {
                "agent": "Writer",
                "tools": ["web_search"],
                "share_context": True,
                "description": "writes",
            }
        ],
    )

    text = export_team(world.service, team["id"])

    assert "Writes copy" in text
    assert lead["id"] not in text  # names, not install-specific IDs
    template = parse_template(text)
    assert template.lead == "lead-agent"
    assert [m.key for m in template.members] == ["lead-agent", "writer"]
    writer = template.members[1]
    assert writer.tools == ("web_search",)
    assert writer.share_context is True
    assert dict(template.settings) == {"max_delegations": 4}
    preview = preview_import(world.service, text, name="Copy 2")
    assert preview.ready
    assert preview.missing_services == []


def test_import_lists_missing_skills_and_services(world) -> None:
    text = builtin_templates()["marketing"]
    for name in ("Marketing Lead", "Video Producer", "Instagram Editor", "Automation"):
        world.agent(name)

    preview = preview_import(world.service, text, skill_installed=lambda s: False)

    assert preview.ready
    assert {m["service"] for m in preview.missing_services} == {
        "mcp:video",
        "mcp:instagram",
        "mcp:n8n",
    }
    skills = {m["skill"]: m["installed"] for m in preview.missing_skills}
    assert skills == {
        "local:video-brief": False,
        "local:instagram-caption": False,
        "local:n8n-schedule": False,
    }


def test_builtin_templates_parse() -> None:
    templates = builtin_templates()
    assert "marketing" in templates
    for text in templates.values():
        template = parse_template(text)
        assert template.members

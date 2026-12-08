"""Team templates: versioned TOML that moves a team between installs.

A template names agents by a key and a suggested name, never by ID, and
carries no credentials. Each member lists the portable references it needs —
skill IDs (``builtin:email-draft``) and services (``mcp:<server name>``,
``connector:<id>``) — and a suggested tool scope.

Importing is two steps. :func:`preview_import` maps every member to an
agent on this install (by an explicit mapping, else by the suggested name),
checks each reference, and plans the team; nothing is written. The plan is
applied with :meth:`TeamService.apply` in one transaction. Missing skills and
services are reported, not granted: the operator of this install grants them.
"""

from __future__ import annotations

import tomllib
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from alp.teams.service import TeamPlan, TeamService, TeamServiceError

TEMPLATE_FORMAT = "alp-team"
TEMPLATE_VERSION = 1
MAX_TEMPLATE_BYTES = 256 * 1024

_MEMBER_KEYS = frozenset(
    {
        "key",
        "name",
        "agent_type",
        "description",
        "tools",
        "share_context",
        "leads_team",
        "skills",
        "services",
    }
)


class TemplateError(ValueError):
    """The template is malformed (not a reference problem)."""


@dataclass(frozen=True, slots=True)
class TemplateMember:
    key: str
    name: str
    agent_type: str = "monitor_operative"
    description: str = ""
    tools: tuple[str, ...] = ()
    share_context: bool = False
    leads_team: str | None = None
    skills: tuple[str, ...] = ()
    services: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class TeamTemplate:
    name: str
    lead: str  # a member key
    members: tuple[TemplateMember, ...]
    description: str = ""
    settings: Mapping[str, Any] = field(default_factory=dict)
    schedule: Mapping[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class ImportPreview:
    """What importing a template would do, and what this install lacks."""

    template: TeamTemplate
    mapping: dict[str, str] = field(default_factory=dict)  # key -> agent ID
    missing_agents: list[dict[str, str]] = field(default_factory=list)
    missing_skills: list[dict[str, str]] = field(default_factory=list)
    missing_services: list[dict[str, str]] = field(default_factory=list)
    plan: TeamPlan | None = None
    error: dict[str, Any] | None = None

    @property
    def ready(self) -> bool:
        return self.plan is not None and not self.missing_agents

    def to_json(self) -> dict[str, Any]:
        return {
            "name": self.template.name,
            "mapping": dict(self.mapping),
            "missing_agents": list(self.missing_agents),
            "missing_skills": list(self.missing_skills),
            "missing_services": list(self.missing_services),
            "plan": self.plan.to_json() if self.plan is not None else None,
            "error": self.error,
            "ready": self.ready,
        }


# ── Parsing ───────────────────────────────────────────────────────


def _strings(value: Any, where: str) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise TemplateError(f"{where} must be a list of strings.")
    return tuple(v.strip() for v in value if v.strip())


def _text(value: Any, where: str, *, required: bool = False) -> str:
    if value is None and not required:
        return ""
    if not isinstance(value, str) or (required and not value.strip()):
        raise TemplateError(f"{where} must be text.")
    return value.strip()


def parse_template(text: str) -> TeamTemplate:
    """Parse and check a template's structure (references are not resolved)."""
    if len(text.encode()) > MAX_TEMPLATE_BYTES:
        raise TemplateError("The template is larger than 256 KiB.")
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise TemplateError(f"Not valid TOML: {exc}") from None
    if data.get("format") != TEMPLATE_FORMAT:
        raise TemplateError(f"Not a team template (format = {TEMPLATE_FORMAT!r}).")
    version = data.get("version")
    if version != TEMPLATE_VERSION:
        raise TemplateError(
            f"Template version {version!r} is not supported (expected "
            f"{TEMPLATE_VERSION})."
        )
    team = data.get("team")
    if not isinstance(team, dict):
        raise TemplateError("The template needs a [team] table.")
    raw_members = data.get("members")
    if not isinstance(raw_members, list) or not raw_members:
        raise TemplateError("The template needs at least one [[members]] entry.")
    members: list[TemplateMember] = []
    keys: set[str] = set()
    for index, raw in enumerate(raw_members, start=1):
        where = f"members[{index}]"
        if not isinstance(raw, dict):
            raise TemplateError(f"{where} must be a table.")
        unknown = set(raw) - _MEMBER_KEYS
        if unknown:
            raise TemplateError(f"{where}: unknown keys {sorted(unknown)}.")
        key = _text(raw.get("key"), f"{where}.key", required=True)
        if key in keys:
            raise TemplateError(f"Member key {key!r} is used twice.")
        keys.add(key)
        share = raw.get("share_context", False)
        if not isinstance(share, bool):
            raise TemplateError(f"{where}.share_context must be true or false.")
        services = _strings(raw.get("services"), f"{where}.services")
        for service in services:
            kind, _, name = service.partition(":")
            if kind not in {"mcp", "connector"} or not name:
                raise TemplateError(
                    f"{where}: service {service!r} must be 'mcp:<server name>' or "
                    "'connector:<id>'."
                )
        members.append(
            TemplateMember(
                key=key,
                name=_text(raw.get("name"), f"{where}.name") or key,
                agent_type=_text(raw.get("agent_type"), f"{where}.agent_type")
                or "monitor_operative",
                description=_text(raw.get("description"), f"{where}.description"),
                tools=_strings(raw.get("tools"), f"{where}.tools"),
                share_context=share,
                leads_team=_text(raw.get("leads_team"), f"{where}.leads_team") or None,
                skills=_strings(raw.get("skills"), f"{where}.skills"),
                services=services,
            )
        )
    lead = _text(team.get("lead"), "team.lead", required=True)
    if lead not in keys:
        raise TemplateError(f"team.lead {lead!r} is not a member key.")
    settings = team.get("settings", {})
    schedule = team.get("schedule", {})
    if not isinstance(settings, dict) or not isinstance(schedule, dict):
        raise TemplateError("team.settings and team.schedule must be tables.")
    return TeamTemplate(
        name=_text(team.get("name"), "team.name", required=True),
        lead=lead,
        members=tuple(members),
        description=_text(team.get("description"), "team.description"),
        settings=settings,
        schedule=schedule,
    )


# ── Export ────────────────────────────────────────────────────────


def export_team(service: TeamService, team_ref: str) -> str:
    """The team as a template: names and portable references only."""
    import tomlkit

    team = service.get(team_ref)
    manager = service.store.manager
    keys: dict[str, str] = {}
    used: set[str] = set()
    for member in team["members"]:
        agent = manager.get_agent(member["agent_id"]) or {}
        base = _slug(str(agent.get("name") or member["agent_id"]))
        key = base
        n = 2
        while key in used:
            key = f"{base}-{n}"
            n += 1
        used.add(key)
        keys[member["agent_id"]] = key

    doc = tomlkit.document()
    doc.add(tomlkit.comment("ALP team template. Import with: alp team import <file>"))
    doc["format"] = TEMPLATE_FORMAT
    doc["version"] = TEMPLATE_VERSION
    table = tomlkit.table()
    table["name"] = team["name"]
    if team["description"]:
        table["description"] = team["description"]
    table["lead"] = keys[team["lead_agent_id"]]
    if team["settings"]:
        table["settings"] = dict(team["settings"])
    if team["schedule"]["type"] != "manual":
        table["schedule"] = dict(team["schedule"])
    doc["team"] = table
    members = tomlkit.aot()
    for member in team["members"]:
        agent = manager.get_agent(member["agent_id"]) or {}
        entry = tomlkit.table()
        entry["key"] = keys[member["agent_id"]]
        entry["name"] = str(agent.get("name") or member["agent_id"])
        entry["agent_type"] = str(agent.get("agent_type") or "monitor_operative")
        if member["description"]:
            entry["description"] = member["description"]
        entry["tools"] = list(member["tool_scope"])
        if member["share_context"]:
            entry["share_context"] = True
        if member["leads_team_id"]:
            linked = service.store.get(member["leads_team_id"])
            if linked is not None:
                entry["leads_team"] = linked["name"]
        skills, services = _references(manager, member["agent_id"])
        if skills:
            entry["skills"] = skills
        if services:
            entry["services"] = services
        members.append(entry)
    doc["members"] = members
    return tomlkit.dumps(doc)


def _references(manager: Any, agent_id: str) -> tuple[list[str], list[str]]:
    grants = manager.grants(agent_id)
    skills = sorted({str(s["skill_id"]) for s in grants.skills if s.get("active")})
    services: set[str] = set()
    for grant in grants.mcp:
        if not grant.get("active"):
            continue
        server = manager.get_mcp_server(grant["server_id"])
        if server is not None:
            services.add(f"mcp:{server['name']}")
    for grant in grants.config_mcp:
        if grant.get("active"):
            services.add(f"mcp:{grant['server_name']}")
    for grant in grants.connectors:
        if grant.get("active"):
            services.add(f"connector:{grant['connector_id']}")
    return skills, sorted(services)


def _slug(name: str) -> str:
    out = "".join(c.lower() if c.isalnum() else "-" for c in name).strip("-")
    while "--" in out:
        out = out.replace("--", "-")
    return out or "member"


# ── Import ────────────────────────────────────────────────────────


def preview_import(
    service: TeamService,
    text: str,
    *,
    mapping: Mapping[str, str] | None = None,
    name: str | None = None,
    skill_installed: Callable[[str], bool] | None = None,
) -> ImportPreview:
    """Map, check and plan a template (nothing is written).

    *mapping* maps member keys to agent IDs or names on this install; an
    unmapped member uses the template's suggested name. *name* renames the
    team (to import a template twice).
    """
    template = parse_template(text)
    manager = service.store.manager
    preview = ImportPreview(template=template)
    mapping = dict(mapping or {})
    unknown = set(mapping) - {m.key for m in template.members}
    if unknown:
        raise TemplateError(f"Unknown member keys in the mapping: {sorted(unknown)}.")
    for member in template.members:
        ref = mapping.get(member.key) or member.name
        agent = _find_agent(manager, ref)
        if agent is None:
            preview.missing_agents.append(
                {
                    "key": member.key,
                    "name": ref,
                    "agent_type": member.agent_type,
                    "message": f"No agent {ref!r} on this install. Create it or "
                    f"map '{member.key}' to an existing agent.",
                }
            )
            continue
        agent_id = str(agent["id"])
        preview.mapping[member.key] = agent_id
        skills, services = _references(manager, agent_id)
        for skill in member.skills:
            installed = skill_installed(skill) if skill_installed else True
            if skill not in skills or not installed:
                preview.missing_skills.append(
                    {
                        "key": member.key,
                        "agent_id": agent_id,
                        "skill": skill,
                        "installed": bool(installed),
                    }
                )
        for ref_service in member.services:
            if ref_service not in services:
                preview.missing_services.append(
                    {"key": member.key, "agent_id": agent_id, "service": ref_service}
                )
    if preview.missing_agents:
        return preview
    try:
        preview.plan = service.plan_create(
            name=name or template.name,
            lead=preview.mapping[template.lead],
            description=template.description,
            settings=dict(template.settings),
            schedule=dict(template.schedule) or None,
            members=[
                {
                    "agent": preview.mapping[m.key],
                    "description": m.description,
                    "tools": list(m.tools),
                    "share_context": m.share_context,
                    "leads_team": m.leads_team,
                }
                for m in template.members
            ],
        )
    except TeamServiceError as exc:
        preview.error = exc.to_json()
    return preview


def _find_agent(manager: Any, ref: str) -> dict[str, Any] | None:
    agent = manager.get_agent(ref)
    if agent is not None and agent.get("status") != "archived":
        return agent
    matches = [
        a
        for a in manager.list_agents()
        if str(a.get("name", "")).lower() == ref.lower()
        and a.get("status") != "archived"
    ]
    return matches[0] if len(matches) == 1 else None


def builtin_templates() -> dict[str, str]:
    """The templates shipped with ALP: name -> TOML text."""
    from importlib import resources

    out: dict[str, str] = {}
    folder = resources.files("alp.teams") / "templates"
    for entry in folder.iterdir():
        if entry.name.endswith(".toml"):
            out[entry.name.removesuffix(".toml")] = entry.read_text(encoding="utf-8")
    return out


__all__ = [
    "MAX_TEMPLATE_BYTES",
    "TEMPLATE_FORMAT",
    "TEMPLATE_VERSION",
    "ImportPreview",
    "TeamTemplate",
    "TemplateError",
    "TemplateMember",
    "builtin_templates",
    "export_team",
    "parse_template",
    "preview_import",
]

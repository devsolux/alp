"""Skill package identities and declared requirements.

A skill package has a stable ID ``<kind>:<name>``:

* ``builtin:<name>``: shipped with ALP (``alp/skills/data``).
* ``workspace:<name>``: in the project's ``./skills`` folder.
* ``local:<name>``: written by the operator under ``<skills_dir>/local/<name>/``.
* ``imported:<source>/<name>``: installed from a catalog source under
  ``<skills_dir>/<source>/<name>/``.

The kinds never share an ID, so a local skill cannot shadow a built-in one
and an import cannot overwrite a local edit. Agents are assigned skills by
this ID.

A skill declares what it needs under ``metadata.alp``::

    metadata:
      alp:
        requires:
          mcp:
            - slot: n8n
              tools: [create_workflow]
          connectors: [gmail]
          tools: []
        optional:
          connectors: [notion]

``requires`` must be satisfied for the skill to run; ``optional`` only
degrades it. An MCP requirement names a *slot*: the operator binds each slot
to one MCP server per agent assignment, by the server's stable ID.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

# ── Package identities ────────────────────────────────────────────


class SkillKind(StrEnum):
    BUILTIN = "builtin"
    WORKSPACE = "workspace"
    LOCAL = "local"
    IMPORTED = "imported"


_SKILL_NAME_RE = re.compile(r"^[a-z0-9](?:[a-z0-9]|-(?!-)){0,62}[a-z0-9]$|^[a-z0-9]$")
_SOURCE_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
MAX_SKILL_ID_LENGTH = 128


def is_skill_name(name: object) -> bool:
    """Whether *name* is a valid skill name (lowercase, digits, single hyphens)."""
    return isinstance(name, str) and bool(_SKILL_NAME_RE.match(name))


def skill_id(kind: SkillKind | str, name: str, *, source: str = "") -> str:
    """Return the stable package ID for a skill. Raises ``ValueError``."""
    kind = SkillKind(kind)
    if not is_skill_name(name):
        raise ValueError(f"Invalid skill name {name!r}")
    if kind is SkillKind.IMPORTED:
        if not _SOURCE_RE.match(source or ""):
            raise ValueError(f"Invalid skill source {source!r}")
        return f"{kind.value}:{source}/{name}"
    if source:
        raise ValueError(f"Only imported skills have a source, not {kind.value}")
    return f"{kind.value}:{name}"


@dataclass(frozen=True, slots=True)
class SkillId:
    """A parsed package ID."""

    kind: SkillKind
    name: str
    source: str = ""

    def __str__(self) -> str:
        return skill_id(self.kind, self.name, source=self.source)


def parse_skill_id(value: object) -> SkillId:
    """Parse a package ID. Raises ``ValueError`` for anything malformed."""
    if not isinstance(value, str) or len(value) > MAX_SKILL_ID_LENGTH:
        raise ValueError("A skill ID is a string like 'local:my-skill'")
    kind_text, sep, rest = value.partition(":")
    if not sep:
        raise ValueError(f"Skill ID {value!r} has no kind (builtin, local, ...)")
    try:
        kind = SkillKind(kind_text)
    except ValueError:
        raise ValueError(f"Unknown skill kind {kind_text!r}") from None
    source = ""
    name = rest
    if kind is SkillKind.IMPORTED:
        source, slash, name = rest.partition("/")
        if not slash:
            raise ValueError(f"Imported skill ID {value!r} needs '<source>/<name>'")
    parsed = SkillId(kind=kind, name=name, source=source)
    # Round-trip validates every part.
    if str(parsed) != value:
        raise ValueError(f"Invalid skill ID {value!r}")
    return parsed


# ── Requirements ──────────────────────────────────────────────────

_SLOT_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_MCP_TOOL_RE = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")
_CONNECTOR_RE = re.compile(r"^[a-z0-9_]{1,64}$")
_TOOL_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
_SECTION_KEYS = frozenset({"mcp", "connectors", "tools"})
MAX_DECLARED = 32


class RequirementsError(ValueError):
    """The declared requirements are malformed. ``problems`` lists each one."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = problems


@dataclass(frozen=True, slots=True)
class McpRequirement:
    """Tools of one MCP server, named by a slot the operator binds."""

    slot: str
    # Upstream tool names. Empty means the skill only needs the server.
    tools: tuple[str, ...] = ()

    def to_json(self) -> dict[str, Any]:
        return {"slot": self.slot, "tools": list(self.tools)}


@dataclass(frozen=True, slots=True)
class RequirementSet:
    mcp: tuple[McpRequirement, ...] = ()
    connectors: tuple[str, ...] = ()
    tools: tuple[str, ...] = ()

    def is_empty(self) -> bool:
        return not (self.mcp or self.connectors or self.tools)

    def to_json(self) -> dict[str, Any]:
        return {
            "mcp": [req.to_json() for req in self.mcp],
            "connectors": list(self.connectors),
            "tools": list(self.tools),
        }


@dataclass(frozen=True, slots=True)
class SkillRequirements:
    requires: RequirementSet = field(default_factory=RequirementSet)
    optional: RequirementSet = field(default_factory=RequirementSet)

    def slots(self) -> list[str]:
        """Every MCP slot, required ones first."""
        return [req.slot for req in (*self.requires.mcp, *self.optional.mcp)]

    def is_empty(self) -> bool:
        return self.requires.is_empty() and self.optional.is_empty()

    def to_json(self) -> dict[str, Any]:
        return {
            "requires": self.requires.to_json(),
            "optional": self.optional.to_json(),
        }


def _names(
    raw: object, where: str, pattern: re.Pattern[str], problems: list[str]
) -> tuple[str, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list):
        problems.append(f"{where} must be a list")
        return ()
    if len(raw) > MAX_DECLARED:
        problems.append(f"{where} lists more than {MAX_DECLARED} entries")
        return ()
    names: list[str] = []
    for item in raw:
        if not isinstance(item, str) or not pattern.match(item):
            problems.append(f"{where} has an invalid name {item!r}")
            continue
        if item in names:
            problems.append(f"{where} lists {item!r} twice")
            continue
        names.append(item)
    return tuple(names)


def _section(raw: object, where: str, problems: list[str]) -> RequirementSet:
    if raw is None:
        return RequirementSet()
    if not isinstance(raw, Mapping):
        problems.append(f"{where} must be a mapping")
        return RequirementSet()
    unknown = sorted(str(key) for key in raw if key not in _SECTION_KEYS)
    if unknown:
        problems.append(f"{where} has unknown keys {unknown}")
    mcp: list[McpRequirement] = []
    raw_mcp = raw.get("mcp")
    if raw_mcp is not None and not isinstance(raw_mcp, list):
        problems.append(f"{where}.mcp must be a list")
    elif raw_mcp:
        if len(raw_mcp) > MAX_DECLARED:
            problems.append(f"{where}.mcp lists more than {MAX_DECLARED} slots")
            raw_mcp = []
        for index, entry in enumerate(raw_mcp):
            at = f"{where}.mcp[{index}]"
            if not isinstance(entry, Mapping):
                problems.append(f"{at} must be a mapping with a slot")
                continue
            extra = sorted(str(key) for key in entry if key not in {"slot", "tools"})
            if extra:
                problems.append(f"{at} has unknown keys {extra}")
            slot = entry.get("slot")
            if not isinstance(slot, str) or not _SLOT_RE.match(slot):
                problems.append(f"{at}.slot {slot!r} is not a valid slot name")
                continue
            if any(req.slot == slot for req in mcp):
                problems.append(f"{where}.mcp declares slot {slot!r} twice")
                continue
            tools = _names(entry.get("tools"), f"{at}.tools", _MCP_TOOL_RE, problems)
            mcp.append(McpRequirement(slot=slot, tools=tools))
    return RequirementSet(
        mcp=tuple(mcp),
        connectors=_names(
            raw.get("connectors"), f"{where}.connectors", _CONNECTOR_RE, problems
        ),
        tools=_names(raw.get("tools"), f"{where}.tools", _TOOL_RE, problems),
    )


def parse_requirements(metadata: object) -> SkillRequirements:
    """Read ``metadata.alp.requires`` and ``metadata.alp.optional``.

    Other metadata is ignored. Raises :class:`RequirementsError` listing every
    problem, including a slot, connector or tool declared in both sections.
    """
    problems: list[str] = []
    alp = metadata.get("alp") if isinstance(metadata, Mapping) else None
    if alp is not None and not isinstance(alp, Mapping):
        raise RequirementsError(["metadata.alp must be a mapping"])
    alp = alp or {}
    requires = _section(alp.get("requires"), "metadata.alp.requires", problems)
    optional = _section(alp.get("optional"), "metadata.alp.optional", problems)
    for kind, left, right in (
        ("slot", [r.slot for r in requires.mcp], [r.slot for r in optional.mcp]),
        ("connector", requires.connectors, optional.connectors),
        ("tool", requires.tools, optional.tools),
    ):
        for name in sorted(set(left) & set(right)):
            problems.append(f"{kind} {name!r} is both required and optional")
    if problems:
        raise RequirementsError(problems)
    return SkillRequirements(requires=requires, optional=optional)


def requirements_of(manifest: Any) -> SkillRequirements:
    """The requirements a manifest declares. Raises :class:`RequirementsError`."""
    return parse_requirements(getattr(manifest, "metadata", None) or {})


# ── Checking requirements against an agent's toolkit ──────────────

STATE_READY = "ready"
STATE_DEGRADED = "degraded"
# Required MCP tools could not be checked yet (the server's tool list is not
# known without connecting). The skill may run; its calls are checked at use.
STATE_UNVERIFIED = "unverified"
# MCP server IDs of [tools.mcp] servers: "config:<name>".
CONFIG_SERVER_PREFIX = "config:"
STATE_UNAVAILABLE = "unavailable"


@dataclass(frozen=True, slots=True)
class ToolkitView:
    """What one agent may use right now, for checking a skill against it.

    Build it from the same effective toolkit the agent runs with, so a skill
    shown as ready is a skill that can run.
    """

    # Advertised names of every tool in the toolkit.
    tools: frozenset[str] = frozenset()
    # Connectors the agent is granted and that are connected.
    connectors: frozenset[str] = frozenset()
    # Server ID -> upstream names of the MCP tools the agent is granted, or
    # None when the server is granted but its tool list is not known.
    mcp_tools: Mapping[str, frozenset[str] | None] = field(default_factory=dict)
    # Server ID -> advertised tool name, keyed by upstream name.
    mcp_exposed: Mapping[str, Mapping[str, str]] = field(default_factory=dict)


def toolkit_view(tools: Iterable[Any]) -> ToolkitView:
    """A :class:`ToolkitView` of the tools a chat or an agent actually has."""
    names: set[str] = set()
    connectors: set[str] = set()
    mcp_tools: dict[str, set[str]] = {}
    exposed: dict[str, dict[str, str]] = {}
    tools = list(tools)
    for tool in tools:
        spec = getattr(tool, "spec", None)
        name = getattr(spec, "name", "") if spec is not None else ""
        if not name:
            continue
        names.add(name)
        metadata = getattr(spec, "metadata", None) or {}
        connector_id = metadata.get("connector_id") or getattr(tool, "connector_id", "")
        if isinstance(connector_id, str) and connector_id:
            connectors.add(connector_id)
        server_id = metadata.get("mcp_server_id")
        upstream = metadata.get("mcp_tool")
        server_key = getattr(tool, "server_key", None)
        if server_id and upstream:
            mcp_tools.setdefault(server_id, set()).add(upstream)
            exposed.setdefault(server_id, {})[upstream] = name
        elif server_key is not None:
            # A [tools.mcp] servers entry: exposed under its upstream name and
            # addressed by slot bindings as config:<name>.
            sid = getattr(tool, "server_id", "") or ""
            if sid.startswith(CONFIG_SERVER_PREFIX) and sid != CONFIG_SERVER_PREFIX:
                mcp_tools.setdefault(sid, set()).add(name)
                exposed.setdefault(sid, {})[name] = name
    # The aggregate search tool stands for every granted connector it covers.
    for tool in tools:
        sources = getattr(tool, "_sources", None)
        if getattr(tool, "tool_id", "") == "connectors_search" and isinstance(
            sources, Mapping
        ):
            connectors.update(sources)
    return ToolkitView(
        tools=frozenset(names),
        connectors=frozenset(connectors),
        mcp_tools={k: frozenset(v) for k, v in mcp_tools.items()},
        mcp_exposed=exposed,
    )


@dataclass(frozen=True, slots=True)
class RequirementProblem:
    kind: str  # "mcp", "connector" or "tool"
    name: str
    required: bool
    reason: str
    # False: not known to be missing, only not checked yet.
    verified: bool = True

    def to_json(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "name": self.name,
            "required": self.required,
            "reason": self.reason,
            "verified": self.verified,
        }


@dataclass(frozen=True, slots=True)
class RequirementStatus:
    state: str
    problems: tuple[RequirementProblem, ...] = ()
    # Advertised names of the MCP tools the skill's slots resolve to.
    exposed_mcp_tools: tuple[str, ...] = ()

    @property
    def runnable(self) -> bool:
        return self.state != STATE_UNAVAILABLE

    def to_json(self) -> dict[str, Any]:
        return {
            "state": self.state,
            "problems": [problem.to_json() for problem in self.problems],
            "exposed_mcp_tools": list(self.exposed_mcp_tools),
        }


def check_requirements(
    requirements: SkillRequirements,
    view: ToolkitView,
    slots: Mapping[str, str],
) -> RequirementStatus:
    """Check *requirements* against *view* with the assignment's *slots*.

    *slots* maps each slot name to the MCP server ID the operator bound it
    to. A missing required item makes the skill unavailable; a missing
    optional one degrades it.
    """
    problems: list[RequirementProblem] = []
    exposed: list[str] = []

    def check(section: RequirementSet, required: bool) -> None:
        for req in section.mcp:
            server_id = slots.get(req.slot)
            if not server_id:
                problems.append(
                    RequirementProblem(
                        "mcp", req.slot, required, "No MCP server is bound to this slot"
                    )
                )
                continue
            if server_id not in view.mcp_tools:
                problems.append(
                    RequirementProblem(
                        "mcp",
                        req.slot,
                        required,
                        "The agent has no access to the bound MCP server",
                    )
                )
                continue
            granted = view.mcp_tools[server_id]
            if granted is None:
                if req.tools:
                    problems.append(
                        RequirementProblem(
                            "mcp",
                            req.slot,
                            required,
                            "Not verified: the server's tools have not been listed",
                            verified=False,
                        )
                    )
                continue
            missing = [name for name in req.tools if name not in granted]
            if missing:
                problems.append(
                    RequirementProblem(
                        "mcp",
                        req.slot,
                        required,
                        "The agent is not granted these tools: " + ", ".join(missing),
                    )
                )
                continue
            names = view.mcp_exposed.get(server_id, {})
            wanted = req.tools or tuple(sorted(granted))
            exposed.extend(names[name] for name in wanted if name in names)
        for connector in section.connectors:
            if connector not in view.connectors:
                problems.append(
                    RequirementProblem(
                        "connector",
                        connector,
                        required,
                        "The connector is not connected or not granted to the agent",
                    )
                )
        for tool in section.tools:
            if tool not in view.tools:
                problems.append(
                    RequirementProblem(
                        "tool", tool, required, "The agent does not have this tool"
                    )
                )

    check(requirements.requires, True)
    check(requirements.optional, False)
    if any(problem.required and problem.verified for problem in problems):
        state = STATE_UNAVAILABLE
    elif any(problem.required for problem in problems):
        state = STATE_UNVERIFIED
    elif problems:
        state = STATE_DEGRADED
    else:
        state = STATE_READY
    return RequirementStatus(
        state=state,
        problems=tuple(problems),
        exposed_mcp_tools=tuple(dict.fromkeys(exposed)),
    )


__all__ = [
    "CONFIG_SERVER_PREFIX",
    "MAX_DECLARED",
    "STATE_DEGRADED",
    "STATE_READY",
    "STATE_UNAVAILABLE",
    "STATE_UNVERIFIED",
    "McpRequirement",
    "RequirementProblem",
    "RequirementSet",
    "RequirementStatus",
    "RequirementsError",
    "SkillId",
    "SkillKind",
    "SkillRequirements",
    "ToolkitView",
    "check_requirements",
    "is_skill_name",
    "parse_requirements",
    "parse_skill_id",
    "requirements_of",
    "skill_id",
    "toolkit_view",
]

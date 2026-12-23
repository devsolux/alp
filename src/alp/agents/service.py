"""The one place that creates, edits, archives and grants managed agents.

The API routes, the ``alp agent`` CLI and the chat control tools all go
through :class:`AgentService`, so they validate the same way and produce the
same previews. A change is two steps:

1. ``plan_*`` validates a request against the store and returns an
   :class:`AgentPlan`: the exact settings and grant changes, a before/after
   diff, warnings, the affected schedules and skills, and the revision it was
   prepared against. Nothing is written. Chat shows the plan on the approval
   card; the UI shows it before saving.
2. :meth:`AgentService.apply` writes the plan in one transaction. It fails
   with ``revision_conflict`` when the agent changed since the plan was made,
   so an approval can never apply to a different agent state than the one
   the operator saw.

Config edits are PATCH merges: only the named public fields change, other
settings are kept, and ``null`` clears a field only where the field allows it.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from alp.agents.grants import (
    KEEP,
    AgentChanges,
    AgentStoreError,
    ConfigMcpChange,
    ConnectorChange,
    McpChange,
    SkillChange,
    StoreConflict,
    StoreInvalid,
    StoreNotFound,
    is_config_server_id,
    normalize_selection,
)
from alp.skills.requirements import RequirementsError, parse_skill_id, requirements_of

MAX_NAME_LENGTH = 80
MAX_TEXT_LENGTH = 20_000

# ── Public config fields ──────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class FieldRule:
    """How one public config field is validated and whether null clears it."""

    kind: str  # str, int, float, bool, enum, list, strings, schedule
    clearable: bool = True
    low: float | None = None
    high: float | None = None
    choices: tuple[str, ...] = ()
    max_length: int = MAX_TEXT_LENGTH
    help: str = ""


CONFIG_FIELDS: dict[str, FieldRule] = {
    "instruction": FieldRule("str", help="What the agent works on."),
    "system_prompt": FieldRule("str", help="Replaces the default system prompt."),
    "model": FieldRule("str", max_length=200, help="Model ID; empty uses the default."),
    "temperature": FieldRule("float", low=0.0, high=2.0),
    # Sampler settings, sent to the engine only when set.
    "top_p": FieldRule("float", low=0.0, high=1.0),
    "top_k": FieldRule("int", low=0, high=100_000),
    "min_p": FieldRule("float", low=0.0, high=1.0),
    "repetition_penalty": FieldRule("float", low=0.0, high=10.0),
    "frequency_penalty": FieldRule("float", low=-2.0, high=2.0),
    "presence_penalty": FieldRule("float", low=-2.0, high=2.0),
    "stop": FieldRule("strings", max_length=200, help="Texts that end an answer."),
    "max_tokens": FieldRule("int", low=1, high=1_000_000),
    "max_turns": FieldRule("int", low=1, high=200),
    "timeout_seconds": FieldRule("int", low=1, high=86_400),
    "schedule_type": FieldRule(
        "enum", clearable=False, choices=("manual", "cron", "interval")
    ),
    "schedule_value": FieldRule("schedule", max_length=200),
    "timezone": FieldRule("str", max_length=64),
    "max_total_tokens": FieldRule("int", clearable=False, low=0, high=10**12),
    "max_stall_retries": FieldRule("int", low=0, high=20),
    "tools": FieldRule("list"),
    "mcp_tools": FieldRule("bool", help="false turns every MCP server off."),
    "connector_tools": FieldRule("bool", help="false turns every connector off."),
    "learning_enabled": FieldRule("bool"),
    "learning_schedule": FieldRule("str", max_length=200),
    "router_policy": FieldRule("str", max_length=64),
    "memory_extraction": FieldRule("str", max_length=64),
    "observation_compression": FieldRule("str", max_length=64),
    "retrieval_strategy": FieldRule("str", max_length=64),
    "task_decomposition": FieldRule("str", max_length=64),
    "icon": FieldRule("str", max_length=16),
}

_STATUS_CODES = {
    "not_found": 404,
    "conflict": 409,
    "invalid": 422,
}


class AgentServiceError(Exception):
    """A request the service refused. ``code`` is stable for clients."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        kind: str = "invalid",
        details: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.kind = kind
        self.details = dict(details or {})

    @property
    def status_code(self) -> int:
        return _STATUS_CODES.get(self.kind, 400)

    def to_json(self) -> dict[str, Any]:
        out: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.details:
            out["details"] = self.details
        return out

    @classmethod
    def from_store(cls, exc: AgentStoreError) -> AgentServiceError:
        kind = (
            "not_found"
            if isinstance(exc, StoreNotFound)
            else "conflict"
            if isinstance(exc, StoreConflict)
            else "invalid"
        )
        return cls(exc.code, exc.message, kind=kind)


def _invalid(code: str, message: str, **details: Any) -> AgentServiceError:
    return AgentServiceError(code, message, kind="invalid", details=details)


def _check_value(key: str, rule: FieldRule, value: Any) -> Any:
    where = f"config.{key}"
    if rule.kind == "str":
        if not isinstance(value, str) or len(value) > rule.max_length:
            raise _invalid(
                "invalid_config",
                f"{where} must be text of at most {rule.max_length} characters",
            )
        return value
    if rule.kind == "bool":
        if not isinstance(value, bool):
            raise _invalid("invalid_config", f"{where} must be true or false")
        return value
    if rule.kind in {"int", "float"}:
        number_ok = (
            isinstance(value, int)
            if rule.kind == "int"
            else isinstance(value, int | float)
        )
        if isinstance(value, bool) or not number_ok:
            raise _invalid("invalid_config", f"{where} must be a {rule.kind} number")
        if (rule.low is not None and value < rule.low) or (
            rule.high is not None and value > rule.high
        ):
            raise _invalid(
                "invalid_config",
                f"{where} must be between {rule.low:g} and {rule.high:g}",
            )
        return value
    if rule.kind == "enum":
        if value not in rule.choices:
            raise _invalid(
                "invalid_config", f"{where} must be one of {', '.join(rule.choices)}"
            )
        return value
    if rule.kind == "schedule":
        if isinstance(value, bool) or not isinstance(value, str | int):
            raise _invalid("invalid_config", f"{where} must be text or seconds")
        if isinstance(value, str) and len(value) > rule.max_length:
            raise _invalid("invalid_config", f"{where} is too long")
        return value
    if rule.kind == "strings":
        if (
            not isinstance(value, list)
            or len(value) > 16
            or not all(
                isinstance(item, str) and 0 < len(item) <= rule.max_length
                for item in value
            )
        ):
            raise _invalid(
                "invalid_config",
                f"{where} must be a list of at most 16 texts of 1 to "
                f"{rule.max_length} characters",
            )
        return value
    if rule.kind == "list":
        if not isinstance(value, list) or len(value) > 200:
            raise _invalid("invalid_config", f"{where} must be a list")
        for item in value:
            if isinstance(item, str):
                if not item or len(item) > 128:
                    raise _invalid("invalid_config", f"{where} has an invalid name")
            elif not isinstance(item, dict):
                raise _invalid(
                    "invalid_config", f"{where} entries are names or tool specs"
                )
        return value
    raise _invalid("invalid_config", f"{where} has an unsupported type")


def merge_config(
    current: Mapping[str, Any], patch: Mapping[str, Any] | None
) -> dict[str, Any]:
    """Merge a config PATCH into *current*, validating every named field.

    Unknown fields are refused. ``None`` removes a clearable field and is
    refused for the others. Fields the patch does not name are kept as they
    are, including template settings outside the public fields.
    """
    merged = dict(current)
    if not patch:
        return merged
    if not isinstance(patch, Mapping):
        raise _invalid("invalid_config", "config must be an object")
    unknown = sorted(str(key) for key in patch if key not in CONFIG_FIELDS)
    if unknown:
        raise _invalid(
            "unknown_config_field",
            f"Unknown config fields: {', '.join(unknown)}",
            fields=unknown,
        )
    for key, value in patch.items():
        rule = CONFIG_FIELDS[key]
        if value is None:
            if not rule.clearable:
                raise _invalid("invalid_config", f"config.{key} cannot be cleared")
            merged.pop(key, None)
            continue
        merged[key] = _check_value(key, rule, value)
    return merged


# ── Grant requests ────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class GrantRequest:
    """Grant changes requested together with (or instead of) an edit."""

    skills: tuple[SkillChange, ...] = ()
    mcp: tuple[McpChange, ...] = ()
    config_mcp: tuple[ConfigMcpChange, ...] = ()
    connectors: tuple[ConnectorChange, ...] = ()

    def is_empty(self) -> bool:
        return not (self.skills or self.mcp or self.config_mcp or self.connectors)

    @classmethod
    def from_json(cls, raw: Mapping[str, Any] | None) -> GrantRequest:
        """Parse the API/tool form: lists of ``{id, remove?, active?, ...}``."""
        if not raw:
            return cls()
        if not isinstance(raw, Mapping):
            raise _invalid("invalid_grants", "grants must be an object")
        unknown = sorted(
            str(k)
            for k in raw
            if k not in {"skills", "mcp", "config_mcp", "connectors"}
        )
        if unknown:
            raise _invalid("invalid_grants", f"Unknown grant kinds: {unknown}")

        def items(key: str) -> list[Mapping[str, Any]]:
            value = raw.get(key) or []
            if not isinstance(value, list) or len(value) > 100:
                raise _invalid("invalid_grants", f"grants.{key} must be a list")
            for item in value:
                if not isinstance(item, Mapping) or not isinstance(item.get("id"), str):
                    raise _invalid(
                        "invalid_grants", f"grants.{key} entries need a string id"
                    )
            return value

        def flag(item: Mapping[str, Any], key: str) -> bool | None:
            value = item.get(key)
            if value is not None and not isinstance(value, bool):
                raise _invalid("invalid_grants", f"'{key}' must be true or false")
            return value

        def selection(item: Mapping[str, Any]) -> Any:
            if "tools" not in item:
                return KEEP
            try:
                return normalize_selection(item["tools"])
            except StoreInvalid as exc:
                raise _invalid(exc.code, exc.message) from None

        def slots(item: Mapping[str, Any]) -> dict[str, str | None] | None:
            value = item.get("slots")
            if value is None:
                return None
            if not isinstance(value, Mapping) or not all(
                isinstance(k, str) and (v is None or isinstance(v, str))
                for k, v in value.items()
            ):
                raise _invalid(
                    "invalid_grants", "slots map slot names to server IDs or null"
                )
            return dict(value)

        return cls(
            skills=tuple(
                SkillChange(
                    item["id"],
                    remove=bool(flag(item, "remove")),
                    active=flag(item, "active"),
                    slots=slots(item),
                )
                for item in items("skills")
            ),
            mcp=tuple(
                McpChange(
                    item["id"],
                    remove=bool(flag(item, "remove")),
                    active=flag(item, "active"),
                    tool_selection=selection(item),
                )
                for item in items("mcp")
            ),
            config_mcp=tuple(
                ConfigMcpChange(
                    item["id"],
                    remove=bool(flag(item, "remove")),
                    active=flag(item, "active"),
                    tool_selection=selection(item),
                )
                for item in items("config_mcp")
            ),
            connectors=tuple(
                ConnectorChange(
                    item["id"],
                    remove=bool(flag(item, "remove")),
                    active=flag(item, "active"),
                    tool_selection=selection(item),
                    search=flag(item, "search"),
                )
                for item in items("connectors")
            ),
        )


# ── Plans ─────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class AgentPlan:
    """A validated change that has not been applied."""

    action: str  # create, update, archive
    agent_id: str | None
    expected_revision: int | None
    name: str
    agent_type: str
    config: dict[str, Any]
    changes: AgentChanges
    diff: dict[str, Any] = field(default_factory=dict)
    grant_diff: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    affected: dict[str, Any] = field(default_factory=dict)
    suggestions: dict[str, Any] = field(default_factory=dict)

    def is_empty(self) -> bool:
        return self.action == "update" and self.changes.is_empty()

    def digest(self) -> str:
        """Identifies exactly this operation (for binding an approval to it)."""
        payload = {
            "action": self.action,
            "agent_id": self.agent_id,
            "revision": self.expected_revision,
            "diff": self.diff,
            "grants": self.grant_diff,
        }
        return hashlib.sha256(
            json.dumps(payload, sort_keys=True, default=str).encode()
        ).hexdigest()

    def to_json(self) -> dict[str, Any]:
        return {
            "action": self.action,
            "agent_id": self.agent_id,
            "expected_revision": self.expected_revision,
            "name": self.name,
            "agent_type": self.agent_type,
            "diff": self.diff,
            "grants": self.grant_diff,
            "warnings": list(self.warnings),
            "affected": self.affected,
            "suggestions": self.suggestions,
            "digest": self.digest(),
            "empty": self.is_empty(),
        }


ConnectorStatus = Callable[[str], str]
"""``connector_id`` -> ``"connected"``, ``"disconnected"`` or ``"unknown"``."""


def registry_connector_status(connector_id: str) -> str:
    """Whether a registered connector is connected right now."""
    from alp.core.registry import ConnectorRegistry

    try:
        import alp.connectors  # noqa: F401
    except Exception:
        pass
    if not ConnectorRegistry.contains(connector_id):
        return "unknown"
    try:
        instance = ConnectorRegistry.get(connector_id)()
        return "connected" if instance.is_connected() else "disconnected"
    except Exception:
        return "disconnected"


def _agent_type_known(agent_type: str) -> bool:
    from alp.core.registry import AgentRegistry

    try:
        import alp.agents  # noqa: F401
    except Exception:
        pass
    return AgentRegistry.contains(agent_type)


_NAME_RE = re.compile(r"^[^\x00-\x1f\x7f]+$")


class AgentService:
    """Validated create, edit, archive and grant operations on managed agents.

    *skill_lookup* returns the installed package for a skill ID (an object
    with ``manifest`` and ``problems``) or ``None``. *config_servers* lists
    the names of the ``[tools.mcp] servers`` entries. *connector_status*
    tells whether a connector is connected. *scheduler* (optional) is told
    about schedule changes.
    """

    def __init__(
        self,
        manager: Any,
        *,
        skill_lookup: Callable[[str], Any] | None = None,
        config_servers: Callable[[], Sequence[str]] | None = None,
        connector_status: ConnectorStatus = registry_connector_status,
        scheduler: Any = None,
        agent_type_known: Callable[[str], bool] = _agent_type_known,
        model_check: Callable[[str], str | None] | None = None,
    ) -> None:
        self._manager = manager
        self._skill_lookup = skill_lookup
        self._config_servers = config_servers or (lambda: ())
        self._connector_status = connector_status
        self._scheduler = scheduler
        self._agent_type_known = agent_type_known
        self._model_check = model_check or _default_model_check

    @property
    def manager(self) -> Any:
        return self._manager

    def config_server_names(self) -> list[str]:
        """Names of the ``[tools.mcp] servers`` entries."""
        return list(self._config_servers())

    # ── Reads ─────────────────────────────────────────────────────

    def get(self, agent_id: str) -> dict[str, Any]:
        agent = self._manager.get_agent(agent_id)
        if agent is None:
            raise AgentServiceError(
                "agent_not_found", "Agent not found", kind="not_found"
            )
        return agent

    def describe(self, agent_id: str) -> dict[str, Any]:
        """The agent, its grants and its revision history."""
        agent = self.get(agent_id)
        return {
            "agent": agent,
            "grants": self._manager.grants(agent_id).to_json(),
            "revisions": [r.to_json() for r in self._manager.revisions(agent_id)],
        }

    def resolve(self, name_or_id: str) -> dict[str, Any]:
        """Find a live agent by ID or by its exact (case-insensitive) name."""
        agent = self._manager.get_agent(name_or_id)
        if agent is not None and agent["status"] != "archived":
            return agent
        wanted = name_or_id.strip().lower()
        matches = [
            a
            for a in self._manager.list_agents()
            if a["name"].strip().lower() == wanted
        ]
        if len(matches) == 1:
            return matches[0]
        if not matches:
            raise AgentServiceError(
                "agent_not_found", f"No agent named {name_or_id!r}", kind="not_found"
            )
        raise AgentServiceError(
            "agent_ambiguous",
            f"Several agents are named {name_or_id!r}; use an ID",
            kind="conflict",
            details={
                "candidates": [{"id": a["id"], "name": a["name"]} for a in matches]
            },
        )

    # ── Validation helpers ────────────────────────────────────────

    def _check_name(self, name: Any) -> str:
        if not isinstance(name, str):
            raise _invalid("invalid_name", "name must be text")
        name = name.strip()
        if not name or len(name) > MAX_NAME_LENGTH or not _NAME_RE.match(name):
            raise _invalid(
                "invalid_name", f"name must be 1-{MAX_NAME_LENGTH} printable characters"
            )
        return name

    def _check_type(self, agent_type: Any) -> str:
        if not isinstance(agent_type, str) or not self._agent_type_known(agent_type):
            raise _invalid("unknown_agent_type", f"Unknown agent type {agent_type!r}")
        return agent_type

    def _warnings_for(self, agent_type: str, config: Mapping[str, Any]) -> list[str]:
        warnings: list[str] = []
        model = config.get("model")
        if isinstance(model, str) and model:
            problem = self._model_check(model)
            if problem:
                warnings.append(problem)
        from alp.agents.tool_resolver import agent_supports_tools

        if not agent_supports_tools(agent_type):
            warnings.append(
                f"Agent type {agent_type!r} does not call tools: its skills, "
                "MCP servers and connectors are not used."
            )
        return warnings

    def _validate_grants(
        self, agent_id: str | None, grants: GrantRequest
    ) -> tuple[list[dict[str, Any]], list[str], dict[str, Any]]:
        """Check every referenced object; return (grant diff, warnings, suggestions)."""
        current = self._manager.grants(agent_id) if agent_id is not None else None
        existing = {
            "mcp": {g["server_id"]: g for g in (current.mcp if current else ())},
            "config_mcp": {
                g["server_name"]: g for g in (current.config_mcp if current else ())
            },
            "connectors": {
                g["connector_id"]: g for g in (current.connectors if current else ())
            },
            "skills": {g["skill_id"]: g for g in (current.skills if current else ())},
        }
        diff: list[dict[str, Any]] = []
        warnings: list[str] = []
        suggestions: dict[str, Any] = {}
        config_names = {name.strip().lower() for name in self._config_servers()}

        def entry(kind: str, ident: str, change: Any, before: Any) -> None:
            if change.remove:
                if before is None:
                    raise AgentServiceError(
                        "grant_not_found",
                        f"The agent has no {kind} grant for {ident!r}",
                        kind="not_found",
                    )
                op = "remove"
            else:
                op = "add" if before is None else "update"
            after: dict[str, Any] = {}
            if change.active is not None:
                after["active"] = change.active
            selection = getattr(change, "tool_selection", KEEP)
            if selection is not KEEP:
                after["tools"] = selection
            search = getattr(change, "search", None)
            if search is not None:
                after["search"] = search
            slots = getattr(change, "slots", None)
            if slots:
                after["slots"] = dict(slots)
            diff.append(
                {"kind": kind, "id": ident, "op": op, "before": before, "after": after}
            )

        for change in grants.mcp:
            server = self._manager.get_mcp_server(change.server_id)
            if server is None:
                raise AgentServiceError(
                    "server_not_found",
                    f"MCP server {change.server_id!r} not found",
                    kind="not_found",
                )
            entry(
                "mcp", change.server_id, change, existing["mcp"].get(change.server_id)
            )
            if not change.remove and not server["active"]:
                warnings.append(
                    f"MCP server {server['name']!r} is inactive; the grant takes "
                    "effect once it is turned on."
                )
        for change in grants.config_mcp:
            name = change.server_name.strip().lower()
            if not change.remove and name not in config_names:
                raise AgentServiceError(
                    "server_not_found",
                    f"No [tools.mcp] server named {change.server_name!r}",
                    kind="not_found",
                )
            entry("config_mcp", name, change, existing["config_mcp"].get(name))
        for change in grants.connectors:
            before = existing["connectors"].get(change.connector_id)
            if not change.remove and before is None:
                status = self._connector_status(change.connector_id)
                if status == "unknown":
                    raise AgentServiceError(
                        "connector_not_found",
                        f"No connector {change.connector_id!r}",
                        kind="not_found",
                    )
                if status != "connected":
                    raise AgentServiceError(
                        "connector_not_connected",
                        f"Connect {change.connector_id!r} in Settings → Connectors "
                        "first; then grant it to the agent.",
                        kind="conflict",
                        details={"settings": f"/connectors#{change.connector_id}"},
                    )
            entry("connectors", change.connector_id, change, before)
        for change in grants.skills:
            try:
                parse_skill_id(change.skill_id)
            except ValueError as exc:
                raise _invalid("invalid_skill", str(exc)) from None
            before = existing["skills"].get(change.skill_id)
            entry("skills", change.skill_id, change, before)
            if change.remove:
                continue
            for slot, server_id in (change.slots or {}).items():
                if server_id is None:
                    continue
                if is_config_server_id(server_id):
                    if server_id.split(":", 1)[1] not in config_names:
                        raise AgentServiceError(
                            "server_not_found",
                            f"Slot {slot!r}: no configured server {server_id!r}",
                            kind="not_found",
                        )
                elif self._manager.get_mcp_server(server_id) is None:
                    raise AgentServiceError(
                        "server_not_found",
                        f"Slot {slot!r}: MCP server {server_id!r} not found",
                        kind="not_found",
                    )
            if self._skill_lookup is None:
                warnings.append(
                    f"Skill {change.skill_id!r} could not be checked: the skill "
                    "catalog is not available here."
                )
                continue
            package = self._skill_lookup(change.skill_id)
            if package is None:
                raise AgentServiceError(
                    "skill_not_found",
                    f"No installed skill {change.skill_id!r}",
                    kind="not_found",
                )
            problems = list(getattr(package, "problems", ()) or ())
            if problems:
                warnings.append(
                    f"Skill {change.skill_id!r} has problems and will not run: "
                    + "; ".join(problems[:3])
                )
            manifest = getattr(package, "manifest", None)
            if manifest is None:
                continue
            try:
                requirements = requirements_of(manifest)
            except RequirementsError as exc:
                warnings.append(f"Skill {change.skill_id!r}: {exc}")
                continue
            bound = dict((before or {}).get("slots") or {})
            bound.update({k: v for k, v in (change.slots or {}).items() if v})
            for k, v in (change.slots or {}).items():
                if v is None:
                    bound.pop(k, None)
            slot_hints = self._slot_suggestions(
                requirements.slots(), bound, config_names
            )
            if slot_hints:
                suggestions[change.skill_id] = slot_hints
        return diff, warnings, suggestions

    def _slot_suggestions(
        self,
        slots: Sequence[str],
        bound: Mapping[str, str],
        config_names: set[str],
    ) -> dict[str, Any]:
        """For unbound slots: a unique server-name match, or the candidates."""
        out: dict[str, Any] = {}
        if not slots:
            return out
        servers = [(s["id"], s["name"]) for s in self._manager.list_mcp_servers()]
        servers += [(f"config:{n}", n) for n in sorted(config_names)]
        for slot in slots:
            if slot in bound:
                continue
            matches = [sid for sid, name in servers if name.strip().lower() == slot]
            if len(matches) == 1:
                out[slot] = {"suggested": matches[0]}
            else:
                out[slot] = {
                    "needs_selection": True,
                    "candidates": [sid for sid, _ in servers]
                    if not matches
                    else matches,
                }
        return out

    def _affected(self, agent: Mapping[str, Any]) -> dict[str, Any]:
        config = agent.get("config") or {}
        grants = self._manager.grants(agent["id"])
        return {
            "schedule": {
                "type": config.get("schedule_type", "manual"),
                "value": config.get("schedule_value", ""),
            },
            "grants": {
                "mcp": len(grants.mcp),
                "config_mcp": len(grants.config_mcp),
                "connectors": len(grants.connectors),
                "skills": len(grants.skills),
            },
        }

    # ── Plans ─────────────────────────────────────────────────────

    def plan_create(
        self,
        *,
        name: Any,
        agent_type: Any = "monitor_operative",
        config: Mapping[str, Any] | None = None,
        template_id: str | None = None,
        grants: GrantRequest | None = None,
    ) -> AgentPlan:
        name = self._check_name(name)
        base: dict[str, Any] = {}
        if template_id:
            template = next(
                (
                    t
                    for t in self._manager.list_templates()
                    if t.get("id") == template_id
                ),
                None,
            )
            if template is None:
                raise AgentServiceError(
                    "template_not_found",
                    f"Template {template_id!r} not found",
                    kind="not_found",
                )
            base, agent_type = _template_config(template, config or {})
            merged = merge_config(
                {}, {k: v for k, v in base.items() if k in CONFIG_FIELDS}
            )
            merged.update({k: v for k, v in base.items() if k not in CONFIG_FIELDS})
            merged = merge_config(merged, config)
        else:
            merged = merge_config({}, config)
        merged.setdefault("schedule_type", "manual")
        agent_type = self._check_type(agent_type)
        grants = grants or GrantRequest()
        grant_diff, warnings, suggestions = self._validate_grants(None, grants)
        return AgentPlan(
            action="create",
            agent_id=None,
            expected_revision=None,
            name=name,
            agent_type=agent_type,
            config=merged,
            changes=AgentChanges(
                skills=grants.skills,
                mcp=grants.mcp,
                config_mcp=grants.config_mcp,
                connectors=grants.connectors,
            ),
            diff={
                "name": {"before": None, "after": name},
                "agent_type": {"before": None, "after": agent_type},
                "config": {"before": None, "after": _public(merged)},
            },
            grant_diff=grant_diff,
            warnings=self._warnings_for(agent_type, merged) + warnings,
            suggestions=suggestions,
        )

    def plan_update(
        self,
        agent_id: str,
        *,
        expected_revision: int | None,
        name: Any = None,
        agent_type: Any = None,
        config: Mapping[str, Any] | None = None,
        grants: GrantRequest | None = None,
    ) -> AgentPlan:
        agent = self.get(agent_id)
        if agent["status"] == "archived":
            raise AgentServiceError(
                "agent_archived", "Archived agents cannot be changed", kind="conflict"
            )
        if expected_revision is not None and expected_revision != agent["revision"]:
            raise AgentServiceError(
                "revision_conflict",
                "The agent was changed elsewhere; reload and review the change again",
                kind="conflict",
                details={"current_revision": agent["revision"]},
            )
        diff: dict[str, Any] = {}
        new_name = agent["name"]
        if name is not None:
            new_name = self._check_name(name)
            if new_name != agent["name"]:
                diff["name"] = {"before": agent["name"], "after": new_name}
        new_type = agent["agent_type"]
        if agent_type is not None:
            new_type = self._check_type(agent_type)
            if new_type != agent["agent_type"]:
                diff["agent_type"] = {"before": agent["agent_type"], "after": new_type}
        new_config = merge_config(agent["config"], config)
        if new_config != agent["config"]:
            changed = sorted(
                key
                for key in set(new_config) | set(agent["config"])
                if new_config.get(key) != agent["config"].get(key)
            )
            diff["config"] = {
                key: {
                    "before": _public_value(key, agent["config"].get(key)),
                    "after": _public_value(key, new_config.get(key)),
                }
                for key in changed
            }
        grants = grants or GrantRequest()
        grant_diff, warnings, suggestions = self._validate_grants(agent_id, grants)
        changes = AgentChanges(
            name=new_name if "name" in diff else None,
            agent_type=new_type if "agent_type" in diff else None,
            config=new_config if "config" in diff else None,
            skills=grants.skills,
            mcp=grants.mcp,
            config_mcp=grants.config_mcp,
            connectors=grants.connectors,
        )
        return AgentPlan(
            action="update",
            agent_id=agent_id,
            expected_revision=agent["revision"],
            name=new_name,
            agent_type=new_type,
            config=new_config,
            changes=changes,
            diff=diff,
            grant_diff=grant_diff,
            warnings=(
                self._warnings_for(new_type, new_config)
                if ("config" in diff or "agent_type" in diff)
                else []
            )
            + warnings,
            affected=self._affected(agent),
            suggestions=suggestions,
        )

    def plan_archive(
        self, agent_id: str, *, expected_revision: int | None
    ) -> AgentPlan:
        agent = self.get(agent_id)
        if agent["status"] == "archived":
            raise AgentServiceError(
                "agent_archived", "The agent is already archived", kind="conflict"
            )
        if expected_revision is not None and expected_revision != agent["revision"]:
            raise AgentServiceError(
                "revision_conflict",
                "The agent was changed elsewhere; reload and review the change again",
                kind="conflict",
                details={"current_revision": agent["revision"]},
            )
        from alp.teams.store import TeamStore

        teams = TeamStore(self._manager)
        led = teams.teams_led_by(agent_id, statuses=("active",))
        if led:
            names = ", ".join(repr(t["name"]) for t in led)
            raise AgentServiceError(
                "leads_active_team",
                f"The agent leads {names}. Give the team a new lead, or pause or "
                "archive the team, first.",
                kind="conflict",
                details={"teams": [t["id"] for t in led]},
            )
        affected = self._affected(agent)
        warnings = []
        if affected["schedule"]["type"] in {"cron", "interval"}:
            warnings.append("Its schedule stops.")
        member_of = [m for m in teams.memberships(agent_id) if m["role"] == "member"]
        if member_of:
            warnings.append(
                "Runs of "
                + ", ".join(repr(m["team_name"]) for m in member_of)
                + " report it unavailable; its membership is kept as a record."
            )
        if any(affected["grants"].values()):
            warnings.append("Its grants stop giving access; they are kept as a record.")
        return AgentPlan(
            action="archive",
            agent_id=agent_id,
            expected_revision=agent["revision"],
            name=agent["name"],
            agent_type=agent["agent_type"],
            config=agent["config"],
            changes=AgentChanges(archive=True),
            diff={"status": {"before": agent["status"], "after": "archived"}},
            warnings=warnings,
            affected=affected,
        )

    # ── Apply ─────────────────────────────────────────────────────

    def apply(self, plan: AgentPlan, *, actor: str) -> dict[str, Any]:
        """Write *plan* in one transaction and return the agent."""
        try:
            if plan.action == "create":
                agent = self._manager.create_agent(
                    plan.name,
                    plan.agent_type,
                    plan.config,
                    grants=plan.changes,
                    actor=actor,
                )
            else:
                agent = self._manager.apply_changes(
                    plan.agent_id,
                    plan.changes,
                    expected_revision=plan.expected_revision,
                    actor=actor,
                )
        except AgentStoreError as exc:
            raise AgentServiceError.from_store(exc) from None
        self._sync_schedule(agent)
        return agent

    def _sync_schedule(self, agent: Mapping[str, Any]) -> None:
        scheduler = self._scheduler
        if scheduler is None:
            return
        config = agent.get("config") or {}
        try:
            if agent.get("status") != "archived" and config.get("schedule_type") in {
                "cron",
                "interval",
            }:
                scheduler.register_agent(agent["id"])
            else:
                scheduler.deregister_agent(agent["id"])
        except Exception:
            import logging

            logging.getLogger(__name__).warning(
                "Could not update the schedule of agent %s",
                agent.get("id"),
                exc_info=True,
            )

    # ── One-step conveniences (plan + apply) ──────────────────────

    def create(self, *, actor: str, **kwargs: Any) -> dict[str, Any]:
        return self.apply(self.plan_create(**kwargs), actor=actor)

    def update(
        self, agent_id: str, *, actor: str, expected_revision: int | None, **kwargs: Any
    ) -> dict[str, Any]:
        plan = self.plan_update(agent_id, expected_revision=expected_revision, **kwargs)
        if plan.is_empty():
            return self.get(agent_id)
        return self.apply(plan, actor=actor)

    def archive(
        self, agent_id: str, *, actor: str, expected_revision: int | None = None
    ) -> dict[str, Any]:
        return self.apply(
            self.plan_archive(agent_id, expected_revision=expected_revision),
            actor=actor,
        )


# ── Helpers ───────────────────────────────────────────────────────

_SECRET_HINT = re.compile(r"(token|secret|password|api_key)", re.IGNORECASE)


def _public_value(key: str, value: Any) -> Any:
    """A config value as previews show it: long prompts shortened."""
    if isinstance(value, str) and len(value) > 400:
        return value[:400] + "…"
    if _SECRET_HINT.search(key):
        return "••••" if value else value
    return value


def _public(config: Mapping[str, Any]) -> dict[str, Any]:
    return {key: _public_value(key, value) for key, value in config.items()}


def _template_config(
    template: Mapping[str, Any], overrides: Mapping[str, Any]
) -> tuple[dict[str, Any], str]:
    """A template's settings with *overrides*, as ``create_from_template`` does."""
    skip = {"id", "name", "description", "source"}
    config = {k: v for k, v in template.items() if k not in skip}
    config.update({k: v for k, v in overrides.items() if v is not None})
    agent_type = str(config.pop("agent_type", "monitor_operative"))
    prompt_template = config.pop("system_prompt_template", "")
    if prompt_template:
        instruction = config.get("instruction", "")
        config["system_prompt"] = prompt_template.replace(
            "{instruction}", instruction or "(No specific instruction provided)"
        )
    return config, agent_type


def _default_model_check(model: str) -> str | None:
    from alp.server.model_capabilities import is_embed_only_model

    if is_embed_only_model(model):
        return f"Model {model!r} is an embedding model and cannot run an agent."
    return None


__all__ = [
    "CONFIG_FIELDS",
    "AgentPlan",
    "AgentService",
    "AgentServiceError",
    "FieldRule",
    "GrantRequest",
    "merge_config",
    "registry_connector_status",
]

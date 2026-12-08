"""``skill_manage``: the operator's chat lists, installs, authors and removes skills.

A control tool: it is offered only in chats an operator session started. Every
action goes through :class:`alp.skills.packages.SkillPackageService`, the same
code behind ``/v1/skills`` and ``alp skill``. Listing, reading, searching the
cached catalog and validating are reads; everything else changes ALP and is an
``admin`` action, which waits for the operator's approval.

The model's arguments are untrusted and checked here and in the service. The
chat never imports a package's scripts and never confirms dangerous
capabilities: those are decisions for the CLI or the Skills page. Installing
or editing a skill grants no tools.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from typing import Any

from alp.core.registry import ToolRegistry
from alp.core.types import ToolResult
from alp.skills.packages import (
    MAX_DESCRIPTION_CHARS,
    MAX_QUERY_CHARS,
    SkillDraft,
    SkillPackageService,
    SyncSnapshot,
)
from alp.tools._stubs import BaseTool, ToolSpec

READ_ACTIONS = frozenset({"list", "info", "search", "validate"})
ADMIN_ACTIONS = frozenset(
    {
        "refresh",
        "install",
        "sync_preview",
        "sync_apply",
        "create",
        "update",
        "remove",
    }
)
ACTIONS = tuple(sorted(READ_ACTIONS | ADMIN_ACTIONS))

# What the model may send for each action, besides ``action`` itself.
_ACTION_ARGS: dict[str, frozenset[str]] = {
    "list": frozenset(),
    "info": frozenset({"id"}),
    "search": frozenset({"query", "source"}),
    "validate": frozenset(
        {"id", "name", "description", "body", "requirements", "allowed_tools"}
    ),
    "refresh": frozenset({"source"}),
    "install": frozenset({"source", "name", "category", "expected_digest"}),
    "sync_preview": frozenset({"source"}),
    "sync_apply": frozenset({"snapshot"}),
    "create": frozenset(
        {"name", "description", "body", "requirements", "allowed_tools"}
    ),
    "update": frozenset(
        {
            "id",
            "description",
            "body",
            "requirements",
            "allowed_tools",
            "expected_digest",
        }
    ),
    "remove": frozenset({"id"}),
}

_MAX_ID = 128
_MAX_INSTRUCTIONS = 20_000
_MAX_LISTED = 200

_DESCRIPTION = (
    "Manage ALP skill packages. Package IDs look like 'builtin:email-draft', "
    "'local:my-skill' or 'imported:hermes/apple-notes'. Actions: list, info "
    "(id), search (query, optional source; uses the cached catalog), validate "
    "(id, or a draft: name, description, body, requirements, allowed_tools), "
    "refresh (optional source; downloads the catalog), install (source, name, "
    "optional category and expected_digest), sync_preview (source), sync_apply "
    "(snapshot from sync_preview), create (name, description, body, optional "
    "requirements and allowed_tools), update (id, expected_digest from info, "
    "fields to change), remove (id). Changes wait for the operator's approval. "
    "Installing or editing a skill grants it no tools, and the chat never "
    "imports scripts."
)


class _BadArguments(ValueError):
    pass


def _string(params: dict[str, Any], key: str, *, limit: int, required: bool) -> str:
    value = params.get(key)
    if value is None or value == "":
        if required:
            raise _BadArguments(f"'{key}' is required for this action.")
        return ""
    if not isinstance(value, str) or len(value) > limit:
        raise _BadArguments(f"'{key}' must be text of at most {limit} characters.")
    return value


def _optional_list(params: dict[str, Any], key: str) -> list[str] | None:
    value = params.get(key)
    if value is None:
        return None
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise _BadArguments(f"'{key}' must be a list of names.")
    return value


def _optional_object(params: dict[str, Any], key: str) -> dict[str, Any] | None:
    value = params.get(key)
    if value is None:
        return None
    if not isinstance(value, dict):
        raise _BadArguments(f"'{key}' must be an object.")
    return value


@ToolRegistry.register("skill_manage")
class SkillManageTool(BaseTool):
    """Manage skill packages from the operator's chat."""

    tool_id = "skill_manage"
    # Offered only to runs an operator session started.
    control_tool = True

    def __init__(
        self,
        service: SkillPackageService
        | Callable[[], SkillPackageService | None]
        | None = None,
    ) -> None:
        # A callable is the server's package service, bound once the app exists.
        self._service = service
        self._lock = threading.Lock()

    @property
    def service(self) -> SkillPackageService:
        with self._lock:
            if callable(self._service) and not isinstance(
                self._service, SkillPackageService
            ):
                bound = self._service()
                if bound is not None:
                    return bound
                self._service = None
            if self._service is None:
                from alp.core.config import load_config
                from alp.skills.packages import agent_store_assignments

                config = load_config()
                self._service = SkillPackageService.from_config(
                    config, assignments=agent_store_assignments(config)
                )
            return self._service

    @property
    def spec(self) -> ToolSpec:
        names = {"type": "array", "items": {"type": "string"}, "maxItems": 64}
        return ToolSpec(
            name="skill_manage",
            description=_DESCRIPTION,
            parameters={
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": list(ACTIONS)},
                    "id": {
                        "type": "string",
                        "maxLength": _MAX_ID,
                        "description": "Package ID, e.g. 'local:my-skill'.",
                    },
                    "query": {"type": "string", "maxLength": MAX_QUERY_CHARS},
                    "source": {
                        "type": "string",
                        "maxLength": 32,
                        "description": "Catalog source ID, e.g. 'hermes'.",
                    },
                    "name": {
                        "type": "string",
                        "maxLength": 64,
                        "description": "Lowercase letters, digits and hyphens.",
                    },
                    "category": {"type": "string", "maxLength": 256},
                    "description": {
                        "type": "string",
                        "maxLength": MAX_DESCRIPTION_CHARS,
                        "description": "One line saying when to use the skill.",
                    },
                    "body": {
                        "type": "string",
                        "description": "The skill's Markdown instructions.",
                    },
                    "requirements": {
                        "type": "object",
                        "description": (
                            "{'requires': {...}, 'optional': {...}}, each with "
                            "'mcp' ([{slot, tools}]), 'connectors' and 'tools'."
                        ),
                    },
                    "allowed_tools": {**names, "description": "Tools the skill uses."},
                    "expected_digest": {
                        "type": "string",
                        "maxLength": 80,
                        "description": (
                            "For update: the digest from info. For install: the "
                            "source_digest a search or preview showed."
                        ),
                    },
                    "snapshot": {
                        "type": "object",
                        "description": "The snapshot sync_preview returned.",
                    },
                },
                "required": ["action"],
                "additionalProperties": False,
            },
            category="skill",
            timeout_seconds=300.0,
        )

    def effect_for(self, params: dict[str, Any]) -> str:
        """Reading and validating are reads; every change is an admin action."""
        return "read" if params.get("action") in READ_ACTIONS else "admin"

    def _result(self, data: dict[str, Any], *, ok: bool) -> ToolResult:
        return ToolResult(
            tool_name="skill_manage",
            success=ok,
            content=json.dumps(data, ensure_ascii=False, default=str),
        )

    def _fail(self, message: str) -> ToolResult:
        return self._result(
            {"ok": False, "error": {"code": "invalid_argument", "message": message}},
            ok=False,
        )

    def execute(self, **params: Any) -> ToolResult:
        action = params.get("action")
        if not isinstance(action, str) or action not in _ACTION_ARGS:
            return self._fail(f"'action' must be one of: {', '.join(ACTIONS)}.")
        extra = sorted(set(params) - _ACTION_ARGS[action] - {"action"})
        if extra:
            return self._fail(f"The {action} action does not take: {', '.join(extra)}.")
        try:
            return getattr(self, f"_{action}")(params)
        except _BadArguments as exc:
            return self._fail(str(exc))

    # ── Reads ────────────────────────────────────────────────────

    def _list(self, params: dict[str, Any]) -> ToolResult:
        packages = self.service.list()
        rows = [
            {
                "id": package.id,
                "description": package.description[:200],
                "eligible": package.eligible,
                "problems": list(package.problems)[:3],
            }
            for package in packages[:_MAX_LISTED]
        ]
        return self._result(
            {"ok": True, "packages": rows, "truncated": len(packages) > _MAX_LISTED},
            ok=True,
        )

    def _info(self, params: dict[str, Any]) -> ToolResult:
        package_id = _string(params, "id", limit=_MAX_ID, required=True)
        result = self.service.info(package_id)
        data = result.to_json()
        if len(data["instructions"]) > _MAX_INSTRUCTIONS:
            data["instructions"] = data["instructions"][:_MAX_INSTRUCTIONS]
            data["instructions_truncated"] = True
        return self._result(data, ok=result.ok)

    def _search(self, params: dict[str, Any]) -> ToolResult:
        query = _string(params, "query", limit=MAX_QUERY_CHARS, required=False)
        source = _string(params, "source", limit=32, required=False) or None
        result = self.service.search_catalog(query, source)
        return self._result(result.to_json(), ok=result.ok)

    def _validate(self, params: dict[str, Any]) -> ToolResult:
        package_id = _string(params, "id", limit=_MAX_ID, required=False)
        if package_id:
            if set(params) - {"action", "id"}:
                raise _BadArguments("Validate either an id or a draft, not both.")
            result = self.service.validate(package_id)
        else:
            result = self.service.validate(self._draft(params))
        return self._result(result.to_json(), ok=result.valid)

    # ── Changes ──────────────────────────────────────────────────

    def _refresh(self, params: dict[str, Any]) -> ToolResult:
        source = _string(params, "source", limit=32, required=False) or None
        result = self.service.refresh(source)
        return self._result(result.to_json(), ok=result.ok)

    def _install(self, params: dict[str, Any]) -> ToolResult:
        source = _string(params, "source", limit=32, required=True)
        name = _string(params, "name", limit=64, required=True)
        category = _string(params, "category", limit=256, required=False) or None
        digest = _string(params, "expected_digest", limit=80, required=False) or None
        # Never scripts, never a dangerous-capability confirmation from chat.
        result = self.service.install(
            source, name, category=category, expected_digest=digest
        )
        return self._result(result.to_json(), ok=result.ok)

    def _sync_preview(self, params: dict[str, Any]) -> ToolResult:
        source = _string(params, "source", limit=32, required=True)
        result = self.service.preview_sync(source)
        return self._result(result.to_json(), ok=result.ok)

    def _sync_apply(self, params: dict[str, Any]) -> ToolResult:
        raw = _optional_object(params, "snapshot")
        if raw is None:
            raise _BadArguments(
                "'snapshot' is required: pass what sync_preview returned."
            )
        try:
            snapshot = SyncSnapshot.from_json(raw)
        except ValueError as exc:
            raise _BadArguments(f"Invalid snapshot: {exc}") from None
        result = self.service.apply_sync(snapshot)
        return self._result(result.to_json(), ok=result.ok)

    def _draft(self, params: dict[str, Any]) -> SkillDraft:
        return SkillDraft(
            name=_string(params, "name", limit=64, required=True),
            description=_string(
                params, "description", limit=MAX_DESCRIPTION_CHARS, required=True
            ),
            body=_string(params, "body", limit=1024 * 1024, required=False),
            requirements=_optional_object(params, "requirements"),
            allowed_tools=tuple(_optional_list(params, "allowed_tools") or ()),
        )

    def _create(self, params: dict[str, Any]) -> ToolResult:
        draft = self._draft(params)
        result = self.service.create_local(
            draft.name,
            draft.description,
            draft.body,
            requirements=draft.requirements,
            allowed_tools=draft.allowed_tools,
        )
        return self._result(result.to_json(), ok=result.ok)

    def _update(self, params: dict[str, Any]) -> ToolResult:
        package_id = _string(params, "id", limit=_MAX_ID, required=True)
        digest = _string(params, "expected_digest", limit=80, required=True)
        description = params.get("description")
        body = params.get("body")
        if description is not None:
            description = _string(
                params, "description", limit=MAX_DESCRIPTION_CHARS, required=True
            )
        if body is not None:
            body = _string(params, "body", limit=1024 * 1024, required=False)
        result = self.service.update_local(
            package_id,
            expected_digest=digest,
            description=description,
            body=body,
            requirements=_optional_object(params, "requirements"),
            allowed_tools=_optional_list(params, "allowed_tools"),
        )
        return self._result(result.to_json(), ok=result.ok)

    def _remove(self, params: dict[str, Any]) -> ToolResult:
        package_id = _string(params, "id", limit=_MAX_ID, required=True)
        result = self.service.remove(package_id)
        return self._result(result.to_json(), ok=result.ok)


__all__ = ["ACTIONS", "ADMIN_ACTIONS", "READ_ACTIONS", "SkillManageTool"]

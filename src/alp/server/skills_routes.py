"""``/v1/skills``: skill packages over HTTP.

Every route goes through :class:`alp.skills.packages.SkillPackageService`, the
same code as ``alp skill`` and the ``skill_manage`` chat tool. Reads, previews
and validation need only the API key; every change needs the operator session
(:func:`alp.server.operator.require_operator`). The web never imports a
package's scripts. A package's Markdown instructions are returned as plain
text; the server never renders them.

The service does blocking file and git work, so the routes are plain functions
that FastAPI runs in its thread pool.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from alp.server.operator import OperatorSession, require_operator
from alp.skills.packages import (
    MAX_BODY_BYTES,
    MAX_DESCRIPTION_CHARS,
    MAX_QUERY_CHARS,
    ErrorCode,
    SkillDraft,
    SkillError,
    SkillPackageService,
    SyncSnapshot,
)

router = APIRouter(prefix="/v1/skills", tags=["skills"])

_STATUS = {
    ErrorCode.NOT_FOUND.value: 404,
    ErrorCode.ALREADY_EXISTS.value: 409,
    ErrorCode.ASSIGNED.value: 409,
    ErrorCode.DIGEST_MISMATCH.value: 409,
    ErrorCode.PATH_CONFLICT.value: 409,
    ErrorCode.CHANGED.value: 409,
    ErrorCode.AMBIGUOUS.value: 409,
    # The request is valid but must be repeated with an explicit confirmation.
    ErrorCode.CONFIRMATION_REQUIRED.value: 409,
    ErrorCode.NOT_EDITABLE.value: 403,
    ErrorCode.NOT_REMOVABLE.value: 403,
    ErrorCode.SCRIPTS_NOT_ALLOWED.value: 403,
    ErrorCode.NEEDS_REFRESH.value: 409,
    ErrorCode.CATALOG_UNAVAILABLE.value: 503,
    ErrorCode.REFRESH_FAILED.value: 502,
    ErrorCode.ASSIGNMENTS_UNAVAILABLE.value: 503,
    ErrorCode.IO_ERROR.value: 500,
}


# ── Service ──────────────────────────────────────────────────────


def _assignments(app_state: Any):
    manager = getattr(app_state, "agent_manager", None)
    lister = getattr(manager, "list_skill_assignments", None)
    if not callable(lister):
        return None

    def assignments(package_id: str) -> list[dict[str, Any]]:
        return [
            {"id": item["agent_id"], "name": item["agent_name"]}
            for item in lister(skill_id=package_id)
        ]

    return assignments


def _config(app_state: Any) -> Any:
    config = getattr(app_state, "config", None)
    if config is None:
        from alp.core.config import load_config

        config = load_config()
    return config


_UNSET = object()


def get_service(request: Request) -> SkillPackageService:
    """The app's service, built from its configuration on first use."""
    state = request.app.state
    service = getattr(state, "skill_packages", None)
    current = getattr(state, "config", None)
    built_from = getattr(state, "skill_packages_config", _UNSET)
    # Rebuild a service this module built once the settings are reloaded; a
    # service someone else put on app.state is kept as it is.
    if service is None or (built_from is not _UNSET and built_from is not current):
        service = SkillPackageService.from_config(
            _config(state), assignments=_assignments(state)
        )
        state.skill_packages = service
        state.skill_packages_config = current
    return service


def operator_session(request: Request) -> OperatorSession:
    """Dependency: the request carries a valid operator session."""
    return require_operator(request)


def _raise(error: SkillError | None, default: int = 400) -> None:
    if error is None:
        return
    raise HTTPException(
        status_code=_STATUS.get(error.code, default), detail=error.to_json()
    )


# ── Models ───────────────────────────────────────────────────────


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RequirementSetModel(BaseModel):
    mcp: list[dict[str, Any]] = Field(default_factory=list)
    connectors: list[str] = Field(default_factory=list)
    tools: list[str] = Field(default_factory=list)


class RequirementsModel(BaseModel):
    requires: RequirementSetModel = Field(default_factory=RequirementSetModel)
    optional: RequirementSetModel = Field(default_factory=RequirementSetModel)


class SkillErrorModel(BaseModel):
    code: str
    message: str
    details: dict[str, Any] = Field(default_factory=dict)


class SkillPackageModel(BaseModel):
    id: str
    kind: str
    name: str
    source: str
    path: str
    description: str
    version: str
    author: str
    tags: list[str]
    allowed_tools: list[str]
    required_capabilities: list[str]
    has_steps: bool
    model_invocable: bool
    requirements: RequirementsModel
    problems: list[str]
    eligible: bool
    provenance: dict[str, Any]
    digest: str
    has_scripts: bool
    editable: bool
    removable: bool


class SkippedSkillModel(BaseModel):
    package_id: str
    reason: str


class SkillListResponse(BaseModel):
    skills: list[SkillPackageModel]
    # The packages [skills].active gives the chat, before toolkit checks.
    active: list[str]
    skipped: list[SkippedSkillModel]
    active_setting: str
    enabled: bool


class PackageFileModel(BaseModel):
    path: str
    size: int


class AgentRefModel(BaseModel):
    id: str
    name: str


class SkillInfoResponse(BaseModel):
    package: SkillPackageModel
    # Markdown as plain text; clients must not render it as trusted HTML.
    instructions: str
    files: list[PackageFileModel]
    agents: list[AgentRefModel]


class CatalogEntryModel(BaseModel):
    source: str
    name: str
    category: str
    description: str
    commit: str
    package_id: str
    installable: bool
    installed: bool


class SourceStatusModel(BaseModel):
    source: str
    kind: str
    skills: int
    commit: str
    needs_refresh: bool
    error: SkillErrorModel | None = None


class CatalogSearchResponse(BaseModel):
    query: str
    entries: list[CatalogEntryModel]
    sources: list[SourceStatusModel]
    needs_refresh: bool
    truncated: bool


class SourceModel(BaseModel):
    id: str
    kind: str
    url: str
    filter: dict[str, Any]


class SourcesResponse(BaseModel):
    sources: list[SourceModel]
    problems: list[str]


class RefreshRequest(_Strict):
    source: str | None = Field(default=None, max_length=32)


class RefreshOutcomeModel(BaseModel):
    source: str
    status: str
    cache_usable: bool
    skills: int
    commit: str
    message: str
    error: SkillErrorModel | None = None


class RefreshResponse(BaseModel):
    ok: bool
    outcomes: list[RefreshOutcomeModel]


class InstallPreviewRequest(_Strict):
    source: str = Field(min_length=1, max_length=32)
    name: str = Field(min_length=1, max_length=64)
    category: str | None = Field(default=None, max_length=256)


class InstallPreviewResponse(BaseModel):
    source: str
    name: str
    package_id: str
    category: str
    description: str
    commit: str
    source_digest: str
    action: str
    installed_digest: str
    requirements: RequirementsModel
    required_capabilities: list[str]
    dangerous_capabilities: list[str]
    has_scripts: bool
    files: list[PackageFileModel]
    total_bytes: int
    problems: list[str]


class InstallRequest(InstallPreviewRequest):
    # The source_digest of the preview the operator approved.
    expected_digest: str | None = Field(default=None, max_length=80)
    confirm_dangerous: bool = False
    replace: bool = False


class InstallResponse(BaseModel):
    action: str
    package_id: str
    package: SkillPackageModel | None
    scripts_imported: bool
    translated_tools: list[str]
    untranslated_tools: list[str]
    warnings: list[str]


class SyncPreviewRequest(_Strict):
    source: str = Field(min_length=1, max_length=32)


class SyncItemModel(_Strict):
    name: str = Field(max_length=128)
    status: str = Field(max_length=16)
    category: str = Field(default="", max_length=256)
    source_digest: str = Field(default="", max_length=80)
    installed_digest: str = Field(default="", max_length=80)
    reason: str = Field(default="", max_length=500)


class SyncSnapshotModel(_Strict):
    source: str = Field(max_length=32)
    commit: str = Field(default="", max_length=64)
    items: list[SyncItemModel] = Field(default_factory=list, max_length=5000)
    counts: dict[str, int] | None = None


class SyncPreviewResponse(BaseModel):
    snapshot: SyncSnapshotModel
    warnings: list[str]


class SyncApplyRequest(_Strict):
    snapshot: SyncSnapshotModel
    confirm_dangerous: bool = False


class SyncOutcomeModel(BaseModel):
    name: str
    package_id: str
    status: str
    error: SkillErrorModel | None = None


class SyncApplyResponse(BaseModel):
    ok: bool
    source: str
    commit: str
    outcomes: list[SyncOutcomeModel]


class DraftModel(_Strict):
    name: str = Field(min_length=1, max_length=64)
    description: str = Field(min_length=1, max_length=MAX_DESCRIPTION_CHARS)
    body: str = Field(default="", max_length=MAX_BODY_BYTES)
    requirements: dict[str, Any] | None = None
    allowed_tools: list[str] = Field(default_factory=list, max_length=64)
    required_capabilities: list[str] = Field(default_factory=list, max_length=16)


class CreateLocalRequest(DraftModel):
    confirm_dangerous: bool = False


class UpdateLocalRequest(_Strict):
    # The digest the client read; the edit is refused if the package changed.
    expected_digest: str = Field(min_length=1, max_length=80)
    description: str | None = Field(default=None, max_length=MAX_DESCRIPTION_CHARS)
    body: str | None = Field(default=None, max_length=MAX_BODY_BYTES)
    requirements: dict[str, Any] | None = None
    allowed_tools: list[str] | None = Field(default=None, max_length=64)
    required_capabilities: list[str] | None = Field(default=None, max_length=16)
    confirm_dangerous: bool = False


class MutationResponse(BaseModel):
    action: str
    package_id: str
    package: SkillPackageModel | None
    warnings: list[str]


class ValidateRequest(_Strict):
    id: str | None = Field(default=None, max_length=128)
    draft: DraftModel | None = None


class ValidationResponse(BaseModel):
    valid: bool
    package_id: str
    name: str
    problems: list[str]
    warnings: list[str]
    requirements: RequirementsModel
    dangerous_capabilities: list[str]
    digest: str


# ── Reads ────────────────────────────────────────────────────────


@router.get("", response_model=SkillListResponse)
def list_skills(request: Request) -> dict[str, Any]:
    """Every installed package and the chat's ``[skills].active`` selection."""
    service = get_service(request)
    config = _config(request.app.state)
    skills = getattr(config, "skills", None)
    active = str(getattr(skills, "active", "") or "")
    selection = service.select_active(active)
    return {
        "skills": [package.to_json() for package in service.list()],
        "active": list(selection.ids),
        "skipped": [item.to_json() for item in selection.skipped],
        "active_setting": active,
        "enabled": bool(getattr(skills, "enabled", True)),
    }


@router.get("/sources", response_model=SourcesResponse)
def list_sources(request: Request) -> dict[str, Any]:
    """The configured catalog sources and their IDs."""
    service = get_service(request)
    return {"sources": service.sources(), "problems": list(service.source_problems)}


@router.get("/catalog", response_model=CatalogSearchResponse)
def search_catalog(
    request: Request,
    query: str = Query(default="", max_length=MAX_QUERY_CHARS),
    source: str | None = Query(default=None, max_length=32),
) -> dict[str, Any]:
    """Search the cached catalogs. Never downloads; see ``needs_refresh``."""
    result = get_service(request).search_catalog(query, source)
    _raise(result.error)
    return result.to_json()


@router.post("/validate", response_model=ValidationResponse)
def validate_skill(body: ValidateRequest, request: Request) -> dict[str, Any]:
    """Dry run for an installed package (``id``) or a ``draft``."""
    if (body.id is None) == (body.draft is None):
        raise HTTPException(
            status_code=422, detail="Send exactly one of 'id' or 'draft'."
        )
    service = get_service(request)
    if body.id is not None:
        result = service.validate(body.id)
        _raise(result.error)
    else:
        draft = body.draft
        assert draft is not None
        result = service.validate(
            SkillDraft(
                name=draft.name,
                description=draft.description,
                body=draft.body,
                requirements=draft.requirements,
                allowed_tools=tuple(draft.allowed_tools),
                required_capabilities=tuple(draft.required_capabilities),
            )
        )
    return result.to_json()


@router.post("/install/preview", response_model=InstallPreviewResponse)
def preview_install(body: InstallPreviewRequest, request: Request) -> dict[str, Any]:
    """What installing a catalog skill would do. Uses the cached catalog."""
    result = get_service(request).preview_install(
        body.source, body.name, category=body.category
    )
    _raise(result.error)
    return result.to_json()


@router.post("/sync/preview", response_model=SyncPreviewResponse)
def preview_sync(body: SyncPreviewRequest, request: Request) -> dict[str, Any]:
    """Plan a sync: added, updated and unchanged packages, pinned by digest."""
    result = get_service(request).preview_sync(body.source)
    _raise(result.error)
    return result.to_json()


# ── Changes (operator session) ───────────────────────────────────


@router.post("/catalog/refresh", response_model=RefreshResponse)
def refresh_catalog(
    body: RefreshRequest, request: Request, _session=Depends(operator_session)
) -> dict[str, Any]:
    """Download the catalog of one or every configured source."""
    result = get_service(request).refresh(body.source)
    _raise(result.error)
    return result.to_json()


@router.post("/install", response_model=InstallResponse)
def install_skill(
    body: InstallRequest, request: Request, _session=Depends(operator_session)
) -> dict[str, Any]:
    """Install a catalog skill, without its scripts."""
    result = get_service(request).install(
        body.source,
        body.name,
        category=body.category,
        confirm_dangerous=body.confirm_dangerous,
        replace=body.replace,
        expected_digest=body.expected_digest,
    )
    _raise(result.error)
    return result.to_json()


@router.post("/sync/apply", response_model=SyncApplyResponse)
def apply_sync(
    body: SyncApplyRequest, request: Request, _session=Depends(operator_session)
) -> dict[str, Any]:
    """Apply a previewed snapshot; per-package outcomes, scripts never."""
    try:
        snapshot = SyncSnapshot.from_json(body.snapshot.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    result = get_service(request).apply_sync(
        snapshot, confirm_dangerous=body.confirm_dangerous
    )
    _raise(result.error)
    return result.to_json()


@router.post("/local", response_model=MutationResponse, status_code=201)
def create_local_skill(
    body: CreateLocalRequest, request: Request, _session=Depends(operator_session)
) -> dict[str, Any]:
    """Write a new ``local:<name>`` package."""
    result = get_service(request).create_local(
        body.name,
        body.description,
        body.body,
        requirements=body.requirements,
        allowed_tools=body.allowed_tools,
        required_capabilities=body.required_capabilities,
        confirm_dangerous=body.confirm_dangerous,
    )
    _raise(result.error)
    return result.to_json()


@router.get("/{skill_id:path}", response_model=SkillInfoResponse)
def get_skill(skill_id: str, request: Request) -> dict[str, Any]:
    """One package with its instructions (plain text), files and agents."""
    result = get_service(request).info(skill_id)
    _raise(result.error)
    return result.to_json()


@router.put("/{skill_id:path}", response_model=MutationResponse)
def update_local_skill(
    skill_id: str,
    body: UpdateLocalRequest,
    request: Request,
    _session=Depends(operator_session),
) -> dict[str, Any]:
    """Edit a local package; refused if it changed since ``expected_digest``."""
    result = get_service(request).update_local(
        skill_id,
        expected_digest=body.expected_digest,
        description=body.description,
        body=body.body,
        requirements=body.requirements,
        allowed_tools=body.allowed_tools,
        required_capabilities=body.required_capabilities,
        confirm_dangerous=body.confirm_dangerous,
    )
    _raise(result.error)
    return result.to_json()


@router.delete("/{skill_id:path}", response_model=MutationResponse)
def remove_skill(
    skill_id: str, request: Request, _session=Depends(operator_session)
) -> dict[str, Any]:
    """Remove a local or imported package no agent is assigned."""
    result = get_service(request).remove(skill_id)
    _raise(result.error)
    return result.to_json()


__all__ = ["get_service", "router"]

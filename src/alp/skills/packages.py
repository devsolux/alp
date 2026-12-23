"""Skill packages: list, install, author, sync and remove skills.

:class:`SkillPackageService` is the one implementation behind the
``/v1/skills`` routes, the ``alp skill`` CLI and the ``skill_manage`` chat
tool. Every package has a stable ID (:mod:`alp.skills.requirements`):

* ``builtin:<name>``: a ``<name>.toml`` shipped in ``alp/skills/data``.
* ``workspace:<name>``: ``./skills/<name>/`` of the current project.
* ``local:<name>``: ``<skills_dir>/local/<name>/``, written by the operator.
* ``imported:<source>/<name>``: ``<skills_dir>/<source>/<name>/``, installed
  from a configured catalog source, with an install record (``.source``).

Kinds never shadow each other and :meth:`SkillPackageService.get` resolves by
ID only. Files placed directly in ``skills_dir`` are not packages.

Writes are staged next to their target, flushed to disk and then renamed into
place, so a reader sees either the old package or the new one, never a half
written one. Leftover staging directories from an interrupted write are
cleaned up (and an interrupted replacement rolled back) the next time the
service opens the directory. Installing or editing a package grants no tools:
what a skill may use is decided by the agent's toolkit and the security policy.

Catalog search and previews read the local catalog cache only. Only
:meth:`SkillPackageService.refresh` talks to the network.
"""

from __future__ import annotations

import copy
import dataclasses
import hashlib
import logging
import os
import re
import secrets
import shutil
import stat
import tempfile
import threading
import tomllib
from collections.abc import Callable, Iterable, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from importlib import resources
from importlib.resources.abc import Traversable
from pathlib import Path
from typing import TYPE_CHECKING, Any

import tomlkit
import yaml

from alp.core.file_lock import cross_process_lock
from alp.skills.requirements import (
    STATE_UNAVAILABLE,
    RequirementsError,
    SkillKind,
    SkillRequirements,
    ToolkitView,
    check_requirements,
    is_skill_name,
    parse_requirements,
    parse_skill_id,
    requirements_of,
    skill_id,
    toolkit_view,
)
from alp.skills.security import (
    IGNORED_FILES,
    KNOWN_CAPABILITIES,
    TrustTier,
    has_dangerous_capabilities,
    unknown_capabilities,
)
from alp.skills.types import SkillManifest

if TYPE_CHECKING:
    from alp.core.events import EventBus
    from alp.skills.manager import SkillManager
    from alp.skills.sources.base import ResolvedSkill, SourceResolver
    from alp.tools._stubs import BaseTool

logger = logging.getLogger(__name__)

# ── Limits and layout ─────────────────────────────────────────────

MAX_FILE_BYTES = 1024 * 1024
MAX_PACKAGE_BYTES = 5 * 1024 * 1024
MAX_PACKAGE_FILES = 256
MAX_TREE_DEPTH = 8
MAX_DESCRIPTION_CHARS = 1024
MAX_BODY_BYTES = MAX_FILE_BYTES - 64 * 1024
MAX_STEPS = 32
MAX_ALLOWED_TOOLS = 64
MAX_CAPABILITIES = 16
MAX_ARGUMENT_TEMPLATE_CHARS = 8 * 1024
MAX_PROVENANCE_BYTES = 64 * 1024
MAX_SEARCH_RESULTS = 200
MAX_QUERY_CHARS = 200
MAX_SNAPSHOT_ITEMS = 5000

PROVENANCE_FILE = ".source"
LOCAL_AREA = "local"
# Directory names under skills_dir that are never an import source.
RESERVED_SOURCES = frozenset({LOCAL_AREA})
# Upstream subdirectories copied on install; ``scripts`` only on request.
COPIED_SUBDIRS = ("references", "assets", "templates")
SCRIPTS_DIR = "scripts"

_LOCK_FILE = ".lock"
_STAGING_PREFIX = ".staging-"
_OLD_PREFIX = ".old-"
_REMOVING_PREFIX = ".removing-"
_LEFTOVER_PREFIXES = (_STAGING_PREFIX, _OLD_PREFIX, _REMOVING_PREFIX)
_DEFINITION_FILES = ("SKILL.md", "skill.toml")
_UPSTREAM_DEFINITIONS = ("SKILL.md", "skill.md")
_DEFAULT_VERSION = "0.1.0"

_SOURCE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
_ALLOWED_TOOL_RE = re.compile(r"^[^\s\x00-\x1f\x7f]{1,128}$")
_STEP_TOOL_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
_OUTPUT_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
_DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
_COMMIT_RE = re.compile(r"^[0-9A-Za-z._-]{0,64}$")
_CATEGORY_RE = re.compile(r"^[A-Za-z0-9._/@ -]{0,256}$")
_STEP_KEYS = ("tool_name", "skill_name", "arguments_template", "output_key")
_CREDENTIALS_RE = re.compile(r"(://)[^/@\s]+@")

SOURCE_KINDS = ("hermes", "openclaw", "github")


class ErrorCode(StrEnum):
    INVALID_ARGUMENT = "invalid_argument"
    INVALID_ID = "invalid_id"
    INVALID_NAME = "invalid_name"
    NOT_FOUND = "not_found"
    ALREADY_EXISTS = "already_exists"
    NOT_EDITABLE = "not_editable"
    NOT_REMOVABLE = "not_removable"
    ASSIGNED = "assigned"
    ASSIGNMENTS_UNAVAILABLE = "assignments_unavailable"
    DIGEST_MISMATCH = "digest_mismatch"
    PATH_CONFLICT = "path_conflict"
    INVALID_PACKAGE = "invalid_package"
    INVALID_REQUIREMENTS = "invalid_requirements"
    UNKNOWN_CAPABILITIES = "unknown_capabilities"
    CONFIRMATION_REQUIRED = "confirmation_required"
    SCRIPTS_NOT_ALLOWED = "scripts_not_allowed"
    NO_SOURCES = "no_sources"
    UNKNOWN_SOURCE = "unknown_source"
    NEEDS_REFRESH = "needs_refresh"
    AMBIGUOUS = "ambiguous"
    CHANGED = "changed"
    CATALOG_UNAVAILABLE = "catalog_unavailable"
    REFRESH_FAILED = "refresh_failed"
    IO_ERROR = "io_error"


# ── Results ───────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class SkillError:
    """Why an operation was refused or failed."""

    code: str
    message: str
    details: Mapping[str, Any] = field(default_factory=dict)

    def to_json(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "message": self.message,
            "details": dict(self.details),
        }


class _Refused(Exception):
    def __init__(self, error: SkillError) -> None:
        super().__init__(error.message)
        self.error = error


def _refuse(code: ErrorCode, message: str, **details: Any) -> _Refused:
    return _Refused(SkillError(code.value, message, details))


def _error_json(error: SkillError | None) -> dict[str, Any] | None:
    return error.to_json() if error is not None else None


@dataclass(frozen=True, slots=True)
class SkillPackage:
    """One installed skill package. ``problems`` non-empty: not eligible."""

    id: str
    kind: SkillKind
    name: str
    source: str
    path: str
    manifest: SkillManifest | None
    requirements: SkillRequirements
    problems: tuple[str, ...]
    provenance: dict[str, Any]
    digest: str
    has_scripts: bool

    @property
    def eligible(self) -> bool:
        return self.manifest is not None and not self.problems

    @property
    def description(self) -> str:
        return self.manifest.description if self.manifest is not None else ""

    def to_json(self) -> dict[str, Any]:
        manifest = self.manifest
        return {
            "id": self.id,
            "kind": self.kind.value,
            "name": self.name,
            "source": self.source,
            "path": self.path,
            "description": self.description,
            "version": manifest.version if manifest else "",
            "author": manifest.author if manifest else "",
            "tags": [str(tag) for tag in manifest.tags] if manifest else [],
            "allowed_tools": list(manifest.allowed_tools) if manifest else [],
            "required_capabilities": (
                [str(cap) for cap in manifest.required_capabilities] if manifest else []
            ),
            "has_steps": bool(manifest and manifest.steps),
            "model_invocable": bool(manifest and not manifest.disable_model_invocation),
            "requirements": self.requirements.to_json(),
            "problems": list(self.problems),
            "eligible": self.eligible,
            "provenance": dict(self.provenance),
            "digest": self.digest,
            "has_scripts": self.has_scripts,
            "editable": self.kind is SkillKind.LOCAL,
            "removable": self.kind in (SkillKind.LOCAL, SkillKind.IMPORTED),
        }


@dataclass(frozen=True, slots=True)
class SkillDraft:
    """The fields of a local package, for creating, editing or validating."""

    name: str
    description: str
    body: str = ""
    requirements: Mapping[str, Any] | None = None
    allowed_tools: tuple[str, ...] = ()
    required_capabilities: tuple[str, ...] = ()
    steps: tuple[Mapping[str, Any], ...] = ()
    version: str = _DEFAULT_VERSION
    author: str = ""
    tags: tuple[str, ...] = ()
    depends: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class PackageFile:
    path: str
    size: int

    def to_json(self) -> dict[str, Any]:
        return {"path": self.path, "size": self.size}


@dataclass(frozen=True, slots=True)
class InfoResult:
    package: SkillPackage | None = None
    # The Markdown instructions as plain text. Never rendered by ALP's backend.
    instructions: str = ""
    files: tuple[PackageFile, ...] = ()
    agents: tuple[dict[str, Any], ...] = ()
    error: SkillError | None = None

    @property
    def ok(self) -> bool:
        return self.error is None

    def to_json(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "package": self.package.to_json() if self.package else None,
            "instructions": self.instructions,
            "files": [item.to_json() for item in self.files],
            "agents": [dict(agent) for agent in self.agents],
            "error": _error_json(self.error),
        }


@dataclass(frozen=True, slots=True)
class MutationResult:
    """Result of creating, editing or removing a package."""

    action: str
    package_id: str = ""
    package: SkillPackage | None = None
    warnings: tuple[str, ...] = ()
    agents: tuple[dict[str, Any], ...] = ()
    error: SkillError | None = None

    @property
    def ok(self) -> bool:
        return self.error is None

    def to_json(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "action": self.action,
            "package_id": self.package_id,
            "package": self.package.to_json() if self.package else None,
            "warnings": list(self.warnings),
            "agents": [dict(agent) for agent in self.agents],
            "error": _error_json(self.error),
        }


@dataclass(frozen=True, slots=True)
class CatalogEntry:
    source: str
    name: str
    category: str
    description: str
    commit: str
    package_id: str
    installable: bool
    installed: bool

    def to_json(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "name": self.name,
            "category": self.category,
            "description": self.description,
            "commit": self.commit,
            "package_id": self.package_id,
            "installable": self.installable,
            "installed": self.installed,
        }


@dataclass(frozen=True, slots=True)
class SourceStatus:
    """State of one source's cached catalog."""

    source: str
    kind: str
    skills: int = 0
    commit: str = ""
    needs_refresh: bool = False
    error: SkillError | None = None

    def to_json(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "kind": self.kind,
            "skills": self.skills,
            "commit": self.commit,
            "needs_refresh": self.needs_refresh,
            "error": _error_json(self.error),
        }


@dataclass(frozen=True, slots=True)
class SearchResult:
    query: str
    entries: tuple[CatalogEntry, ...] = ()
    sources: tuple[SourceStatus, ...] = ()
    truncated: bool = False
    error: SkillError | None = None

    @property
    def ok(self) -> bool:
        return self.error is None

    @property
    def needs_refresh(self) -> bool:
        return any(status.needs_refresh for status in self.sources)

    def to_json(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "query": self.query,
            "entries": [entry.to_json() for entry in self.entries],
            "sources": [status.to_json() for status in self.sources],
            "needs_refresh": self.needs_refresh,
            "truncated": self.truncated,
            "error": _error_json(self.error),
        }


REFRESHED = "refreshed"
STALE = "stale"
FAILED = "failed"


@dataclass(frozen=True, slots=True)
class RefreshOutcome:
    """Outcome of refreshing one source.

    ``status`` is ``refreshed``, ``stale`` (the refresh failed but the cached
    catalog is still there) or ``failed``. ``cache_usable`` says whether
    search and install can still use the cached catalog.
    """

    source: str
    status: str
    cache_usable: bool
    skills: int = 0
    commit: str = ""
    message: str = ""
    error: SkillError | None = None

    def to_json(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "status": self.status,
            "cache_usable": self.cache_usable,
            "skills": self.skills,
            "commit": self.commit,
            "message": self.message,
            "error": _error_json(self.error),
        }


@dataclass(frozen=True, slots=True)
class RefreshResult:
    outcomes: tuple[RefreshOutcome, ...] = ()
    error: SkillError | None = None

    @property
    def ok(self) -> bool:
        return self.error is None and all(
            outcome.status == REFRESHED for outcome in self.outcomes
        )

    def to_json(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "outcomes": [outcome.to_json() for outcome in self.outcomes],
            "error": _error_json(self.error),
        }


@dataclass(frozen=True, slots=True)
class InstallPreview:
    """What installing a catalog skill would do. Reads the local cache only."""

    source: str
    name: str
    package_id: str = ""
    category: str = ""
    description: str = ""
    commit: str = ""
    source_digest: str = ""
    # "install", "update" or "unchanged".
    action: str = ""
    installed_digest: str = ""
    requirements: SkillRequirements = field(default_factory=SkillRequirements)
    required_capabilities: tuple[str, ...] = ()
    dangerous_capabilities: tuple[str, ...] = ()
    has_scripts: bool = False
    files: tuple[PackageFile, ...] = ()
    total_bytes: int = 0
    problems: tuple[str, ...] = ()
    error: SkillError | None = None

    @property
    def ok(self) -> bool:
        return self.error is None

    def to_json(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "source": self.source,
            "name": self.name,
            "package_id": self.package_id,
            "category": self.category,
            "description": self.description,
            "commit": self.commit,
            "source_digest": self.source_digest,
            "action": self.action,
            "installed_digest": self.installed_digest,
            "requirements": self.requirements.to_json(),
            "required_capabilities": list(self.required_capabilities),
            "dangerous_capabilities": list(self.dangerous_capabilities),
            "has_scripts": self.has_scripts,
            "files": [item.to_json() for item in self.files],
            "total_bytes": self.total_bytes,
            "problems": list(self.problems),
            "error": _error_json(self.error),
        }


@dataclass(frozen=True, slots=True)
class InstallResult:
    # "installed" or "updated".
    action: str = ""
    package_id: str = ""
    package: SkillPackage | None = None
    scripts_imported: bool = False
    translated_tools: tuple[str, ...] = ()
    untranslated_tools: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    error: SkillError | None = None

    @property
    def ok(self) -> bool:
        return self.error is None

    def to_json(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "action": self.action,
            "package_id": self.package_id,
            "package": self.package.to_json() if self.package else None,
            "scripts_imported": self.scripts_imported,
            "translated_tools": list(self.translated_tools),
            "untranslated_tools": list(self.untranslated_tools),
            "warnings": list(self.warnings),
            "error": _error_json(self.error),
        }


SYNC_ADDED = "added"
SYNC_UPDATED = "updated"
SYNC_UNCHANGED = "unchanged"
SYNC_INVALID = "invalid"
_SYNC_STATUSES = (SYNC_ADDED, SYNC_UPDATED, SYNC_UNCHANGED, SYNC_INVALID)


@dataclass(frozen=True, slots=True)
class SyncItem:
    name: str
    status: str
    category: str = ""
    source_digest: str = ""
    installed_digest: str = ""
    reason: str = ""

    def to_json(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "status": self.status,
            "category": self.category,
            "source_digest": self.source_digest,
            "installed_digest": self.installed_digest,
            "reason": self.reason,
        }


@dataclass(frozen=True, slots=True)
class SyncSnapshot:
    """A pinned sync plan: the source commit and the digest of every package.

    :meth:`SkillPackageService.apply_sync` applies exactly this snapshot and
    refuses packages whose upstream or installed files changed since.
    """

    source: str
    commit: str
    items: tuple[SyncItem, ...] = ()

    def counts(self) -> dict[str, int]:
        counts = dict.fromkeys(_SYNC_STATUSES, 0)
        for item in self.items:
            counts[item.status] += 1
        return counts

    def to_json(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "commit": self.commit,
            "items": [item.to_json() for item in self.items],
            "counts": self.counts(),
        }

    @classmethod
    def from_json(cls, data: object) -> SyncSnapshot:
        """Parse a snapshot sent back by a client. Raises ``ValueError``."""
        if not isinstance(data, Mapping):
            raise ValueError("A sync snapshot is an object")
        source = data.get("source")
        commit = data.get("commit", "")
        raw_items = data.get("items")
        if not isinstance(source, str) or not _SOURCE_ID_RE.match(source):
            raise ValueError("The snapshot's source is not a valid source ID")
        if not isinstance(commit, str) or not _COMMIT_RE.match(commit):
            raise ValueError("The snapshot's commit is not valid")
        if not isinstance(raw_items, list) or len(raw_items) > MAX_SNAPSHOT_ITEMS:
            raise ValueError("The snapshot's items must be a list")
        items: list[SyncItem] = []
        seen: set[str] = set()
        for raw in raw_items:
            if not isinstance(raw, Mapping):
                raise ValueError("Each snapshot item is an object")
            name = raw.get("name")
            status = raw.get("status")
            category = raw.get("category", "")
            source_digest = raw.get("source_digest", "")
            installed_digest = raw.get("installed_digest", "")
            reason = raw.get("reason", "")
            if not isinstance(name, str) or len(name) > 128 or name in seen:
                raise ValueError("Each snapshot item needs a unique name")
            if status not in _SYNC_STATUSES:
                raise ValueError(f"Unknown snapshot status {status!r}")
            if not isinstance(category, str) or not _CATEGORY_RE.match(category):
                raise ValueError(f"Invalid category for {name!r}")
            for digest in (source_digest, installed_digest):
                if not isinstance(digest, str) or (
                    digest and not _DIGEST_RE.match(digest)
                ):
                    raise ValueError(f"Invalid digest for {name!r}")
            if status in (SYNC_ADDED, SYNC_UPDATED) and not source_digest:
                raise ValueError(f"{name!r} has no source digest")
            if status == SYNC_UPDATED and not installed_digest:
                raise ValueError(f"{name!r} has no installed digest")
            if not isinstance(reason, str):
                raise ValueError(f"Invalid reason for {name!r}")
            seen.add(name)
            items.append(
                SyncItem(
                    name=name,
                    status=status,
                    category=category,
                    source_digest=source_digest,
                    installed_digest=installed_digest,
                    reason=reason[:500],
                )
            )
        return cls(source=source, commit=commit, items=tuple(items))


@dataclass(frozen=True, slots=True)
class SyncPreview:
    snapshot: SyncSnapshot | None = None
    warnings: tuple[str, ...] = ()
    error: SkillError | None = None

    @property
    def ok(self) -> bool:
        return self.error is None

    def to_json(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "snapshot": self.snapshot.to_json() if self.snapshot else None,
            "warnings": list(self.warnings),
            "error": _error_json(self.error),
        }


@dataclass(frozen=True, slots=True)
class SyncOutcome:
    name: str
    package_id: str
    # "installed", "updated", "unchanged", "skipped" or "failed".
    status: str
    error: SkillError | None = None

    def to_json(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "package_id": self.package_id,
            "status": self.status,
            "error": _error_json(self.error),
        }


@dataclass(frozen=True, slots=True)
class SyncResult:
    source: str
    commit: str = ""
    outcomes: tuple[SyncOutcome, ...] = ()
    error: SkillError | None = None

    @property
    def ok(self) -> bool:
        return self.error is None and all(
            outcome.status != "failed" for outcome in self.outcomes
        )

    def to_json(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "source": self.source,
            "commit": self.commit,
            "outcomes": [outcome.to_json() for outcome in self.outcomes],
            "error": _error_json(self.error),
        }


@dataclass(frozen=True, slots=True)
class ValidationResult:
    """A dry run: whether a package or draft would load and be eligible."""

    valid: bool
    package_id: str = ""
    name: str = ""
    problems: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    requirements: SkillRequirements = field(default_factory=SkillRequirements)
    dangerous_capabilities: tuple[str, ...] = ()
    digest: str = ""
    error: SkillError | None = None

    def to_json(self) -> dict[str, Any]:
        return {
            "valid": self.valid,
            "package_id": self.package_id,
            "name": self.name,
            "problems": list(self.problems),
            "warnings": list(self.warnings),
            "requirements": self.requirements.to_json(),
            "dangerous_capabilities": list(self.dangerous_capabilities),
            "digest": self.digest,
            "error": _error_json(self.error),
        }


@dataclass(frozen=True, slots=True)
class SkippedSkill:
    package_id: str
    reason: str

    def to_json(self) -> dict[str, Any]:
        return {"package_id": self.package_id, "reason": self.reason}


@dataclass(frozen=True, slots=True)
class SkillSelection:
    """The packages ``[skills].active`` selects, and those it had to skip."""

    packages: tuple[SkillPackage, ...] = ()
    skipped: tuple[SkippedSkill, ...] = ()

    @property
    def ids(self) -> tuple[str, ...]:
        return tuple(package.id for package in self.packages)

    def to_json(self) -> dict[str, Any]:
        return {
            "packages": list(self.ids),
            "skipped": [item.to_json() for item in self.skipped],
        }


# ── File helpers ──────────────────────────────────────────────────


class _TreeError(Exception):
    pass


@dataclass(frozen=True, slots=True)
class _File:
    rel: str
    path: Path
    size: int


class _Budget:
    def __init__(self) -> None:
        self.files = 0
        self.bytes = 0

    def add(self, rel: str, size: int) -> None:
        if size > MAX_FILE_BYTES:
            raise _TreeError(f"{rel} is larger than {MAX_FILE_BYTES // 1024} KiB")
        self.files += 1
        self.bytes += size
        if self.files > MAX_PACKAGE_FILES:
            raise _TreeError(f"The package has more than {MAX_PACKAGE_FILES} files")
        if self.bytes > MAX_PACKAGE_BYTES:
            raise _TreeError(
                f"The package is larger than {MAX_PACKAGE_BYTES // (1024 * 1024)} MiB"
            )


def _walk(
    directory: Path,
    prefix: str,
    depth: int,
    budget: _Budget,
    out: list[_File],
    skip: frozenset[str] = frozenset(),
) -> None:
    if depth > MAX_TREE_DEPTH:
        raise _TreeError(f"{prefix or '.'} is nested too deeply")
    try:
        with os.scandir(directory) as it:
            entries = sorted(it, key=lambda entry: entry.name)
    except OSError as exc:
        raise _TreeError(f"Cannot read {prefix or '.'}: {exc.strerror}") from None
    for entry in entries:
        if depth == 0 and entry.name in skip:
            continue
        rel = f"{prefix}{entry.name}"
        st = entry.stat(follow_symlinks=False)
        if stat.S_ISLNK(st.st_mode):
            raise _TreeError(f"{rel} is a symbolic link")
        if stat.S_ISDIR(st.st_mode):
            _walk(Path(entry.path), f"{rel}/", depth + 1, budget, out)
        elif stat.S_ISREG(st.st_mode):
            if entry.name in IGNORED_FILES:
                continue
            budget.add(rel, st.st_size)
            out.append(_File(rel, Path(entry.path), st.st_size))
        else:
            raise _TreeError(f"{rel} is not a regular file")


def _scan_package(path: Path) -> list[_File]:
    """Every file of an installed package except its install record.

    Files in ``IGNORED_FILES`` are not part of the package. A link or a folder
    with such a name is checked like any other.
    """
    st = os.lstat(path)
    if stat.S_ISLNK(st.st_mode):
        raise _TreeError("The package folder is a symbolic link")
    if not stat.S_ISDIR(st.st_mode):
        raise _TreeError("The package is not a folder")
    out: list[_File] = []
    _walk(path, "", 0, _Budget(), out, skip=frozenset({PROVENANCE_FILE}))
    names = {item.rel for item in out}
    if not any(name in names for name in _DEFINITION_FILES):
        raise _TreeError("The package has no SKILL.md or skill.toml")
    return out


def _scan_upstream(path: Path, cache_root: Path) -> list[_File]:
    """The files an install reads from an upstream package, checked for safety."""
    try:
        relative = path.relative_to(cache_root)
    except ValueError:
        raise _TreeError("The package is outside the source's cache") from None
    if ".." in relative.parts:
        raise _TreeError("The package path leaves the source's cache")
    current = cache_root
    for part in relative.parts:
        current = current / part
        if os.path.islink(current):
            raise _TreeError(f"{relative.as_posix()} goes through a symbolic link")
    if not path.is_dir():
        raise _TreeError("The package is not a folder")
    budget = _Budget()
    out: list[_File] = []
    definition = None
    for name in _UPSTREAM_DEFINITIONS:
        candidate = path / name
        try:
            st = os.lstat(candidate)
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(st.st_mode):
            raise _TreeError(f"{name} is a symbolic link")
        if not stat.S_ISREG(st.st_mode):
            raise _TreeError(f"{name} is not a regular file")
        budget.add(name, st.st_size)
        definition = _File(name, candidate, st.st_size)
        break
    if definition is None:
        raise _TreeError("The package has no SKILL.md")
    out.append(definition)
    for sub in (*COPIED_SUBDIRS, SCRIPTS_DIR):
        candidate = path / sub
        try:
            st = os.lstat(candidate)
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(st.st_mode):
            raise _TreeError(f"{sub} is a symbolic link")
        if stat.S_ISDIR(st.st_mode):
            _walk(candidate, f"{sub}/", 1, budget, out)
    return out


def _read_regular(path: Path, limit: int = MAX_FILE_BYTES) -> bytes:
    """Read a regular file without following a symbolic link."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    fd = os.open(path, flags)
    with os.fdopen(fd, "rb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise _TreeError(f"{path.name} is not a regular file")
        data = handle.read(limit + 1)
    if len(data) > limit:
        raise _TreeError(f"{path.name} is larger than {limit // 1024} KiB")
    return data


def _digest(files: Iterable[_File]) -> str:
    """SHA-256 over the files' relative paths and contents, in a stable order."""
    hasher = hashlib.sha256()
    for item in sorted(files, key=lambda f: f.rel):
        data = _read_regular(item.path)
        hasher.update(item.rel.encode("utf-8"))
        hasher.update(b"\0")
        hasher.update(str(len(data)).encode("ascii"))
        hasher.update(b"\0")
        hasher.update(data)
    return "sha256:" + hasher.hexdigest()


def _fsync_dir(path: Path) -> None:
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _fsync_tree(root: Path) -> None:
    for dirpath, _dirnames, filenames in os.walk(root):
        for name in filenames:
            fd = os.open(os.path.join(dirpath, name), os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        _fsync_dir(Path(dirpath))


def _write_file(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    fd = os.open(path, flags, 0o644)
    with os.fdopen(fd, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())


def _short(exc: BaseException, limit: int = 300) -> str:
    text = str(exc) or type(exc).__name__
    text = _CREDENTIALS_RE.sub(r"\1***@", text)
    text = " ".join(text.split())
    return text[:limit]


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _catalog_commit(catalog: Sequence[Any]) -> str:
    """The cached catalog's commit, or "" when it has none or an odd one."""
    commit = next((str(entry.commit) for entry in catalog if entry.commit), "")
    return commit if _COMMIT_RE.match(commit) else ""


def _token() -> str:
    return secrets.token_hex(6)


# ── Sources ───────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class _Source:
    id: str
    kind: str
    url: str
    filter: Mapping[str, Any]


ResolverFactory = Callable[[str, str, str, Path], "SourceResolver"]


def source_id_for(kind: str, url: str = "") -> str:
    """The stable source ID of a ``[[skills.sources]]`` entry. ``ValueError``."""
    kind = (kind or "").strip().lower()
    if kind in ("hermes", "openclaw"):
        return kind
    if kind == "github":
        repo = (url or "").strip().rstrip("/").rsplit("/", 1)[-1]
        repo = repo.removesuffix(".git").lower()
        slug = re.sub(r"[^a-z0-9_-]+", "-", repo).strip("-_")
        if not slug:
            raise ValueError("A github source needs a repository url")
        return f"github-{slug}"[:32].rstrip("-_")
    raise ValueError(f"Unknown skill source {kind!r}; use one of {SOURCE_KINDS}")


def default_resolver(
    source_id: str, kind: str, url: str, cache_root: Path
) -> SourceResolver:
    """Build the git-cached resolver for a configured source."""
    if kind == "hermes":
        from alp.skills.sources.hermes import HermesResolver

        return HermesResolver(cache_root / "hermes")
    if kind == "openclaw":
        from alp.skills.sources.openclaw import OpenClawResolver

        return OpenClawResolver(cache_root / "openclaw")
    if kind == "github":
        from alp.skills.sources.github import GitHubResolver

        return GitHubResolver(
            cache_root / "github" / source_id.removeprefix("github-"), url
        )
    raise ValueError(f"Unknown skill source {kind!r}")


def _source_field(entry: Any, name: str, default: Any) -> Any:
    if isinstance(entry, Mapping):
        return entry.get(name, default)
    return getattr(entry, name, default)


# ── Local package fields ──────────────────────────────────────────


def _text(value: object, field_name: str) -> str:
    if not isinstance(value, str):
        raise _refuse(
            ErrorCode.INVALID_ARGUMENT, f"{field_name} must be text", field=field_name
        )
    return value


def _string_list(
    value: object, field_name: str, limit: int, pattern: re.Pattern[str]
) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str) or not isinstance(value, Sequence):
        raise _refuse(
            ErrorCode.INVALID_ARGUMENT,
            f"{field_name} must be a list of names",
            field=field_name,
        )
    if len(value) > limit:
        raise _refuse(
            ErrorCode.INVALID_ARGUMENT,
            f"{field_name} lists more than {limit} entries",
            field=field_name,
        )
    out: list[str] = []
    for item in value:
        if not isinstance(item, str) or not pattern.match(item):
            raise _refuse(
                ErrorCode.INVALID_ARGUMENT,
                f"{field_name} has an invalid entry {str(item)[:80]!r}",
                field=field_name,
            )
        if item not in out:
            out.append(item)
    return tuple(out)


def _check_description(value: object) -> str:
    description = _text(value, "description").strip()
    if not description or len(description) > MAX_DESCRIPTION_CHARS:
        raise _refuse(
            ErrorCode.INVALID_ARGUMENT,
            f"The description must be 1 to {MAX_DESCRIPTION_CHARS} characters",
            field="description",
        )
    if any(ch in description for ch in "\r\n\x00"):
        raise _refuse(
            ErrorCode.INVALID_ARGUMENT,
            "The description must be a single line",
            field="description",
        )
    return description


def _check_body(value: object) -> str:
    body = _text(value, "body").replace("\r\n", "\n")
    if "\x00" in body:
        raise _refuse(
            ErrorCode.INVALID_ARGUMENT, "The body must be plain text", field="body"
        )
    if len(body.encode("utf-8")) > MAX_BODY_BYTES:
        raise _refuse(
            ErrorCode.INVALID_ARGUMENT,
            f"The body is larger than {MAX_BODY_BYTES // 1024} KiB",
            field="body",
        )
    return body.strip("\n")


def _check_steps(value: object) -> tuple[dict[str, str], ...]:
    if value is None:
        return ()
    if isinstance(value, str) or not isinstance(value, Sequence):
        raise _refuse(ErrorCode.INVALID_ARGUMENT, "steps must be a list", field="steps")
    if len(value) > MAX_STEPS:
        raise _refuse(
            ErrorCode.INVALID_ARGUMENT,
            f"A skill has at most {MAX_STEPS} steps",
            field="steps",
        )
    steps: list[dict[str, str]] = []
    for index, raw in enumerate(value):
        where = f"steps[{index}]"
        if not isinstance(raw, Mapping):
            raise _refuse(ErrorCode.INVALID_ARGUMENT, f"{where} must be an object")
        extra = sorted(str(key) for key in raw if key not in _STEP_KEYS)
        if extra:
            raise _refuse(
                ErrorCode.INVALID_ARGUMENT, f"{where} has unknown keys {extra}"
            )
        step = {key: raw.get(key, "") for key in _STEP_KEYS}
        if not all(isinstance(item, str) for item in step.values()):
            raise _refuse(ErrorCode.INVALID_ARGUMENT, f"{where} values must be text")
        tool, skill = step["tool_name"], step["skill_name"]
        if bool(tool) == bool(skill):
            raise _refuse(
                ErrorCode.INVALID_ARGUMENT,
                f"{where} needs exactly one of tool_name or skill_name",
            )
        if tool and not _STEP_TOOL_RE.match(tool):
            raise _refuse(ErrorCode.INVALID_ARGUMENT, f"{where}.tool_name is invalid")
        if skill and not is_skill_name(skill):
            raise _refuse(ErrorCode.INVALID_ARGUMENT, f"{where}.skill_name is invalid")
        if len(step["arguments_template"]) > MAX_ARGUMENT_TEMPLATE_CHARS:
            raise _refuse(
                ErrorCode.INVALID_ARGUMENT, f"{where}.arguments_template is too long"
            )
        if step["output_key"] and not _OUTPUT_KEY_RE.match(step["output_key"]):
            raise _refuse(ErrorCode.INVALID_ARGUMENT, f"{where}.output_key is invalid")
        steps.append({key: val for key, val in step.items() if val})
    return tuple(steps)


def _requirements_metadata(raw: object) -> tuple[dict[str, Any], SkillRequirements]:
    """Validate a ``{"requires": ..., "optional": ...}`` mapping."""
    if raw is None:
        return {}, SkillRequirements()
    if not isinstance(raw, Mapping):
        raise _refuse(
            ErrorCode.INVALID_REQUIREMENTS,
            "requirements must be an object with 'requires' and 'optional'",
        )
    unknown = sorted(str(key) for key in raw if key not in ("requires", "optional"))
    if unknown:
        raise _refuse(
            ErrorCode.INVALID_REQUIREMENTS,
            f"requirements has unknown keys {unknown}",
            problems=[f"unknown keys {unknown}"],
        )
    try:
        parsed = parse_requirements({"alp": dict(raw)})
    except RequirementsError as exc:
        raise _refuse(
            ErrorCode.INVALID_REQUIREMENTS,
            "The requirements are invalid: " + "; ".join(exc.problems),
            problems=list(exc.problems),
        ) from None
    meta: dict[str, Any] = {}
    for key, section in (("requires", parsed.requires), ("optional", parsed.optional)):
        if section.is_empty():
            continue
        out: dict[str, Any] = {}
        if section.mcp:
            out["mcp"] = [
                {"slot": req.slot, **({"tools": list(req.tools)} if req.tools else {})}
                for req in section.mcp
            ]
        if section.connectors:
            out["connectors"] = list(section.connectors)
        if section.tools:
            out["tools"] = list(section.tools)
        meta[key] = out
    return meta, parsed


def _check_capabilities(value: object) -> tuple[str, ...]:
    capabilities = _string_list(
        value, "required_capabilities", MAX_CAPABILITIES, re.compile(r"^[a-z:_]{1,64}$")
    )
    unknown = [cap for cap in capabilities if cap not in KNOWN_CAPABILITIES]
    if unknown:
        raise _refuse(
            ErrorCode.UNKNOWN_CAPABILITIES,
            f"Unknown capabilities {unknown}. ALP's capabilities are "
            f"{sorted(KNOWN_CAPABILITIES)}.",
            capabilities=unknown,
        )
    return capabilities


@dataclass(frozen=True, slots=True)
class _CheckedDraft:
    draft: SkillDraft
    requirements_meta: dict[str, Any]
    requirements: SkillRequirements
    steps: tuple[dict[str, str], ...]


def _check_draft(draft: SkillDraft) -> _CheckedDraft:
    if not is_skill_name(draft.name):
        raise _refuse(
            ErrorCode.INVALID_NAME,
            "A skill name is 1 to 64 lowercase letters, digits and single hyphens",
            name=str(draft.name)[:80],
        )
    description = _check_description(draft.description)
    body = _check_body(draft.body)
    meta, requirements = _requirements_metadata(draft.requirements)
    allowed = _string_list(
        draft.allowed_tools, "allowed_tools", MAX_ALLOWED_TOOLS, _ALLOWED_TOOL_RE
    )
    capabilities = _check_capabilities(draft.required_capabilities)
    steps = _check_steps(draft.steps)
    if not steps and not body:
        raise _refuse(
            ErrorCode.INVALID_ARGUMENT,
            "A skill needs instructions (body) or steps",
            field="body",
        )
    version = _text(draft.version, "version").strip() or _DEFAULT_VERSION
    author = _text(draft.author, "author").strip()
    if len(version) > 64 or len(author) > 128:
        raise _refuse(ErrorCode.INVALID_ARGUMENT, "version or author is too long")
    tags = _string_list(draft.tags, "tags", 32, re.compile(r"^[^\s\x00-\x1f]{1,64}$"))
    depends = _string_list(
        draft.depends, "depends", 32, re.compile(r"^[a-z0-9-]{1,64}$")
    )
    normalized = dataclasses.replace(
        draft,
        description=description,
        body=body,
        allowed_tools=allowed,
        required_capabilities=capabilities,
        steps=steps,
        version=version,
        author=author,
        tags=tags,
        depends=depends,
    )
    return _CheckedDraft(normalized, meta, requirements, steps)


def _skill_md(frontmatter: Mapping[str, Any], body: str) -> str:
    text = yaml.safe_dump(
        dict(frontmatter), sort_keys=False, allow_unicode=True, default_flow_style=False
    )
    rendered = f"---\n{text}---\n"
    if body:
        rendered += f"\n{body}\n"
    return rendered


def _render_local(checked: _CheckedDraft) -> dict[str, bytes]:
    """The files of a local package: SKILL.md, plus skill.toml for steps."""
    draft = checked.draft
    alp_meta: dict[str, Any] = {}
    if draft.version != _DEFAULT_VERSION:
        alp_meta["version"] = draft.version
    if draft.author:
        alp_meta["author"] = draft.author
    if draft.tags:
        alp_meta["tags"] = list(draft.tags)
    if draft.depends:
        alp_meta["depends"] = list(draft.depends)
    if draft.required_capabilities:
        alp_meta["required_capabilities"] = list(draft.required_capabilities)
    if not checked.steps:
        frontmatter: dict[str, Any] = {
            "name": draft.name,
            "description": draft.description,
        }
        if draft.allowed_tools:
            frontmatter["allowed-tools"] = list(draft.allowed_tools)
        alp_meta.update(checked.requirements_meta)
        if alp_meta:
            frontmatter["metadata"] = {"alp": alp_meta}
        return {"SKILL.md": _skill_md(frontmatter, draft.body).encode("utf-8")}
    skill: dict[str, Any] = {
        "name": draft.name,
        "description": draft.description,
        "version": draft.version,
    }
    if draft.author:
        skill["author"] = draft.author
    if draft.tags:
        skill["tags"] = list(draft.tags)
    if draft.depends:
        skill["depends"] = list(draft.depends)
    if draft.required_capabilities:
        skill["required_capabilities"] = list(draft.required_capabilities)
    if draft.allowed_tools:
        skill["allowed_tools"] = list(draft.allowed_tools)
    if checked.requirements_meta:
        skill["metadata"] = {"alp": dict(checked.requirements_meta)}
    skill["steps"] = [dict(step) for step in checked.steps]
    files = {"skill.toml": tomlkit.dumps({"skill": skill}).encode("utf-8")}
    if draft.body:
        files["SKILL.md"] = _skill_md(
            {"name": draft.name, "description": draft.description}, draft.body
        ).encode("utf-8")
    return files


def _draft_from_manifest(manifest: SkillManifest) -> SkillDraft:
    alp_meta = (
        manifest.metadata.get("alp") if isinstance(manifest.metadata, dict) else {}
    )
    alp_meta = alp_meta if isinstance(alp_meta, dict) else {}
    requirements = {
        key: alp_meta[key] for key in ("requires", "optional") if key in alp_meta
    }
    steps = tuple(
        {
            key: value
            for key, value in {
                "tool_name": step.tool_name,
                "skill_name": step.skill_name,
                "arguments_template": step.arguments_template,
                "output_key": step.output_key,
            }.items()
            if value
        }
        for step in manifest.steps
    )
    return SkillDraft(
        name=manifest.name,
        description=manifest.description,
        body=(manifest.markdown_content or "").strip("\n"),
        requirements=requirements or None,
        allowed_tools=tuple(manifest.allowed_tools),
        required_capabilities=tuple(str(cap) for cap in manifest.required_capabilities),
        steps=steps,
        version=str(manifest.version or _DEFAULT_VERSION),
        author=str(manifest.author or ""),
        tags=tuple(str(tag) for tag in manifest.tags),
        depends=tuple(str(dep) for dep in manifest.depends),
    )


# ── The service ───────────────────────────────────────────────────

Assignments = Callable[[str], list[dict[str, Any]]]


class SkillPackageService:
    """List, install, author, sync, validate and remove skill packages."""

    def __init__(
        self,
        *,
        skills_dir: Path,
        workspace_dir: Path | None,
        sources: Sequence[Any] = (),
        cache_dir: Path | None = None,
        assignments: Assignments | None = None,
        builtin_dir: Path | None = None,
        resolver_factory: ResolverFactory | None = None,
    ) -> None:
        self._skills_dir = Path(skills_dir).expanduser()
        self._workspace_dir = (
            Path(workspace_dir).expanduser() if workspace_dir is not None else None
        )
        if cache_dir is None:
            from alp.core.paths import get_config_dir

            cache_dir = get_config_dir() / "skill-cache"
        self._cache_dir = Path(cache_dir).expanduser()
        self._assignments = assignments
        self._builtin_dir = builtin_dir
        self._resolver_factory = resolver_factory or default_resolver
        self._sources: dict[str, _Source] = {}
        self._source_problems: list[str] = []
        for entry in sources:
            kind = str(_source_field(entry, "source", "") or "").strip().lower()
            url = str(_source_field(entry, "url", "") or "")
            raw_filter = _source_field(entry, "filter", None) or {}
            try:
                sid = source_id_for(kind, url)
            except ValueError as exc:
                self._source_problems.append(str(exc))
                continue
            if sid in self._sources or sid in RESERVED_SOURCES:
                self._source_problems.append(
                    f"Skill source {sid!r} is configured twice"
                )
                continue
            self._sources[sid] = _Source(
                sid,
                kind,
                url,
                dict(raw_filter) if isinstance(raw_filter, Mapping) else {},
            )
        self._resolvers: dict[str, SourceResolver] = {}
        self._lock = threading.RLock()
        self._local_state = threading.local()
        self._reconciled = False

    @classmethod
    def from_config(
        cls,
        config: Any,
        *,
        assignments: Assignments | None = None,
        workspace_dir: Path | None = None,
        cache_dir: Path | None = None,
    ) -> SkillPackageService:
        skills = config.skills
        return cls(
            skills_dir=Path(skills.skills_dir).expanduser(),
            workspace_dir=workspace_dir
            if workspace_dir is not None
            else Path.cwd() / "skills",
            sources=list(skills.sources or ()),
            cache_dir=cache_dir,
            assignments=assignments,
        )

    # ── Properties ───────────────────────────────────────────────

    @property
    def skills_dir(self) -> Path:
        return self._skills_dir

    @property
    def source_ids(self) -> tuple[str, ...]:
        return tuple(self._sources)

    @property
    def source_problems(self) -> tuple[str, ...]:
        return tuple(self._source_problems)

    def sources(self) -> list[dict[str, Any]]:
        """The configured sources, with their IDs."""
        return [
            {
                "id": src.id,
                "kind": src.kind,
                "url": _CREDENTIALS_RE.sub(r"\1***@", src.url),
                "filter": dict(src.filter),
            }
            for src in self._sources.values()
        ]

    # ── Locking and recovery ─────────────────────────────────────

    @contextmanager
    def _mutation(self):
        depth = getattr(self._local_state, "depth", 0)
        if depth:
            self._local_state.depth = depth + 1
            try:
                yield
            finally:
                self._local_state.depth -= 1
            return
        with self._lock:
            self._skills_dir.mkdir(parents=True, exist_ok=True)
            with cross_process_lock(self._skills_dir / _LOCK_FILE):
                self._local_state.depth = 1
                try:
                    self._reconcile_locked()
                    yield
                finally:
                    self._local_state.depth = 0

    def _leftovers(self) -> list[Path]:
        found: list[Path] = []
        try:
            areas = [
                entry
                for entry in os.scandir(self._skills_dir)
                if entry.is_dir(follow_symlinks=False)
                and not entry.name.startswith(".")
            ]
        except OSError:
            return found
        for area in areas:
            try:
                with os.scandir(area.path) as it:
                    found.extend(
                        Path(entry.path)
                        for entry in it
                        if entry.name.startswith(_LEFTOVER_PREFIXES)
                    )
            except OSError:
                continue
        return found

    def reconcile(self) -> list[str]:
        """Clean up after an interrupted write. Returns what it did."""
        with self._mutation():
            return list(getattr(self._local_state, "reconciled", []))

    def _reconcile_locked(self) -> None:
        actions: list[str] = []
        for leftover in self._leftovers():
            name = leftover.name
            if name.startswith(_OLD_PREFIX):
                original = name[len(_OLD_PREFIX) :].rsplit("-", 1)[0]
                target = leftover.parent / original
                if is_skill_name(original) and not os.path.lexists(target):
                    os.rename(leftover, target)
                    actions.append(f"restored {target.parent.name}/{original}")
                    continue
            shutil.rmtree(leftover, ignore_errors=True)
            actions.append(f"removed {leftover.parent.name}/{name}")
        if actions:
            logger.info(
                "Recovered skill packages after an interrupted write: %s", actions
            )
            _fsync_dir(self._skills_dir)
        self._local_state.reconciled = actions
        self._reconciled = True

    def _ensure_reconciled(self) -> None:
        if self._reconciled or getattr(self._local_state, "depth", 0):
            return
        if not self._skills_dir.is_dir() or not self._leftovers():
            self._reconciled = True
            return
        with self._mutation():
            pass

    # ── Loading ──────────────────────────────────────────────────

    def _builtin_root(self) -> Traversable:
        if self._builtin_dir is not None:
            return self._builtin_dir
        return resources.files("alp.skills").joinpath("data")

    def _builtin_entries(self) -> list[Traversable]:
        root = self._builtin_root()
        try:
            entries = [
                entry
                for entry in root.iterdir()
                if entry.name.endswith(".toml") and entry.is_file()
            ]
        except (FileNotFoundError, NotADirectoryError):
            return []
        return sorted(entries, key=lambda entry: entry.name)

    def _load_builtin(self, entry: Traversable) -> SkillPackage | None:
        from alp.skills.loader import load_skill

        name = entry.name.removesuffix(".toml")
        if not is_skill_name(name):
            logger.warning(
                "Ignoring built-in skill with an invalid name: %s", entry.name
            )
            return None
        pid = skill_id(SkillKind.BUILTIN, name)
        problems: list[str] = []
        manifest: SkillManifest | None = None
        digest = ""
        try:
            data = entry.read_bytes()
            if len(data) > MAX_FILE_BYTES:
                raise _TreeError("The skill file is larger than 1 MiB")
            hasher = hashlib.sha256()
            rel = entry.name
            hasher.update(rel.encode() + b"\0" + str(len(data)).encode() + b"\0" + data)
            digest = "sha256:" + hasher.hexdigest()
            with resources.as_file(entry) as path:
                manifest = load_skill(path)
        except Exception as exc:
            problems.append(f"Could not load the package: {_short(exc)}")
        return self._finish(
            pid,
            SkillKind.BUILTIN,
            name,
            "",
            str(entry),
            manifest,
            problems,
            {"trust_tier": TrustTier.BUNDLED.value},
            digest,
            has_scripts=False,
        )

    def _load_dir(
        self,
        kind: SkillKind,
        name: str,
        source: str,
        path: Path,
        *,
        provenance_check: bool = True,
    ) -> SkillPackage:
        from alp.skills.loader import load_skill_directory

        pid = skill_id(kind, name, source=source)
        problems: list[str] = []
        manifest: SkillManifest | None = None
        digest = ""
        try:
            files = _scan_package(path)
            digest = _digest(files)
        except (_TreeError, OSError) as exc:
            problems.append(_short(exc))
        else:
            try:
                manifest = load_skill_directory(path)
            except Exception as exc:
                problems.append(f"Could not load the package: {_short(exc)}")
        if kind is SkillKind.IMPORTED:
            provenance, prov_problems = self._imported_provenance(
                path, source, name, digest, check=provenance_check
            )
            problems.extend(prov_problems)
        elif kind is SkillKind.WORKSPACE:
            provenance = {"trust_tier": TrustTier.WORKSPACE.value}
        else:
            provenance = {"trust_tier": TrustTier.UNREVIEWED.value}
        has_scripts = os.path.isdir(path / SCRIPTS_DIR) and not os.path.islink(
            path / SCRIPTS_DIR
        )
        return self._finish(
            pid,
            kind,
            name,
            source,
            str(path),
            manifest,
            problems,
            provenance,
            digest,
            has_scripts=has_scripts,
        )

    @staticmethod
    def _imported_provenance(
        path: Path, source: str, name: str, digest: str, *, check: bool
    ) -> tuple[dict[str, Any], list[str]]:
        record, problem = _read_provenance(path)
        if record is None:
            return {"trust_tier": TrustTier.UNREVIEWED.value}, [problem or ""]
        provenance = _clean_provenance(record)
        problems: list[str] = []
        if (
            record.get("kind") != SkillKind.IMPORTED.value
            or record.get("source") != source
            or record.get("name") != name
        ):
            problems.append("The install record does not match this package")
        elif check and digest and record.get("package_digest") != digest:
            problems.append(
                "The package files changed since it was installed; reinstall it"
            )
        return provenance, problems

    @staticmethod
    def _finish(
        pid: str,
        kind: SkillKind,
        name: str,
        source: str,
        path: str,
        manifest: SkillManifest | None,
        problems: list[str],
        provenance: dict[str, Any],
        digest: str,
        *,
        has_scripts: bool,
    ) -> SkillPackage:
        requirements = SkillRequirements()
        if manifest is not None:
            if manifest.name != name:
                problems.append(
                    f"The skill is named {manifest.name!r} but its package is {name!r}"
                )
            manifest.package_id = pid
            metadata = (
                dict(manifest.metadata) if isinstance(manifest.metadata, dict) else {}
            )
            alp_meta = metadata.get("alp")
            alp_meta = dict(alp_meta) if isinstance(alp_meta, dict) else {}
            # Provenance comes from where the package lives, never from its
            # own files.
            alp_meta["source"] = source if kind is SkillKind.IMPORTED else kind.value
            metadata["alp"] = alp_meta
            manifest.metadata = metadata
            try:
                requirements = requirements_of(manifest)
            except RequirementsError as exc:
                problems.extend(f"Requirements: {item}" for item in exc.problems)
            unknown = unknown_capabilities(manifest)
            if unknown:
                problems.append(f"Unknown capabilities {unknown}")
        return SkillPackage(
            id=pid,
            kind=kind,
            name=name,
            source=source,
            path=path,
            manifest=manifest,
            requirements=requirements,
            problems=tuple(problem for problem in problems if problem),
            provenance=provenance,
            digest=digest,
            has_scripts=has_scripts,
        )

    def _package_dirs(self, area: Path) -> list[tuple[str, Path]]:
        try:
            with os.scandir(area) as it:
                entries = sorted(it, key=lambda entry: entry.name)
        except OSError:
            return []
        found: list[tuple[str, Path]] = []
        for entry in entries:
            if entry.name.startswith("."):
                continue
            if not is_skill_name(entry.name):
                logger.debug("Ignoring %s: not a skill package name", entry.path)
                continue
            if entry.is_dir(follow_symlinks=False) or entry.is_symlink():
                found.append((entry.name, Path(entry.path)))
        return found

    def _import_areas(self) -> list[tuple[str, Path]]:
        try:
            with os.scandir(self._skills_dir) as it:
                entries = sorted(it, key=lambda entry: entry.name)
        except OSError:
            return []
        areas: list[tuple[str, Path]] = []
        for entry in entries:
            if (
                entry.name.startswith(".")
                or entry.name in RESERVED_SOURCES
                or not _SOURCE_ID_RE.match(entry.name)
                or not entry.is_dir(follow_symlinks=False)
            ):
                continue
            path = Path(entry.path)
            if any((path / name).exists() for name in _DEFINITION_FILES):
                logger.debug(
                    "Ignoring %s: skills belong in %s or a source folder",
                    path,
                    self._skills_dir / LOCAL_AREA,
                )
                continue
            areas.append((entry.name, path))
        return areas

    def list(self) -> list[SkillPackage]:
        """Every installed package: built-in, workspace, local, then imported."""
        self._ensure_reconciled()
        packages: list[SkillPackage] = []
        for entry in self._builtin_entries():
            package = self._load_builtin(entry)
            if package is not None:
                packages.append(package)
        if self._workspace_dir is not None and self._workspace_dir.is_dir():
            for name, path in self._package_dirs(self._workspace_dir):
                packages.append(self._load_dir(SkillKind.WORKSPACE, name, "", path))
        local_area = self._skills_dir / LOCAL_AREA
        if local_area.is_dir() and not local_area.is_symlink():
            for name, path in self._package_dirs(local_area):
                packages.append(self._load_dir(SkillKind.LOCAL, name, "", path))
        for source, area in self._import_areas():
            for name, path in self._package_dirs(area):
                packages.append(self._load_dir(SkillKind.IMPORTED, name, source, path))
        return packages

    def _path_for(self, package_id: str) -> tuple[SkillKind, str, str, Path] | None:
        try:
            parsed = parse_skill_id(package_id)
        except ValueError:
            return None
        if parsed.kind is SkillKind.BUILTIN:
            return None
        if parsed.kind is SkillKind.WORKSPACE:
            if self._workspace_dir is None:
                return None
            return parsed.kind, parsed.name, "", self._workspace_dir / parsed.name
        if parsed.kind is SkillKind.LOCAL:
            return (
                parsed.kind,
                parsed.name,
                "",
                self._skills_dir / LOCAL_AREA / parsed.name,
            )
        if parsed.source in RESERVED_SOURCES:
            return None
        return (
            parsed.kind,
            parsed.name,
            parsed.source,
            self._skills_dir / parsed.source / parsed.name,
        )

    def get(self, package_id: str) -> SkillPackage | None:
        """The package with this stable ID, or ``None``."""
        self._ensure_reconciled()
        try:
            parsed = parse_skill_id(package_id)
        except ValueError:
            return None
        if parsed.kind is SkillKind.BUILTIN:
            for entry in self._builtin_entries():
                if entry.name == f"{parsed.name}.toml":
                    return self._load_builtin(entry)
            return None
        located = self._path_for(package_id)
        if located is None:
            return None
        kind, name, source, path = located
        if not os.path.lexists(path):
            return None
        if kind is SkillKind.LOCAL and os.path.islink(path.parent):
            return None
        return self._load_dir(kind, name, source, path)

    def _assigned(self, package_id: str) -> list[dict[str, Any]]:
        if self._assignments is None:
            return []
        try:
            agents = self._assignments(package_id) or []
        except Exception as exc:
            raise _refuse(
                ErrorCode.ASSIGNMENTS_UNAVAILABLE,
                "Could not check which agents use this skill: " + _short(exc),
            ) from None
        return [
            {"id": str(agent.get("id", "")), "name": str(agent.get("name", ""))}
            for agent in agents
            if isinstance(agent, Mapping)
        ]

    def info(self, package_id: str) -> InfoResult:
        """A package with its instructions (as text), files and assigned agents."""
        package = self.get(package_id)
        if package is None:
            return InfoResult(error=_not_found(package_id))
        files: tuple[PackageFile, ...] = ()
        if package.kind is not SkillKind.BUILTIN:
            try:
                files = tuple(
                    PackageFile(item.rel, item.size)
                    for item in _scan_package(Path(package.path))
                )
            except (_TreeError, OSError):
                files = ()
        try:
            agents = tuple(self._assigned(package.id))
        except _Refused:
            agents = ()
        instructions = ""
        if package.manifest is not None:
            instructions = (package.manifest.markdown_content or "").strip("\n")
        return InfoResult(
            package=package, instructions=instructions, files=files, agents=agents
        )

    # ── Selection for chat ───────────────────────────────────────

    def select_active(
        self, active: str, *, toolkit: ToolkitView | None = None
    ) -> SkillSelection:
        """The packages ``[skills].active`` selects.

        *active* is empty (nothing), exactly ``"*"`` (every eligible package)
        or a comma-separated list of package IDs. With *toolkit*, a package
        whose required tools or connectors it lacks is skipped; MCP slots are
        bound per agent, so a chat cannot satisfy them.
        """
        text = (active or "").strip() if isinstance(active, str) else ""
        skipped: list[SkippedSkill] = []
        chosen: list[SkillPackage] = []
        if not text:
            return SkillSelection()
        tokens = [token.strip() for token in text.split(",") if token.strip()]
        if tokens == ["*"]:
            candidates = []
            for package in self.list():
                if package.eligible:
                    candidates.append(package)
                else:
                    skipped.append(
                        SkippedSkill(
                            package.id, "Not eligible: " + "; ".join(package.problems)
                        )
                    )
        else:
            candidates = []
            for token in dict.fromkeys(tokens):
                if token == "*":
                    skipped.append(SkippedSkill(token, '"*" must be used on its own'))
                    continue
                package = self.get(token)
                if package is None:
                    skipped.append(
                        SkippedSkill(token, "No installed package has this ID")
                    )
                elif not package.eligible:
                    skipped.append(
                        SkippedSkill(
                            token, "Not eligible: " + "; ".join(package.problems)
                        )
                    )
                else:
                    candidates.append(package)
        for package in candidates:
            if toolkit is not None:
                status = check_requirements(package.requirements, toolkit, {})
                if status.state == STATE_UNAVAILABLE:
                    reasons = "; ".join(
                        f"{problem.kind} {problem.name}: {problem.reason}"
                        for problem in status.problems
                        if problem.required
                    )
                    skipped.append(SkippedSkill(package.id, "Requirements: " + reasons))
                    continue
            chosen.append(package)
        by_name: dict[str, list[SkillPackage]] = {}
        for package in chosen:
            by_name.setdefault(package.name, []).append(package)
        final: list[SkillPackage] = []
        for package in chosen:
            if len(by_name[package.name]) > 1:
                others = ", ".join(p.id for p in by_name[package.name])
                skipped.append(
                    SkippedSkill(
                        package.id,
                        f"Several selected skills are named {package.name!r} "
                        f"({others}); select one by ID",
                    )
                )
                continue
            final.append(package)
        return SkillSelection(packages=tuple(final), skipped=tuple(skipped))

    # ── Catalog ──────────────────────────────────────────────────

    def _source(self, source: object) -> _Source:
        if not self._sources:
            raise _refuse(
                ErrorCode.NO_SOURCES,
                "No skill sources are configured. Add [[skills.sources]] to "
                "config.toml.",
                problems=list(self._source_problems),
            )
        if not isinstance(source, str) or source not in self._sources:
            raise _refuse(
                ErrorCode.UNKNOWN_SOURCE,
                f"No configured skill source has the ID {str(source)[:64]!r}",
                sources=list(self._sources),
            )
        return self._sources[source]

    def _selected_sources(self, source: str | None) -> list[_Source]:
        if source:
            return [self._source(source)]
        if not self._sources:
            self._source(None)  # raises: no sources configured
        return list(self._sources.values())

    def _resolver(self, src: _Source) -> SourceResolver:
        resolver = self._resolvers.get(src.id)
        if resolver is None:
            resolver = self._resolver_factory(
                src.id, src.kind, src.url, self._cache_dir
            )
            self._resolvers[src.id] = resolver
        return resolver

    def _catalog(self, src: _Source) -> list[ResolvedSkill]:
        """The source's cached catalog. No network access."""
        resolver = self._resolver(src)
        try:
            entries = resolver.list_skills()
        except Exception as exc:
            raise _refuse(
                ErrorCode.CATALOG_UNAVAILABLE,
                f"Could not read the cached catalog of {src.id}: {_short(exc)}",
            ) from None
        return [dataclasses.replace(entry, source=src.id) for entry in entries]

    def _status(self, src: _Source) -> tuple[SourceStatus, list[ResolvedSkill]]:
        try:
            entries = self._catalog(src)
        except _Refused as exc:
            return SourceStatus(src.id, src.kind, error=exc.error), []
        commit = _catalog_commit(entries)
        return (
            SourceStatus(
                src.id,
                src.kind,
                skills=len(entries),
                commit=commit,
                needs_refresh=not entries,
            ),
            entries,
        )

    def search_catalog(self, query: str, source: str | None = None) -> SearchResult:
        """Search the cached catalogs. A source with no cache needs a refresh."""
        if not isinstance(query, str) or len(query) > MAX_QUERY_CHARS:
            return SearchResult(
                query="",
                error=SkillError(
                    ErrorCode.INVALID_ARGUMENT.value,
                    f"The query is text of at most {MAX_QUERY_CHARS} characters",
                ),
            )
        try:
            selected = self._selected_sources(source)
        except _Refused as exc:
            return SearchResult(query=query, error=exc.error)
        needle = query.strip().lower()
        installed = self._installed_imports()
        statuses: list[SourceStatus] = []
        entries: list[CatalogEntry] = []
        truncated = False
        for src in selected:
            status, catalog = self._status(src)
            statuses.append(status)
            for entry in catalog:
                haystack = f"{entry.name} {entry.description} {entry.category}".lower()
                if needle and needle not in haystack:
                    continue
                if len(entries) >= MAX_SEARCH_RESULTS:
                    truncated = True
                    break
                valid = is_skill_name(entry.name)
                pid = (
                    skill_id(SkillKind.IMPORTED, entry.name, source=src.id)
                    if valid
                    else ""
                )
                entries.append(
                    CatalogEntry(
                        source=src.id,
                        name=str(entry.name)[:128],
                        category=str(entry.category)[:256],
                        description=str(entry.description)[:MAX_DESCRIPTION_CHARS],
                        commit=str(entry.commit)[:64],
                        package_id=pid,
                        installable=valid,
                        installed=pid in installed,
                    )
                )
        return SearchResult(
            query=query,
            entries=tuple(entries),
            sources=tuple(statuses),
            truncated=truncated,
        )

    def _installed_imports(self) -> set[str]:
        found: set[str] = set()
        for source, area in self._import_areas():
            for name, _path in self._package_dirs(area):
                found.add(skill_id(SkillKind.IMPORTED, name, source=source))
        return found

    def refresh(self, source: str | None = None) -> RefreshResult:
        """Update the catalog cache of one or every configured source (network)."""
        try:
            selected = self._selected_sources(source)
        except _Refused as exc:
            return RefreshResult(error=exc.error)
        outcomes: list[RefreshOutcome] = []
        for src in selected:
            resolver = self._resolver(src)
            try:
                resolver.sync()
            except Exception as exc:
                outcomes.append(self._failed_refresh(src, resolver, exc))
                continue
            status, _ = self._status(src)
            warning = str(getattr(resolver, "refresh_warning", "") or "")
            if warning:
                outcomes.append(
                    RefreshOutcome(
                        source=src.id,
                        status=STALE,
                        cache_usable=status.skills > 0,
                        skills=status.skills,
                        commit=status.commit,
                        message=_CREDENTIALS_RE.sub(r"\1***@", warning)[:500],
                    )
                )
            else:
                outcomes.append(
                    RefreshOutcome(
                        source=src.id,
                        status=REFRESHED,
                        cache_usable=status.skills > 0,
                        skills=status.skills,
                        commit=status.commit,
                        message=f"{status.skills} skills in the catalog",
                    )
                )
        return RefreshResult(outcomes=tuple(outcomes))

    def _failed_refresh(
        self, src: _Source, resolver: SourceResolver, exc: Exception
    ) -> RefreshOutcome:
        status, _ = self._status(src)
        usable = status.error is None and status.skills > 0
        if usable:
            message = (
                f"Could not refresh {src.id}: {_short(exc)}. The cached catalog "
                f"({status.skills} skills) is still usable but may be stale."
            )
        else:
            message = (
                f"Could not refresh {src.id}: {_short(exc)}. There is no cached "
                "catalog to fall back on."
            )
        return RefreshOutcome(
            source=src.id,
            status=STALE if usable else FAILED,
            cache_usable=usable,
            skills=status.skills,
            commit=status.commit,
            message=message,
            error=SkillError(ErrorCode.REFRESH_FAILED.value, message),
        )

    # ── Install ──────────────────────────────────────────────────

    def _find_entry(
        self, src: _Source, name: str, category: str | None
    ) -> ResolvedSkill:
        if not is_skill_name(name):
            raise _refuse(
                ErrorCode.INVALID_NAME,
                f"{str(name)[:80]!r} is not a valid skill name",
            )
        if category is not None and (
            not isinstance(category, str) or not _CATEGORY_RE.match(category)
        ):
            raise _refuse(
                ErrorCode.INVALID_ARGUMENT, "Invalid category", field="category"
            )
        catalog = self._catalog(src)
        if not catalog:
            raise _refuse(
                ErrorCode.NEEDS_REFRESH,
                f"The catalog of {src.id} is not cached yet. Refresh the source first.",
                source=src.id,
            )
        matches = [
            entry
            for entry in catalog
            if entry.name == name and (category is None or entry.category == category)
        ]
        if not matches:
            raise _refuse(
                ErrorCode.NOT_FOUND,
                f"No skill named {name!r} in the cached catalog of {src.id}",
                source=src.id,
                name=name,
            )
        if len(matches) > 1:
            raise _refuse(
                ErrorCode.AMBIGUOUS,
                f"Several skills in {src.id} are named {name!r}; pick a category",
                categories=sorted({entry.category for entry in matches}),
            )
        return matches[0]

    def _prepare(
        self, source: str, name: str, category: str | None
    ) -> tuple[_Source, ResolvedSkill, list[_File], str, SkillManifest]:
        from alp.skills.loader import load_skill_markdown

        src = self._source(source)
        entry = self._find_entry(src, name, category)
        resolver = self._resolver(src)
        cache_root = Path(resolver.cache_dir())
        try:
            files = _scan_upstream(Path(entry.path), cache_root)
            source_digest = _digest(files)
        except (_TreeError, OSError) as exc:
            raise _refuse(
                ErrorCode.INVALID_PACKAGE,
                f"Refusing to install {name}: {_short(exc)}",
                problems=[_short(exc)],
            ) from None
        try:
            manifest = load_skill_markdown(files[0].path)
        except Exception as exc:
            raise _refuse(
                ErrorCode.INVALID_PACKAGE,
                f"Refusing to install {name}: {_short(exc)}",
                problems=[_short(exc)],
            ) from None
        if manifest.name != name:
            raise _refuse(
                ErrorCode.INVALID_PACKAGE,
                f"The skill's SKILL.md names it {manifest.name!r}, not {name!r}",
            )
        return src, entry, files, source_digest, manifest

    def preview_install(
        self, source: str, name: str, *, category: str | None = None
    ) -> InstallPreview:
        """What installing *name* from *source* would do, from the local cache."""
        try:
            src, entry, files, source_digest, manifest = self._prepare(
                source, name, category
            )
        except _Refused as exc:
            return InstallPreview(
                source=str(source)[:64], name=str(name)[:80], error=exc.error
            )
        pid = skill_id(SkillKind.IMPORTED, name, source=src.id)
        problems: list[str] = []
        requirements = SkillRequirements()
        try:
            requirements = requirements_of(manifest)
        except RequirementsError as exc:
            problems.extend(f"Requirements: {item}" for item in exc.problems)
        unknown = unknown_capabilities(manifest)
        if unknown:
            problems.append(f"Unknown capabilities {unknown}")
        existing = self.get(pid)
        action = "install"
        installed_digest = ""
        if existing is not None:
            installed_digest = existing.digest
            recorded = existing.provenance.get("source_digest", "")
            action = (
                "unchanged"
                if recorded == source_digest and not existing.problems
                else "update"
            )
        return InstallPreview(
            source=src.id,
            name=name,
            package_id=pid,
            category=str(entry.category),
            description=manifest.description,
            commit=str(entry.commit),
            source_digest=source_digest,
            action=action,
            installed_digest=installed_digest,
            requirements=requirements,
            required_capabilities=tuple(str(c) for c in manifest.required_capabilities),
            dangerous_capabilities=tuple(has_dangerous_capabilities(manifest)),
            has_scripts=any(item.rel.startswith(f"{SCRIPTS_DIR}/") for item in files),
            files=tuple(PackageFile(item.rel, item.size) for item in files),
            total_bytes=sum(item.size for item in files),
            problems=tuple(problems),
        )

    def install(
        self,
        source: str,
        name: str,
        *,
        category: str | None = None,
        with_scripts: bool = False,
        allow_scripts: bool = False,
        confirm_dangerous: bool = False,
        replace: bool = False,
        expected_digest: str | None = None,
    ) -> InstallResult:
        """Install a catalog skill as ``imported:<source>/<name>``.

        *with_scripts* copies the package's ``scripts/`` folder; only a caller
        that passes *allow_scripts* (the CLI, on the operator's explicit
        request) may ask for it. *expected_digest* pins the upstream files to
        what a preview showed. *replace* updates an installed package.
        """
        return self._install(
            source,
            name,
            category=category,
            with_scripts=with_scripts,
            allow_scripts=allow_scripts,
            confirm_dangerous=confirm_dangerous,
            replace=replace,
            expected_digest=expected_digest,
            expected_installed_digest=None,
        )

    def _install(
        self,
        source: str,
        name: str,
        *,
        category: str | None,
        with_scripts: bool,
        allow_scripts: bool,
        confirm_dangerous: bool,
        replace: bool,
        expected_digest: str | None,
        expected_installed_digest: str | None,
    ) -> InstallResult:
        pid = ""
        try:
            if with_scripts and not allow_scripts:
                raise _refuse(
                    ErrorCode.SCRIPTS_NOT_ALLOWED,
                    "Skill scripts can only be imported from the CLI "
                    "(alp skill install --with-scripts).",
                )
            src, entry, files, source_digest, manifest = self._prepare(
                source, name, category
            )
            upstream_scripts = any(
                item.rel.startswith(f"{SCRIPTS_DIR}/") for item in files
            )
            pid = skill_id(SkillKind.IMPORTED, name, source=src.id)
            if expected_digest is not None and expected_digest != source_digest:
                raise _refuse(
                    ErrorCode.CHANGED,
                    f"{name} changed in the catalog since the preview; preview again",
                    source_digest=source_digest,
                )
            try:
                requirements_of(manifest)
            except RequirementsError as exc:
                raise _refuse(
                    ErrorCode.INVALID_REQUIREMENTS,
                    "The skill declares invalid requirements: "
                    + "; ".join(exc.problems),
                    problems=list(exc.problems),
                ) from None
            unknown = unknown_capabilities(manifest)
            if unknown:
                raise _refuse(
                    ErrorCode.UNKNOWN_CAPABILITIES,
                    f"Refusing to install: unknown capabilities {unknown}",
                    capabilities=unknown,
                )
            dangerous = has_dangerous_capabilities(manifest)
            if dangerous and not confirm_dangerous:
                raise _refuse(
                    ErrorCode.CONFIRMATION_REQUIRED,
                    "This unreviewed skill requests dangerous capabilities "
                    f"{dangerous}. Confirm only if you trust the source and have "
                    "reviewed what it does.",
                    capabilities=dangerous,
                )
            with self._mutation():
                return self._install_locked(
                    src,
                    entry,
                    source_digest,
                    pid,
                    with_scripts=with_scripts,
                    confirm_dangerous=confirm_dangerous,
                    replace=replace,
                    expected_installed_digest=expected_installed_digest,
                    upstream_scripts=upstream_scripts,
                )
        except _Refused as exc:
            return InstallResult(package_id=pid, error=exc.error)
        except OSError as exc:
            return InstallResult(
                package_id=pid,
                error=SkillError(ErrorCode.IO_ERROR.value, _short(exc)),
            )

    def _install_locked(
        self,
        src: _Source,
        entry: ResolvedSkill,
        source_digest: str,
        pid: str,
        *,
        with_scripts: bool,
        confirm_dangerous: bool,
        replace: bool,
        expected_installed_digest: str | None,
        upstream_scripts: bool,
    ) -> InstallResult:
        from alp.skills.importer import SkillImporter
        from alp.skills.parser import SkillParser
        from alp.skills.tool_translator import ToolTranslator

        name = entry.name
        area = self._area(src.id)
        target = area / name
        action = "installed"
        if os.path.lexists(target):
            if os.path.islink(target) or not target.is_dir():
                raise _refuse(
                    ErrorCode.PATH_CONFLICT, f"{target} is not a skill package folder"
                )
            record, _ = _read_provenance(target)
            if (
                record is None
                or record.get("kind") != SkillKind.IMPORTED.value
                or record.get("source") != src.id
                or record.get("name") != name
            ):
                raise _refuse(
                    ErrorCode.PATH_CONFLICT,
                    f"{target} holds a different package; refusing to overwrite it",
                )
            if not replace:
                raise _refuse(
                    ErrorCode.ALREADY_EXISTS,
                    f"{pid} is already installed",
                    package_id=pid,
                )
            if expected_installed_digest is not None:
                current = self._load_dir(SkillKind.IMPORTED, name, src.id, target)
                if current.digest != expected_installed_digest:
                    raise _refuse(
                        ErrorCode.CHANGED,
                        f"{pid} changed since the preview; preview again",
                        installed_digest=current.digest,
                    )
            action = "updated"
        staging_root = area / f"{_STAGING_PREFIX}{name}-{_token()}"
        staging_root.mkdir()
        try:
            importer = SkillImporter(
                parser=SkillParser(),
                tool_translator=ToolTranslator(),
                target_root=staging_root,
            )
            resolved = dataclasses.replace(entry, source=src.id, name=name)
            imported = importer.import_skill(
                resolved,
                with_scripts=with_scripts,
                force=True,
                confirm_dangerous=confirm_dangerous,
            )
            if not imported.success:
                code = (
                    ErrorCode.CONFIRMATION_REQUIRED
                    if imported.requires_confirmation
                    else ErrorCode.INVALID_PACKAGE
                )
                raise _refuse(
                    code,
                    "; ".join(imported.warnings) or f"Could not install {name}",
                    problems=list(imported.warnings),
                )
            staged = staging_root / src.id / name
            # The importer's own record is replaced by one the service
            # writes, so the package cannot carry provenance of its own.
            (staged / PROVENANCE_FILE).unlink(missing_ok=True)
            try:
                package_digest = _digest(_scan_package(staged))
            except _TreeError as exc:
                raise _refuse(
                    ErrorCode.INVALID_PACKAGE, _short(exc), problems=[_short(exc)]
                ) from None
            record = {
                "kind": SkillKind.IMPORTED.value,
                "source": src.id,
                "name": name,
                "category": str(entry.category),
                "commit": str(entry.commit),
                "source_digest": source_digest,
                "package_digest": package_digest,
                "installed_at": _now(),
                "trust_tier": imported.trust_tier.value,
                "scripts_imported": bool(imported.scripts_imported),
                "translated_tools": list(imported.translated_tools),
                "untranslated_tools": list(imported.untranslated_tools),
                "dangerous_capabilities": list(imported.dangerous_capabilities),
            }
            _write_file(staged / PROVENANCE_FILE, tomlkit.dumps(record).encode("utf-8"))
            check = self._load_dir(SkillKind.IMPORTED, name, src.id, staged)
            if check.problems:
                raise _refuse(
                    ErrorCode.INVALID_PACKAGE,
                    f"Refusing to install {name}: " + "; ".join(check.problems),
                    problems=list(check.problems),
                )
            _fsync_tree(staged)
            self._publish(staged, target)
        finally:
            shutil.rmtree(staging_root, ignore_errors=True)
        warnings = [
            warning
            for warning in imported.warnings
            if not warning.startswith("Skipped scripts/")
        ]
        if upstream_scripts and not with_scripts:
            warnings.append(
                "The package's scripts/ folder was not imported. Scripts are only "
                "imported by `alp skill install --with-scripts`."
            )
        return InstallResult(
            action=action,
            package_id=pid,
            package=self.get(pid),
            scripts_imported=bool(imported.scripts_imported),
            translated_tools=tuple(imported.translated_tools),
            untranslated_tools=tuple(imported.untranslated_tools),
            warnings=tuple(warnings),
        )

    def _area(self, name: str) -> Path:
        area = self._skills_dir / name
        if os.path.islink(area):
            raise _refuse(
                ErrorCode.PATH_CONFLICT, f"{area} is a symbolic link; refusing to write"
            )
        area.mkdir(parents=True, exist_ok=True)
        return area

    @staticmethod
    def _publish(staged: Path, target: Path) -> None:
        """Move a complete package into place; a reader never sees half of it."""
        parent = target.parent
        if os.path.lexists(target):
            old = parent / f"{_OLD_PREFIX}{target.name}-{_token()}"
            os.rename(target, old)
            try:
                os.rename(staged, target)
            except OSError:
                os.rename(old, target)
                raise
            _fsync_dir(parent)
            shutil.rmtree(old, ignore_errors=True)
        else:
            os.rename(staged, target)
            _fsync_dir(parent)

    # ── Sync ─────────────────────────────────────────────────────

    def _filtered(
        self,
        src: _Source,
        catalog: list[ResolvedSkill],
        categories: Sequence[str] | None = None,
        search: str | None = None,
    ) -> list[ResolvedSkill]:
        if categories is None:
            categories = src.filter.get("category") or []
        if isinstance(categories, str):
            categories = [categories]
        if search is None:
            search = src.filter.get("search") or ""
        pattern = None
        if isinstance(search, str) and search:
            try:
                pattern = re.compile(search, re.IGNORECASE)
            except re.error:
                pattern = re.compile(re.escape(search), re.IGNORECASE)
        out: list[ResolvedSkill] = []
        for entry in catalog:
            if categories and entry.category not in categories:
                continue
            if pattern is not None and not pattern.search(
                f"{entry.name} {entry.description}"
            ):
                continue
            out.append(entry)
        return out

    def preview_sync(
        self,
        source: str,
        *,
        categories: Sequence[str] | None = None,
        search: str | None = None,
    ) -> SyncPreview:
        """Plan a sync from the cached catalog: added, updated and unchanged.

        The source's configured filter picks the packages unless *categories*
        or *search* (a case-insensitive pattern) replace it.
        """
        try:
            src = self._source(source)
            catalog = self._catalog(src)
            if categories is not None:
                categories = _string_list(categories, "categories", 64, _CATEGORY_RE)
            if search is not None:
                search = _text(search, "search")[:MAX_QUERY_CHARS]
        except _Refused as exc:
            return SyncPreview(error=exc.error)
        if not catalog:
            return SyncPreview(
                error=SkillError(
                    ErrorCode.NEEDS_REFRESH.value,
                    f"The catalog of {src.id} is not cached yet. Refresh the source "
                    "first.",
                    {"source": src.id},
                )
            )
        commit = _catalog_commit(catalog)
        warnings: list[str] = []
        items: dict[str, SyncItem] = {}
        cache_root = Path(self._resolver(src).cache_dir())
        selected = self._filtered(src, catalog, categories, search)
        for entry in sorted(selected, key=lambda e: (e.name, e.category)):
            name = str(entry.name)
            if name in items:
                warnings.append(
                    f"Several skills in {src.id} are named {name!r}; "
                    f"syncing the one in {items[name].category!r}"
                )
                continue
            if not is_skill_name(name):
                items[name[:128]] = SyncItem(
                    name=name[:128],
                    status=SYNC_INVALID,
                    category=str(entry.category)[:256],
                    reason="Not a valid skill name",
                )
                continue
            try:
                source_digest = _digest(_scan_upstream(Path(entry.path), cache_root))
            except (_TreeError, OSError) as exc:
                items[name] = SyncItem(
                    name=name,
                    status=SYNC_INVALID,
                    category=str(entry.category),
                    reason=_short(exc),
                )
                continue
            pid = skill_id(SkillKind.IMPORTED, name, source=src.id)
            existing = self.get(pid)
            if existing is None:
                status, installed = SYNC_ADDED, ""
            else:
                installed = existing.digest
                recorded = existing.provenance.get("source_digest", "")
                status = (
                    SYNC_UNCHANGED
                    if recorded == source_digest and not existing.problems
                    else SYNC_UPDATED
                )
            items[name] = SyncItem(
                name=name,
                status=status,
                category=str(entry.category),
                source_digest=source_digest,
                installed_digest=installed,
            )
        snapshot = SyncSnapshot(
            source=src.id, commit=commit, items=tuple(items.values())
        )
        return SyncPreview(snapshot=snapshot, warnings=tuple(warnings))

    def apply_sync(
        self,
        snapshot: SyncSnapshot,
        *,
        with_scripts: bool = False,
        allow_scripts: bool = False,
        confirm_dangerous: bool = False,
    ) -> SyncResult:
        """Apply exactly *snapshot*, one staged and validated package at a time."""
        try:
            src = self._source(snapshot.source)
            catalog = self._catalog(src)
        except _Refused as exc:
            return SyncResult(source=snapshot.source, error=exc.error)
        commit = _catalog_commit(catalog)
        if commit != snapshot.commit:
            return SyncResult(
                source=src.id,
                commit=commit,
                error=SkillError(
                    ErrorCode.CHANGED.value,
                    f"The catalog of {src.id} changed since the preview; preview again",
                    {"commit": commit, "snapshot_commit": snapshot.commit},
                ),
            )
        outcomes: list[SyncOutcome] = []
        for item in snapshot.items:
            pid = (
                skill_id(SkillKind.IMPORTED, item.name, source=src.id)
                if is_skill_name(item.name)
                else ""
            )
            if item.status == SYNC_UNCHANGED:
                outcomes.append(SyncOutcome(item.name, pid, "unchanged"))
                continue
            if item.status == SYNC_INVALID:
                outcomes.append(
                    SyncOutcome(
                        item.name,
                        pid,
                        "skipped",
                        SkillError(ErrorCode.INVALID_PACKAGE.value, item.reason),
                    )
                )
                continue
            updating = item.status == SYNC_UPDATED
            result = self._install(
                src.id,
                item.name,
                category=item.category,
                with_scripts=with_scripts,
                allow_scripts=allow_scripts,
                confirm_dangerous=confirm_dangerous,
                replace=updating,
                expected_digest=item.source_digest,
                expected_installed_digest=item.installed_digest if updating else None,
            )
            if result.ok:
                outcomes.append(SyncOutcome(item.name, pid, result.action))
            else:
                outcomes.append(SyncOutcome(item.name, pid, "failed", result.error))
        return SyncResult(source=src.id, commit=commit, outcomes=tuple(outcomes))

    # ── Local authoring ──────────────────────────────────────────

    def _stage_local(
        self, area: Path, checked: _CheckedDraft, copy_from: Path | None
    ) -> Path:
        staged = area / f"{_STAGING_PREFIX}{checked.draft.name}-{_token()}"
        staged.mkdir()
        try:
            if copy_from is not None:
                for item in _scan_package(copy_from):
                    if item.rel in ("SKILL.md", "skill.md", "skill.toml"):
                        continue
                    _write_file(staged / item.rel, _read_regular(item.path))
            for rel, data in _render_local(checked).items():
                _write_file(staged / rel, data)
        except BaseException:
            shutil.rmtree(staged, ignore_errors=True)
            raise
        return staged

    def _check_staged(
        self, staged: Path, checked: _CheckedDraft, confirm_dangerous: bool
    ) -> SkillPackage:
        package = self._load_dir(SkillKind.LOCAL, checked.draft.name, "", staged)
        if package.problems or package.manifest is None:
            raise _refuse(
                ErrorCode.INVALID_PACKAGE,
                "The skill would not load: " + "; ".join(package.problems),
                problems=list(package.problems),
            )
        dangerous = has_dangerous_capabilities(package.manifest)
        if dangerous and not confirm_dangerous:
            raise _refuse(
                ErrorCode.CONFIRMATION_REQUIRED,
                f"The skill requests dangerous capabilities {dangerous}; confirm "
                "them explicitly",
                capabilities=dangerous,
            )
        return package

    def _same_name_warnings(self, name: str, own_id: str) -> tuple[str, ...]:
        others = [
            package.id
            for package in self.list()
            if package.name == name and package.id != own_id
        ]
        if not others:
            return ()
        return (
            f"Other packages are also named {name!r} ({', '.join(others)}); "
            "select skills by ID",
        )

    def create_local(
        self,
        name: str,
        description: str,
        body: str = "",
        *,
        requirements: Mapping[str, Any] | None = None,
        allowed_tools: Sequence[str] | None = None,
        required_capabilities: Sequence[str] | None = None,
        steps: Sequence[Mapping[str, Any]] | None = None,
        confirm_dangerous: bool = False,
    ) -> MutationResult:
        """Write a new ``local:<name>`` package."""
        pid = skill_id(SkillKind.LOCAL, name) if is_skill_name(name) else ""
        try:
            checked = _check_draft(
                SkillDraft(
                    name=name,
                    description=description,
                    body=body,
                    requirements=requirements,
                    # Shapes are checked by _check_draft; the caller is
                    # untrusted (chat, web).
                    allowed_tools=allowed_tools,  # type: ignore[arg-type]
                    required_capabilities=required_capabilities,  # type: ignore[arg-type]
                    steps=steps,  # type: ignore[arg-type]
                )
            )
            with self._mutation():
                area = self._area(LOCAL_AREA)
                target = area / checked.draft.name
                if os.path.lexists(target):
                    raise _refuse(
                        ErrorCode.ALREADY_EXISTS,
                        f"{pid} already exists; edit it instead",
                        package_id=pid,
                    )
                staged = self._stage_local(area, checked, None)
                try:
                    self._check_staged(staged, checked, confirm_dangerous)
                    _fsync_tree(staged)
                    self._publish(staged, target)
                finally:
                    shutil.rmtree(staged, ignore_errors=True)
            return MutationResult(
                action="created",
                package_id=pid,
                package=self.get(pid),
                warnings=self._same_name_warnings(checked.draft.name, pid),
            )
        except _Refused as exc:
            return MutationResult(action="created", package_id=pid, error=exc.error)
        except OSError as exc:
            return MutationResult(
                action="created",
                package_id=pid,
                error=SkillError(ErrorCode.IO_ERROR.value, _short(exc)),
            )

    def update_local(
        self,
        package_id: str,
        *,
        expected_digest: str,
        description: str | None = None,
        body: str | None = None,
        requirements: Mapping[str, Any] | None = None,
        allowed_tools: Sequence[str] | None = None,
        required_capabilities: Sequence[str] | None = None,
        confirm_dangerous: bool = False,
    ) -> MutationResult:
        """Edit a local package. Refused unless *expected_digest* is current.

        A field left as ``None`` keeps its value. Files other than the skill
        definition (references, assets) are kept.
        """
        try:
            try:
                parsed = parse_skill_id(package_id)
            except ValueError as exc:
                raise _refuse(ErrorCode.INVALID_ID, str(exc)) from None
            if parsed.kind is not SkillKind.LOCAL:
                raise _refuse(
                    ErrorCode.NOT_EDITABLE,
                    "Only local skills can be edited. Create a local copy instead.",
                )
            name = parsed.name
            target = self._skills_dir / LOCAL_AREA / name
            with self._mutation():
                current = self.get(package_id)
                if current is None:
                    raise _not_found_refusal(package_id)
                if current.manifest is None:
                    raise _refuse(
                        ErrorCode.INVALID_PACKAGE,
                        f"{package_id} does not load; fix or remove it: "
                        + "; ".join(current.problems),
                        problems=list(current.problems),
                    )
                if (
                    not isinstance(expected_digest, str)
                    or expected_digest != current.digest
                ):
                    raise _refuse(
                        ErrorCode.DIGEST_MISMATCH,
                        f"{package_id} changed since you read it; reload and retry",
                        digest=current.digest,
                    )
                draft = _draft_from_manifest(current.manifest)
                changes: dict[str, Any] = {}
                if description is not None:
                    changes["description"] = description
                if body is not None:
                    changes["body"] = body
                if requirements is not None:
                    changes["requirements"] = requirements
                if allowed_tools is not None:
                    changes["allowed_tools"] = allowed_tools
                if required_capabilities is not None:
                    changes["required_capabilities"] = required_capabilities
                checked = _check_draft(dataclasses.replace(draft, **changes))
                area = self._area(LOCAL_AREA)
                staged = self._stage_local(area, checked, target)
                try:
                    self._check_staged(staged, checked, confirm_dangerous)
                    _fsync_tree(staged)
                    self._publish(staged, target)
                finally:
                    shutil.rmtree(staged, ignore_errors=True)
            return MutationResult(
                action="updated",
                package_id=package_id,
                package=self.get(package_id),
                warnings=self._same_name_warnings(name, package_id),
            )
        except _Refused as exc:
            return MutationResult(
                action="updated", package_id=str(package_id)[:128], error=exc.error
            )
        except (OSError, _TreeError) as exc:
            return MutationResult(
                action="updated",
                package_id=str(package_id)[:128],
                error=SkillError(ErrorCode.IO_ERROR.value, _short(exc)),
            )

    # ── Remove ───────────────────────────────────────────────────

    def remove(self, package_id: str) -> MutationResult:
        """Delete a local or imported package that no agent is assigned."""
        try:
            try:
                parsed = parse_skill_id(package_id)
            except ValueError as exc:
                raise _refuse(ErrorCode.INVALID_ID, str(exc)) from None
            if parsed.kind in (SkillKind.BUILTIN, SkillKind.WORKSPACE):
                raise _refuse(
                    ErrorCode.NOT_REMOVABLE,
                    f"{parsed.kind.value} skills cannot be removed"
                    + (
                        "; delete the folder from ./skills yourself"
                        if parsed.kind is SkillKind.WORKSPACE
                        else ""
                    ),
                )
            located = self._path_for(package_id)
            if located is None:
                raise _not_found_refusal(package_id)
            _kind, name, _source, target = located
            with self._mutation():
                if not os.path.lexists(target):
                    raise _not_found_refusal(package_id)
                agents = self._assigned(package_id)
                if agents:
                    names = ", ".join(agent["name"] or agent["id"] for agent in agents)
                    raise _refuse(
                        ErrorCode.ASSIGNED,
                        f"{package_id} is assigned to {names}. Unassign it first.",
                        agents=agents,
                    )
                trash = target.parent / f"{_REMOVING_PREFIX}{name}-{_token()}"
                os.rename(target, trash)
                _fsync_dir(target.parent)
                shutil.rmtree(trash, ignore_errors=True)
            return MutationResult(action="removed", package_id=package_id)
        except _Refused as exc:
            return MutationResult(
                action="removed",
                package_id=str(package_id)[:128],
                error=exc.error,
                agents=tuple(exc.error.details.get("agents", ())),
            )
        except OSError as exc:
            return MutationResult(
                action="removed",
                package_id=str(package_id)[:128],
                error=SkillError(ErrorCode.IO_ERROR.value, _short(exc)),
            )

    # ── Validation ───────────────────────────────────────────────

    def validate(self, target: str | Path | SkillDraft) -> ValidationResult:
        """Dry run: load, check requirements, capabilities and references."""
        if isinstance(target, SkillDraft):
            return self._validate_draft(target)
        if isinstance(target, Path):
            return self._validate_path(target)
        package = self.get(target) if isinstance(target, str) else None
        if package is None:
            return ValidationResult(valid=False, error=_not_found(str(target)))
        return self._validation(package)

    def _validation(
        self, package: SkillPackage, *, package_id: str | None = None
    ) -> ValidationResult:
        warnings: list[str] = []
        dangerous: list[str] = []
        if package.manifest is not None:
            warnings.extend(_reference_warnings(package.manifest, package.requirements))
            dangerous = has_dangerous_capabilities(package.manifest)
            if dangerous and package.kind in (SkillKind.LOCAL, SkillKind.IMPORTED):
                warnings.append(
                    f"Requests dangerous capabilities {dangerous}: creating or "
                    "installing it needs explicit confirmation"
                )
        return ValidationResult(
            valid=package.eligible,
            package_id=package_id if package_id is not None else package.id,
            name=package.name,
            problems=package.problems,
            warnings=tuple(warnings),
            requirements=package.requirements,
            dangerous_capabilities=tuple(dangerous),
            digest=package.digest,
        )

    def _validate_draft(self, draft: SkillDraft) -> ValidationResult:
        try:
            checked = _check_draft(draft)
        except _Refused as exc:
            problems = exc.error.details.get("problems") or [exc.error.message]
            return ValidationResult(
                valid=False,
                name=str(draft.name)[:80],
                problems=tuple(str(item) for item in problems),
                error=exc.error,
            )
        with tempfile.TemporaryDirectory(prefix="alp-skill-validate-") as tmp:
            root = Path(tmp) / checked.draft.name
            for rel, data in _render_local(checked).items():
                _write_file(root / rel, data)
            package = self._load_dir(SkillKind.LOCAL, checked.draft.name, "", root)
            return self._validation(
                package, package_id=skill_id(SkillKind.LOCAL, checked.draft.name)
            )

    def _validate_path(self, path: Path) -> ValidationResult:
        from alp.skills.loader import load_skill_directory

        path = path.expanduser()
        if os.path.islink(path) or not path.is_dir():
            return ValidationResult(
                valid=False,
                problems=("The path is not a skill package folder",),
            )
        try:
            files = _scan_package(path)
            digest = _digest(files)
            manifest = load_skill_directory(path)
        except Exception as exc:
            return ValidationResult(valid=False, problems=(_short(exc),))
        name = manifest.name
        if not is_skill_name(name):
            return ValidationResult(
                valid=False,
                name=str(name)[:80],
                problems=(f"{str(name)[:80]!r} is not a valid skill name",),
            )
        package = self._finish(
            skill_id(SkillKind.LOCAL, name),
            SkillKind.LOCAL,
            name,
            "",
            str(path),
            manifest,
            [],
            {"trust_tier": TrustTier.UNREVIEWED.value},
            digest,
            has_scripts=(path / SCRIPTS_DIR).is_dir(),
        )
        return self._validation(package, package_id="")


# ── Module helpers ────────────────────────────────────────────────


def _not_found(package_id: str) -> SkillError:
    return SkillError(
        ErrorCode.NOT_FOUND.value,
        f"No installed skill package has the ID {str(package_id)[:128]!r}",
    )


def _not_found_refusal(package_id: str) -> _Refused:
    return _Refused(_not_found(package_id))


def _read_provenance(path: Path) -> tuple[dict[str, Any] | None, str | None]:
    record_path = path / PROVENANCE_FILE
    try:
        st = os.lstat(record_path)
    except FileNotFoundError:
        return None, "The package has no install record (.source)"
    except OSError as exc:
        return None, f"Cannot read the install record: {exc.strerror}"
    if not stat.S_ISREG(st.st_mode):
        return None, "The install record is not a regular file"
    try:
        data = _read_regular(record_path, MAX_PROVENANCE_BYTES)
        record = tomllib.loads(data.decode("utf-8"))
    except (OSError, _TreeError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        return None, "The install record is unreadable"
    return record, None


_PROVENANCE_TEXT = (
    "kind",
    "source",
    "name",
    "category",
    "commit",
    "source_digest",
    "package_digest",
    "installed_at",
    "trust_tier",
)
_PROVENANCE_LISTS = ("translated_tools", "untranslated_tools", "dangerous_capabilities")


def _clean_provenance(record: Mapping[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key in _PROVENANCE_TEXT:
        value = record.get(key)
        if isinstance(value, str):
            out[key] = value[:256]
    out["scripts_imported"] = record.get("scripts_imported") is True
    for key in _PROVENANCE_LISTS:
        value = record.get(key)
        if isinstance(value, list):
            out[key] = [str(item)[:128] for item in value[:64]]
    out.setdefault("trust_tier", TrustTier.UNREVIEWED.value)
    return out


def _known_tools() -> set[str]:
    try:
        import alp.tools  # noqa: F401
        from alp.core.registry import ToolRegistry

        return set(ToolRegistry.keys())
    except Exception:
        return set()


def _known_connectors() -> set[str]:
    try:
        import alp.connectors  # noqa: F401
        from alp.core.registry import ConnectorRegistry

        return set(ConnectorRegistry.keys())
    except Exception:
        return set()


def _reference_warnings(
    manifest: SkillManifest, requirements: SkillRequirements
) -> list[str]:
    """Names the skill uses that this installation does not know (cheap check)."""
    warnings: list[str] = []
    tools = _known_tools()
    if tools:
        referenced = [step.tool_name for step in manifest.steps if step.tool_name]
        referenced += list(requirements.requires.tools) + list(
            requirements.optional.tools
        )
        unknown = sorted({name for name in referenced if name not in tools})
        if unknown:
            warnings.append(
                f"Unknown tools {unknown}: they must come from an MCP server or "
                "a connector, or the skill cannot use them"
            )
    connectors = _known_connectors()
    if connectors:
        named = list(requirements.requires.connectors) + list(
            requirements.optional.connectors
        )
        unknown = sorted({name for name in named if name not in connectors})
        if unknown:
            warnings.append(f"Unknown connectors {unknown}")
    return warnings


def overlay_dir_for(config: Any) -> Path | None:
    """The folder ``[learning.skills] overlay_dir`` names, if any."""
    learning = getattr(getattr(config, "learning", None), "skills", None)
    overlay = getattr(learning, "overlay_dir", "") or ""
    return Path(overlay).expanduser() if overlay else None


def skill_manager_for(
    packages: Iterable[SkillPackage],
    bus: EventBus,
    *,
    overlay_dir: Path | None = None,
) -> SkillManager:
    """A :class:`SkillManager` holding exactly *packages*.

    Skills in a dependency cycle are dropped and optimization overlays apply.
    The manager gets copies, so overlays never change the packages themselves.
    """
    from alp.skills.manager import SkillManager

    return SkillManager(
        bus,
        [
            copy.deepcopy(package.manifest)
            for package in packages
            if package.manifest is not None
        ],
        overlay_dir=overlay_dir,
    )


def chat_skill_manager(
    config: Any,
    bus: EventBus,
    tools: Iterable[BaseTool],
    *,
    service: SkillPackageService | None = None,
) -> tuple[SkillManager, SkillSelection]:
    """The skills ``[skills].active`` gives a chat with these *tools*.

    Only installed, eligible packages whose required tools and connectors the
    chat has are loaded. Nothing is downloaded.
    """
    if service is None:
        service = SkillPackageService.from_config(config)
    selection = service.select_active(
        getattr(config.skills, "active", ""), toolkit=toolkit_view(tools)
    )
    for skipped in selection.skipped:
        logger.warning("Skill %s not activated: %s", skipped.package_id, skipped.reason)
    manager = skill_manager_for(
        selection.packages, bus, overlay_dir=overlay_dir_for(config)
    )
    return manager, selection


def installed_skill_names(
    config: Any, *, service: SkillPackageService | None = None
) -> frozenset[str]:
    """Names of the installed packages without problems.

    Trace-driven optimization (``alp optimize skills`` and
    ``[learning.skills] auto_optimize``) writes overlays only for these.
    Overlays are keyed by name, so one applies to every package of that name.
    """
    if service is None:
        service = SkillPackageService.from_config(config)
    return frozenset(package.name for package in service.list() if package.eligible)


def agent_store_assignments(config: Any) -> Assignments | None:
    """Look up skill assignments in the agent store named by *config*."""
    settings = getattr(config, "agent_manager", None)
    if settings is None or not getattr(settings, "enabled", False):
        return None
    db_path = Path(str(settings.db_path)).expanduser()

    def assignments(package_id: str) -> list[dict[str, Any]]:
        if not db_path.exists():
            return []
        from alp.agents.manager import AgentManager

        manager = AgentManager(db_path=str(db_path))
        try:
            return [
                {"id": item["agent_id"], "name": item["agent_name"]}
                for item in manager.list_skill_assignments(skill_id=package_id)
            ]
        finally:
            manager.close()

    return assignments


__all__ = [
    "COPIED_SUBDIRS",
    "LOCAL_AREA",
    "MAX_FILE_BYTES",
    "MAX_PACKAGE_BYTES",
    "MAX_PACKAGE_FILES",
    "PROVENANCE_FILE",
    "SOURCE_KINDS",
    "CatalogEntry",
    "ErrorCode",
    "InfoResult",
    "InstallPreview",
    "InstallResult",
    "MutationResult",
    "PackageFile",
    "RefreshOutcome",
    "RefreshResult",
    "SearchResult",
    "SkillDraft",
    "SkillError",
    "SkillPackage",
    "SkillPackageService",
    "SkillSelection",
    "SkippedSkill",
    "SourceStatus",
    "SyncItem",
    "SyncOutcome",
    "SyncPreview",
    "SyncResult",
    "SyncSnapshot",
    "ValidationResult",
    "agent_store_assignments",
    "chat_skill_manager",
    "default_resolver",
    "installed_skill_names",
    "overlay_dir_for",
    "skill_manager_for",
    "source_id_for",
]

"""Fake catalog sources for skill package tests. Nothing here touches the network."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from alp.skills.packages import SkillPackageService
from alp.skills.sources.base import ResolvedSkill, SourceResolver


class FakeResolver(SourceResolver):
    """A source whose cache is a folder of ``skills/<category>/<name>/SKILL.md``.

    ``sync()`` never downloads: it raises ``sync_error`` or sets
    ``refresh_warning`` to ``sync_warning``, and counts its calls.
    """

    def __init__(self, cache_root: Path, name: str = "hermes") -> None:
        self.name = name
        self._cache_root = Path(cache_root)
        self.commit = "abc123"
        self.sync_error: Exception | None = None
        self.sync_warning = ""
        self.syncs = 0
        self.list_error: Exception | None = None

    def cache_dir(self) -> Path:
        return self._cache_root

    def sync(self) -> None:
        self.syncs += 1
        self.refresh_warning = ""
        if self.sync_error is not None:
            raise self.sync_error
        self.refresh_warning = self.sync_warning

    def list_skills(self) -> list[ResolvedSkill]:
        if self.list_error is not None:
            raise self.list_error
        root = self._cache_root / "skills"
        if not root.is_dir():
            return []
        found: list[ResolvedSkill] = []
        for category in sorted(p for p in root.iterdir() if p.is_dir()):
            for folder in sorted(p for p in category.iterdir() if p.is_dir()):
                md = folder / "SKILL.md"
                if not md.is_file():
                    continue
                text = md.read_text(encoding="utf-8")
                meta = yaml.safe_load(text.split("---")[1]) or {}
                found.append(
                    ResolvedSkill(
                        name=str(meta.get("name", folder.name)),
                        source=self.name,
                        path=folder,
                        category=category.name,
                        description=str(meta.get("description", "")),
                        commit=self.commit,
                    )
                )
        return found


def write_upstream(
    cache_root: Path,
    name: str,
    *,
    category: str = "research",
    description: str | None = None,
    body: str = "Read the notes, then summarise them.",
    frontmatter: dict[str, Any] | None = None,
    files: dict[str, str] | None = None,
) -> Path:
    """Write one upstream skill into a fake cache and return its folder."""
    folder = cache_root / "skills" / category / name
    folder.mkdir(parents=True, exist_ok=True)
    meta: dict[str, Any] = {
        "name": name,
        "description": description or f"The {name} skill",
    }
    meta.update(frontmatter or {})
    text = "---\n" + yaml.safe_dump(meta, sort_keys=False) + "---\n\n" + body + "\n"
    (folder / "SKILL.md").write_text(text, encoding="utf-8")
    for rel, content in (files or {}).items():
        path = folder / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    return folder


def make_service(
    tmp_path: Path,
    *,
    sources: list[dict[str, Any]] | None = None,
    assignments: Any = None,
    workspace_dir: Path | None = None,
    builtin_dir: Path | None = None,
) -> tuple[SkillPackageService, dict[str, FakeResolver]]:
    """A service over ``tmp_path/skills`` whose sources are fake resolvers.

    Each source's cache lives in ``tmp_path/cache/<source id>``. The returned
    dict maps source IDs to their resolvers (built on first use).
    """
    resolvers: dict[str, FakeResolver] = {}

    def factory(source_id: str, kind: str, url: str, cache_root: Path):
        resolver = resolvers.get(source_id)
        if resolver is None:
            resolver = FakeResolver(cache_root / source_id, kind)
            resolvers[source_id] = resolver
        return resolver

    service = SkillPackageService(
        skills_dir=tmp_path / "skills",
        workspace_dir=workspace_dir,
        sources=sources if sources is not None else [{"source": "hermes"}],
        cache_dir=tmp_path / "cache",
        assignments=assignments,
        builtin_dir=builtin_dir,
        resolver_factory=factory,
    )
    return service, resolvers


def resolver_for(service: SkillPackageService, source_id: str) -> FakeResolver:
    """The fake resolver the service uses for *source_id*."""
    return service._resolver(service._sources[source_id])  # type: ignore[return-value]

"""Source resolver ABC + ResolvedSkill dataclass."""

from __future__ import annotations

import logging
import shutil
import subprocess
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# How long one clone or pull may take, in seconds.
GIT_TIMEOUT = 600.0


@dataclass(slots=True)
class ResolvedSkill:
    """A skill found in an upstream source, ready to import.

    Lightweight — does not include the full SKILL.md body.  The importer
    reads the file from *path* when actually installing.
    """

    name: str
    source: str
    path: Path
    category: str
    description: str
    commit: str
    sidecar_data: dict[str, Any] = field(default_factory=dict)


class SourceResolver(ABC):
    """Abstract base for a skill source resolver.

    Implementations clone or pull an upstream repo into a cache directory,
    walk the cache to find SKILL.md files, and return ResolvedSkill objects
    that the importer can install.
    """

    name: str = ""
    refresh_warning: str = ""

    @abstractmethod
    def cache_dir(self) -> Path:
        """Where this source clones its repo."""

    @abstractmethod
    def sync(self) -> None:
        """Clone or pull the upstream repo into the cache."""

    @abstractmethod
    def list_skills(self) -> list[ResolvedSkill]:
        """Walk the cache directory and return all discoverable skills."""

    def _sync_git_cache(self, repo_url: str) -> None:
        """Refresh a usable cache best-effort; an initial clone must succeed."""
        cache = self.cache_dir()
        self.refresh_warning = ""
        if (cache / ".git").exists():
            try:
                subprocess.run(
                    ["git", "-C", str(cache), "pull", "--ff-only"],
                    check=True,
                    capture_output=True,
                    text=True,
                    timeout=GIT_TIMEOUT,
                )
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
                if not self.list_skills():
                    raise
                self.refresh_warning = (
                    f"Could not refresh {self.name}; using the existing skill "
                    "cache, which may be stale."
                )
                logging.getLogger(__name__).warning(self.refresh_warning)
        else:
            cache.parent.mkdir(parents=True, exist_ok=True)
            try:
                subprocess.run(
                    ["git", "clone", repo_url, str(cache)],
                    check=True,
                    timeout=GIT_TIMEOUT,
                )
            except subprocess.TimeoutExpired:
                # The killed git leaves a half-made clone, which the next
                # refresh would take for a cache and try to pull.
                shutil.rmtree(cache, ignore_errors=True)
                raise

    def resolve(self, query: str) -> list[ResolvedSkill]:
        """Filter list_skills() by name (substring match).

        Empty *query* returns all skills.
        """
        all_skills = self.list_skills()
        if not query:
            return all_skills
        q = query.lower()
        return [s for s in all_skills if q in s.name.lower()]

    def filter_by_category(self, category: str) -> list[ResolvedSkill]:
        """Return skills whose category exactly matches *category*."""
        return [s for s in self.list_skills() if s.category == category]


__all__ = ["ResolvedSkill", "SourceResolver"]

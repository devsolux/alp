"""Skill source resolvers — Hermes, OpenClaw, generic GitHub."""

from alp.skills.sources.base import ResolvedSkill, SourceResolver
from alp.skills.sources.github import GitHubResolver
from alp.skills.sources.hermes import HERMES_REPO_URL, HermesResolver
from alp.skills.sources.openclaw import OPENCLAW_REPO_URL, OpenClawResolver

__all__ = [
    "GitHubResolver",
    "HERMES_REPO_URL",
    "HermesResolver",
    "OPENCLAW_REPO_URL",
    "OpenClawResolver",
    "ResolvedSkill",
    "SourceResolver",
]

"""Skill security — capability validation and trust tiers."""

from __future__ import annotations

from enum import Enum

from alp.security.capabilities import Capability
from alp.skills.types import SkillManifest

KNOWN_CAPABILITIES: frozenset[str] = frozenset(cap.value for cap in Capability)

# Capabilities an unreviewed skill may only request after the user confirms.
DANGEROUS_CAPABILITIES: frozenset[str] = frozenset(
    {
        Capability.CODE_EXECUTE.value,
        Capability.FILE_WRITE.value,
        Capability.SYSTEM_ADMIN.value,
    }
)


class TrustTier(str, Enum):
    """Trust tier for a skill, ordered from most to least trusted."""

    BUNDLED = "bundled"
    WORKSPACE = "workspace"
    UNREVIEWED = "unreviewed"


def classify_trust_tier(
    *,
    is_bundled: bool = False,
    is_workspace: bool = False,
) -> TrustTier:
    """Return the trust tier for a skill based on its provenance.

    Priority (highest to lowest): bundled > workspace > unreviewed.
    """
    if is_bundled:
        return TrustTier.BUNDLED
    if is_workspace:
        return TrustTier.WORKSPACE
    return TrustTier.UNREVIEWED


def validate_capabilities(manifest: SkillManifest, allowed: set[str]) -> list[str]:
    """Return a list of capabilities required by *manifest* that are not in *allowed*.

    An empty list means the manifest is fully authorized.
    """
    return [cap for cap in manifest.required_capabilities if cap not in allowed]


def unknown_capabilities(manifest: SkillManifest) -> list[str]:
    """Return the capabilities *manifest* requests that ALP does not define."""
    return [
        cap for cap in manifest.required_capabilities if cap not in KNOWN_CAPABILITIES
    ]


def has_dangerous_capabilities(manifest: SkillManifest) -> list[str]:
    """Return the subset of *manifest*'s required capabilities that are dangerous."""
    return [
        cap for cap in manifest.required_capabilities if cap in DANGEROUS_CAPABILITIES
    ]


__all__ = [
    "DANGEROUS_CAPABILITIES",
    "KNOWN_CAPABILITIES",
    "TrustTier",
    "classify_trust_tier",
    "has_dangerous_capabilities",
    "unknown_capabilities",
    "validate_capabilities",
]

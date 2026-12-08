"""Tests for skill security — capability validation and trust tiers."""

from __future__ import annotations

from alp.security.capabilities import Capability
from alp.skills.security import (
    DANGEROUS_CAPABILITIES,
    KNOWN_CAPABILITIES,
    TrustTier,
    classify_trust_tier,
    has_dangerous_capabilities,
    unknown_capabilities,
    validate_capabilities,
)
from alp.skills.types import SkillManifest


class TestTrustTiers:
    def test_bundled_tier(self):
        assert classify_trust_tier(is_bundled=True) == TrustTier.BUNDLED

    def test_unreviewed_tier(self):
        assert classify_trust_tier() == TrustTier.UNREVIEWED

    def test_workspace_tier(self):
        assert classify_trust_tier(is_workspace=True) == TrustTier.WORKSPACE


class TestCapabilityValidation:
    def test_valid_capabilities(self):
        manifest = SkillManifest(name="test", required_capabilities=["network:fetch"])
        allowed = {"network:fetch", "file:read"}
        assert validate_capabilities(manifest, allowed) == []

    def test_missing_capability(self):
        manifest = SkillManifest(name="test", required_capabilities=["code:execute"])
        allowed = {"network:fetch"}
        violations = validate_capabilities(manifest, allowed)
        assert "code:execute" in violations


class TestKnownCapabilities:
    def test_known_labels_are_alps_capabilities(self):
        assert KNOWN_CAPABILITIES == {cap.value for cap in Capability}

    def test_dangerous_labels_are_known(self):
        """Regression: the danger gate listed labels no ALP tool uses."""
        assert DANGEROUS_CAPABILITIES <= KNOWN_CAPABILITIES

    def test_unknown_capabilities(self):
        manifest = SkillManifest(
            name="test",
            required_capabilities=["file:read", "shell:execute", "filesystem:write"],
        )
        assert unknown_capabilities(manifest) == ["shell:execute", "filesystem:write"]


class TestDangerousCapabilities:
    def test_detects_dangerous(self):
        manifest = SkillManifest(
            name="test",
            required_capabilities=[
                "code:execute",
                "file:write",
                "system:admin",
                "network:fetch",
            ],
        )
        assert has_dangerous_capabilities(manifest) == [
            "code:execute",
            "file:write",
            "system:admin",
        ]

    def test_no_dangerous(self):
        manifest = SkillManifest(
            name="test", required_capabilities=["network:fetch", "file:read"]
        )
        assert has_dangerous_capabilities(manifest) == []

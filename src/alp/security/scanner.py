"""Concrete security scanners — secrets and PII detection."""

from __future__ import annotations

import logging
import re

from alp import _rust_bridge
from alp.security._stubs import BaseScanner
from alp.security.types import ScanFinding, ScanResult, ThreatLevel

logger = logging.getLogger(__name__)


class _RegexScanner(BaseScanner):
    """Prefer the native scanner and fall back to equivalent Python regexes."""

    PATTERNS: dict[str, tuple[str, ThreatLevel, str]] = {}
    PYTHON_PATTERN_PREFIXES: dict[str, str] = {}
    _rust_class_name = ""

    def __init__(self) -> None:
        self._patterns = [
            (
                name,
                re.compile(self.PYTHON_PATTERN_PREFIXES.get(name, "") + pattern),
                threat,
                description,
            )
            for name, (pattern, threat, description) in self.PATTERNS.items()
        ]
        self._rust_impl = None
        if _rust_bridge.RUST_AVAILABLE:
            try:
                rust_class = getattr(
                    _rust_bridge.get_rust_module(), self._rust_class_name
                )
                self._rust_impl = rust_class()
            except Exception as exc:  # noqa: BLE001 - Python scanner remains available
                logger.warning(
                    "Rust %s unavailable (%s); using Python fallback",
                    self.scanner_id,
                    type(exc).__name__,
                )

    @staticmethod
    def _valid_match(name: str, text: str, match: re.Match[str]) -> bool:
        if name != "ipv4_address":
            return True
        octets = match.group(0).split(".")
        if any(
            not octet.isascii() or not octet.isdigit() or int(octet) > 255
            for octet in octets
        ):
            return False
        start, end = match.span()
        joined_before = (
            start >= 2 and text[start - 1] == "." and text[start - 2] in "0123456789"
        )
        joined_after = (
            end + 1 < len(text) and text[end] == "." and text[end + 1] in "0123456789"
        )
        return not (joined_before or joined_after)

    def _scan_python(self, text: str) -> ScanResult:
        findings = []
        for name, regex, threat, description in self._patterns:
            for match in regex.finditer(text):
                if not self._valid_match(name, text, match):
                    continue
                findings.append(
                    ScanFinding(
                        pattern_name=name,
                        matched_text=match.group(0),
                        threat_level=threat,
                        start=match.start(),
                        end=match.end(),
                        description=description,
                    )
                )
        return ScanResult(findings=findings)

    def _redact_python(self, text: str) -> str:
        result = text
        for name, regex, _threat, _description in self._patterns:
            marker = f"[REDACTED:{name}]"

            def replace(match: re.Match[str]) -> str:
                if self._valid_match(name, result, match):
                    return marker
                return match.group(0)

            result = regex.sub(replace, result)
        return result

    def scan(self, text: str) -> ScanResult:
        """Scan *text* with Rust when available, otherwise use Python."""
        if self._rust_impl is not None:
            try:
                return _rust_bridge.scan_result_from_json(self._rust_impl.scan(text))
            except Exception as exc:  # noqa: BLE001 - fail over to equivalent patterns
                logger.warning(
                    "Rust %s scan failed (%s); using Python fallback",
                    self.scanner_id,
                    type(exc).__name__,
                )
                self._rust_impl = None
        return self._scan_python(text)

    def redact(self, text: str) -> str:
        """Redact *text* with Rust when available, otherwise use Python."""
        if self._rust_impl is not None:
            try:
                return self._rust_impl.redact(text)
            except Exception as exc:  # noqa: BLE001 - fail over to equivalent patterns
                logger.warning(
                    "Rust %s redaction failed (%s); using Python fallback",
                    self.scanner_id,
                    type(exc).__name__,
                )
                self._rust_impl = None
        return self._redact_python(text)


# ---------------------------------------------------------------------------
# SecretScanner
# ---------------------------------------------------------------------------


class SecretScanner(_RegexScanner):
    """Detect API keys, tokens, passwords, and other secrets in text."""

    scanner_id = "secrets"
    _rust_class_name = "SecretScanner"

    PATTERNS: dict[str, tuple[str, ThreatLevel, str]] = {
        "openai_key": (
            r"sk-[A-Za-z0-9_-]{20,}",
            ThreatLevel.CRITICAL,
            "OpenAI API key",
        ),
        "anthropic_key": (
            r"sk-ant-[A-Za-z0-9_-]{20,}",
            ThreatLevel.CRITICAL,
            "Anthropic API key",
        ),
        "aws_access_key": (
            r"AKIA[0-9A-Z]{16}",
            ThreatLevel.CRITICAL,
            "AWS access key",
        ),
        "github_token": (
            r"(?:ghp|gho|ghu|ghs|ghr|github_pat)_[A-Za-z0-9_]{36,}",
            ThreatLevel.CRITICAL,
            "GitHub token",
        ),
        "password_assignment": (
            r"""(?i:password|passwd|pwd)\s*[=:]\s*['"]([^'"]{4,})['"]""",
            ThreatLevel.HIGH,
            "Password assignment",
        ),
        "db_connection_string": (
            r"(?:postgres(?:ql)?|mysql|mongodb(?:\+srv)?|rediss?|amqps?)://[^\s]{10,}",
            ThreatLevel.HIGH,
            "Database connection string",
        ),
        # The whole PEM block, header to footer. The body cannot contain
        # "-----", so a header without a footer fails at the next dash run
        # instead of scanning to the end of the text. A truncated key (no
        # footer) still loses its header and the base64 lines after it.
        "private_key": (
            r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"
            r"(?:(?:[^-]|-{1,4}[^-])*-----END [A-Z0-9 ]*PRIVATE KEY-----"
            r"|(?:\s*(?:(?:Proc-Type|DEK-Info):[^\r\n]*|[A-Za-z0-9+/=]{16,}))*)",
            ThreatLevel.CRITICAL,
            "Private key",
        ),
        "slack_token": (
            r"xox[bpors]-[A-Za-z0-9\-]{10,}",
            ThreatLevel.HIGH,
            "Slack token",
        ),
        "stripe_key": (
            r"(?:sk|pk)_(?:test|live)_[A-Za-z0-9]{20,}",
            ThreatLevel.CRITICAL,
            "Stripe key",
        ),
        "alp_api_key": (
            r"alp_(?:sk|op)_[A-Za-z0-9_-]{20,}",
            ThreatLevel.CRITICAL,
            "ALP API key or operator token",
        ),
        "google_api_key": (
            r"AIza[0-9A-Za-z_-]{35}",
            ThreatLevel.CRITICAL,
            "Google API key",
        ),
        "huggingface_token": (
            r"hf_[A-Za-z0-9]{30,}",
            ThreatLevel.CRITICAL,
            "Hugging Face token",
        ),
        "generic_api_key": (
            r"""(?:api_key|secret_key|auth_token)\s*[=:]\s*['"]([^'"]{8,})['"]""",
            ThreatLevel.HIGH,
            "Generic API key/secret",
        ),
    }


# ---------------------------------------------------------------------------
# PIIScanner
# ---------------------------------------------------------------------------


class PIIScanner(_RegexScanner):
    """Detect personally identifiable information in text."""

    scanner_id = "pii"
    _rust_class_name = "PIIScanner"

    # Python's backtracking regex engine otherwise retries the unbounded email
    # local-part at every character in long non-email input. Restricting starts
    # to the beginning of each local-part run preserves matches and linearizes
    # that adversarial case; Rust's regex engine does not need this guard.
    PYTHON_PATTERN_PREFIXES = {"email": r"(?<![a-zA-Z0-9._%+-])"}

    PATTERNS: dict[str, tuple[str, ThreatLevel, str]] = {
        "email": (
            r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}",
            ThreatLevel.MEDIUM,
            "Email address",
        ),
        "us_ssn": (
            r"\b\d{3}-\d{2}-\d{4}\b",
            ThreatLevel.CRITICAL,
            "US Social Security Number",
        ),
        "credit_card_visa": (
            r"\b4\d{3}[\s-]?\d{4}[\s-]?\d{4}[\s-]?\d{4}\b",
            ThreatLevel.CRITICAL,
            "Visa credit card",
        ),
        "credit_card_mastercard": (
            r"\b5[1-5]\d{2}[\s-]?\d{4}[\s-]?\d{4}[\s-]?\d{4}\b",
            ThreatLevel.CRITICAL,
            "Mastercard credit card",
        ),
        "credit_card_amex": (
            r"\b3[47]\d{2}[\s-]?\d{6}[\s-]?\d{5}\b",
            ThreatLevel.CRITICAL,
            "Amex credit card",
        ),
        "us_phone": (
            r"\b(?:\+1[-.\s]?)?\(?\d{3}\)?[-.\s]?\d{3}[-.\s]?\d{4}\b",
            ThreatLevel.MEDIUM,
            "US phone number",
        ),
        "ipv4_address": (
            r"\b\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}\b",
            ThreatLevel.LOW,
            "IPv4 address",
        ),
    }


__all__ = ["PIIScanner", "SecretScanner"]

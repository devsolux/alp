"""Taint tracking — information flow control.

Prevents data leakage through tool chains.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum

from alp.security.scanner import SecretScanner


class TaintLabel(str, Enum):
    """Labels for tainted data."""

    PII = "pii"
    SECRET = "secret"
    USER_PRIVATE = "user_private"
    EXTERNAL = "external"


@dataclass(frozen=True)
class TaintSet:
    """Immutable set of taint labels attached to data."""

    labels: frozenset[TaintLabel] = field(default_factory=frozenset)

    def union(self, other: TaintSet) -> TaintSet:
        """Merge two taint sets."""
        return TaintSet(labels=self.labels | other.labels)

    def has(self, label: TaintLabel) -> bool:
        """Check if a specific label is present."""
        return label in self.labels

    def __bool__(self) -> bool:
        return bool(self.labels)

    @classmethod
    def from_labels(cls, *labels: TaintLabel) -> TaintSet:
        """Create from one or more labels."""
        return cls(labels=frozenset(labels))


# Sink policy: which taint labels are forbidden for each tool
# If a tool appears here, data with any of the listed labels MUST NOT
# be passed to that tool.
SINK_POLICY: dict[str, set[TaintLabel]] = {
    "web_search": {TaintLabel.PII, TaintLabel.SECRET},
    # http_request is the primary outbound-exfiltration sink (is_local=False):
    # tainted data must never be POSTed/GET-appended to an arbitrary URL.
    "http_request": {TaintLabel.PII, TaintLabel.SECRET},
    # A page address and a form field reach any site. Only secrets count: a
    # page that shows a phone number must not end the browsing.
    "browser_navigate": {TaintLabel.SECRET},
    "browser_type": {TaintLabel.SECRET},
    # Prompts and queries go to another company's service.
    "image_generate": {TaintLabel.SECRET},
    "mcp_directory_search": {TaintLabel.SECRET},
    "channel_send": {TaintLabel.SECRET},
    # These ask for approval first, but with --yes nobody sees what they run.
    "code_interpreter": {TaintLabel.SECRET},
    "repl": {TaintLabel.SECRET},
    "shell_exec": {TaintLabel.SECRET},
    # File writes can stage data for later exfiltration; block secrets.
    "file_write": {TaintLabel.SECRET},
    "apply_patch": {TaintLabel.SECRET},
}

# Patterns for auto-detecting taint in text. They run on every tool result, so
# none may look through the same text again from each position.
_PII_PATTERNS = [
    re.compile(r"\b\d{3}-\d{2}-\d{4}\b"),  # SSN
    re.compile(
        r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]++@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"
    ),  # email
    re.compile(r"\b\d{4}[\s-]?\d{4}[\s-]?\d{4}[\s-]?\d{4}\b"),  # credit card
    re.compile(r"\b\+?1?\s*\(?[2-9]\d{2}\)?\s*[-.\s]?\d{3}\s*[-.\s]?\d{4}\b"),  # phone
]

# The credential formats are the scanner's, so a new one is added only there.
# One match labels the whole run and ends its web access, so the patterns that
# also match ordinary pages are narrower here.
_SCANNER_PATTERNS = {
    name: pattern for name, (pattern, _, _) in SecretScanner.PATTERNS.items()
}

# "token=...", "api_key: ..." and the like. With a digit, a value counts from 8
# characters on. Without one it must be longer, because "key: Anthropic" is on
# many pages, and must not be one of these, which only stand for a value:
_NAMED = r"(?i:bearer|token|secret|key)\s*[=:]\s*"
_NO_VALUE = "|".join(
    (
        r"[=:$]",  # a == b, a::b, $TOKEN, ${TOKEN}
        r"(.)\1{3}",  # xxxxxxxx, ********
        r"[A-Z]{1,64}+[-_][A-Z_-]{0,64}+(?![A-Za-z])",  # API_KEY_GOES_HERE
        r"(?i:(?:(?:insert|enter|paste|replace[-_]with)[-_])?your[-_])",
        r"(?:self|this|process\.env)\.",  # self.token
        r"[\w.:]{1,128}+[(\[]",  # load_token()
    )
)
_SECRET_PATTERNS = [
    re.compile(pattern)
    for pattern in {
        **_SCANNER_PATTERNS,
        # Not "risk-assessment-and-planning" or "task-list-item-extension".
        "openai_key": r"(?<![aeiou])" + _SCANNER_PATTERNS["openai_key"],
        # Only with a password: most READMEs name "redis://localhost:6379".
        "db_connection_string": (
            r"(?:postgres(?:ql)?|mysql|mongodb(?:\+srv)?|rediss?|amqps?)"
            r"://[^\s:/@]{0,128}:[^\s/@]{1,256}@"
        ),
        "generic_api_key": _NAMED + r"(?=[^\s\d]{0,64}\d)\S{8,}",
        "generic_long_value": (
            _NAMED + rf"[\"']?(?!{_NO_VALUE})[^\s\"'`<>(){{}}\[\],;&|\\]{{16}}"
        ),
        # Only with a digit: not "api-getdynamictimezoneinformation".
        "generic_prefix": r"(?:sk|pk|api)[_-](?=[A-Za-z]{0,64}\d)[a-zA-Z0-9]{20,}",
        "generic_password": r"(?i:password)\s*[=:]\s*\S{8,}",
    }.values()
]


def check_taint(tool_name: str, taint: TaintSet) -> str | None:
    """Check if *taint* labels violate the sink policy for *tool_name*.

    Returns a violation description string, or None if clean.
    """
    forbidden = SINK_POLICY.get(tool_name)
    if forbidden is None:
        return None
    violations = taint.labels & forbidden
    if violations:
        labels_str = ", ".join(
            v.value for v in sorted(violations, key=lambda x: x.value)
        )
        return f"Data with labels [{labels_str}] cannot be sent to '{tool_name}'."
    return None


def declassify(taint: TaintSet, remove: TaintLabel, reason: str) -> TaintSet:
    """Remove a taint label with an explicit reason (for audit).

    The *reason* is not stored on the TaintSet itself but should be
    logged externally for accountability.
    """
    return TaintSet(labels=taint.labels - {remove})


def auto_detect_taint(text: str) -> TaintSet:
    """Auto-detect taint labels in text content.

    Uses regex patterns to detect PII and secrets in tool output.
    """
    labels: set[TaintLabel] = set()

    for pattern in _PII_PATTERNS:
        if pattern.search(text):
            labels.add(TaintLabel.PII)
            break

    for pattern in _SECRET_PATTERNS:
        if pattern.search(text):
            labels.add(TaintLabel.SECRET)
            break

    return TaintSet(labels=frozenset(labels))


def propagate_taint(
    input_taint: TaintSet,
    output_text: str,
) -> TaintSet:
    """Propagate taint: union of input taint with auto-detected output taint."""
    output_taint = auto_detect_taint(output_text)
    return input_taint.union(output_taint)


__all__ = [
    "SINK_POLICY",
    "TaintLabel",
    "TaintSet",
    "auto_detect_taint",
    "check_taint",
    "declassify",
    "propagate_taint",
]

"""Replaces credentials in log lines and approval previews."""

from __future__ import annotations

import re

from alp.security.scanner import SecretScanner

# The formats are the scanner's, so a new one is added only there. The
# anthropic_key goes first, because openai_key matches it as well.
_FORMATS = {
    name: SecretScanner.PATTERNS[name][0]
    for name in ("anthropic_key", *SecretScanner.PATTERNS)
}
# Not "risk-assessment-2024-planning" or "sk-fading-circle-container".
_FORMATS["openai_key"] = (
    r"(?<![aeiou])(?=sk-[A-Za-z_-]{0,128}\d)" + _FORMATS["openai_key"]
)
_FORMATS["bearer_token"] = r"Bearer\s+[a-zA-Z0-9_\-.]{20,}"

# An operator approves what the preview shows. So where a match is more than the
# secret, only the secret goes, and only when it holds nothing that a shell
# runs: in `password="; rm -rf ~; "` the "value" is a command. Group 1 stays.
_ACTIVE = r"""\s'"`$;|&<>()\\"""
_QUOTED = rf"""^([^'"]*['"])(?!\[REDACTED:)[^{_ACTIVE}]+(?=['"]$)"""
_PEM_BREAK = r"""(?:\\[nr]|[\s"',\\])*+"""
_SECRET_PARTS = {
    name: re.compile(pattern)
    for name, pattern in {
        "password_assignment": _QUOTED,
        "generic_api_key": _QUOTED,
        "db_connection_string": rf"^([a-z+]+://[^\s:/@]*:)[^/{_ACTIVE}]+(?=@)",
        "bearer_token": r"^(Bearer\s+)\S+",
        # Header, lines of base64 and footer. Other lines are not part of a key.
        "private_key": (
            r"^()-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"
            rf"(?:{_PEM_BREAK}"
            r"(?:(?:Proc-Type|DEK-Info):[ \w,-]*+|[A-Za-z0-9+/=]{16,}+))*+"
            rf"(?:{_PEM_BREAK}[A-Za-z0-9+/=]{{0,15}}+"
            rf"{_PEM_BREAK}-----END [A-Z0-9 ]*PRIVATE KEY-----)?"
        ),
    }.items()
}
_PATTERNS = {name: re.compile(pattern) for name, pattern in _FORMATS.items()}


class CredentialStripper:
    """Replaces every known credential in a text with ``[REDACTED:<format>]``."""

    def strip(self, text: str) -> str:
        for name, pattern in _PATTERNS.items():
            marker = f"[REDACTED:{name}]"
            part = _SECRET_PARTS.get(name)
            if part is None:
                text = pattern.sub(marker, text)
            else:
                text = pattern.sub(
                    lambda match: part.sub(rf"\1{marker}", match[0], count=1), text
                )
        return text


def wrap_tool_output(tool_name: str, content: str, success: bool = True) -> str:
    status = "success" if success else "error"
    header = f'<tool_result name="{tool_name}" status="{status}">'
    return f"{header}\n{content}\n</tool_result>"

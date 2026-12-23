"""ToolTranslator — translate external tool names to ALP equivalents.

External skill libraries (Hermes Agent, OpenClaw) reference tools by Claude
Code's standard tool names (Bash, Read, Write, etc.).  ALP uses
different names (shell_exec, file_read, file_write).  This module translates
those references in skill markdown bodies and ``allowed-tools`` fields.

The table covers Claude Code's standard tools. Every target is a built-in ALP
tool; a tool with no ALP equivalent (Task, NotebookEdit, TodoWrite) stays
untranslated, so the import reports it in ``missing_tools``.
"""

from __future__ import annotations

import re

# ---------------------------------------------------------------------------
# Translation table — external name → ALP name
# ---------------------------------------------------------------------------

TOOL_TRANSLATION: dict[str, str] = {
    "Bash": "shell_exec",
    "Read": "file_read",
    "Write": "file_write",
    "Edit": "apply_patch",
    "MultiEdit": "apply_patch",
    # ALP has no file-search tool; searches run through the shell (rg, find).
    "Glob": "shell_exec",
    "Grep": "shell_exec",
    "WebFetch": "http_request",
    "WebSearch": "web_search",
}

# Tool names that are also English verbs. "Read the file first" is an
# instruction, so in prose they count as tools only where the text says so.
_ENGLISH_WORDS = frozenset({"Read", "Write", "Edit"})


class ToolTranslator:
    """Rewrite tool references in markdown bodies and allowed-tools fields.

    Only whole words count, so 'Reader' stays as it is. 'Read', 'Write' and
    'Edit' are rewritten in code (`Read`, Read(...)), before "tool" and after
    "use" or "using".
    """

    def __init__(
        self,
        translation_table: dict[str, str] | None = None,
    ) -> None:
        self._table = dict(translation_table or TOOL_TRANSLATION)
        # Longest first, so that "MultiEdit" wins over a shorter name.
        names = sorted(self._table, key=len, reverse=True)
        words = "|".join(re.escape(n) for n in names if n in _ENGLISH_WORDS)
        others = "|".join(re.escape(n) for n in names if n not in _ENGLISH_WORDS)
        patterns = []
        if others:
            patterns.append(rf"\b(?:{others})\b")
        if words:
            patterns += [
                rf"(?<=`)(?:{words})(?=[`(])",
                rf"\b(?:{words})(?=\(|\s+tools?\b)",
                rf"(?:(?<=\b[Uu]se )|(?<=\b[Uu]sing ))(?:{words})\b",
            ]
        self._pattern = re.compile("|".join(patterns)) if patterns else None

    def translate_markdown(self, body: str) -> tuple[str, list[str]]:
        """Translate tool references in a markdown body.

        Returns
        -------
        tuple[str, list[str]]
            (rewritten body, list of untranslated tool names found)
        """
        if not body or self._pattern is None:
            return body, []

        def _sub(match: re.Match) -> str:
            return self._table[match.group()]

        new_body = self._pattern.sub(_sub, body)

        # Find untranslated tool-like references (CamelCase words that look
        # like tool names but aren't in the table).  Conservative heuristic:
        # words with internal uppercase (true CamelCase) followed by ' tool'
        # or a word boundary, length 3-30, not in the translation table.
        untranslated: list[str] = []
        # Require at least one uppercase letter after position 0 (true CamelCase)
        candidate_pattern = re.compile(r"\b([A-Z][a-z]+[A-Z][a-zA-Z]*)(?:\s+tool|\b)")
        for cand in candidate_pattern.findall(body):
            if cand not in self._table and cand not in untranslated:
                if 3 <= len(cand) <= 30:
                    untranslated.append(cand)
        return new_body, untranslated

    def translate_allowed_tools(self, allowed: str) -> tuple[str, list[str]]:
        """Translate the space-delimited allowed-tools field.

        Tokens may have parenthesized arguments like ``Bash(git:*)``.  Only
        the prefix before the first ``(`` is translated.
        """
        if not allowed:
            return allowed, []

        out_tokens: list[str] = []
        untranslated: list[str] = []
        for token in allowed.split():
            # Split off any (args) suffix
            if "(" in token:
                head, _, tail = token.partition("(")
                tail = "(" + tail
            else:
                head, tail = token, ""

            if head in self._table:
                out_tokens.append(self._table[head] + tail)
            else:
                out_tokens.append(token)
                if head not in untranslated:
                    untranslated.append(head)

        return " ".join(out_tokens), untranslated


__all__ = ["TOOL_TRANSLATION", "ToolTranslator"]

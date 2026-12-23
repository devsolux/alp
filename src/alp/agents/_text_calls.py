"""Tool calls that a model writes as text: ``Action:`` and ``Action Input:``."""

from __future__ import annotations

import re

# ``Action:`` starts a line, or its input follows on the next one. Elsewhere it
# is part of a sentence, such as "Recommended action: restart the router."
_ACTION = re.compile(
    r"^[ \t]*Action:\s*(?P<line>.+)"
    r"|\bAction:\s*(?P<inline>.+)(?=\n\s*Action Input:)",
    re.IGNORECASE | re.MULTILINE,
)


def find_action(text: str) -> tuple[str, int] | None:
    """The tool named by the first ``Action:`` in *text*, and where it ends."""
    match = _ACTION.search(text)
    if match is None:
        return None
    return (match["line"] or match["inline"]).strip(), match.end()


__all__ = ["find_action"]

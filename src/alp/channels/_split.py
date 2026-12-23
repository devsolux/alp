"""Split a long message into parts a platform accepts."""

from __future__ import annotations

import textwrap


def split_message(content: str, limit: int) -> list[str]:
    """*content* in parts of at most *limit* characters, broken between words.

    Text that fits is returned unchanged. Blank text has no parts: there is
    nothing to send, and the platforms refuse an empty message.
    """
    if not content.strip():
        return []
    if len(content) <= limit:
        return [content]
    return textwrap.wrap(
        content,
        width=limit,
        break_long_words=True,
        expand_tabs=False,
        replace_whitespace=False,
    )


__all__ = ["split_message"]

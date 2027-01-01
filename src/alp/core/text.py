"""Text that can be encoded.

Half of a UTF-16 pair is not valid text: a Python string can hold one (a file
name that is not UTF-8, a mail header in UTF-7, a broken JSON escape), but
UTF-8, and so SQLite and every HTTP request, cannot.
"""

from __future__ import annotations

import re
from typing import Any

_LONE_SURROGATE = re.compile("[\ud800-\udfff]")


def replace_lone_surrogates(value: Any) -> Any:
    """*value* with every lone surrogate in its strings replaced by U+FFFD.

    Looks into dicts, lists and tuples; other objects are returned as they are.
    """
    if isinstance(value, str):
        return value if value.isascii() else _LONE_SURROGATE.sub("\ufffd", value)
    if isinstance(value, dict):
        return {
            replace_lone_surrogates(key): replace_lone_surrogates(item)
            for key, item in value.items()
        }
    if type(value) in (list, tuple):
        return type(value)(replace_lone_surrogates(item) for item in value)
    return value


__all__ = ["replace_lone_surrogates"]

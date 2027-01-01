"""The sync cursor of connectors that list their whole source on every run.

An item can reach such a source long after the date it carries: a note written
on the phone arrives later, a file is copied with its old modification time, a
feed comes back after an outage. A sync that compares that date with the last
sync skips the item for good. These connectors report what they have read as
their cursor instead, JSON of ``{item: version}``, and read every item that is
missing from it or has another version there.

``since`` then filters only for callers without a cursor, such as the morning
digest. The cursor never goes stale, so these connectors also set
``cursor_expires = False``; otherwise a failed run would drop it and bring the
comparison with the last sync back.
"""

from __future__ import annotations

import json
import os
from typing import Any


def read_items(cursor: str | None) -> dict[str, Any]:
    """What earlier syncs read, by item; empty for no or an unknown cursor."""
    try:
        data = json.loads(cursor) if cursor else {}
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def items_cursor(read: dict[str, Any]) -> str:
    """The cursor that :func:`read_items` turns back into *read*."""
    return json.dumps(read, separators=(",", ":"))


def file_version(info: os.stat_result) -> list[int]:
    """The version of a file: its size and modification time."""
    return [info.st_size, info.st_mtime_ns]


__all__ = ["file_version", "items_cursor", "read_items"]

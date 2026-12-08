"""The user's opt-in for local connectors.

A local connector (an Apple app, iMessage, iCloud Drive, Hacker News) needs no
credential, so finding its data on this computer says nothing about whether
the user wants ALP to read it. A connected connector also gives every agent
its tools, and some of them write: reminders, notes, events, files and mail
drafts. So a local connector is connected only after the user connects it.
Connect in Connectors (``POST /v1/connectors/{id}/connect``) or
``alp connect <id>`` stores the opt-in, and disconnecting deletes it.

The opt-in is ``<config dir>/connectors/<connector id>.json``, holding
``{"enabled": true}`` and written owner-only (mode 0600). No local connector
keeps anything else in that file. RSS (``news_rss``) has no opt-in here: the
feed list it saves under the same name is its opt-in.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import TYPE_CHECKING

from alp.core.paths import get_config_dir
from alp.security.file_utils import secure_write_json

if TYPE_CHECKING:
    from alp.connectors._stubs import BaseConnector

_CONNECTOR_ID = re.compile(r"[a-z0-9_]{1,64}")


class LocalAccessError(ValueError):
    """ALP cannot read a local connector's data; the message says what to fix."""


def access_path(connector_id: str) -> Path:
    """Return ``<config dir>/connectors/<connector_id>.json``."""
    if not isinstance(connector_id, str) or not _CONNECTOR_ID.fullmatch(connector_id):
        raise ValueError(f"Not a connector id: {connector_id!r}")
    return get_config_dir() / "connectors" / f"{connector_id}.json"


def grant(connector_id: str) -> None:
    """Record that the user connected *connector_id* (idempotent)."""
    secure_write_json(access_path(connector_id), {"enabled": True})


def revoke(connector_id: str) -> None:
    """Delete the opt-in for *connector_id* (idempotent)."""
    access_path(connector_id).unlink(missing_ok=True)


def granted(connector_id: str) -> bool:
    """Return True when the user connected *connector_id*.

    Reads one small file; never raises. A missing, unreadable or malformed
    file means not connected.
    """
    try:
        data = json.loads(access_path(connector_id).read_text(encoding="utf-8"))
    except (OSError, ValueError, RuntimeError):
        # RuntimeError: the config dir is refused (inside the source tree).
        return False
    return isinstance(data, dict) and data.get("enabled") is True


def connect_local(connector_id: str, connector: BaseConnector) -> None:
    """Store the opt-in for *connector*, then check that ALP can read it.

    The Connect button and ``alp connect`` call this. When the connector names
    a problem (:meth:`~alp.connectors._stubs.BaseConnector.local_setup_problem`)
    or is still not connected, the opt-in is deleted again and
    :class:`LocalAccessError` says what to fix.
    """
    grant(connector_id)
    problem: str | None = None
    checked = False
    try:
        problem = connector.local_setup_problem()
        if problem is None and not connector.is_connected():
            problem = f"{connector.display_name} found nothing it can read on this Mac."
        checked = True
    finally:
        if not checked or problem is not None:
            revoke(connector_id)
    if problem is not None:
        raise LocalAccessError(problem)

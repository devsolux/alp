"""Granola connector — syncs meeting notes via the Granola public API.

Uses an API key (Bearer token) stored locally.  All network calls are
isolated in module-level functions (``_granola_api_*``) to make them
trivially mockable in tests.

Users create an API key in the Granola desktop app under
Settings → API (requires Business or Enterprise plan).
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Iterator, Mapping
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import httpx

from alp.connectors._stubs import BaseConnector, Document, SyncStatus, to_utc
from alp.connectors.agent_tools import (
    ConnectorTool,
    ConnectorToolError,
    bounded_int,
    optional_str,
    require_str,
)
from alp.connectors.oauth import (
    ReconnectRequiredError,
    delete_tokens,
    load_tokens,
    save_tokens,
)
from alp.core.config import DEFAULT_CONFIG_DIR
from alp.core.registry import ConnectorRegistry

if TYPE_CHECKING:
    from alp.tools._stubs import BaseTool

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_GRANOLA_API_BASE = "https://public-api.granola.ai"
_DEFAULT_CREDENTIALS_PATH = str(DEFAULT_CONFIG_DIR / "connectors" / "granola.json")
# Notes per ``GET /v1/notes`` page.
_PAGE_SIZE = 30
# Pages the list tool reads at most while it filters titles.
_MAX_TOOL_PAGES = 10
_REJECTED_KEY_PROBLEM = (
    "Granola rejected the stored API key: it was revoked or replaced."
)

# ---------------------------------------------------------------------------
# Module-level API functions (easy to patch in tests)
# ---------------------------------------------------------------------------


def _granola_api_list_notes(
    api_key: str,
    *,
    cursor: str | None = None,
    created_after: str | None = None,
    page_size: int = _PAGE_SIZE,
) -> dict[str, Any]:
    """Call the Granola ``GET /v1/notes`` endpoint.

    Parameters
    ----------
    api_key:
        Granola API key (Bearer token).
    cursor:
        Pagination cursor from a previous response.
    created_after:
        ISO 8601 datetime string; only notes created after this time are
        returned.
    page_size:
        Notes per page (at most 30).

    Returns
    -------
    dict
        Raw API response containing ``notes`` list, ``hasMore`` flag, and
        optional ``cursor``.
    """
    params: dict[str, Any] = {"page_size": page_size}
    if cursor:
        params["cursor"] = cursor
    if created_after:
        params["created_after"] = created_after

    resp = httpx.get(
        f"{_GRANOLA_API_BASE}/v1/notes",
        headers={"Authorization": f"Bearer {api_key}"},
        params=params,
        timeout=30.0,
    )
    resp.raise_for_status()
    return resp.json()


class GranolaKeyError(ValueError):
    """Raised when a Granola API key is missing or rejected by the API.

    Surfaced through the ``/connect`` endpoint as an HTTP 400 so the user
    sees why the key was refused instead of a silent failed sync later.
    """


def _granola_api_validate_key(api_key: str) -> None:
    """Verify an API key with a minimal ``GET /v1/notes?limit=1`` probe.

    Raises :class:`GranolaKeyError` when the key is empty or the API
    responds 401/403, so an invalid key never overwrites a working
    credential on disk. Other HTTP errors propagate via ``raise_for_status``.
    """
    if not api_key:
        raise GranolaKeyError("Granola API key is empty.")
    try:
        resp = httpx.get(
            f"{_GRANOLA_API_BASE}/v1/notes",
            headers={"Authorization": f"Bearer {api_key}"},
            params={"limit": 1},
            timeout=30.0,
        )
    except httpx.HTTPError as exc:
        raise GranolaKeyError(
            f"Could not reach Granola to verify the key: {exc}"
        ) from exc
    if resp.status_code in (401, 403):
        raise GranolaKeyError(
            "Invalid API key. Check your key in Granola Settings → API."
        )
    resp.raise_for_status()


def _granola_api_get_note(api_key: str, note_id: str) -> dict[str, Any]:
    """Fetch a single Granola note by ID (includes transcript).

    Parameters
    ----------
    api_key:
        Granola API key (Bearer token).
    note_id:
        Note ID matching pattern ``not_[a-zA-Z0-9]{14}``.

    Returns
    -------
    dict
        Raw API response for the note resource including summary and
        transcript.
    """
    resp = httpx.get(
        f"{_GRANOLA_API_BASE}/v1/notes/{note_id}",
        headers={"Authorization": f"Bearer {api_key}"},
        params={"include": "transcript"},
        timeout=30.0,
    )
    resp.raise_for_status()
    return resp.json()


# ---------------------------------------------------------------------------
# Content formatting helper
# ---------------------------------------------------------------------------


def _format_note_content(note: dict[str, Any]) -> str:
    """Build a markdown string combining the note summary and transcript.

    Parameters
    ----------
    note:
        Full note object as returned by :func:`_granola_api_get_note`.

    Returns
    -------
    str
        Formatted markdown with ``## Summary`` and ``## Transcript`` sections.
    """
    parts: list[str] = []

    # Summary section
    summary_markdown: str = (note.get("summary", {}) or {}).get("markdown", "")
    parts.append("## Summary")
    parts.append(summary_markdown)

    # Transcript section
    transcript: list[dict[str, Any]] = note.get("transcript") or []
    parts.append("")
    parts.append("## Transcript")
    if transcript:
        for turn in transcript:
            raw_speaker = turn.get("speaker", "unknown")
            # API may return speaker as dict {"source": "microphone"}
            if isinstance(raw_speaker, dict):
                speaker = raw_speaker.get("source", "unknown")
            else:
                speaker = str(raw_speaker)
            text: str = turn.get("text", "")
            parts.append(f"**{speaker}:** {text}")
    # (empty transcript → section header with no turns is fine)

    return "\n".join(parts)


# ---------------------------------------------------------------------------
# ISO datetime parser
# ---------------------------------------------------------------------------


def _parse_iso_datetime(dt_str: str) -> datetime:
    """Parse an ISO 8601 datetime string into a :class:`~datetime.datetime`.

    Falls back to UTC now if the string is missing or unparseable.
    """
    if not dt_str:
        return datetime.now(tz=UTC)
    try:
        return datetime.fromisoformat(dt_str.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return datetime.now(tz=UTC)


# ---------------------------------------------------------------------------
# Agent tool helpers
# ---------------------------------------------------------------------------

_NOTE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def _note_summary(note: Mapping[str, Any]) -> dict[str, Any]:
    owner = note.get("owner") if isinstance(note.get("owner"), Mapping) else {}
    return {
        "id": note.get("id", ""),
        "title": note.get("title") or "",
        "created_at": note.get("created_at"),
        "updated_at": note.get("updated_at"),
        "owner": owner.get("name") or owner.get("email") or "",
    }


def _granola_error_text(exc: httpx.HTTPStatusError) -> str:
    status = exc.response.status_code
    if status == 404:
        return "Granola has no note with that id (HTTP 404)."
    if status == 429:
        return "Granola is rate limiting requests (HTTP 429). Try again in a minute."
    return f"Granola answered HTTP {status}."


# ---------------------------------------------------------------------------
# GranolaConnector
# ---------------------------------------------------------------------------


@ConnectorRegistry.register("granola")
class GranolaConnector(BaseConnector):
    """Connector that syncs meeting notes from Granola via the public REST API.

    Authentication uses an API key created in the Granola desktop app
    (Settings → API, requires Business or Enterprise plan).  The key is
    stored locally in a JSON credentials file.

    Parameters
    ----------
    api_key:
        Granola API key.  If provided, it takes priority over any stored
        credentials file.
    credentials_path:
        Path to the JSON file where the API key is stored.  Defaults to
        ``~/.alp/connectors/granola.json``.
    """

    connector_id = "granola"
    display_name = "Granola"
    auth_type = "oauth"  # API key, same credential-storage pattern as OAuth

    def __init__(
        self,
        api_key: str = "",
        credentials_path: str = "",
    ) -> None:
        self._api_key: str = api_key
        self._credentials_path: str = credentials_path or _DEFAULT_CREDENTIALS_PATH
        self._items_synced: int = 0
        self._items_total: int = 0
        self._last_sync: datetime | None = None
        self._last_cursor: str | None = None

    # ------------------------------------------------------------------
    # Internal key resolution
    # ------------------------------------------------------------------

    def _resolve_api_key(self) -> str:
        """Return the active API key — direct > credentials file."""
        if self._api_key:
            return self._api_key
        tokens = load_tokens(self._credentials_path)
        if tokens:
            return tokens.get("token", "")
        return ""

    # ------------------------------------------------------------------
    # BaseConnector interface
    # ------------------------------------------------------------------

    def is_connected(self) -> bool:
        """Return ``True`` if a valid API key is available."""
        return bool(self._resolve_api_key())

    def disconnect(self) -> None:
        """Clear the in-memory API key and delete the stored credentials file."""
        self._api_key = ""
        delete_tokens(self._credentials_path)

    def auth_url(self) -> str:
        """Return the URL where users can create a Granola API key.

        Users must open the Granola desktop app and navigate to
        Settings → API to generate their key.
        """
        return (
            "https://www.granola.ai — open the Granola desktop app and go to "
            "Settings → API to create your API key "
            "(Business or Enterprise plan required)."
        )

    def handle_callback(self, code: str) -> None:
        """Validate and persist the API key.

        The *code* parameter holds the raw API key string provided by the
        user. The key is verified with a live ``GET /v1/notes?limit=1``
        probe *before* it is written, so an invalid key can never overwrite
        a working credential on disk (raises :class:`GranolaKeyError` on a
        401/403).
        """
        _granola_api_validate_key(code)
        save_tokens(self._credentials_path, {"token": code})

    def _require_key(self) -> str:
        api_key = self._resolve_api_key()
        if not api_key:
            raise ReconnectRequiredError(
                self.display_name, "No Granola API key is stored."
            )
        return api_key

    def _call[T](self, api_fn: Callable[[], T]) -> T:
        """Run *api_fn*; turn a 401 into :class:`ReconnectRequiredError`.

        An API key cannot be refreshed: only a new one helps.
        """
        try:
            return api_fn()
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code != 401:
                raise
        raise ReconnectRequiredError(self.display_name, _REJECTED_KEY_PROBLEM)

    def sync(
        self,
        *,
        since: datetime | None = None,
        cursor: str | None = None,
    ) -> Iterator[Document]:
        """Yield :class:`Document` objects for Granola meeting notes.

        Paginates through ``GET /v1/notes`` and fetches each note's full
        content (summary + transcript) via ``GET /v1/notes/{id}``.

        A missing or rejected key raises :class:`ReconnectRequiredError`; a
        page that says there is more but gives no new cursor raises
        :class:`ValueError` instead of listing the first page again.

        Parameters
        ----------
        since:
            If provided, only notes created after this datetime are returned
            (passed as ``created_after`` to the API).
        cursor:
            Pagination cursor from a previous sync to resume paginating.
        """
        api_key = self._require_key()

        # Convert since to ISO string if provided.
        # Granola API requires ISO 8601 with Z suffix (not +00:00).
        created_after: str | None = None
        if since is not None:
            created_after = to_utc(since).strftime("%Y-%m-%dT%H:%M:%SZ")

        page_cursor: str | None = cursor
        seen_cursors: set[str] = set()
        synced = 0

        while True:
            list_resp = self._call(
                lambda: _granola_api_list_notes(
                    api_key,
                    cursor=page_cursor,
                    created_after=created_after,
                )
            )
            notes: list[dict[str, Any]] = list_resp.get("notes", [])
            logger.info("Granola: Found %d notes on this page", len(notes))

            for note_summary in notes:
                note_id: str = note_summary.get("id", "")
                if not note_id:
                    continue

                # Fetch full note with transcript
                note = self._call(
                    lambda note_id=note_id: _granola_api_get_note(api_key, note_id)
                )

                title: str = note.get("title", "")
                owner: dict[str, Any] = note.get("owner") or {}
                author: str = (owner.get("email") or "").lower()

                attendees: list[dict[str, Any]] = note.get("attendees") or []
                participants: list[str] = [
                    (a.get("email") or "").lower() for a in attendees if a.get("email")
                ]
                participants_raw: list[str] = [
                    a.get("name") or a.get("email") or ""
                    for a in attendees
                    if a.get("name") or a.get("email")
                ]

                created_at_str: str = note.get("created_at", "")
                timestamp = _parse_iso_datetime(created_at_str)

                content = _format_note_content(note)

                cal_event: dict[str, Any] = note.get("calendar_event") or {}
                channel: str = cal_event.get("event_title") or "meeting"

                # ``web_url`` (e.g. https://notes.granola.ai/d/{uuid}) is the
                # only reliable way to deep-link to a Granola note — the API
                # ``note_id`` and the web UUID are different, so we must store
                # what the API gives us here.
                web_url: str | None = note.get("web_url") or None

                doc = Document(
                    doc_id=f"granola:{note_id}",
                    source="granola",
                    doc_type="document",
                    content=content,
                    title=title,
                    author=author,
                    participants=participants,
                    participants_raw=participants_raw,
                    channel=channel,
                    thread_id=note_id,
                    timestamp=timestamp,
                    url=web_url,
                    metadata={
                        "note_id": note_id,
                        "owner_name": owner.get("name", ""),
                        "updated_at": note.get("updated_at", ""),
                    },
                )
                synced += 1
                yield doc

            has_more: bool = list_resp.get("hasMore", False)
            if not has_more:
                self._last_cursor = None
                break
            next_cursor = list_resp.get("cursor")
            if (
                not isinstance(next_cursor, str)
                or not next_cursor
                or next_cursor in seen_cursors
                or next_cursor == page_cursor
            ):
                raise ValueError("Granola returned an invalid pagination cursor")
            seen_cursors.add(next_cursor)
            page_cursor = next_cursor
            self._last_cursor = page_cursor

        self._items_synced = synced
        self._last_sync = datetime.now(tz=UTC)
        logger.info("Granola: Sync complete, %d notes total", synced)

    def sync_status(self) -> SyncStatus:
        """Return sync progress from the most recent :meth:`sync` call."""
        return SyncStatus(
            state="idle",
            items_synced=self._items_synced,
            last_sync=self._last_sync,
            cursor=self._last_cursor,
        )

    # ------------------------------------------------------------------
    # Agent tools (read only: the connector uses no Granola write endpoint)
    # ------------------------------------------------------------------

    def _tool_call[T](self, api_fn: Callable[[str], T]) -> T:
        """Run *api_fn(api_key)* for a tool; Granola's refusals become tool errors."""
        api_key = self._require_key()
        try:
            return self._call(lambda: api_fn(api_key))
        except httpx.HTTPStatusError as exc:
            raise ConnectorToolError(_granola_error_text(exc)) from None

    def _tool_list_notes(self, **params: Any) -> dict[str, Any]:
        query = optional_str(params, "query", max_len=200)
        terms = [t.lower() for t in query.split()] if query else []
        limit = bounded_int(params, "limit", default=20, low=1, high=100)
        raw_after = optional_str(params, "created_after", max_len=64)
        created_after: str | None = None
        if raw_after:
            try:
                created_after = to_utc(datetime.fromisoformat(raw_after)).strftime(
                    "%Y-%m-%dT%H:%M:%SZ"
                )
            except ValueError:
                raise ConnectorToolError(
                    "'created_after' must be an ISO 8601 time such as "
                    "2026-12-01T09:00:00Z."
                ) from None

        notes: list[dict[str, Any]] = []
        cursor: str | None = None
        seen: set[str] = set()
        more = False
        for _page in range(_MAX_TOOL_PAGES):
            resp = self._tool_call(
                lambda key, cursor=cursor: _granola_api_list_notes(
                    key, cursor=cursor, created_after=created_after
                )
            )
            for note in resp.get("notes") or []:
                if not isinstance(note, Mapping):
                    continue
                title = str(note.get("title") or "").lower()
                if all(t in title for t in terms):
                    notes.append(_note_summary(note))
            next_cursor = resp.get("cursor")
            more = bool(resp.get("hasMore")) and isinstance(next_cursor, str)
            if len(notes) >= limit or not more or next_cursor in seen:
                break
            seen.add(next_cursor)
            cursor = next_cursor
        result: dict[str, Any] = {"notes": notes[:limit]}
        if more and len(notes) < limit:
            result["note"] = (
                f"Looked at the newest {_MAX_TOOL_PAGES * _PAGE_SIZE} notes only; "
                "narrow it down with created_after, or use connectors_search."
            )
        return result

    def _tool_read_note(self, **params: Any) -> str:
        note_id = require_str(params, "note_id", max_len=64)
        if not _NOTE_ID_RE.match(note_id):
            raise ConnectorToolError(
                "'note_id' must be a Granola note id such as not_1a2b3c4d5e6f7g."
            )
        max_chars = bounded_int(
            params, "max_chars", default=15_000, low=500, high=19_000
        )
        note = self._tool_call(lambda key: _granola_api_get_note(key, note_id))
        attendees = [
            a.get("name") or a.get("email")
            for a in note.get("attendees") or []
            if isinstance(a, Mapping) and (a.get("name") or a.get("email"))
        ]
        lines = [f"# {note.get('title') or '(untitled)'}"]
        if note.get("created_at"):
            lines.append(f"Date: {note['created_at']}")
        if attendees:
            lines.append(f"Attendees: {', '.join(attendees)}")
        if note.get("web_url"):
            lines.append(f"Link: {note['web_url']}")
        text = "\n".join(lines) + "\n\n" + _format_note_content(note)
        if len(text) > max_chars:
            text = text[:max_chars] + "\n\n[Truncated: the note is longer.]"
        return text

    def agent_tools(self) -> list[BaseTool]:
        """Live read tools: list (and filter by title) and read meeting notes."""

        def tool(name: str, description: str, handler: Any, parameters: Any) -> Any:
            return ConnectorTool(
                connector_id=self.connector_id,
                connector_name=self.display_name,
                name=name,
                description=description,
                handler=handler,
                parameters=parameters,
            )

        return [
            tool(
                "granola_list_notes",
                "List Granola meeting notes, newest first, optionally only "
                "those whose title contains every word of 'query'. For words "
                "inside notes use connectors_search.",
                self._tool_list_notes,
                {
                    "type": "object",
                    "properties": {
                        "query": {
                            "type": "string",
                            "description": "Words the title must contain.",
                        },
                        "created_after": {
                            "type": "string",
                            "description": "Only notes created after this ISO time.",
                        },
                        "limit": {
                            "type": "integer",
                            "description": "Maximum notes (default 20, max 100).",
                        },
                    },
                },
            ),
            tool(
                "granola_read_note",
                "Read a Granola meeting note: summary, attendees and transcript.",
                self._tool_read_note,
                {
                    "type": "object",
                    "properties": {
                        "note_id": {
                            "type": "string",
                            "description": "Note id from granola_list_notes.",
                        },
                        "max_chars": {
                            "type": "integer",
                            "description": "Maximum characters (default 15000).",
                        },
                    },
                    "required": ["note_id"],
                },
            ),
        ]

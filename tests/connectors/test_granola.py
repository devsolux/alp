"""Tests for GranolaConnector — Granola meeting notes sync connector.

All Granola API calls are mocked; no network access is required.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from unittest.mock import patch

import pytest

from alp.connectors._stubs import Document
from alp.core.registry import ConnectorRegistry

# ---------------------------------------------------------------------------
# Fake API payloads
# ---------------------------------------------------------------------------

_LIST_RESPONSE = {
    "notes": [
        {
            "id": "not_abc12345678901",
            "title": "Sprint Planning",
            "owner": {"name": "Alice", "email": "alice@co.com"},
            "created_at": "2024-03-15T10:00:00Z",
            "updated_at": "2024-03-15T11:00:00Z",
        },
        {
            "id": "not_def12345678901",
            "title": "Design Review",
            "owner": {"name": "Bob", "email": "bob@co.com"},
            "created_at": "2024-03-16T14:00:00Z",
            "updated_at": "2024-03-16T15:00:00Z",
        },
    ],
    "hasMore": False,
    "cursor": None,
}

_NOTE_1_WEB_URL = "https://notes.granola.ai/d/e98b5d85-ff57-46ac-a0ce-849fc68d086f"

_NOTE_1 = {
    "id": "not_abc12345678901",
    "title": "Sprint Planning",
    "owner": {"name": "Alice", "email": "alice@co.com"},
    "created_at": "2024-03-15T10:00:00Z",
    "updated_at": "2024-03-15T11:00:00Z",
    "attendees": [
        {"name": "Alice", "email": "alice@co.com"},
        {"name": "Carol", "email": "carol@co.com"},
    ],
    "summary": {"markdown": "Discussed sprint goals and capacity."},
    "transcript": [
        {
            "speaker": "microphone",
            "text": "Let's start with the sprint goals.",
            "start": 0,
            "end": 5,
        },
        {
            "speaker": "speaker",
            "text": "I think we should focus on auth.",
            "start": 5,
            "end": 10,
        },
    ],
    "calendar_event": {
        "event_title": "Sprint Planning",
        "scheduled_start": "2024-03-15T10:00:00Z",
    },
    "web_url": _NOTE_1_WEB_URL,
}

_NOTE_2 = {
    "id": "not_def12345678901",
    "title": "Design Review",
    "owner": {"name": "Bob", "email": "bob@co.com"},
    "created_at": "2024-03-16T14:00:00Z",
    "updated_at": "2024-03-16T15:00:00Z",
    "attendees": [{"name": "Bob", "email": "bob@co.com"}],
    "summary": {"markdown": "Reviewed new dashboard mockups."},
    "transcript": [],
    "calendar_event": None,
    # Some notes have no associated web_url (e.g. quick notes without a
    # calendar event). The connector must tolerate the absence.
}

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture()
def connector(tmp_path: Path):
    """GranolaConnector pointing at a tmp credentials path (no file yet)."""
    from alp.connectors.granola import GranolaConnector  # noqa: PLC0415

    creds_path = str(tmp_path / "granola.json")
    return GranolaConnector(credentials_path=creds_path)


# ---------------------------------------------------------------------------
# Test 1 — not connected without a key or credentials file
# ---------------------------------------------------------------------------


def test_not_connected_without_key(connector) -> None:
    """is_connected() returns False when no API key and no credentials file."""
    assert connector.is_connected() is False


# ---------------------------------------------------------------------------
# Test 2 — connected when api_key is provided directly
# ---------------------------------------------------------------------------


def test_connected_with_key() -> None:
    """is_connected() returns True when an api_key is passed directly."""
    from alp.connectors.granola import GranolaConnector  # noqa: PLC0415

    conn = GranolaConnector(api_key="grl_fake_key")
    assert conn.is_connected() is True


# ---------------------------------------------------------------------------
# Test 3 — auth_url references granola.ai
# ---------------------------------------------------------------------------


def test_auth_url(connector) -> None:
    """auth_url() returns a URL pointing users to the Granola settings page."""
    url = connector.auth_url()
    assert "granola.ai" in url


# ---------------------------------------------------------------------------
# Test 4 — sync yields documents with correct fields (mocked API)
# ---------------------------------------------------------------------------


@patch("alp.connectors.granola._granola_api_list_notes")
@patch("alp.connectors.granola._granola_api_get_note")
def test_sync_yields_documents(
    mock_get,
    mock_list,
    connector,
    tmp_path: Path,
) -> None:
    """sync() yields one Document per note with correct metadata."""
    # Write fake credentials so is_connected() returns True
    creds_path = Path(connector._credentials_path)
    creds_path.parent.mkdir(parents=True, exist_ok=True)
    creds_path.write_text(json.dumps({"token": "grl_fake_key"}), encoding="utf-8")

    mock_list.return_value = _LIST_RESPONSE
    mock_get.side_effect = [_NOTE_1, _NOTE_2]

    docs: list[Document] = list(connector.sync())

    assert len(docs) == 2

    # --- Note 1 (has calendar_event + attendees) ---
    doc1 = next(d for d in docs if d.doc_id == "granola:not_abc12345678901")
    assert doc1.source == "granola"
    assert doc1.doc_type == "document"
    assert doc1.title == "Sprint Planning"
    assert doc1.author == "alice@co.com"
    # Participants are lowercased emails (cross-source matching).
    assert doc1.participants == ["alice@co.com", "carol@co.com"]
    # participants_raw keeps the human-readable names.
    assert doc1.participants_raw == ["Alice", "Carol"]
    # channel is derived from calendar_event.event_title when present.
    assert doc1.channel == "Sprint Planning"
    # thread_id namespaces transcript chunks under one note.
    assert doc1.thread_id == "not_abc12345678901"
    # The connector persists the API-provided web_url verbatim. The web URL
    # uses a different UUID than the API note_id so this is the *only* way
    # to get a working deep-link to the note.
    assert doc1.url == _NOTE_1_WEB_URL
    assert "Discussed sprint goals and capacity." in doc1.content
    assert "Let's start with the sprint goals." in doc1.content
    assert "I think we should focus on auth." in doc1.content

    # --- Note 2 (no calendar_event → channel falls back to "meeting") ---
    doc2 = next(d for d in docs if d.doc_id == "granola:not_def12345678901")
    assert doc2.title == "Design Review"
    assert doc2.author == "bob@co.com"
    assert doc2.participants == ["bob@co.com"]
    assert doc2.participants_raw == ["Bob"]
    assert doc2.channel == "meeting"
    assert doc2.thread_id == "not_def12345678901"
    # Note 2's fixture has no web_url; the connector tolerates the absence.
    assert doc2.url is None
    assert "Reviewed new dashboard mockups." in doc2.content

    # Verify the API was called correctly
    mock_list.assert_called_once()
    assert mock_get.call_count == 2


# ---------------------------------------------------------------------------
# Test 5 — _format_note_content produces correct summary + transcript
# ---------------------------------------------------------------------------


def test_format_note_content() -> None:
    """_format_note_content combines summary and transcript into correct markdown."""
    from alp.connectors.granola import _format_note_content  # noqa: PLC0415

    result = _format_note_content(_NOTE_1)

    assert "## Summary" in result
    assert "Discussed sprint goals and capacity." in result
    assert "## Transcript" in result
    assert "**microphone:**" in result
    assert "Let's start with the sprint goals." in result
    assert "**speaker:**" in result
    assert "I think we should focus on auth." in result


# ---------------------------------------------------------------------------
# Test 6 — disconnect removes the credentials file
# ---------------------------------------------------------------------------


def test_disconnect(connector, tmp_path: Path) -> None:
    """disconnect() deletes the credentials file."""
    creds_path = Path(connector._credentials_path)
    creds_path.parent.mkdir(parents=True, exist_ok=True)
    creds_path.write_text(json.dumps({"token": "grl_fake_key"}), encoding="utf-8")
    assert connector.is_connected() is True

    connector.disconnect()

    assert not creds_path.exists()
    assert connector.is_connected() is False


# ---------------------------------------------------------------------------
# Test 7 — agent_tools: two read tools, no network to build them
# ---------------------------------------------------------------------------


def test_agent_tools(connector, respx_mock) -> None:
    tools = connector.agent_tools()
    assert [(t.spec.name, t.writes) for t in tools] == [
        ("granola_list_notes", False),
        ("granola_read_note", False),
    ]
    assert not respx_mock.calls


# ---------------------------------------------------------------------------
# Test 8 — ConnectorRegistry contains "granola" after import
# ---------------------------------------------------------------------------


def test_registry() -> None:
    """GranolaConnector can be registered and retrieved via ConnectorRegistry."""
    from alp.connectors.granola import GranolaConnector  # noqa: PLC0415

    ConnectorRegistry.register_value("granola", GranolaConnector)
    assert ConnectorRegistry.contains("granola")
    cls = ConnectorRegistry.get("granola")
    assert cls.connector_id == "granola"


# ---------------------------------------------------------------------------
# Test 9 — sync logs the per-page and total note counts at INFO
# ---------------------------------------------------------------------------


@patch("alp.connectors.granola._granola_api_list_notes")
@patch("alp.connectors.granola._granola_api_get_note")
def test_sync_logs_note_count(
    mock_get,
    mock_list,
    connector,
    caplog,
) -> None:
    """sync() emits 'Found N notes' and 'Sync complete' INFO lines.

    Matches the Slack connector's per-sync logging shape so operators can
    grep server logs for sync activity.
    """
    creds_path = Path(connector._credentials_path)
    creds_path.parent.mkdir(parents=True, exist_ok=True)
    creds_path.write_text(json.dumps({"token": "grl_fake"}), encoding="utf-8")

    mock_list.return_value = _LIST_RESPONSE
    mock_get.side_effect = [_NOTE_1, _NOTE_2]

    with caplog.at_level(logging.INFO, logger="alp.connectors.granola"):
        list(connector.sync())

    text = caplog.text
    assert "Granola: Found 2 notes on this page" in text
    assert "Granola: Sync complete, 2 notes total" in text


# ---------------------------------------------------------------------------
# Test 10 — end-to-end: connector → pipeline → KnowledgeStore → HybridSearch
# ---------------------------------------------------------------------------


@patch("alp.connectors.granola._granola_api_list_notes")
@patch("alp.connectors.granola._granola_api_get_note")
def test_end_to_end_ingest_and_search(
    mock_get,
    mock_list,
    connector,
    tmp_path: Path,
) -> None:
    """Synced Granola notes are searchable via HybridSearch with provenance.

    Lexical-only path (no embedder) so this stays a pure unit test — no
    Ollama daemon needed. Confirms the provenance contract end-to-end: source,
    namespaced thread_id, channel, participants, and that the research-loop
    URL builder reconstructs the Granola web deep-link from the doc_id.
    """
    from alp.connectors.hybrid_search import HybridSearch  # noqa: PLC0415
    from alp.connectors.pipeline import IngestionPipeline  # noqa: PLC0415
    from alp.connectors.store import KnowledgeStore  # noqa: PLC0415

    creds_path = Path(connector._credentials_path)
    creds_path.parent.mkdir(parents=True, exist_ok=True)
    creds_path.write_text(json.dumps({"token": "grl_fake"}), encoding="utf-8")

    mock_list.return_value = _LIST_RESPONSE
    mock_get.side_effect = [_NOTE_1, _NOTE_2]

    store = KnowledgeStore(db_path=tmp_path / "granola_e2e.db")
    pipeline = IngestionPipeline(store)
    chunks_stored = pipeline.ingest(connector.sync())

    # Two notes; the chunker may split summary/transcript sections, so
    # we just assert at least one chunk per note made it in.
    assert chunks_stored >= 2

    hybrid = HybridSearch(store)
    hits = hybrid.search("sprint goals", limit=5)
    assert len(hits) >= 1

    target = next(
        (h for h in hits if "Sprint Planning" in h.title),
        None,
    )
    assert target is not None
    assert target.source == "granola"
    assert target.title == "Sprint Planning"
    # thread_id is namespaced by the pipeline.
    assert target.thread_id == "granola:not_abc12345678901"
    assert target.participants == ["alice@co.com", "carol@co.com"]
    assert target.document_id == "granola:not_abc12345678901"
    # The connector-supplied web_url survives ingest → store → hit and is
    # what the research-loop client sees as the citation URL. The doc_id-
    # based reconstruction can't recover this because the web UUID is
    # different from the API note_id.
    assert target.url == _NOTE_1_WEB_URL

    from alp.agents.research_loop import (  # noqa: PLC0415
        _hit_url,
        build_sources_for_client,
    )

    # _hit_url alone cannot reconstruct a Granola URL — there is no UUID
    # in the doc_id. It must return empty, leaving the URL to be sourced
    # from the stored ``SearchHit.url``.
    assert _hit_url(target.source, target.document_id) == ""

    # And the client-facing sources list does end up with the stored URL.
    client_sources = build_sources_for_client([target])
    assert client_sources[0]["url"] == _NOTE_1_WEB_URL


# ---------------------------------------------------------------------------
# Test — API-key validation happens BEFORE the key is written to disk, so an
# invalid key is rejected at connect time and can never overwrite a working
# credential (the data-loss bug this guards against, GH #409).
# ---------------------------------------------------------------------------


class _FakeResponse:
    """Minimal httpx.Response stand-in for the validation probe."""

    def __init__(self, status_code: int) -> None:
        self.status_code = status_code

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            import httpx  # noqa: PLC0415

            raise httpx.HTTPStatusError(
                "error",
                request=None,
                response=None,  # type: ignore[arg-type]
            )


def test_validate_key_empty_raises() -> None:
    """An empty key is rejected without any network call."""
    from alp.connectors.granola import (  # noqa: PLC0415
        GranolaKeyError,
        _granola_api_validate_key,
    )

    with pytest.raises(GranolaKeyError):
        _granola_api_validate_key("")


@pytest.mark.parametrize("status", [401, 403])
def test_validate_key_rejects_unauthorized(status: int) -> None:
    """A 401/403 from GET /v1/notes raises GranolaKeyError with guidance."""
    from alp.connectors.granola import (  # noqa: PLC0415
        GranolaKeyError,
        _granola_api_validate_key,
    )

    with patch(
        "alp.connectors.granola.httpx.get",
        return_value=_FakeResponse(status),
    ) as mock_get:
        with pytest.raises(GranolaKeyError) as excinfo:
            _granola_api_validate_key("grl_bad_key")

    assert str(excinfo.value) == (
        "Invalid API key. Check your key in Granola Settings → API."
    )
    # The probe must hit GET /v1/notes with limit=1 (cheap validation call).
    _, kwargs = mock_get.call_args
    assert kwargs["params"] == {"limit": 1}


@patch("alp.connectors.granola._granola_api_validate_key")
def test_handle_callback_persists_after_validation(mock_validate, connector) -> None:
    """A valid key is written only after the validation probe succeeds."""
    connector.handle_callback("grl_good_key")

    mock_validate.assert_called_once_with("grl_good_key")
    stored = json.loads(Path(connector._credentials_path).read_text())
    assert stored["token"] == "grl_good_key"


def test_handle_callback_invalid_key_does_not_overwrite_existing(connector) -> None:
    """A bad key must not clobber an existing, working credential on disk."""
    from alp.connectors.granola import GranolaKeyError  # noqa: PLC0415

    creds_path = Path(connector._credentials_path)
    creds_path.write_text(json.dumps({"token": "grl_real_existing_key"}))

    with patch(
        "alp.connectors.granola.httpx.get",
        return_value=_FakeResponse(401),
    ):
        with pytest.raises(GranolaKeyError):
            connector.handle_callback("fake-key-12345")

    # The pre-existing credential must be untouched.
    stored = json.loads(creds_path.read_text())
    assert stored["token"] == "grl_real_existing_key"


# ---------------------------------------------------------------------------
# Sync failures that must not look like an empty sync
# ---------------------------------------------------------------------------


def _with_key(connector, key: str = "grl_test_key") -> None:
    Path(connector._credentials_path).write_text(
        json.dumps({"token": key}), encoding="utf-8"
    )


def _granola_error(status: int) -> Exception:
    import httpx

    request = httpx.Request("GET", "https://public-api.granola.ai/v1/notes")
    response = httpx.Response(status, request=request)
    return httpx.HTTPStatusError(f"HTTP {status}", request=request, response=response)


@patch("alp.connectors.granola._granola_api_list_notes")
def test_sync_without_a_key_is_not_an_empty_sync(mock_list, connector) -> None:
    from alp.connectors.oauth import ReconnectRequiredError

    with pytest.raises(ReconnectRequiredError, match="No Granola API key"):
        list(connector.sync())
    mock_list.assert_not_called()


@patch("alp.connectors.granola._granola_api_list_notes")
def test_rejected_key_asks_to_reconnect(mock_list, connector) -> None:
    from alp.connectors.oauth import ReconnectRequiredError

    _with_key(connector, "grl_revoked")
    mock_list.side_effect = _granola_error(401)

    with pytest.raises(ReconnectRequiredError) as info:
        list(connector.sync())
    assert "grl_revoked" not in str(info.value)
    assert str(info.value).endswith("Disconnect Granola and connect it again.")


@pytest.mark.parametrize("status", [403, 429, 500])
@patch("alp.connectors.granola._granola_api_list_notes")
def test_other_http_errors_propagate(mock_list, connector, status: int) -> None:
    import httpx

    _with_key(connector)
    mock_list.side_effect = _granola_error(status)

    with pytest.raises(httpx.HTTPStatusError, match=str(status)):
        list(connector.sync())


@pytest.mark.parametrize("cursor", [None, "", "page-1"])
@patch("alp.connectors.granola._granola_api_get_note", return_value=_NOTE_1)
@patch("alp.connectors.granola._granola_api_list_notes")
def test_more_pages_without_a_new_cursor_stop(
    mock_list, _mock_note, connector, cursor
) -> None:
    """Regression: ``hasMore`` without a usable cursor listed page 1 forever."""
    _with_key(connector)
    first = {
        "notes": [{"id": "not_abc12345678901"}],
        "hasMore": True,
        "cursor": "page-1",
    }
    mock_list.side_effect = [
        first,
        {"notes": [], "hasMore": True, "cursor": cursor},
        {"notes": [], "hasMore": True, "cursor": cursor},
    ]

    with pytest.raises(ValueError, match="pagination cursor"):
        list(connector.sync())
    assert mock_list.call_count == 2


@pytest.mark.parametrize("aware", [True, False], ids=["aware", "naive"])
@patch("alp.connectors.granola._granola_api_get_note", return_value=_NOTE_1)
@patch("alp.connectors.granola._granola_api_list_notes")
def test_since_becomes_created_after(
    mock_list, _mock_note, connector, aware: bool
) -> None:
    from datetime import UTC, datetime

    _with_key(connector)
    mock_list.return_value = {"notes": [], "hasMore": False}
    cutoff = datetime(2024, 3, 15, 10, 0, tzinfo=UTC)
    since = cutoff if aware else cutoff.astimezone().replace(tzinfo=None)

    list(connector.sync(since=since))

    assert mock_list.call_args.kwargs["created_after"] == "2024-03-15T10:00:00Z"


# ---------------------------------------------------------------------------
# Agent tools
# ---------------------------------------------------------------------------


def _tool(connector, name: str):
    return next(t for t in connector.agent_tools() if t.spec.name == name)


@patch("alp.connectors.granola._granola_api_list_notes")
def test_list_tool_filters_titles_across_pages(mock_list, connector) -> None:
    _with_key(connector)
    mock_list.side_effect = [
        {
            "notes": [
                {"id": "not_a", "title": "Sprint Planning", "created_at": "2024-03-15"},
                {"id": "not_b", "title": "Design Review", "created_at": "2024-03-14"},
            ],
            "hasMore": True,
            "cursor": "c2",
        },
        {
            "notes": [
                {
                    "id": "not_c",
                    "title": "Sprint retro planning",
                    "owner": {"name": "Alice"},
                }
            ],
            "hasMore": False,
            "cursor": None,
        },
    ]

    result = _tool(connector, "granola_list_notes").execute(
        query="planning sprint", created_after="2024-03-01T00:00:00+02:00"
    )

    assert result.success, result.content
    notes = json.loads(result.content)["notes"]
    assert [n["id"] for n in notes] == ["not_a", "not_c"]
    assert notes[1]["owner"] == "Alice"
    assert mock_list.call_args_list[0].kwargs == {
        "cursor": None,
        "created_after": "2024-02-29T22:00:00Z",
    }
    assert mock_list.call_args_list[1].kwargs["cursor"] == "c2"


@patch("alp.connectors.granola._granola_api_list_notes")
def test_list_tool_stops_at_the_limit(mock_list, connector) -> None:
    _with_key(connector)
    mock_list.return_value = {
        "notes": [{"id": f"not_{n}", "title": f"Note {n}"} for n in range(30)],
        "hasMore": True,
        "cursor": "next",
    }

    result = _tool(connector, "granola_list_notes").execute(limit=5)

    assert len(json.loads(result.content)["notes"]) == 5
    assert mock_list.call_count == 1


def test_list_tool_rejects_a_bad_date(connector) -> None:
    _with_key(connector)
    result = _tool(connector, "granola_list_notes").execute(created_after="last week")
    assert not result.success
    assert "ISO 8601" in result.content


@patch("alp.connectors.granola._granola_api_get_note", return_value=_NOTE_1)
def test_read_tool(mock_note, connector) -> None:
    _with_key(connector)

    result = _tool(connector, "granola_read_note").execute(note_id="not_abc12345678901")

    assert result.success, result.content
    assert result.content.startswith(
        "# Sprint Planning\nDate: 2024-03-15T10:00:00Z\nAttendees: Alice, Carol\n"
        f"Link: {_NOTE_1_WEB_URL}\n\n## Summary\n"
    )
    assert "**microphone:** Let's start with the sprint goals." in result.content
    mock_note.assert_called_once_with("grl_test_key", "not_abc12345678901")


@pytest.mark.parametrize("note_id", ["", "../v1/notes", "not abc"])
@patch("alp.connectors.granola._granola_api_get_note")
def test_read_tool_rejects_bad_ids(mock_note, connector, note_id) -> None:
    _with_key(connector)
    result = _tool(connector, "granola_read_note").execute(note_id=note_id)
    assert not result.success
    mock_note.assert_not_called()


@patch("alp.connectors.granola._granola_api_get_note")
def test_read_tool_reports_a_missing_note(mock_note, connector) -> None:
    _with_key(connector)
    mock_note.side_effect = _granola_error(404)

    result = _tool(connector, "granola_read_note").execute(note_id="not_missing")

    assert not result.success
    assert "no note" in result.content


@patch("alp.connectors.granola._granola_api_list_notes")
def test_tool_with_a_revoked_key_asks_to_reconnect(mock_list, connector) -> None:
    _with_key(connector)
    mock_list.side_effect = _granola_error(401)

    result = _tool(connector, "granola_list_notes").execute()

    assert not result.success
    assert "Disconnect Granola and connect it again." in result.content

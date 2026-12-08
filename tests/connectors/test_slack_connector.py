"""Tests for SlackConnector — OAuth-authenticated Slack channel message sync.

All Slack API calls are mocked; no network access is required.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest

from alp.connectors._stubs import Document
from alp.core.registry import ConnectorRegistry

# ---------------------------------------------------------------------------
# Fake API payloads
# ---------------------------------------------------------------------------

_CHANNELS_RESPONSE = {
    "ok": True,
    "channels": [
        {"id": "C001", "name": "general", "is_member": True},
        {"id": "C002", "name": "engineering", "is_member": True},
    ],
    "response_metadata": {"next_cursor": ""},
}

_HISTORY_RESPONSE = {
    "ok": True,
    "messages": [
        {
            "ts": "1710500000.000100",
            "user": "U001",
            "text": "Let's discuss the API redesign.",
            "thread_ts": "1710500000.000100",
        },
        {
            "ts": "1710500060.000200",
            "user": "U002",
            "text": "Sounds good, I'll prepare a doc.",
        },
    ],
    "has_more": False,
}

_USERS_RESPONSE = {
    "ok": True,
    "members": [
        {"id": "U001", "real_name": "Alice", "profile": {"email": "alice@co.com"}},
        {"id": "U002", "real_name": "Bob", "profile": {"email": "bob@co.com"}},
    ],
}

_AUTH_TEST_RESPONSE = {
    "ok": True,
    "team_id": "T0ACME",
    "team": "Acme",
    "url": "https://acme.slack.com/",
    "user": "bot",
    "user_id": "UBOT",
}


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture()
def connector(tmp_path: Path):
    """SlackConnector pointing at a tmp credentials path (no file yet)."""
    from alp.connectors.slack_connector import SlackConnector  # noqa: PLC0415

    creds_path = str(tmp_path / "slack.json")
    return SlackConnector(credentials_path=creds_path)


# ---------------------------------------------------------------------------
# Test 1 — not connected without a credentials file
# ---------------------------------------------------------------------------


def test_not_connected_without_credentials(connector) -> None:
    """is_connected() returns False when no credentials file exists."""
    assert connector.is_connected() is False


# ---------------------------------------------------------------------------
# Test 2 — auth_type is "oauth"
# ---------------------------------------------------------------------------


def test_auth_type_is_oauth(connector) -> None:
    """SlackConnector.auth_type must be 'oauth'."""
    assert connector.auth_type == "oauth"


# ---------------------------------------------------------------------------
# Test 3 — auth_url contains "slack.com"
# ---------------------------------------------------------------------------


def test_auth_url(connector) -> None:
    """Regression: auth_url() built an OAuth URL with an empty client_id.

    Slack has no OAuth provider in ALP; the user creates their own app and
    pastes its User OAuth Token, so the URL is the app management page.
    """
    assert connector.auth_url() == "https://api.slack.com/apps"


# ---------------------------------------------------------------------------
# Test 4 — sync yields documents with correct fields (mocked API)
# ---------------------------------------------------------------------------


@patch("alp.connectors.slack_connector._slack_api_auth_test")
@patch("alp.connectors.slack_connector._slack_api_conversations_list")
@patch("alp.connectors.slack_connector._slack_api_conversations_history")
@patch("alp.connectors.slack_connector._slack_api_users_list")
def test_sync_yields_documents(
    mock_users,
    mock_history,
    mock_channels,
    mock_auth,
    connector,
    tmp_path: Path,
) -> None:
    """sync() yields one Document per message with correct metadata.

    With 2 channels each having 2 messages, we expect exactly 4 documents.
    """
    # Set up fake credentials so is_connected() returns True. User tokens
    # (``xoxp-``) are the only shape the connector accepts post-migration.
    creds_path = Path(connector._credentials_path)
    creds_path.write_text(
        json.dumps({"token": "xoxp-fake-user-token"}), encoding="utf-8"
    )

    # Configure mocks
    mock_auth.return_value = _AUTH_TEST_RESPONSE
    mock_users.return_value = _USERS_RESPONSE
    mock_channels.return_value = _CHANNELS_RESPONSE
    mock_history.return_value = _HISTORY_RESPONSE

    docs: list[Document] = list(connector.sync())

    # 2 channels × 2 messages = 4 documents
    assert len(docs) == 4

    # Verify all docs have correct source and doc_type
    for doc in docs:
        assert doc.source == "slack"
        assert doc.doc_type == "message"

    # Check a specific document from #general — doc_id encodes the
    # workspace subdomain so research_loop can rebuild the permalink.
    doc_c001 = next(
        (d for d in docs if d.doc_id == "slack:acme:C001:1710500000.000100"),
        None,
    )
    assert doc_c001 is not None
    assert doc_c001.title == "#general"
    assert doc_c001.author == "alice@co.com"
    assert doc_c001.content == "Let's discuss the API redesign."
    assert doc_c001.thread_id == "1710500000.000100"
    # Provenance fields
    assert doc_c001.participants == ["alice@co.com"]
    assert doc_c001.participants_raw == ["U001"]
    assert doc_c001.channel == "general"
    assert doc_c001.url == ("https://acme.slack.com/archives/C001/p1710500000000100")
    assert doc_c001.metadata["channel_id"] == "C001"
    assert doc_c001.metadata["channel_name"] == "general"
    assert doc_c001.metadata["team_id"] == "T0ACME"
    assert doc_c001.metadata["team_domain"] == "acme"

    # Check a specific document from #engineering
    doc_c002 = next(
        (d for d in docs if d.doc_id == "slack:acme:C002:1710500060.000200"),
        None,
    )
    assert doc_c002 is not None
    assert doc_c002.title == "#engineering"
    assert doc_c002.author == "bob@co.com"
    assert doc_c002.content == "Sounds good, I'll prepare a doc."
    assert doc_c002.thread_id is None
    assert doc_c002.channel == "engineering"

    # Verify the API was called correctly
    mock_auth.assert_called_once()
    mock_users.assert_called_once()
    assert mock_channels.call_count == 1
    # conversations.history called once per channel (2 channels)
    assert mock_history.call_count == 2


# ---------------------------------------------------------------------------
# Test — conversations.list is called with every conversation type so
# DMs and group DMs auto-sync alongside public/private channels.
# ---------------------------------------------------------------------------


@patch("alp.connectors.slack_connector._slack_api_with_retry")
def test_conversations_list_requests_all_conversation_types(mock_retry) -> None:
    """``_slack_api_conversations_list`` widens ``types`` to cover IMs + MPIMs.

    A user connecting Slack expects ``everything I can see is searchable``
    without a per-channel opt-in — same as Gmail. The proxy for that here
    is the API request shape: ``types`` must include im + mpim so the bot
    token's DMs and group DMs come back in the listing.
    """
    from alp.connectors.slack_connector import (  # noqa: PLC0415
        _slack_api_conversations_list,
    )

    mock_retry.return_value = {"channels": [], "response_metadata": {}}
    _slack_api_conversations_list("fake-token")

    method, _token, params = mock_retry.call_args.args[:3]
    assert method == "conversations.list"
    types = params["types"].split(",")
    assert set(types) == {"public_channel", "private_channel", "mpim", "im"}


# ---------------------------------------------------------------------------
# Test — sync() yields documents for DMs (im) and group DMs (mpim) too,
# without requiring conversations.join (no join concept on those types).
# ---------------------------------------------------------------------------


@patch("alp.connectors.slack_connector._slack_api_with_retry")
@patch("alp.connectors.slack_connector._slack_api_auth_test")
@patch("alp.connectors.slack_connector._slack_api_conversations_list")
@patch("alp.connectors.slack_connector._slack_api_conversations_history")
@patch("alp.connectors.slack_connector._slack_api_users_list")
def test_sync_includes_dms_and_group_dms(
    mock_users,
    mock_history,
    mock_channels,
    mock_auth,
    mock_retry,
    connector,
    tmp_path: Path,
) -> None:
    """IMs and MPIMs are synced with sensible labels — no join, no membership filter.

    With a user token, ``conversations.list`` already reflects what the
    user can see. The connector must NOT call ``conversations.join`` for
    any conversation type, and must NOT skip non-``is_member`` channels.
    """
    creds_path = Path(connector._credentials_path)
    creds_path.write_text(
        json.dumps({"token": "xoxp-fake-user-token"}), encoding="utf-8"
    )

    mock_auth.return_value = _AUTH_TEST_RESPONSE
    mock_users.return_value = _USERS_RESPONSE
    mock_channels.return_value = {
        "ok": True,
        "channels": [
            {
                "id": "C001",
                "name": "general",
                # No is_member field — user tokens shouldn't depend on it.
            },
            {
                "id": "D001",
                "is_im": True,
                "user": "U001",  # 1:1 DM with Alice
            },
            {
                "id": "G001",
                "name": "mpdm-alice--bob-1",
                "is_mpim": True,
            },
        ],
        "response_metadata": {"next_cursor": ""},
    }
    mock_history.return_value = {
        "ok": True,
        "messages": [
            {
                "ts": "1710500000.000100",
                "user": "U001",
                "text": "context-specific message",
            },
        ],
        "has_more": False,
    }
    # _slack_api_with_retry covers any endpoint not individually mocked
    # (auth.test, users.list, conversations.list, conversations.history
    # are intercepted above). A call to ``conversations.join`` here would
    # mean the connector is back to bot-token behavior.
    mock_retry.return_value = {"ok": False}

    docs: list[Document] = list(connector.sync())

    # One message per conversation × 3 conversations = 3 documents.
    assert len(docs) == 3

    by_chan_id = {d.metadata["channel_id"]: d for d in docs}

    public_doc = by_chan_id["C001"]
    assert public_doc.title == "#general"
    assert public_doc.channel == "general"
    assert public_doc.metadata["channel_type"] == "public_channel"

    im_doc = by_chan_id["D001"]
    assert im_doc.title == "DM with Alice"
    assert im_doc.channel == "dm-Alice"
    assert im_doc.metadata["channel_type"] == "im"

    mpim_doc = by_chan_id["G001"]
    assert mpim_doc.title == "#mpdm-alice--bob-1"
    assert mpim_doc.channel == "mpdm-alice--bob-1"
    assert mpim_doc.metadata["channel_type"] == "mpim"

    # User-token sync must NEVER call conversations.join (the user is
    # already in the conversations the listing returns).
    join_calls = [
        c
        for c in mock_retry.call_args_list
        if c.args and c.args[0] == "conversations.join"
    ]
    assert join_calls == []


# ---------------------------------------------------------------------------
# Test 5 — disconnect removes the credentials file
# ---------------------------------------------------------------------------


def test_disconnect(connector, tmp_path: Path) -> None:
    """disconnect() deletes the credentials file."""
    creds_path = Path(connector._credentials_path)
    creds_path.write_text(
        json.dumps({"token": "xoxp-fake-user-token"}), encoding="utf-8"
    )
    assert connector.is_connected() is True

    connector.disconnect()

    assert not creds_path.exists()
    assert connector.is_connected() is False


# ---------------------------------------------------------------------------
# Test 6 — agent_tools: read-only live tools, no network to build them
# ---------------------------------------------------------------------------


def test_agent_tools_are_read_only(connector, respx_mock) -> None:
    """Four read tools; none posts, and building them calls no API."""
    tools = connector.agent_tools()

    assert [(t.spec.name, t.writes) for t in tools] == [
        ("slack_list_channels", False),
        ("slack_read_channel", False),
        ("slack_read_thread", False),
        ("slack_get_user", False),
    ]
    assert all(t.spec.metadata["connector_id"] == "slack" for t in tools)
    assert not respx_mock.calls


# ---------------------------------------------------------------------------
# Test 7 — ConnectorRegistry contains "slack" after import
# ---------------------------------------------------------------------------


def test_registry() -> None:
    """SlackConnector can be registered and retrieved via ConnectorRegistry."""
    from alp.connectors.slack_connector import SlackConnector  # noqa: PLC0415

    # The registry is cleared before each test by the autouse conftest fixture,
    # so we imperatively re-register here (same pattern as test_gmail.py).
    ConnectorRegistry.register_value("slack", SlackConnector)
    assert ConnectorRegistry.contains("slack")
    cls = ConnectorRegistry.get("slack")
    assert cls.connector_id == "slack"


# ---------------------------------------------------------------------------
# Test 8 — end-to-end: connector → pipeline → KnowledgeStore → HybridSearch
# ---------------------------------------------------------------------------


@patch("alp.connectors.slack_connector._slack_api_auth_test")
@patch("alp.connectors.slack_connector._slack_api_conversations_list")
@patch("alp.connectors.slack_connector._slack_api_conversations_history")
@patch("alp.connectors.slack_connector._slack_api_users_list")
def test_end_to_end_ingest_and_search(
    mock_users,
    mock_history,
    mock_channels,
    mock_auth,
    connector,
    tmp_path: Path,
) -> None:
    """Synced Slack messages are searchable via HybridSearch with provenance.

    Lexical-only path (no embedder) so this stays a pure unit test — no
    Ollama daemon needed. Confirms the provenance contract end-to-end: source,
    namespaced thread_id, channel, participants, and a workspace-qualified
    permalink all survive ingest → store → hit.
    """
    from alp.connectors.hybrid_search import HybridSearch  # noqa: PLC0415
    from alp.connectors.pipeline import IngestionPipeline  # noqa: PLC0415
    from alp.connectors.store import KnowledgeStore  # noqa: PLC0415

    creds_path = Path(connector._credentials_path)
    creds_path.write_text(
        json.dumps({"token": "xoxp-fake-user-token"}), encoding="utf-8"
    )
    mock_auth.return_value = _AUTH_TEST_RESPONSE
    mock_users.return_value = _USERS_RESPONSE
    mock_channels.return_value = _CHANNELS_RESPONSE
    mock_history.return_value = _HISTORY_RESPONSE

    store = KnowledgeStore(db_path=tmp_path / "slack_e2e.db")
    pipeline = IngestionPipeline(store)
    chunks_stored = pipeline.ingest(connector.sync())

    # 4 short messages → 4 chunks (no chunk splitting at this length).
    assert chunks_stored == 4

    hybrid = HybridSearch(store)
    hits = hybrid.search("API redesign", limit=5)
    assert len(hits) >= 1

    target = next(
        (h for h in hits if "API redesign" in h.content_snippet),
        None,
    )
    assert target is not None
    assert target.source == "slack"
    assert target.title == "#general"
    # Thread id is namespaced by the pipeline.
    assert target.thread_id == "slack:1710500000.000100"
    assert target.participants == ["alice@co.com"]
    # The stored doc_id flows through the hit and is the format the
    # research-loop URL builder expects.
    assert target.document_id == "slack:acme:C001:1710500000.000100"

    # And the research-loop builder reconstructs the workspace permalink.
    from alp.agents.research_loop import _hit_url  # noqa: PLC0415

    assert _hit_url(target.source, target.document_id) == (
        "https://acme.slack.com/archives/C001/p1710500000000100"
    )


# ---------------------------------------------------------------------------
# Test — bot tokens (xoxb-) are rejected with a clear error at connect time.
# ---------------------------------------------------------------------------


def test_handle_callback_rejects_xoxb(connector) -> None:
    """handle_callback() refuses bot tokens before writing them to disk."""
    from alp.connectors.slack_connector import (  # noqa: PLC0415
        SlackTokenError,
    )

    with pytest.raises(SlackTokenError) as excinfo:
        connector.handle_callback("xoxb-some-bot-token")

    msg = str(excinfo.value).lower()
    assert "xoxb" in msg
    assert "user oauth token" in msg or "xoxp" in msg
    # Token must not have been persisted on rejection.
    assert not Path(connector._credentials_path).exists()


def test_handle_callback_rejects_unknown_prefix(connector) -> None:
    """handle_callback() refuses tokens that don't match the user-token shape."""
    from alp.connectors.slack_connector import (  # noqa: PLC0415
        SlackTokenError,
    )

    with pytest.raises(SlackTokenError):
        connector.handle_callback("xapp-app-level-token")
    assert not Path(connector._credentials_path).exists()


# ---------------------------------------------------------------------------
# Test — a stored bot token surfaces an error in sync_status and yields
# zero documents (defensive guard for credentials written before this
# migration).
# ---------------------------------------------------------------------------


def test_sync_with_xoxb_token_surfaces_error(connector, tmp_path: Path) -> None:
    """A leftover bot token fails the sync with an explanatory error.

    Regression: it used to end the sync with zero documents, which the
    Connectors page reported as a successful sync.
    """
    from alp.connectors.oauth import ReconnectRequiredError  # noqa: PLC0415

    creds_path = Path(connector._credentials_path)
    creds_path.write_text(json.dumps({"token": "xoxb-bot-token"}), encoding="utf-8")

    with pytest.raises(ReconnectRequiredError, match="xoxp") as info:
        list(connector.sync())

    assert "xoxb-bot-token" not in str(info.value)
    status = connector.sync_status()
    assert status.error is not None
    assert "xoxb" in status.error.lower() or "user oauth token" in status.error.lower()
    assert "xoxp" in status.error.lower()


# ---------------------------------------------------------------------------
# Test — sync logs a per-type channel count before fetching history so
# operators can see at a glance what the token has access to.
# ---------------------------------------------------------------------------


@patch("alp.connectors.slack_connector._slack_api_auth_test")
@patch("alp.connectors.slack_connector._slack_api_conversations_list")
@patch("alp.connectors.slack_connector._slack_api_conversations_history")
@patch("alp.connectors.slack_connector._slack_api_users_list")
def test_sync_logs_per_type_channel_counts(
    mock_users,
    mock_history,
    mock_channels,
    mock_auth,
    connector,
    tmp_path: Path,
    caplog,
) -> None:
    """Each sync logs ``Found X public, Y private, Z DMs, W group DMs``.

    The diagnostic is the single fastest way to tell whether a token's
    scopes are correct without grepping per-channel logs.
    """
    creds_path = Path(connector._credentials_path)
    creds_path.write_text(
        json.dumps({"token": "xoxp-fake-user-token"}), encoding="utf-8"
    )

    mock_auth.return_value = _AUTH_TEST_RESPONSE
    mock_users.return_value = _USERS_RESPONSE
    mock_channels.return_value = {
        "ok": True,
        "channels": [
            {"id": "C001", "name": "public-1"},
            {"id": "C002", "name": "public-2"},
            {"id": "C003", "name": "public-3"},
            {"id": "P001", "name": "private-1", "is_private": True},
            {"id": "D001", "is_im": True, "user": "U001"},
            {"id": "D002", "is_im": True, "user": "U002"},
            {"id": "G001", "name": "mpdm-x", "is_mpim": True},
        ],
        "response_metadata": {"next_cursor": ""},
    }
    mock_history.return_value = {"ok": True, "messages": [], "has_more": False}

    with caplog.at_level("INFO", logger="alp.connectors.slack_connector"):
        list(connector.sync())

    summary = " ".join(r.message for r in caplog.records)
    assert "Found 3 public channels" in summary
    assert "1 private channels" in summary
    assert "2 DMs" in summary
    assert "1 group DMs" in summary


# ---------------------------------------------------------------------------
# Test — handle_callback verifies the token with a live auth.test BEFORE it
# persists anything, so a syntactically-valid-but-dead token is rejected at
# connect time instead of overwriting a working credential on disk.
# ---------------------------------------------------------------------------


@patch("alp.connectors.slack_connector._slack_api_auth_test")
def test_handle_callback_persists_after_auth_test_succeeds(
    mock_auth, connector
) -> None:
    """A valid xoxp- token is persisted only after auth.test returns ok."""
    mock_auth.return_value = _AUTH_TEST_RESPONSE

    connector.handle_callback("xoxp-valid-user-token")

    mock_auth.assert_called_once_with("xoxp-valid-user-token")
    stored = json.loads(Path(connector._credentials_path).read_text())
    assert stored["token"] == "xoxp-valid-user-token"


@patch("alp.connectors.slack_connector._slack_api_auth_test")
def test_handle_callback_rejects_when_auth_test_fails(mock_auth, connector) -> None:
    """A well-formed token Slack rejects (auth.test not ok) is never written."""
    from alp.connectors.slack_connector import SlackTokenError  # noqa: PLC0415

    mock_auth.return_value = {"ok": False, "error": "invalid_auth"}

    with pytest.raises(SlackTokenError) as excinfo:
        connector.handle_callback("xoxp-revoked-token")

    assert "invalid_auth" in str(excinfo.value)
    assert not Path(connector._credentials_path).exists()


@patch("alp.connectors.slack_connector._slack_api_auth_test")
def test_handle_callback_skips_auth_test_for_bad_shape(mock_auth, connector) -> None:
    """Shape validation short-circuits before any network call is made."""
    from alp.connectors.slack_connector import SlackTokenError  # noqa: PLC0415

    with pytest.raises(SlackTokenError):
        connector.handle_callback("xoxb-bot-token")

    mock_auth.assert_not_called()
    assert not Path(connector._credentials_path).exists()


def test_handle_callback_xoxb_message_wording(connector) -> None:
    """The xoxb- rejection carries the user-facing 'can't read DMs' guidance."""
    from alp.connectors.slack_connector import SlackTokenError  # noqa: PLC0415

    with pytest.raises(SlackTokenError) as excinfo:
        connector.handle_callback("xoxb-bot-token")

    assert str(excinfo.value) == (
        "Bot tokens (xoxb-) can't read DMs. Use a User OAuth Token (xoxp-) instead."
    )


# ---------------------------------------------------------------------------
# Sync: incremental ``since``, errors that must fail the run, pagination
# ---------------------------------------------------------------------------


def _with_user_token(connector) -> None:
    Path(connector._credentials_path).write_text(
        json.dumps({"token": "xoxp-fake-user-token"}), encoding="utf-8"
    )


def _http_error(status: int) -> Exception:
    import httpx

    request = httpx.Request("GET", "https://slack.com/api/conversations.history")
    response = httpx.Response(status, request=request)
    return httpx.HTTPStatusError(f"HTTP {status}", request=request, response=response)


@pytest.fixture()
def slack_api():
    """Patch the four sync helpers with one-channel defaults."""
    with (
        patch(
            "alp.connectors.slack_connector._slack_api_auth_test",
            return_value=_AUTH_TEST_RESPONSE,
        ) as auth,
        patch(
            "alp.connectors.slack_connector._slack_api_users_list",
            return_value=_USERS_RESPONSE,
        ) as users,
        patch(
            "alp.connectors.slack_connector._slack_api_conversations_list",
            return_value=_CHANNELS_RESPONSE,
        ) as channels,
        patch(
            "alp.connectors.slack_connector._slack_api_conversations_history",
            return_value=_HISTORY_RESPONSE,
        ) as history,
    ):
        yield {"auth": auth, "users": users, "channels": channels, "history": history}


@pytest.mark.parametrize("aware", [True, False], ids=["aware", "naive"])
def test_since_becomes_oldest(connector, slack_api, aware: bool) -> None:
    """Regression: ``since`` was ignored, so every sync (and the digest's
    last-24-hours read) walked the whole history of every conversation."""
    from datetime import UTC, datetime

    _with_user_token(connector)
    cutoff = datetime(2024, 3, 15, 10, 0, tzinfo=UTC)
    since = cutoff if aware else cutoff.astimezone().replace(tzinfo=None)

    list(connector.sync(since=since))

    for call in slack_api["history"].call_args_list:
        assert call.kwargs["oldest"] == f"{cutoff.timestamp():.6f}"


def test_sync_without_since_reads_all_history(connector, slack_api) -> None:
    _with_user_token(connector)
    list(connector.sync())
    assert slack_api["history"].call_args.kwargs["oldest"] == ""


def test_auth_test_failure_fails_the_sync(connector, slack_api) -> None:
    """Regression: a failed auth.test was ignored and the sync went on with an
    empty workspace domain, which re-keyed every doc_id (``slack::C001:...``)
    and duplicated every indexed message."""
    import httpx

    _with_user_token(connector)
    slack_api["auth"].side_effect = _http_error(503)

    with pytest.raises(httpx.HTTPStatusError, match="503"):
        list(connector.sync())
    slack_api["history"].assert_not_called()


@pytest.mark.parametrize(
    "error", ["invalid_auth", "token_revoked", "account_inactive", "not_authed"]
)
def test_refused_token_asks_to_reconnect(connector, slack_api, error: str) -> None:
    from alp.connectors.oauth import ReconnectRequiredError

    _with_user_token(connector)
    slack_api["auth"].return_value = {"ok": False, "error": error}

    with pytest.raises(ReconnectRequiredError, match=error) as info:
        list(connector.sync())
    assert str(info.value).endswith("Disconnect Slack and connect it again.")


def test_conversations_list_error_is_not_an_empty_sync(connector, slack_api) -> None:
    """Regression: a refused conversations.list ended the sync with 0 messages."""
    from alp.connectors.slack_connector import SlackAPIError

    _with_user_token(connector)
    slack_api["channels"].return_value = {"ok": False, "error": "internal_error"}

    with pytest.raises(SlackAPIError, match="internal_error"):
        list(connector.sync())


@pytest.mark.parametrize("status", [429, 500])
def test_history_http_error_fails_the_sync(connector, slack_api, status) -> None:
    """Regression: a failed history request skipped the channel silently."""
    import httpx

    _with_user_token(connector)
    slack_api["history"].side_effect = _http_error(status)

    with pytest.raises(httpx.HTTPStatusError, match=str(status)):
        list(connector.sync())


def test_rate_limited_history_fails_the_sync(connector, slack_api) -> None:
    from alp.connectors.slack_connector import SlackAPIError

    _with_user_token(connector)
    slack_api["history"].return_value = {"ok": False, "error": "ratelimited"}

    with pytest.raises(SlackAPIError, match="429"):
        list(connector.sync())


def test_unreadable_channel_is_skipped(connector, slack_api) -> None:
    _with_user_token(connector)
    slack_api["history"].side_effect = [
        {"ok": False, "error": "not_in_channel"},
        _HISTORY_RESPONSE,
    ]

    docs = list(connector.sync())

    assert {d.metadata["channel_id"] for d in docs} == {"C002"}


def test_missing_scope_fails_after_the_other_channels(connector, slack_api) -> None:
    """A conversation type the token lacks a scope for is skipped, every other
    conversation is yielded, and then the run fails naming the scope."""
    from alp.connectors.slack_connector import SlackAPIError

    _with_user_token(connector)
    slack_api["history"].side_effect = [
        {"ok": False, "error": "missing_scope", "needed": "im:history"},
        _HISTORY_RESPONSE,
    ]

    docs = []
    with pytest.raises(SlackAPIError, match="im:history") as info:
        for doc in connector.sync():
            docs.append(doc)

    assert len(docs) == 2
    assert "reinstall" in str(info.value)
    assert connector.sync_status().error == str(info.value)


def test_history_follows_cursor_and_stops_on_a_repeat(connector, slack_api) -> None:
    _with_user_token(connector)
    slack_api["channels"].return_value = {
        "ok": True,
        "channels": [{"id": "C001", "name": "general"}],
    }
    page = {
        "ok": True,
        "messages": [{"ts": "1710500000.000100", "user": "U001", "text": "one"}],
        "has_more": True,
        "response_metadata": {"next_cursor": "c2"},
    }
    slack_api["history"].side_effect = [
        page,
        {**page, "messages": [{"ts": "1710500001.000100", "text": "two"}]},
        {**page, "messages": [{"ts": "1710500002.000100", "text": "three"}]},
    ]

    docs = list(connector.sync())

    assert [d.content for d in docs] == ["one", "two"]
    cursors = [c.kwargs["cursor"] for c in slack_api["history"].call_args_list]
    assert cursors == ["", "c2"]


def test_users_list_is_paginated(connector, slack_api) -> None:
    """Regression: only the first users.list page was read, so authors on
    later pages showed as raw user IDs."""
    _with_user_token(connector)
    slack_api["users"].side_effect = [
        {
            "ok": True,
            "members": [{"id": "U001", "real_name": "Alice", "profile": {}}],
            "response_metadata": {"next_cursor": "u2"},
        },
        {
            "ok": True,
            "members": [{"id": "U002", "real_name": "Bob", "profile": {}}],
            "response_metadata": {"next_cursor": ""},
        },
    ]

    docs = list(connector.sync())

    assert {d.author for d in docs} == {"Alice", "Bob"}
    assert slack_api["users"].call_args_list[1].kwargs == {"cursor": "u2"}


def test_credentials_without_token_are_not_connected(connector) -> None:
    """Regression: any non-empty JSON file counted as connected."""
    from alp.connectors.oauth import ReconnectRequiredError

    Path(connector._credentials_path).write_text(
        json.dumps({"team": "acme"}), encoding="utf-8"
    )

    assert connector.is_connected() is False
    with pytest.raises(ReconnectRequiredError, match="No Slack"):
        list(connector.sync())


def test_timestamps_are_aware_utc() -> None:
    from datetime import UTC

    from alp.connectors.slack_connector import _ts_to_datetime

    assert _ts_to_datetime("1710500000.000100").tzinfo is UTC
    # Regression: a missing ts fell back to a naive local datetime.
    assert _ts_to_datetime("").tzinfo is UTC


# ---------------------------------------------------------------------------
# _slack_api_with_retry: 429 and ``ratelimited``
# ---------------------------------------------------------------------------

_HISTORY_URL = "https://slack.com/api/conversations.history"


def test_retry_honors_retry_after_then_succeeds(respx_mock, monkeypatch) -> None:
    import httpx

    from alp.connectors.slack_connector import _slack_api_with_retry

    sleeps: list[float] = []
    monkeypatch.setattr("alp.connectors.slack_connector.time.sleep", sleeps.append)
    route = respx_mock.get(_HISTORY_URL).mock(
        side_effect=[
            httpx.Response(429, headers={"Retry-After": "2"}),
            httpx.Response(200, json={"ok": True, "messages": []}),
        ]
    )

    data = _slack_api_with_retry("conversations.history", "xoxp-t", {"channel": "C1"})

    assert data == {"ok": True, "messages": []}
    assert sleeps == [2.0]
    request = route.calls[1].request
    assert request.headers["Authorization"] == "Bearer xoxp-t"
    assert request.url.params["channel"] == "C1"


def test_retry_gives_up_with_the_429(respx_mock, monkeypatch) -> None:
    import httpx

    from alp.connectors.slack_connector import _slack_api_with_retry

    sleeps: list[float] = []
    monkeypatch.setattr("alp.connectors.slack_connector.time.sleep", sleeps.append)
    respx_mock.get(_HISTORY_URL).respond(429, headers={"Retry-After": "600"})

    with pytest.raises(httpx.HTTPStatusError, match="429"):
        _slack_api_with_retry("conversations.history", "xoxp-t")
    # Long waits are capped.
    assert sleeps == [30.0, 30.0, 30.0]


def test_ratelimited_answer_is_retried(respx_mock, monkeypatch) -> None:
    import httpx

    from alp.connectors.slack_connector import _slack_api_with_retry

    monkeypatch.setattr("alp.connectors.slack_connector.time.sleep", lambda _s: None)
    respx_mock.get(_HISTORY_URL).mock(
        side_effect=[
            httpx.Response(200, json={"ok": False, "error": "ratelimited"}),
            httpx.Response(200, json={"ok": True}),
        ]
    )

    assert _slack_api_with_retry("conversations.history", "xoxp-t") == {"ok": True}


def test_history_helper_sends_oldest_and_limit() -> None:
    from alp.connectors.slack_connector import _slack_api_conversations_history

    with patch("alp.connectors.slack_connector._slack_api_with_retry") as api:
        _slack_api_conversations_history(
            "xoxp-t", "C1", oldest="1.000000", latest="2.000000", limit=5
        )

    assert api.call_args.args == (
        "conversations.history",
        "xoxp-t",
        {"channel": "C1", "oldest": "1.000000", "latest": "2.000000", "limit": "5"},
    )


# ---------------------------------------------------------------------------
# Agent tools
# ---------------------------------------------------------------------------


def _tool(connector, name: str):
    return next(t for t in connector.agent_tools() if t.spec.name == name)


def test_list_channels_tool(connector) -> None:
    _with_user_token(connector)
    with patch(
        "alp.connectors.slack_connector._slack_api_conversations_list",
        return_value={
            "ok": True,
            "channels": [
                {
                    "id": "C001",
                    "name": "general",
                    "is_member": True,
                    "topic": {"value": "Company news"},
                    "num_members": 12,
                },
                {"id": "D001", "is_im": True, "user": "U001"},
            ],
            "response_metadata": {"next_cursor": "page-2"},
        },
    ) as api:
        result = _tool(connector, "slack_list_channels").execute(
            types="public_channel,im", limit=10
        )

    assert result.success, result.content
    data = json.loads(result.content)
    assert data["channels"] == [
        {
            "id": "C001",
            "name": "general",
            "type": "public_channel",
            "is_member": True,
            "topic": "Company news",
            "num_members": 12,
        },
        {"id": "D001", "name": "", "type": "im", "user": "U001"},
    ]
    assert data["next_cursor"] == "page-2"
    assert api.call_args.kwargs == {
        "cursor": "",
        "types": "public_channel,im",
        "limit": 10,
    }


def test_list_channels_tool_rejects_unknown_types(connector) -> None:
    _with_user_token(connector)
    with patch("alp.connectors.slack_connector._slack_api_conversations_list") as api:
        result = _tool(connector, "slack_list_channels").execute(types="dms")

    assert not result.success
    assert "public_channel" in result.content
    api.assert_not_called()


def test_read_channel_tool(connector) -> None:
    from datetime import UTC, datetime

    _with_user_token(connector)
    with patch(
        "alp.connectors.slack_connector._slack_api_conversations_history",
        return_value={
            "ok": True,
            "messages": [
                {
                    "ts": "1710500000.000100",
                    "user": "U001",
                    "text": "Release today",
                    "thread_ts": "1710500000.000100",
                    "reply_count": 3,
                }
            ],
            "has_more": False,
        },
    ) as api:
        result = _tool(connector, "slack_read_channel").execute(
            channel_id="C001", limit=5, oldest="2024-03-15T00:00:00Z"
        )

    assert result.success, result.content
    data = json.loads(result.content)
    assert data["messages"] == [
        {
            "ts": "1710500000.000100",
            "time": "2024-03-15T10:53:20.000100+00:00",
            "user": "U001",
            "text": "Release today",
            "thread_ts": "1710500000.000100",
            "reply_count": 3,
        }
    ]
    oldest = datetime(2024, 3, 15, tzinfo=UTC).timestamp()
    assert api.call_args.kwargs == {
        "cursor": "",
        "oldest": f"{oldest:.6f}",
        "latest": "",
        "limit": 5,
    }


@pytest.mark.parametrize(
    ("params", "message"),
    [
        ({}, "'channel_id'"),
        ({"channel_id": "C0../x"}, "Slack ID"),
        ({"channel_id": "C001", "oldest": "yesterday"}, "ISO 8601"),
        ({"channel_id": "C001", "limit": "many"}, "integer"),
    ],
)
def test_read_channel_tool_bad_arguments(connector, params, message) -> None:
    _with_user_token(connector)
    with patch(
        "alp.connectors.slack_connector._slack_api_conversations_history"
    ) as api:
        result = _tool(connector, "slack_read_channel").execute(**params)

    assert not result.success
    assert message in result.content
    api.assert_not_called()


def test_read_channel_tool_reports_slack_errors(connector) -> None:
    _with_user_token(connector)
    with patch(
        "alp.connectors.slack_connector._slack_api_conversations_history",
        return_value={"ok": False, "error": "channel_not_found"},
    ):
        result = _tool(connector, "slack_read_channel").execute(channel_id="C404")

    assert not result.success
    assert "channel_not_found" in result.content


def test_read_channel_tool_http_error(connector) -> None:
    _with_user_token(connector)
    with patch(
        "alp.connectors.slack_connector._slack_api_conversations_history",
        side_effect=_http_error(503),
    ):
        result = _tool(connector, "slack_read_channel").execute(channel_id="C001")

    assert not result.success
    assert "503" in result.content
    assert "xoxp-fake-user-token" not in result.content


def test_read_thread_tool(connector) -> None:
    _with_user_token(connector)
    with patch(
        "alp.connectors.slack_connector._slack_api_conversations_replies",
        return_value={
            "ok": True,
            "messages": [
                {"ts": "1710500000.000100", "user": "U001", "text": "Question?"},
                {"ts": "1710500060.000200", "user": "U002", "text": "Answer."},
            ],
            "has_more": False,
        },
    ) as api:
        result = _tool(connector, "slack_read_thread").execute(
            channel_id="C001", thread_ts="1710500000.000100"
        )

    assert result.success, result.content
    data = json.loads(result.content)
    assert [m["text"] for m in data["messages"]] == ["Question?", "Answer."]
    assert api.call_args.args == ("xoxp-fake-user-token", "C001", "1710500000.000100")
    assert api.call_args.kwargs == {"cursor": "", "limit": 50}


def test_read_thread_tool_rejects_a_bad_ts(connector) -> None:
    _with_user_token(connector)
    result = _tool(connector, "slack_read_thread").execute(
        channel_id="C001", thread_ts="yesterday"
    )
    assert not result.success
    assert "timestamp" in result.content


def test_get_user_tool(connector) -> None:
    _with_user_token(connector)
    with patch(
        "alp.connectors.slack_connector._slack_api_users_info",
        return_value={
            "ok": True,
            "user": {
                "id": "U001",
                "name": "alice",
                "real_name": "Alice Example",
                "tz": "Europe/Berlin",
                "is_bot": False,
                "deleted": False,
                "profile": {"display_name": "alice", "title": "Engineer"},
            },
        },
    ) as api:
        result = _tool(connector, "slack_get_user").execute(user_id="U001")

    assert result.success, result.content
    assert json.loads(result.content) == {
        "id": "U001",
        "name": "alice",
        "real_name": "Alice Example",
        "display_name": "alice",
        "title": "Engineer",
        "tz": "Europe/Berlin",
        "is_bot": False,
        "deleted": False,
    }
    api.assert_called_once_with("xoxp-fake-user-token", "U001")


def test_tools_report_a_revoked_token(connector) -> None:
    _with_user_token(connector)
    with patch(
        "alp.connectors.slack_connector._slack_api_users_info",
        return_value={"ok": False, "error": "token_revoked"},
    ):
        result = _tool(connector, "slack_get_user").execute(user_id="U001")

    assert not result.success
    assert "Disconnect Slack and connect it again." in result.content


def test_tools_without_a_token_ask_to_reconnect(connector) -> None:
    result = _tool(connector, "slack_list_channels").execute()
    assert not result.success
    assert "No Slack User OAuth Token" in result.content

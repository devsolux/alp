"""Tests for DropboxConnector — OAuth-authenticated Dropbox sync connector.

All Dropbox API calls are mocked; no network access is required.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

import pytest

from alp.connectors._stubs import Document
from alp.core.registry import ConnectorRegistry

# ---------------------------------------------------------------------------
# Helpers — fake API payloads
# ---------------------------------------------------------------------------

_LIST_RESPONSE = {
    "entries": [
        {
            "name": "notes.md",
            "path_lower": "/notes.md",
            ".tag": "file",
            "server_modified": "2024-03-15T10:00:00Z",
            "size": 1024,
        },
        {
            "name": "report.txt",
            "path_lower": "/docs/report.txt",
            ".tag": "file",
            "server_modified": "2024-03-16T11:00:00Z",
            "size": 2048,
        },
    ],
    "has_more": False,
    "cursor": "cursor-abc123",
}

_DOWNLOAD_RESPONSE = "# My Notes\n\nSome content here."


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture()
def connector(tmp_path: Path):
    """DropboxConnector pointing at a tmp credentials path (no file yet)."""
    from alp.connectors.dropbox import DropboxConnector  # noqa: PLC0415

    creds_path = str(tmp_path / "dropbox.json")
    return DropboxConnector(credentials_path=creds_path)


# ---------------------------------------------------------------------------
# Test 1 — not connected without a credentials file
# ---------------------------------------------------------------------------


def test_not_connected(connector) -> None:
    """is_connected() returns False when no credentials file exists."""
    assert connector.is_connected() is False


# ---------------------------------------------------------------------------
# Test 2 — auth_url contains dropbox
# ---------------------------------------------------------------------------


def test_auth_url(connector) -> None:
    """auth_url() returns a Dropbox OAuth URL."""
    url = connector.auth_url()
    assert isinstance(url, str)
    assert "dropbox" in url.lower()


# ---------------------------------------------------------------------------
# Test 3 — sync yields documents with correct fields (mocked API)
# ---------------------------------------------------------------------------


@patch("alp.connectors.dropbox._dropbox_api_list_folder")
@patch("alp.connectors.dropbox._dropbox_api_download")
def test_sync_yields_documents(
    mock_download,
    mock_list,
    connector,
    tmp_path: Path,
) -> None:
    """sync() yields one Document per file with correct metadata."""
    # Set up fake credentials so is_connected() returns True
    creds_path = Path(connector._credentials_path)
    creds_path.write_text(json.dumps({"token": "fake-access-token"}), encoding="utf-8")

    # Configure mocks
    mock_list.return_value = _LIST_RESPONSE
    mock_download.return_value = _DOWNLOAD_RESPONSE

    docs: list[Document] = list(connector.sync())

    assert len(docs) == 2

    # --- Document 1 (notes.md) ---
    doc1 = next(d for d in docs if d.doc_id == "dropbox:/notes.md")
    assert doc1.source == "dropbox"
    assert doc1.doc_type == "document"
    assert doc1.title == "notes.md"
    assert doc1.content == _DOWNLOAD_RESPONSE

    # --- Document 2 (report.txt) ---
    doc2 = next(d for d in docs if d.doc_id == "dropbox:/docs/report.txt")
    assert doc2.title == "report.txt"
    assert doc2.content == _DOWNLOAD_RESPONSE

    # Verify the API was called correctly
    mock_list.assert_called_once()
    assert mock_download.call_count == 2


# ---------------------------------------------------------------------------
# Test 4 — disconnect removes the credentials file
# ---------------------------------------------------------------------------


def test_disconnect(connector, tmp_path: Path) -> None:
    """disconnect() deletes the credentials file."""
    creds_path = Path(connector._credentials_path)
    creds_path.write_text(json.dumps({"token": "fake-access-token"}), encoding="utf-8")
    assert connector.is_connected() is True

    connector.disconnect()

    assert not creds_path.exists()
    assert connector.is_connected() is False


# ---------------------------------------------------------------------------
# Test 5 — mcp_tools returns the three expected tool specs
# ---------------------------------------------------------------------------


def test_mcp_tools(connector) -> None:
    """mcp_tools() returns exactly 3 tools with the required names."""
    tools = connector.mcp_tools()
    names = {t.name for t in tools}
    assert len(tools) == 3
    assert "dropbox_search_files" in names
    assert "dropbox_get_file" in names
    assert "dropbox_list_recent" in names


# ---------------------------------------------------------------------------
# Test 6 — ConnectorRegistry contains "dropbox" after import
# ---------------------------------------------------------------------------


def test_registry() -> None:
    """DropboxConnector can be registered and retrieved via ConnectorRegistry."""
    from alp.connectors.dropbox import DropboxConnector  # noqa: PLC0415

    ConnectorRegistry.register_value("dropbox", DropboxConnector)
    assert ConnectorRegistry.contains("dropbox")
    cls = ConnectorRegistry.get("dropbox")
    assert cls.connector_id == "dropbox"


# ---------------------------------------------------------------------------
# Pagination, expired tokens and error statuses
# ---------------------------------------------------------------------------


def _status_error(status: int) -> Exception:
    import httpx

    request = httpx.Request("POST", "https://api.dropboxapi.com/2/files/list_folder")
    response = httpx.Response(status, request=request)
    return httpx.HTTPStatusError(f"HTTP {status}", request=request, response=response)


def _with_token(connector, token: str = "sl.pasted-token") -> None:
    Path(connector._credentials_path).write_text(
        json.dumps({"token": token}), encoding="utf-8"
    )


@patch("alp.connectors.dropbox._dropbox_api_download", return_value="text")
@patch("alp.connectors.dropbox._dropbox_api_list_folder")
def test_sync_follows_has_more_cursor(mock_list, _mock_download, connector) -> None:
    _with_token(connector)
    first = {**_LIST_RESPONSE, "has_more": True, "cursor": "page-2"}
    second = {
        "entries": [
            {
                "name": "later.md",
                "path_lower": "/later.md",
                ".tag": "file",
                "server_modified": "2024-03-17T09:00:00Z",
                "size": 10,
            }
        ],
        "has_more": False,
        "cursor": "final",
    }
    mock_list.side_effect = [first, second]

    docs = list(connector.sync())

    assert [d.doc_id for d in docs] == [
        "dropbox:/notes.md",
        "dropbox:/docs/report.txt",
        "dropbox:/later.md",
    ]
    assert mock_list.call_args_list[0].kwargs["cursor"] is None
    assert mock_list.call_args_list[1].kwargs["cursor"] == "page-2"
    assert connector.sync_status().cursor == "final"


@pytest.mark.parametrize(
    "since",
    [datetime(2024, 3, 1, tzinfo=UTC), datetime(2024, 3, 1)],
    ids=["aware", "naive"],
)
@patch("alp.connectors.dropbox._dropbox_api_download", return_value="text")
@patch("alp.connectors.dropbox._dropbox_api_list_folder", return_value=_LIST_RESPONSE)
def test_sync_accepts_naive_and_aware_since(
    _mock_list, _mock_download, connector, since
) -> None:
    _with_token(connector)
    assert len(list(connector.sync(since=since))) == 2


@patch("alp.connectors.dropbox._dropbox_api_list_folder")
def test_expired_token_asks_to_reconnect(mock_list, connector) -> None:
    """A pasted token cannot be refreshed: a 401 must say to reconnect."""
    from alp.connectors.oauth import ReconnectRequiredError

    _with_token(connector, "sl.expired-secret")
    mock_list.side_effect = _status_error(401)

    with pytest.raises(ReconnectRequiredError) as info:
        list(connector.sync())

    message = str(info.value)
    assert "cannot be refreshed" in message
    assert message.endswith("Disconnect Dropbox and connect it again.")
    assert "sl.expired-secret" not in message
    assert "401" not in message


@patch("alp.connectors.dropbox._dropbox_api_download")
@patch("alp.connectors.dropbox._dropbox_api_list_folder", return_value=_LIST_RESPONSE)
def test_expired_token_during_download_fails_the_sync(
    _mock_list, mock_download, connector
) -> None:
    """Regression: a 401 on a download used to become ``[File: name]`` content,
    which replaced the indexed text of every file."""
    from alp.connectors.oauth import ReconnectRequiredError

    _with_token(connector)
    mock_download.side_effect = _status_error(401)

    with pytest.raises(ReconnectRequiredError):
        list(connector.sync())


@patch("alp.connectors.dropbox._dropbox_api_download")
@patch("alp.connectors.dropbox._dropbox_api_list_folder", return_value=_LIST_RESPONSE)
def test_other_download_errors_keep_a_placeholder(
    _mock_list, mock_download, connector
) -> None:
    _with_token(connector)
    mock_download.side_effect = [_status_error(409), "second file"]

    docs = list(connector.sync())

    assert docs[0].content == "[File: notes.md]"
    assert docs[1].content == "second file"


@pytest.mark.parametrize("status", [403, 429, 500, 503])
@patch("alp.connectors.dropbox._dropbox_api_download")
@patch("alp.connectors.dropbox._dropbox_api_list_folder", return_value=_LIST_RESPONSE)
def test_transient_download_errors_fail_instead_of_indexing_a_placeholder(
    _mock_list, mock_download, connector, status: int
) -> None:
    """Regression: a 429 or 5xx on a download became ``[File: name]`` content,
    which replaced the file's indexed text on every rate-limited sync."""
    import httpx

    _with_token(connector)
    mock_download.side_effect = _status_error(status)

    with pytest.raises(httpx.HTTPStatusError):
        list(connector.sync())


@patch("alp.connectors.dropbox._dropbox_api_download")
@patch("alp.connectors.dropbox._dropbox_api_list_folder", return_value=_LIST_RESPONSE)
def test_network_error_during_download_fails_the_sync(
    _mock_list, mock_download, connector
) -> None:
    import httpx

    _with_token(connector)
    mock_download.side_effect = httpx.ConnectError("connection reset")

    with pytest.raises(httpx.ConnectError):
        list(connector.sync())


@pytest.mark.parametrize("status", [403, 429])
@patch("alp.connectors.dropbox._dropbox_api_list_folder")
def test_403_and_429_propagate(mock_list, connector, status: int) -> None:
    import httpx

    _with_token(connector)
    mock_list.side_effect = _status_error(status)

    with pytest.raises(httpx.HTTPStatusError) as info:
        list(connector.sync())
    assert str(status) in str(info.value)


def _text_files(count: int) -> list[dict]:
    return [
        {
            "name": f"note{n}.md",
            "path_lower": f"/note{n}.md",
            ".tag": "file",
            "server_modified": "2024-03-15T10:00:00Z",
            "size": 10,
        }
        for n in range(1, count + 1)
    ]


def test_reindex_after_reconnect_never_resumes_from_the_old_cursor(
    tmp_path: Path, connector
) -> None:
    """Regression: sync, disconnect and reconnect on the same instance (the
    router keeps it), then a 429 after file 120 of the full re-index. The
    progress checkpoint held the previous run's list cursor, the next sync
    continued from it and Dropbox listed no changes, so files 101-150 were
    never indexed again."""
    import httpx

    from alp.connectors.pipeline import IngestionPipeline
    from alp.connectors.store import KnowledgeStore
    from alp.connectors.sync_engine import SyncEngine

    listing = {"entries": _text_files(150), "has_more": False, "cursor": "AAH-run-1"}

    def list_folder(_token: str, *, path: str = "", cursor: str | None = None):
        # A list cursor returns only what changed since it: nothing here.
        if cursor is not None:
            return {"entries": [], "has_more": False, "cursor": cursor}
        return listing

    downloads = {"count": 0, "limit": None}

    def download(_token: str, path: str) -> str:
        downloads["count"] += 1
        if downloads["limit"] is not None and downloads["count"] > downloads["limit"]:
            raise _status_error(429)
        return f"text of {path}"

    with (
        KnowledgeStore(db_path=tmp_path / "knowledge.db") as store,
        SyncEngine(
            IngestionPipeline(store), state_db=str(tmp_path / "sync_state.db")
        ) as engine,
        patch(
            "alp.connectors.dropbox._dropbox_api_list_folder", side_effect=list_folder
        ) as mock_list,
        patch("alp.connectors.dropbox._dropbox_api_download", side_effect=download),
    ):
        _with_token(connector)
        engine.sync(connector)
        assert store.count() == 150
        assert engine.get_checkpoint("dropbox")["cursor"] == "AAH-run-1"

        # Disconnect (credentials, indexed files, checkpoint), then reconnect.
        connector.disconnect()
        store.delete_by_sources(connector.knowledge_sources())
        engine.reset_checkpoint("dropbox")
        _with_token(connector)

        downloads.update(count=0, limit=120)
        with pytest.raises(httpx.HTTPStatusError):
            engine.sync(connector)
        assert store.count() == 100
        assert engine.get_checkpoint("dropbox")["cursor"] is None

        downloads["limit"] = None
        mock_list.reset_mock()
        engine.sync(connector)

        assert mock_list.call_args.kwargs["cursor"] is None
        assert store.count() == 150
        assert engine.get_checkpoint("dropbox")["cursor"] == "AAH-run-1"


@patch("alp.connectors.dropbox._dropbox_api_list_folder")
def test_credentials_without_token_are_not_a_silent_empty_sync(
    mock_list, connector
) -> None:
    """Regression: a file without a token counted as connected and synced 0."""
    from alp.connectors.oauth import ReconnectRequiredError

    Path(connector._credentials_path).write_text(
        json.dumps({"client_id": "app-key"}), encoding="utf-8"
    )

    assert connector.is_connected() is False
    with pytest.raises(ReconnectRequiredError, match="No Dropbox access token"):
        list(connector.sync())
    mock_list.assert_not_called()


_GET_CURRENT_ACCOUNT = "https://api.dropboxapi.com/2/users/get_current_account"


def test_handle_callback_stores_pasted_token_owner_only(respx_mock, connector) -> None:
    import stat

    route = respx_mock.post(_GET_CURRENT_ACCOUNT).respond(
        200, json={"account_id": "dbid:abc", "email": "user@example.com"}
    )

    connector.handle_callback("  sl.pasted-token \n")

    # The RPC takes no arguments: no body, only the bearer token.
    request = route.calls[0].request
    assert request.headers["Authorization"] == "Bearer sl.pasted-token"
    assert request.content == b""
    path = Path(connector._credentials_path)
    assert json.loads(path.read_text(encoding="utf-8")) == {"token": "sl.pasted-token"}
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert connector.is_connected() is True


def test_handle_callback_rejects_empty_token(connector) -> None:
    with pytest.raises(ValueError, match="access token is required"):
        connector.handle_callback("   ")
    assert not Path(connector._credentials_path).exists()


# ---------------------------------------------------------------------------
# handle_callback checks the token with users/get_current_account before
# saving it (regression: a pasted token was saved unchecked)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "body", "message"),
    [
        (401, {"error": {".tag": "invalid_access_token"}}, "rejected the access token"),
        (401, {"error": {".tag": "expired_access_token"}}, "has expired"),
        (401, {"error": {".tag": "missing_scope"}}, "account_info.read"),
        (401, "not json", "rejected the access token"),
        (403, {"error": {".tag": "paper_access_denied"}}, "HTTP 403"),
        (429, {"error": {"reason": {".tag": "too_many_requests"}}}, "rate limiting"),
        # Dropbox may echo a malformed Authorization header in a 400 body.
        (400, 'Invalid "Authorization": "Bearer sl.refused-token"', "HTTP 400"),
        (500, "", "HTTP 500"),
    ],
)
def test_handle_callback_refused_token_keeps_the_saved_one(
    respx_mock, connector, status: int, body, message: str
) -> None:
    from alp.connectors.dropbox import DropboxTokenError

    path = Path(connector._credentials_path)
    path.write_text(json.dumps({"token": "sl.working"}), encoding="utf-8")
    route = respx_mock.post(_GET_CURRENT_ACCOUNT)
    if isinstance(body, dict):
        route.respond(status, json=body)
    else:
        route.respond(status, text=body)

    with pytest.raises(DropboxTokenError, match=message) as info:
        connector.handle_callback("sl.refused-token")

    assert "sl.refused-token" not in str(info.value)
    assert json.loads(path.read_text(encoding="utf-8")) == {"token": "sl.working"}


def test_handle_callback_network_error_saves_nothing(respx_mock, connector) -> None:
    import httpx

    from alp.connectors.dropbox import DropboxTokenError

    respx_mock.post(_GET_CURRENT_ACCOUNT).mock(side_effect=httpx.ConnectTimeout("t"))

    with pytest.raises(DropboxTokenError, match="Could not reach Dropbox"):
        connector.handle_callback("sl.token")

    assert not Path(connector._credentials_path).exists()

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
    """Regression: auth_url() built an OAuth URL with an empty client_id.

    Dropbox has no OAuth provider in ALP; the user generates an access token
    in the App Console, so the URL is the console.
    """
    assert connector.auth_url() == "https://www.dropbox.com/developers/apps"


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
# Test 5 — agent_tools: read tools only (the app has no write scope)
# ---------------------------------------------------------------------------


def test_agent_tools_and_their_writes_flags(connector, respx_mock) -> None:
    tools = connector.agent_tools()

    assert [(t.spec.name, t.writes) for t in tools] == [
        ("dropbox_search", False),
        ("dropbox_list_folder", False),
        ("dropbox_read_file", False),
        ("dropbox_upload_text", True),
        ("dropbox_create_folder", True),
    ]
    # Listing the tools makes no network call.
    assert not respx_mock.calls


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


# ---------------------------------------------------------------------------
# Size cap, streamed downloads and missing scopes
# ---------------------------------------------------------------------------

_DOWNLOAD_URL = "https://content.dropboxapi.com/2/files/download"


@patch("alp.connectors.dropbox._dropbox_api_download")
@patch("alp.connectors.dropbox._dropbox_api_list_folder")
def test_large_text_files_are_indexed_by_name(mock_list, mock_download, connector):
    """Regression: every text file was downloaded whole, however large."""
    _with_token(connector)
    mock_list.return_value = {
        "entries": [
            {
                "name": "huge.log",
                "path_lower": "/huge.log",
                ".tag": "file",
                "server_modified": "2024-03-15T10:00:00Z",
                "size": 50 * 1024 * 1024,
            }
        ],
        "has_more": False,
        "cursor": "c",
    }

    (doc,) = list(connector.sync())

    assert doc.content == "[File: huge.log]"
    mock_download.assert_not_called()


def test_download_reads_at_most_max_bytes(respx_mock) -> None:
    from alp.connectors.dropbox import _dropbox_api_download

    route = respx_mock.post(_DOWNLOAD_URL).respond(200, content=b"a" * 10_000)

    text = _dropbox_api_download("sl.t", "/Notes/café.md", max_bytes=1000)

    assert text == "a" * 1000
    headers = route.calls[0].request.headers
    assert headers["Authorization"] == "Bearer sl.t"
    # ASCII-only JSON in the header, as Dropbox requires.
    assert headers["Dropbox-API-Arg"] == '{"path": "/Notes/caf\\u00e9.md"}'


def test_download_error_keeps_the_json_error(respx_mock) -> None:
    import httpx

    from alp.connectors.dropbox import _dropbox_api_download

    respx_mock.post(_DOWNLOAD_URL).respond(
        409, json={"error_summary": "path/not_found/..", "error": {".tag": "path"}}
    )

    with pytest.raises(httpx.HTTPStatusError) as info:
        _dropbox_api_download("sl.t", "/missing.md")
    assert info.value.response.json()["error_summary"] == "path/not_found/.."


@patch("alp.connectors.dropbox._dropbox_api_list_folder")
def test_missing_scope_names_the_permission(mock_list, connector) -> None:
    """Regression: a 401 missing_scope said the token had expired."""
    import httpx

    from alp.connectors.oauth import ReconnectRequiredError

    _with_token(connector)
    request = httpx.Request("POST", "https://api.dropboxapi.com/2/files/list_folder")
    response = httpx.Response(
        401,
        request=request,
        json={
            "error_summary": "missing_scope/.",
            "error": {".tag": "missing_scope", "required_scope": "files.content.read"},
        },
    )
    mock_list.side_effect = httpx.HTTPStatusError(
        "401", request=request, response=response
    )

    with pytest.raises(ReconnectRequiredError, match="files.content.read") as info:
        list(connector.sync())
    assert "expired" not in str(info.value)


# ---------------------------------------------------------------------------
# Agent tools
# ---------------------------------------------------------------------------


def _tool(connector, name: str):
    return next(t for t in connector.agent_tools() if t.spec.name == name)


def test_search_tool(respx_mock, connector) -> None:
    _with_token(connector)
    route = respx_mock.post("https://api.dropboxapi.com/2/files/search_v2").respond(
        200,
        json={
            "matches": [
                {
                    "match_type": {".tag": "filename"},
                    "metadata": {
                        ".tag": "metadata",
                        "metadata": {
                            ".tag": "file",
                            "name": "Budget.csv",
                            "path_display": "/Finance/Budget.csv",
                            "path_lower": "/finance/budget.csv",
                            "server_modified": "2026-11-01T08:00:00Z",
                            "size": 2048,
                        },
                    },
                }
            ],
            "has_more": False,
        },
    )

    result = _tool(connector, "dropbox_search").execute(
        query="budget", path="/Finance/", limit=5
    )

    assert result.success, result.content
    assert json.loads(route.calls[0].request.content) == {
        "query": "budget",
        "options": {"max_results": 5, "path": "/Finance"},
    }
    assert json.loads(result.content) == {
        "results": [
            {
                "name": "Budget.csv",
                "path": "/Finance/Budget.csv",
                "type": "file",
                "size": 2048,
                "modified": "2026-11-01T08:00:00Z",
            }
        ],
        "has_more": False,
    }


def test_list_folder_tool_lists_one_level(respx_mock, connector) -> None:
    _with_token(connector)
    route = respx_mock.post("https://api.dropboxapi.com/2/files/list_folder").respond(
        200,
        json={
            "entries": [
                {".tag": "folder", "name": "Finance", "path_display": "/Finance"},
                {".tag": "deleted", "name": "old.txt", "path_display": "/old.txt"},
            ],
            "has_more": True,
            "cursor": "more-1",
        },
    )

    result = _tool(connector, "dropbox_list_folder").execute(path="/", limit=2)

    assert result.success, result.content
    assert json.loads(route.calls[0].request.content) == {
        "path": "",
        "recursive": False,
        "limit": 2,
    }
    assert json.loads(result.content) == {
        "entries": [{"name": "Finance", "path": "/Finance", "type": "folder"}],
        "cursor": "more-1",
    }


def test_list_folder_tool_continues_from_a_cursor(respx_mock, connector) -> None:
    _with_token(connector)
    route = respx_mock.post(
        "https://api.dropboxapi.com/2/files/list_folder/continue"
    ).respond(200, json={"entries": [], "has_more": False, "cursor": "end"})

    result = _tool(connector, "dropbox_list_folder").execute(cursor="more-1")

    assert result.success, result.content
    assert json.loads(route.calls[0].request.content) == {"cursor": "more-1"}
    assert json.loads(result.content)["cursor"] is None


def test_read_file_tool(respx_mock, connector) -> None:
    _with_token(connector)
    respx_mock.post(_DOWNLOAD_URL).respond(200, content=b"# Todo\n- call Ana\n")

    result = _tool(connector, "dropbox_read_file").execute(path="/Notes/todo.md")

    assert result.success, result.content
    assert result.content == "Path: /Notes/todo.md\n\n# Todo\n- call Ana\n"


def test_read_file_tool_refuses_binary_files(respx_mock, connector) -> None:
    _with_token(connector)
    respx_mock.post(_DOWNLOAD_URL).respond(200, content=b"\x89PNG\r\n\x1a\n\x00\x00")

    result = _tool(connector, "dropbox_read_file").execute(path="/photo.png")

    assert not result.success
    assert "not a text file" in result.content


@pytest.mark.parametrize("path", ["", "/", "Notes/todo.md", "/bad\npath"])
def test_read_file_tool_bad_paths(respx_mock, connector, path) -> None:
    _with_token(connector)
    result = _tool(connector, "dropbox_read_file").execute(path=path)
    assert not result.success
    assert not respx_mock.calls


def test_read_file_tool_reports_dropbox_errors(respx_mock, connector) -> None:
    _with_token(connector)
    respx_mock.post(_DOWNLOAD_URL).respond(
        409, json={"error_summary": "path/not_found/.."}
    )

    result = _tool(connector, "dropbox_read_file").execute(path="/missing.md")

    assert not result.success
    assert "path/not_found" in result.content


def test_tool_error_never_echoes_a_400_body(respx_mock, connector) -> None:
    _with_token(connector, "sl.secret-token")
    respx_mock.post("https://api.dropboxapi.com/2/files/search_v2").respond(
        400, text='Invalid "Authorization": "Bearer sl.secret-token"'
    )

    result = _tool(connector, "dropbox_search").execute(query="x")

    assert not result.success
    assert "HTTP 400" in result.content
    assert "sl.secret-token" not in result.content


def test_tool_with_an_expired_token_asks_to_reconnect(respx_mock, connector) -> None:
    _with_token(connector)
    respx_mock.post("https://api.dropboxapi.com/2/files/search_v2").respond(
        401, json={"error": {".tag": "expired_access_token"}}
    )

    result = _tool(connector, "dropbox_search").execute(query="x")

    assert not result.success
    assert "Disconnect Dropbox and connect it again." in result.content


# ---------------------------------------------------------------------------
# Write tools: upload a text file, create a folder
# ---------------------------------------------------------------------------

_UPLOAD_URL = "https://content.dropboxapi.com/2/files/upload"
_CREATE_FOLDER_URL = "https://api.dropboxapi.com/2/files/create_folder_v2"


def _file_meta(path: str, size: int) -> dict:
    return {
        "name": path.rsplit("/", 1)[-1],
        "id": "id:a4ayc_80_OEAAAAAAAAAXw",
        "path_display": path,
        "path_lower": path.lower(),
        "server_modified": "2026-12-01T09:00:00Z",
        "size": size,
    }


def _missing_scope_error(url: str) -> Exception:
    import httpx

    request = httpx.Request("POST", url)
    response = httpx.Response(
        401,
        request=request,
        json={
            "error_summary": "missing_scope/..",
            "error": {".tag": "missing_scope", "required_scope": "files.content.write"},
        },
    )
    return httpx.HTTPStatusError("HTTP 401", request=request, response=response)


def test_upload_request_adds_with_autorename(respx_mock) -> None:
    from alp.connectors.dropbox import _dropbox_api_upload

    route = respx_mock.post(_UPLOAD_URL).respond(
        200, json=_file_meta("/Notes/todo.md", 6)
    )

    meta = _dropbox_api_upload("sl.pasted-token", "/Notes/todo.md", b"- milk")

    request = route.calls[0].request
    assert request.headers["Authorization"] == "Bearer sl.pasted-token"
    assert request.headers["Content-Type"] == "application/octet-stream"
    assert json.loads(request.headers["Dropbox-API-Arg"]) == {
        "path": "/Notes/todo.md",
        "mode": "add",
        "autorename": True,
    }
    assert request.content == b"- milk"
    assert meta["path_display"] == "/Notes/todo.md"


def test_upload_request_overwrites_when_asked(respx_mock) -> None:
    from alp.connectors.dropbox import _dropbox_api_upload

    route = respx_mock.post(_UPLOAD_URL).respond(200, json=_file_meta("/é.md", 1))

    _dropbox_api_upload("sl.pasted-token", "/é.md", b"x", overwrite=True)

    header = route.calls[0].request.headers["Dropbox-API-Arg"]
    # Dropbox wants ASCII-only JSON in the header.
    assert header.isascii()
    assert json.loads(header) == {
        "path": "/é.md",
        "mode": "overwrite",
        "autorename": False,
    }


def test_create_folder_request(respx_mock) -> None:
    from alp.connectors.dropbox import _dropbox_api_create_folder

    route = respx_mock.post(_CREATE_FOLDER_URL).respond(
        200,
        json={"metadata": {"name": "Ideas", "path_display": "/Notes/Ideas"}},
    )

    result = _dropbox_api_create_folder("sl.pasted-token", "/Notes/Ideas")

    assert json.loads(route.calls[0].request.content) == {
        "path": "/Notes/Ideas",
        "autorename": False,
    }
    assert result["metadata"]["path_display"] == "/Notes/Ideas"


@patch("alp.connectors.dropbox._dropbox_api_upload")
def test_upload_text_tool(mock_upload, connector) -> None:
    _with_token(connector)
    mock_upload.return_value = _file_meta("/Notes/todo.md", 7)

    result = _tool(connector, "dropbox_upload_text").execute(
        path="/Notes/todo.md", content="- milk\n"
    )

    assert result.success, result.content
    mock_upload.assert_called_once_with(
        "sl.pasted-token", "/Notes/todo.md", b"- milk\n", overwrite=False
    )
    assert json.loads(result.content) == {
        "name": "todo.md",
        "path": "/Notes/todo.md",
        "type": "file",
        "size": 7,
        "modified": "2026-12-01T09:00:00Z",
    }
    assert result.metadata["writes"] is True


@patch("alp.connectors.dropbox._dropbox_api_upload")
def test_upload_text_tool_reports_an_autorenamed_file(mock_upload, connector) -> None:
    _with_token(connector)
    mock_upload.return_value = _file_meta("/Notes/todo (1).md", 3)

    result = _tool(connector, "dropbox_upload_text").execute(
        path="/Notes/todo.md", content="new"
    )

    assert result.success, result.content
    body = json.loads(result.content)
    assert body["path"] == "/Notes/todo (1).md"
    assert "saved it as /Notes/todo (1).md" in body["note"]


@patch("alp.connectors.dropbox._dropbox_api_upload")
def test_upload_text_tool_overwrite(mock_upload, connector) -> None:
    _with_token(connector)
    mock_upload.return_value = _file_meta("/Notes/todo.md", 3)

    result = _tool(connector, "dropbox_upload_text").execute(
        path="/Notes/todo.md", content="new", overwrite=True
    )

    assert result.success, result.content
    assert mock_upload.call_args.kwargs == {"overwrite": True}
    assert "note" not in json.loads(result.content)


@patch("alp.connectors.dropbox._dropbox_api_upload")
def test_upload_text_tool_caps_content_at_one_mib(mock_upload, connector) -> None:
    _with_token(connector)
    mock_upload.return_value = _file_meta("/big.txt", 1024 * 1024)

    # Exactly 1 MiB once encoded is accepted; one byte more is refused, and
    # the cap counts UTF-8 bytes, not characters.
    assert (
        _tool(connector, "dropbox_upload_text")
        .execute(path="/big.txt", content="a" * (1024 * 1024))
        .success
    )
    for content in ("a" * (1024 * 1024 + 1), "é" * (512 * 1024 + 1)):
        result = _tool(connector, "dropbox_upload_text").execute(
            path="/big.txt", content=content
        )
        assert not result.success
        assert "1 MiB" in result.content
    assert mock_upload.call_count == 1


@pytest.mark.parametrize(
    "path",
    [
        "",
        "/",
        "Notes/todo.md",
        "/Notes/",
        "/Notes/../secrets.txt",
        "/../todo.md",
        "/Notes/./todo.md",
        "/Notes//todo.md",
        "/bad\npath.md",
        "id:a4ayc_80_OEAAAAAAAAAXw",
    ],
)
@patch("alp.connectors.dropbox._dropbox_api_upload")
def test_upload_text_tool_refuses_bad_paths(mock_upload, connector, path) -> None:
    _with_token(connector)

    result = _tool(connector, "dropbox_upload_text").execute(path=path, content="x")

    assert not result.success
    mock_upload.assert_not_called()


@pytest.mark.parametrize("content", [None, 5, ["x"]])
@patch("alp.connectors.dropbox._dropbox_api_upload")
def test_upload_text_tool_needs_string_content(mock_upload, connector, content):
    _with_token(connector)

    result = _tool(connector, "dropbox_upload_text").execute(
        path="/a.txt", content=content
    )

    assert not result.success
    assert "'content' must be a string" in result.content
    mock_upload.assert_not_called()


@patch("alp.connectors.dropbox._dropbox_api_upload")
def test_upload_text_tool_without_write_permission(mock_upload, connector) -> None:
    _with_token(connector)
    mock_upload.side_effect = _missing_scope_error(_UPLOAD_URL)

    result = _tool(connector, "dropbox_upload_text").execute(
        path="/Notes/todo.md", content="x"
    )

    assert not result.success
    assert "missing_scope" in result.content
    assert "files.content.write" in result.content
    assert "Permissions tab" in result.content
    assert "generate a new access token" in result.content
    # A tool error, not a broken connection: sync keeps working with the token.
    assert "tool failed" not in result.content


@patch("alp.connectors.dropbox._dropbox_api_upload")
def test_upload_text_tool_with_an_expired_token_asks_to_reconnect(
    mock_upload, connector
) -> None:
    import httpx

    _with_token(connector)
    request = httpx.Request("POST", _UPLOAD_URL)
    mock_upload.side_effect = httpx.HTTPStatusError(
        "HTTP 401",
        request=request,
        response=httpx.Response(
            401, request=request, json={"error": {".tag": "expired_access_token"}}
        ),
    )

    result = _tool(connector, "dropbox_upload_text").execute(path="/a.txt", content="x")

    assert not result.success
    assert "Disconnect Dropbox and connect it again." in result.content


@pytest.mark.parametrize("status", [403, 429])
@patch("alp.connectors.dropbox._dropbox_api_upload")
def test_upload_text_tool_reports_403_and_429(mock_upload, connector, status) -> None:
    _with_token(connector)
    mock_upload.side_effect = _status_error(status)

    result = _tool(connector, "dropbox_upload_text").execute(path="/a.txt", content="x")

    assert not result.success
    assert f"HTTP {status}" in result.content


@patch("alp.connectors.dropbox._dropbox_api_create_folder")
def test_create_folder_tool(mock_create, connector) -> None:
    _with_token(connector)
    mock_create.return_value = {
        "metadata": {
            "name": "Ideas",
            "id": "id:a4ayc_80_OEAAAAAAAAAYa",
            "path_display": "/Notes/Ideas",
            "path_lower": "/notes/ideas",
        }
    }

    result = _tool(connector, "dropbox_create_folder").execute(path="/Notes/Ideas/")

    assert result.success, result.content
    mock_create.assert_called_once_with("sl.pasted-token", "/Notes/Ideas")
    assert json.loads(result.content) == {
        "name": "Ideas",
        "path": "/Notes/Ideas",
        "type": "folder",
    }


@pytest.mark.parametrize("path", ["", "/", "Ideas", "/Notes/../Ideas", "/a/./b"])
@patch("alp.connectors.dropbox._dropbox_api_create_folder")
def test_create_folder_tool_refuses_bad_paths(mock_create, connector, path) -> None:
    _with_token(connector)

    result = _tool(connector, "dropbox_create_folder").execute(path=path)

    assert not result.success
    mock_create.assert_not_called()


def test_create_folder_tool_reports_a_taken_name(respx_mock, connector) -> None:
    _with_token(connector)
    respx_mock.post(_CREATE_FOLDER_URL).respond(
        409,
        json={
            "error_summary": "path/conflict/folder/..",
            "error": {
                ".tag": "path",
                "path": {".tag": "conflict", "conflict": {".tag": "folder"}},
            },
        },
    )

    result = _tool(connector, "dropbox_create_folder").execute(path="/Notes")

    assert not result.success
    assert "path/conflict/folder" in result.content


@patch("alp.connectors.dropbox._dropbox_api_create_folder")
def test_create_folder_tool_without_write_permission(mock_create, connector) -> None:
    _with_token(connector)
    mock_create.side_effect = _missing_scope_error(_CREATE_FOLDER_URL)

    result = _tool(connector, "dropbox_create_folder").execute(path="/Notes/Ideas")

    assert not result.success
    assert "missing_scope" in result.content
    assert "files.content.write" in result.content


def test_write_tools_never_call_delete_move_or_share_endpoints(connector) -> None:
    import inspect

    from alp.connectors import dropbox

    source = inspect.getsource(dropbox)
    for endpoint in ("files/delete", "files/permanently_delete", "files/move"):
        assert endpoint not in source
    assert "files/copy" not in source
    assert "sharing/" not in source

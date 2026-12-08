"""Tests for NotionConnector — Notion API sync connector.

All Notion API calls are mocked; no network access is required.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import call, patch

import httpx
import pytest

from alp.connectors._stubs import Document
from alp.core.registry import ConnectorRegistry

# ---------------------------------------------------------------------------
# Fake API payloads
# ---------------------------------------------------------------------------

_SEARCH_RESPONSE = {
    "results": [
        {
            "id": "page1",
            "object": "page",
            "properties": {"title": {"title": [{"plain_text": "Meeting Notes"}]}},
            "last_edited_time": "2024-03-15T10:00:00.000Z",
            "url": "https://notion.so/page1",
        },
        {
            "id": "page2",
            "object": "page",
            "properties": {"title": {"title": [{"plain_text": "Project Plan"}]}},
            "last_edited_time": "2024-03-16T11:00:00.000Z",
            "url": "https://notion.so/page2",
        },
    ],
    "has_more": False,
}

_BLOCKS_RESPONSE = [
    {"type": "paragraph", "paragraph": {"rich_text": [{"plain_text": "Hello world"}]}},
    {"type": "heading_2", "heading_2": {"rich_text": [{"plain_text": "Section"}]}},
]

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture()
def connector(tmp_path: Path):
    """NotionConnector pointing at a tmp credentials path (no file yet)."""
    from alp.connectors.notion import NotionConnector  # noqa: PLC0415

    creds_path = str(tmp_path / "notion.json")
    return NotionConnector(credentials_path=creds_path)


# ---------------------------------------------------------------------------
# Test 1 — not connected without a token or credentials file
# ---------------------------------------------------------------------------


def test_not_connected_without_token(connector) -> None:
    """is_connected() returns False when no token and no credentials file exist."""
    assert connector.is_connected() is False


# ---------------------------------------------------------------------------
# Test 2 — connected when token is provided directly
# ---------------------------------------------------------------------------


def test_connected_with_token() -> None:
    """is_connected() returns True when a token is passed directly."""
    from alp.connectors.notion import NotionConnector  # noqa: PLC0415

    conn = NotionConnector(token="ntn_fake")
    assert conn.is_connected() is True


# ---------------------------------------------------------------------------
# Test 3 — auth_url references notion.so
# ---------------------------------------------------------------------------


def test_auth_url(connector) -> None:
    """auth_url() returns a URL pointing users to the Notion integrations page."""
    url = connector.auth_url()
    assert "notion.so" in url


# ---------------------------------------------------------------------------
# Test 4 — sync yields documents with correct fields (mocked API)
# ---------------------------------------------------------------------------


@patch("alp.connectors.notion._notion_api_search")
@patch("alp.connectors.notion._notion_api_get_blocks")
def test_sync_yields_documents(
    mock_blocks,
    mock_search,
    connector,
    tmp_path: Path,
) -> None:
    """sync() yields one Document per page with correct metadata."""
    # Write fake credentials so is_connected() returns True
    creds_path = Path(connector._credentials_path)
    creds_path.write_text(json.dumps({"token": "ntn_fake"}), encoding="utf-8")

    mock_search.return_value = _SEARCH_RESPONSE
    mock_blocks.return_value = _BLOCKS_RESPONSE

    docs: list[Document] = list(connector.sync())

    assert len(docs) == 2

    # --- Page 1 ---
    doc1 = next(d for d in docs if d.doc_id == "notion:page1")
    assert doc1.source == "notion"
    assert doc1.doc_type == "document"
    assert doc1.title == "Meeting Notes"
    assert doc1.url == "https://notion.so/page1"
    assert "Hello world" in doc1.content
    assert "## Section" in doc1.content

    # --- Page 2 ---
    doc2 = next(d for d in docs if d.doc_id == "notion:page2")
    assert doc2.title == "Project Plan"
    assert doc2.url == "https://notion.so/page2"

    # Verify the API was called correctly
    mock_search.assert_called_once()
    assert mock_blocks.call_count == 2


# ---------------------------------------------------------------------------
# Test 5 — render_blocks_to_markdown handles various block types
# ---------------------------------------------------------------------------


def test_render_blocks_to_markdown() -> None:
    """_render_blocks_to_markdown converts each block type to the correct markdown."""
    from alp.connectors.notion import _render_blocks_to_markdown  # noqa: PLC0415

    blocks = [
        {
            "type": "paragraph",
            "paragraph": {"rich_text": [{"plain_text": "Para text"}]},
        },
        {
            "type": "heading_1",
            "heading_1": {"rich_text": [{"plain_text": "H1 Title"}]},
        },
        {
            "type": "heading_2",
            "heading_2": {"rich_text": [{"plain_text": "H2 Title"}]},
        },
        {"type": "heading_3", "heading_3": {"rich_text": [{"plain_text": "H3 Title"}]}},
        {
            "type": "bulleted_list_item",
            "bulleted_list_item": {"rich_text": [{"plain_text": "Bullet point"}]},
        },
        {
            "type": "numbered_list_item",
            "numbered_list_item": {"rich_text": [{"plain_text": "Numbered item"}]},
        },
        {
            "type": "to_do",
            "to_do": {
                "rich_text": [{"plain_text": "Unchecked task"}],
                "checked": False,
            },
        },
        {
            "type": "to_do",
            "to_do": {"rich_text": [{"plain_text": "Checked task"}], "checked": True},
        },
        {
            "type": "code",
            "code": {
                "rich_text": [{"plain_text": "print('hello')"}],
                "language": "python",
            },
        },
        {"type": "quote", "quote": {"rich_text": [{"plain_text": "A wise saying"}]}},
        {"type": "divider"},
    ]

    result = _render_blocks_to_markdown(blocks)

    assert "Para text" in result
    assert "# H1 Title" in result
    assert "## H2 Title" in result
    assert "### H3 Title" in result
    assert "- Bullet point" in result
    assert "1. Numbered item" in result
    assert "- [ ] Unchecked task" in result
    assert "- [x] Checked task" in result
    assert "```" in result
    assert "print('hello')" in result
    assert "> A wise saying" in result
    assert "---" in result


# ---------------------------------------------------------------------------
# Test 6 — disconnect removes the credentials file
# ---------------------------------------------------------------------------


def test_disconnect(connector, tmp_path: Path) -> None:
    """disconnect() deletes the credentials file."""
    creds_path = Path(connector._credentials_path)
    creds_path.write_text(json.dumps({"token": "ntn_fake"}), encoding="utf-8")
    assert connector.is_connected() is True

    connector.disconnect()

    assert not creds_path.exists()
    assert connector.is_connected() is False


# ---------------------------------------------------------------------------
# Test 7 — agent_tools: read tools plus two writes, no network to build them
# ---------------------------------------------------------------------------


def test_agent_tools(connector, respx_mock) -> None:
    tools = connector.agent_tools()

    assert [(t.spec.name, t.writes) for t in tools] == [
        ("notion_search", False),
        ("notion_read_page", False),
        ("notion_query_database", False),
        ("notion_create_page", True),
        ("notion_append_text", True),
    ]
    assert not respx_mock.calls


# ---------------------------------------------------------------------------
# Test 8 — ConnectorRegistry contains "notion" after import
# ---------------------------------------------------------------------------


def test_registry() -> None:
    """NotionConnector can be registered and retrieved via ConnectorRegistry."""
    from alp.connectors.notion import NotionConnector  # noqa: PLC0415

    ConnectorRegistry.register_value("notion", NotionConnector)
    assert ConnectorRegistry.contains("notion")
    cls = ConnectorRegistry.get("notion")
    assert cls.connector_id == "notion"


# ---------------------------------------------------------------------------
# Test 9 — Database title extraction and inline child_database block rendering
# ---------------------------------------------------------------------------


def test_extract_page_title_database() -> None:
    """_extract_page_title extracts title from database objects correctly."""
    from alp.connectors.notion import _extract_page_title  # noqa: PLC0415

    db_obj = {
        "object": "database",
        "title": [{"type": "text", "plain_text": "Tasks Tracker"}],
        "properties": {"Task name": {"type": "title", "title": {}}},
    }
    assert _extract_page_title(db_obj) == "Tasks Tracker"


def test_extract_property_value() -> None:
    """_extract_property_value parses readable strings across Notion properties."""
    from alp.connectors.notion import _extract_property_value  # noqa: PLC0415

    assert (
        _extract_property_value({"type": "status", "status": {"name": "In progress"}})
        == "In progress"
    )
    assert (
        _extract_property_value({"type": "select", "select": {"name": "High"}})
        == "High"
    )
    assert (
        _extract_property_value(
            {"type": "multi_select", "multi_select": [{"name": "A"}, {"name": "B"}]}
        )
        == "A, B"
    )
    assert (
        _extract_property_value({"type": "date", "date": {"start": "2026-11-11"}})
        == "2026-11-11"
    )
    assert _extract_property_value({"type": "checkbox", "checkbox": True}) == "Yes"
    assert _extract_property_value({"type": "number", "number": 42}) == "42"
    assert (
        _extract_property_value({"type": "people", "people": [{"name": "Alice"}]})
        == "Alice"
    )
    assert _extract_property_value({}) == ""


def test_render_blocks_child_database_and_page() -> None:
    """_render_blocks_to_markdown renders child_database and child_page blocks."""
    from alp.connectors.notion import _render_blocks_to_markdown  # noqa: PLC0415

    blocks = [
        {"type": "child_database", "child_database": {"title": "Tasks Tracker"}},
        {"type": "child_page", "child_page": {"title": "Subpage 1"}},
    ]
    md = _render_blocks_to_markdown(blocks)
    assert "## Tasks Tracker" in md
    assert "[Page: Subpage 1]" in md


# ---------------------------------------------------------------------------
# Test 10 — sync handles databases and queries rows
# ---------------------------------------------------------------------------


@patch("alp.connectors.notion._notion_api_search")
@patch("alp.connectors.notion._notion_api_query_database")
def test_sync_yields_database_document(
    mock_query_db,
    mock_search,
    connector,
    tmp_path: Path,
) -> None:
    """sync() yields a Document for database objects with properties and rows."""
    creds_path = Path(connector._credentials_path)
    creds_path.write_text(json.dumps({"token": "ntn_fake"}), encoding="utf-8")

    mock_search.return_value = {
        "results": [
            {
                "id": "db1",
                "object": "database",
                "title": [{"plain_text": "Tasks Tracker"}],
                "last_edited_time": "2024-03-15T10:00:00.000Z",
                "url": "https://notion.so/db1",
                "properties": {
                    "Status": {"type": "status"},
                    "Task name": {"type": "title"},
                },
            }
        ],
        "has_more": False,
    }
    mock_query_db.return_value = {
        "results": [
            {
                "id": "row1",
                "object": "page",
                "properties": {
                    "Task name": {
                        "type": "title",
                        "title": [{"plain_text": "Finish Project"}],
                    },
                    "Status": {"type": "status", "status": {"name": "In progress"}},
                },
            }
        ]
    }

    docs: list[Document] = list(connector.sync())

    assert len(docs) == 1
    doc = docs[0]
    assert doc.doc_id == "notion:db1"
    assert doc.title == "Tasks Tracker"
    assert "# Tasks Tracker" in doc.content
    assert "## Properties" in doc.content
    assert "Status (status)" in doc.content
    assert "## Rows" in doc.content
    assert "Finish Project" in doc.content
    assert "In progress" in doc.content
    assert doc.metadata.get("object") == "database"
    mock_query_db.assert_called_once_with("ntn_fake", "db1")


def _database_payload():
    return {
        "results": [
            {
                "id": "db1",
                "object": "database",
                "title": [{"plain_text": "Tasks"}],
                "last_edited_time": "2024-03-15T10:00:00.000Z",
                "properties": {},
            }
        ],
        "has_more": False,
    }


def _database_row(title, edited="2024-03-15T10:00:00.000Z"):
    return {
        "object": "page",
        "last_edited_time": edited,
        "properties": {"Name": {"type": "title", "title": [{"plain_text": title}]}},
    }


@patch("alp.connectors.notion._notion_api_search")
@patch("alp.connectors.notion._notion_api_query_database")
def test_database_rows_are_paginated(mock_query, mock_search, connector):
    Path(connector._credentials_path).write_text(
        '{"token":"ntn_fake"}', encoding="utf-8"
    )
    mock_search.return_value = _database_payload()
    mock_query.side_effect = [
        {
            "results": [_database_row("First page task")],
            "has_more": True,
            "next_cursor": "rows-2",
        },
        {"results": [_database_row("Second page task")], "has_more": False},
    ]

    docs = list(connector.sync())

    assert len(docs) == 1
    assert "First page task" in docs[0].content
    assert "Second page task" in docs[0].content
    assert mock_query.call_args_list == [
        call("ntn_fake", "db1"),
        call("ntn_fake", "db1", cursor="rows-2"),
    ]


@patch("alp.connectors.notion._notion_api_search")
@patch("alp.connectors.notion._notion_api_query_database")
def test_incremental_sync_refreshes_rows_under_an_old_database(
    mock_query, mock_search, connector
):
    Path(connector._credentials_path).write_text(
        '{"token":"ntn_fake"}', encoding="utf-8"
    )
    mock_search.return_value = _database_payload()
    edited = "2026-11-14T10:00:00.000Z"
    mock_query.return_value = {
        "results": [_database_row("Updated task", edited)],
        "has_more": False,
    }

    docs = list(connector.sync(since=datetime(2026, 11, 1, tzinfo=UTC)))

    assert len(docs) == 1
    assert "Updated task" in docs[0].content
    assert docs[0].timestamp == datetime(2026, 11, 14, 10, tzinfo=UTC)


@patch("alp.connectors.notion._notion_api_search")
@patch("alp.connectors.notion._notion_api_query_database")
def test_database_query_failure_is_not_reported_as_success(
    mock_query, mock_search, connector
):
    Path(connector._credentials_path).write_text(
        '{"token":"ntn_fake"}', encoding="utf-8"
    )
    mock_search.return_value = _database_payload()
    request = httpx.Request("POST", "https://api.notion.com/v1/databases/db1/query")
    response = httpx.Response(403, request=request)
    mock_query.side_effect = httpx.HTTPStatusError(
        "database query denied", request=request, response=response
    )

    with pytest.raises(httpx.HTTPStatusError, match="database query denied"):
        list(connector.sync())


@pytest.mark.parametrize("cursor", [None, "", "repeat"])
@patch("alp.connectors.notion._notion_api_search")
@patch("alp.connectors.notion._notion_api_query_database")
def test_invalid_database_pagination_stops(mock_query, mock_search, cursor, connector):
    Path(connector._credentials_path).write_text(
        '{"token":"ntn_fake"}', encoding="utf-8"
    )
    mock_search.return_value = _database_payload()
    mock_query.return_value = {"results": [], "has_more": True, "next_cursor": cursor}

    with pytest.raises(ValueError, match="pagination cursor"):
        list(connector.sync())
    assert mock_query.call_count <= 2


def test_http_database_query_uses_the_pinned_api_and_cursor(respx_mock):
    from alp.connectors.notion import _notion_api_query_database

    route = respx_mock.post("https://api.notion.com/v1/databases/db1/query").respond(
        200, json={"results": [], "has_more": False}
    )
    _notion_api_query_database("ntn_fake", "db1", cursor="opaque-cursor")

    request = route.calls[0].request
    assert request.headers["Notion-Version"] == "2022-06-28"
    assert request.headers["Authorization"] == "Bearer ntn_fake"
    assert json.loads(request.content) == {
        "page_size": 100,
        "start_cursor": "opaque-cursor",
    }


def test_http_search_does_not_filter_out_databases(respx_mock):
    from alp.connectors.notion import _notion_api_search

    route = respx_mock.post("https://api.notion.com/v1/search").respond(
        200, json={"results": [], "has_more": False}
    )
    _notion_api_search("ntn_fake")

    assert "filter" not in json.loads(route.calls[0].request.content)
    assert route.calls[0].request.headers["Notion-Version"] == "2022-06-28"


# ---------------------------------------------------------------------------
# handle_callback checks the secret with GET /v1/users/me before saving it
# (regression: a pasted secret was saved unchecked)
# ---------------------------------------------------------------------------

_USERS_ME = "https://api.notion.com/v1/users/me"


def test_handle_callback_checks_secret_then_saves_it_owner_only(
    respx_mock, connector
) -> None:
    import stat

    route = respx_mock.get(_USERS_ME).respond(
        200, json={"object": "user", "id": "bot-1", "type": "bot", "bot": {}}
    )

    connector.handle_callback("  ntn_valid_secret \n")

    request = route.calls[0].request
    assert request.headers["Authorization"] == "Bearer ntn_valid_secret"
    assert request.headers["Notion-Version"] == "2022-06-28"
    path = Path(connector._credentials_path)
    assert json.loads(path.read_text(encoding="utf-8")) == {"token": "ntn_valid_secret"}
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert connector.is_connected() is True


@pytest.mark.parametrize(
    ("status", "code", "message"),
    [
        (401, "unauthorized", "rejected the integration secret"),
        (403, "restricted_resource", "Read content capability"),
        (429, "rate_limited", "rate limiting"),
        (502, "bad_gateway", "HTTP 502"),
    ],
)
def test_handle_callback_refused_secret_keeps_the_saved_one(
    respx_mock, connector, status: int, code: str, message: str
) -> None:
    from alp.connectors.notion import NotionTokenError

    path = Path(connector._credentials_path)
    path.write_text(json.dumps({"token": "ntn_working"}), encoding="utf-8")
    respx_mock.get(_USERS_ME).respond(
        status,
        json={"object": "error", "status": status, "code": code, "message": "x"},
    )

    with pytest.raises(NotionTokenError, match=message) as info:
        connector.handle_callback("ntn_revoked_secret")

    assert "ntn_revoked_secret" not in str(info.value)
    assert json.loads(path.read_text(encoding="utf-8")) == {"token": "ntn_working"}


def test_handle_callback_network_error_saves_nothing(respx_mock, connector) -> None:
    from alp.connectors.notion import NotionTokenError

    respx_mock.get(_USERS_ME).mock(side_effect=httpx.ConnectError("refused"))

    with pytest.raises(NotionTokenError, match="Could not reach Notion") as info:
        connector.handle_callback("ntn_secret")

    assert "ntn_secret" not in str(info.value)
    assert not Path(connector._credentials_path).exists()


def test_handle_callback_rejects_empty_secret_without_network(
    respx_mock, connector
) -> None:
    from alp.connectors.notion import NotionTokenError

    with pytest.raises(NotionTokenError, match="secret is required"):
        connector.handle_callback("   ")

    assert not respx_mock.calls
    assert not Path(connector._credentials_path).exists()


# ---------------------------------------------------------------------------
# Block pagination, 429 retry, refused secrets
# ---------------------------------------------------------------------------

_PAGE_ID = "1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d"
_BLOCKS_URL = f"https://api.notion.com/v1/blocks/{_PAGE_ID}/children"


def _paragraph(text: str) -> dict:
    return {
        "object": "block",
        "type": "paragraph",
        "paragraph": {"rich_text": [{"plain_text": text}]},
    }


def test_blocks_are_paginated(respx_mock) -> None:
    """Regression: only the first 100 blocks of a page were read."""
    import httpx

    from alp.connectors.notion import _notion_api_get_blocks

    route = respx_mock.get(_BLOCKS_URL).mock(
        side_effect=[
            httpx.Response(
                200,
                json={
                    "results": [_paragraph("first")],
                    "has_more": True,
                    "next_cursor": "blk-2",
                },
            ),
            httpx.Response(
                200,
                json={"results": [_paragraph("second")], "has_more": False},
            ),
        ]
    )

    blocks = _notion_api_get_blocks("ntn_fake", _PAGE_ID)

    assert [b["paragraph"]["rich_text"][0]["plain_text"] for b in blocks] == [
        "first",
        "second",
    ]
    assert "start_cursor" not in route.calls[0].request.url.params
    assert route.calls[1].request.url.params["start_cursor"] == "blk-2"
    assert route.calls[1].request.url.params["page_size"] == "100"


def test_blocks_with_a_bad_cursor_raise(respx_mock) -> None:
    from alp.connectors.notion import _notion_api_get_blocks

    respx_mock.get(_BLOCKS_URL).respond(
        200, json={"results": [], "has_more": True, "next_cursor": None}
    )

    with pytest.raises(ValueError, match="pagination cursor"):
        _notion_api_get_blocks("ntn_fake", _PAGE_ID)


def test_rate_limit_is_retried_after_retry_after(respx_mock, monkeypatch) -> None:
    import httpx

    from alp.connectors.notion import _notion_api_search

    sleeps: list[float] = []
    monkeypatch.setattr("alp.connectors.notion.time.sleep", sleeps.append)
    respx_mock.post("https://api.notion.com/v1/search").mock(
        side_effect=[
            httpx.Response(429, headers={"Retry-After": "3"}),
            httpx.Response(200, json={"results": [], "has_more": False}),
        ]
    )

    assert _notion_api_search("ntn_fake") == {"results": [], "has_more": False}
    assert sleeps == [3.0]


def test_persistent_rate_limit_raises_429(respx_mock, monkeypatch) -> None:
    from alp.connectors.notion import _notion_api_search

    monkeypatch.setattr("alp.connectors.notion.time.sleep", lambda _s: None)
    respx_mock.post("https://api.notion.com/v1/search").respond(429)

    with pytest.raises(httpx.HTTPStatusError, match="429"):
        _notion_api_search("ntn_fake")


def _notion_status_error(status: int, code: str = "", message: str = "") -> Exception:
    request = httpx.Request("POST", "https://api.notion.com/v1/search")
    response = httpx.Response(
        status,
        request=request,
        json={"object": "error", "status": status, "code": code, "message": message},
    )
    return httpx.HTTPStatusError(f"HTTP {status}", request=request, response=response)


@patch("alp.connectors.notion._notion_api_search")
def test_rejected_secret_asks_to_reconnect(mock_search, connector) -> None:
    from alp.connectors.oauth import ReconnectRequiredError

    Path(connector._credentials_path).write_text(
        '{"token":"ntn_revoked"}', encoding="utf-8"
    )
    mock_search.side_effect = _notion_status_error(401, "unauthorized")

    with pytest.raises(ReconnectRequiredError) as info:
        list(connector.sync())
    assert "ntn_revoked" not in str(info.value)
    assert str(info.value).endswith("Disconnect Notion and connect it again.")


@patch("alp.connectors.notion._notion_api_search")
def test_sync_without_a_secret_is_not_an_empty_sync(mock_search, connector) -> None:
    """Regression: a credentials file without a token synced 0 pages."""
    from alp.connectors.oauth import ReconnectRequiredError

    with pytest.raises(ReconnectRequiredError, match="No Notion"):
        list(connector.sync())
    mock_search.assert_not_called()


@pytest.mark.parametrize("aware", [True, False], ids=["aware", "naive"])
@patch("alp.connectors.notion._notion_api_search")
@patch("alp.connectors.notion._notion_api_get_blocks", return_value=[])
def test_since_skips_older_pages(_blocks, mock_search, connector, aware) -> None:
    Path(connector._credentials_path).write_text(
        '{"token":"ntn_fake"}', encoding="utf-8"
    )
    mock_search.return_value = _SEARCH_RESPONSE
    cutoff = datetime(2024, 3, 16, tzinfo=UTC)
    since = cutoff if aware else cutoff.astimezone().replace(tzinfo=None)

    docs = list(connector.sync(since=since))

    assert [d.doc_id for d in docs] == ["notion:page2"]


# ---------------------------------------------------------------------------
# Agent tools
# ---------------------------------------------------------------------------


def _tool(connector, name: str):
    return next(t for t in connector.agent_tools() if t.spec.name == name)


@pytest.fixture()
def connected(connector):
    Path(connector._credentials_path).write_text(
        '{"token":"ntn_fake"}', encoding="utf-8"
    )
    return connector


def test_search_tool_sends_query_and_filter(respx_mock, connected) -> None:
    route = respx_mock.post("https://api.notion.com/v1/search").respond(
        200,
        json={
            "results": [
                {
                    "object": "page",
                    "id": _PAGE_ID,
                    "url": "https://www.notion.so/Roadmap-1a2b",
                    "last_edited_time": "2026-11-30T09:00:00.000Z",
                    "properties": {
                        "title": {"type": "title", "title": [{"plain_text": "Roadmap"}]}
                    },
                }
            ],
            "has_more": True,
            "next_cursor": "next-1",
        },
    )

    result = _tool(connected, "notion_search").execute(
        query="roadmap", type="page", limit=5
    )

    assert result.success, result.content
    assert json.loads(route.calls[0].request.content) == {
        "page_size": 5,
        "query": "roadmap",
        "filter": {"property": "object", "value": "page"},
    }
    data = json.loads(result.content)
    assert data["results"] == [
        {
            "id": _PAGE_ID,
            "object": "page",
            "title": "Roadmap",
            "url": "https://www.notion.so/Roadmap-1a2b",
            "last_edited_time": "2026-11-30T09:00:00.000Z",
        }
    ]
    assert data["next_cursor"] == "next-1"


def test_search_tool_rejects_an_unknown_type(respx_mock, connected) -> None:
    result = _tool(connected, "notion_search").execute(query="x", type="block")
    assert not result.success
    assert "'type'" in result.content
    assert not respx_mock.calls


def test_read_page_tool_takes_a_url(respx_mock, connected) -> None:
    page_route = respx_mock.get(f"https://api.notion.com/v1/pages/{_PAGE_ID}").respond(
        200,
        json={
            "object": "page",
            "id": _PAGE_ID,
            "url": "https://www.notion.so/Plan-1a2b",
            "last_edited_time": "2026-11-30T09:00:00.000Z",
            "properties": {
                "title": {"type": "title", "title": [{"plain_text": "Plan"}]},
                "Status": {"type": "select", "select": {"name": "Draft"}},
            },
        },
    )
    respx_mock.get(_BLOCKS_URL).respond(
        200, json={"results": [_paragraph("Ship it.")], "has_more": False}
    )

    result = _tool(connected, "notion_read_page").execute(
        page_id="https://www.notion.so/acme/Plan-1a2b3c4d5e6f4a7b8c9d0e1f2a3b4c5d?pvs=4"
    )

    assert result.success, result.content
    assert page_route.called
    assert result.content.startswith("# Plan\nURL: https://www.notion.so/Plan-1a2b")
    assert "- Status: Draft" in result.content
    assert result.content.endswith("Ship it.")


@pytest.mark.parametrize("page_id", ["", "not-an-id", "../users/me"])
def test_read_page_tool_rejects_bad_ids(respx_mock, connected, page_id) -> None:
    result = _tool(connected, "notion_read_page").execute(page_id=page_id)
    assert not result.success
    assert not respx_mock.calls


def test_read_page_tool_reports_notion_404(respx_mock, connected) -> None:
    respx_mock.get(f"https://api.notion.com/v1/pages/{_PAGE_ID}").respond(
        404,
        json={
            "object": "error",
            "status": 404,
            "code": "object_not_found",
            "message": "Could not find page.",
        },
    )

    result = _tool(connected, "notion_read_page").execute(page_id=_PAGE_ID)

    assert not result.success
    assert "object_not_found" in result.content
    assert "shared with the ALP integration" in result.content


def test_query_database_tool(respx_mock, connected) -> None:
    route = respx_mock.post(
        f"https://api.notion.com/v1/databases/{_PAGE_ID}/query"
    ).respond(
        200,
        json={
            "results": [
                {
                    "id": "row-1",
                    "url": "https://www.notion.so/row-1",
                    "properties": {
                        "Name": {"type": "title", "title": [{"plain_text": "Task"}]},
                        "Done": {"type": "checkbox", "checkbox": True},
                    },
                }
            ],
            "has_more": False,
        },
    )

    result = _tool(connected, "notion_query_database").execute(
        database_id=_PAGE_ID.replace("-", ""), limit=3
    )

    assert result.success, result.content
    assert json.loads(route.calls[0].request.content) == {"page_size": 3}
    data = json.loads(result.content)
    assert data["rows"][0]["title"] == "Task"
    assert data["rows"][0]["properties"] == {"Done": "Yes"}
    assert data["next_cursor"] is None


def test_create_page_tool_builds_blocks(respx_mock, connected) -> None:
    route = respx_mock.post("https://api.notion.com/v1/pages").respond(
        200, json={"object": "page", "id": "new-page", "url": "https://notion.so/new"}
    )

    result = _tool(connected, "notion_create_page").execute(
        parent_page_id=_PAGE_ID,
        title="Weekly notes",
        content="# Agenda\n- Budget\n- [x] Hiring\n\nFirst line\nsecond line",
    )

    assert result.success, result.content
    body = json.loads(route.calls[0].request.content)
    assert body["parent"] == {"page_id": _PAGE_ID}
    assert body["properties"] == {
        "title": {"title": [{"type": "text", "text": {"content": "Weekly notes"}}]}
    }
    assert [b["type"] for b in body["children"]] == [
        "heading_1",
        "bulleted_list_item",
        "to_do",
        "paragraph",
    ]
    assert body["children"][2]["to_do"]["checked"] is True
    assert body["children"][3]["paragraph"]["rich_text"][0]["text"]["content"] == (
        "First line\nsecond line"
    )
    assert json.loads(result.content)["url"] == "https://notion.so/new"


def test_create_page_tool_appends_blocks_past_100(respx_mock, connected) -> None:
    respx_mock.post("https://api.notion.com/v1/pages").respond(
        200, json={"object": "page", "id": "new-page"}
    )
    append = respx_mock.patch(
        "https://api.notion.com/v1/blocks/new-page/children"
    ).respond(200, json={"results": []})

    content = "\n".join(f"- item {n}" for n in range(150))
    result = _tool(connected, "notion_create_page").execute(
        parent_page_id=_PAGE_ID, title="Long", content=content
    )

    assert result.success, result.content
    assert len(json.loads(append.calls[0].request.content)["children"]) == 50


def test_long_paragraphs_are_split_into_2000_character_texts() -> None:
    from alp.connectors.notion import _text_blocks

    (block,) = _text_blocks("x" * 4500)
    pieces = block["paragraph"]["rich_text"]
    assert [len(p["text"]["content"]) for p in pieces] == [2000, 2000, 500]


def test_write_tool_without_capability_explains_it(respx_mock, connected) -> None:
    respx_mock.patch(_BLOCKS_URL).respond(
        403,
        json={
            "object": "error",
            "status": 403,
            "code": "restricted_resource",
            "message": "Insufficient permissions for this endpoint.",
        },
    )

    result = _tool(connected, "notion_append_text").execute(
        page_id=_PAGE_ID, text="Follow-up"
    )

    assert not result.success
    assert "restricted_resource" in result.content
    assert "Insufficient permissions" in result.content
    assert "Insert content" in result.content


def test_append_text_tool(respx_mock, connected) -> None:
    route = respx_mock.patch(_BLOCKS_URL).respond(200, json={"results": []})

    result = _tool(connected, "notion_append_text").execute(
        page_id=_PAGE_ID, text="Decision: ship Friday"
    )

    assert result.success, result.content
    assert json.loads(route.calls[0].request.content) == {
        "children": [
            {
                "object": "block",
                "type": "paragraph",
                "paragraph": {
                    "rich_text": [
                        {"type": "text", "text": {"content": "Decision: ship Friday"}}
                    ]
                },
            }
        ]
    }
    assert json.loads(result.content) == {
        "appended": True,
        "page_id": _PAGE_ID,
        "blocks": 1,
    }


def test_tool_with_a_revoked_secret_asks_to_reconnect(respx_mock, connected) -> None:
    respx_mock.post("https://api.notion.com/v1/search").respond(
        401, json={"object": "error", "status": 401, "code": "unauthorized"}
    )

    result = _tool(connected, "notion_search").execute(query="x")

    assert not result.success
    assert "Disconnect Notion and connect it again." in result.content
    assert "ntn_fake" not in result.content

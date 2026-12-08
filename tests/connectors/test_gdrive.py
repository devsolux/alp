"""Tests for GDriveConnector: Google Drive through Google's Drive MCP server.

The MCP session is replaced with FakeGoogleMcp; no network access is needed.
Payload shapes follow the ``outputSchema`` of ``search_files`` and
``read_file_content`` on ``drivemcp.googleapis.com``.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest

import alp.connectors.gdrive as gdrive_mod
from alp.connectors.gdrive import GDriveConnector
from alp.connectors.google_mcp import GoogleMcpToolError, clear_agent_tool_cache
from alp.connectors.oauth import SetupRequiredError
from alp.core.registry import ConnectorRegistry
from tests.connectors.google_mcp_fake import FakeGoogleMcp, mcp_tool

_DOC = {
    "id": "doc1",
    "title": "Q3 Roadmap",
    "mimeType": "application/vnd.google-apps.document",
    "modifiedTime": "2026-11-15T10:00:00.000Z",
    "owner": "alice@co.com",
    "ownerName": "Alice",
    "viewUrl": "https://docs.google.com/document/d/doc1/edit",
}
_PDF = {
    "id": "pdf1",
    "title": "Contract.pdf",
    "mimeType": "application/pdf",
    "modifiedTime": "2026-11-14T09:30:00Z",
    "owner": "bob@co.com",
    "viewUrl": "https://drive.google.com/file/d/pdf1/view",
}
_ZIP = {
    "id": "zip1",
    "title": "photos.zip",
    "mimeType": "application/zip",
    "modifiedTime": "2026-11-13T08:00:00Z",
    "owner": "bob@co.com",
    "ownerName": "Bob",
    "viewUrl": "https://drive.google.com/file/d/zip1/view",
}


def _content(text: str, **extra: object) -> dict:
    return {"fileContent": text, "title": "t", "viewUrl": "https://x", **extra}


@pytest.fixture()
def creds(tmp_path: Path) -> str:
    path = tmp_path / "gdrive.json"
    path.write_text(json.dumps({"access_token": "ya29.token"}), encoding="utf-8")
    return str(path)


@pytest.fixture()
def use_fake(monkeypatch: pytest.MonkeyPatch):
    def install(fake: FakeGoogleMcp) -> FakeGoogleMcp:
        monkeypatch.setattr(gdrive_mod, "_drive_mcp", lambda _path: fake)
        return fake

    return install


def test_registry_and_identity() -> None:
    ConnectorRegistry.register_value("gdrive", GDriveConnector)
    assert ConnectorRegistry.get("gdrive") is GDriveConnector
    connector = GDriveConnector()
    assert connector.connector_id == "gdrive"
    assert connector.display_name == "Google Drive"
    assert connector.auth_type == "oauth"
    assert connector.syncs is True


def test_agent_tools_are_the_drive_servers_tools(creds: str, use_fake) -> None:
    clear_agent_tool_cache()
    fake = use_fake(
        FakeGoogleMcp(
            {"create_file": {"id": "new1"}},
            tools=[
                mcp_tool("search_files", read_only=True),
                mcp_tool("create_file", read_only=False),
                # v1-only today; sharing notifies other people.
                mcp_tool("share_file", read_only=False),
            ],
        )
    )

    tools = {
        t.spec.name: t for t in GDriveConnector(credentials_path=creds).agent_tools()
    }

    assert {name: t.writes for name, t in tools.items()} == {
        "gdrive_search_files": False,
        "gdrive_create_file": True,
    }
    result = tools["gdrive_create_file"].execute(title="Notes")
    assert result.success is True
    assert fake.calls == [("create_file", {"title": "Notes"}, False)]
    clear_agent_tool_cache()


def test_agent_tools_need_a_stored_token(tmp_path: Path, use_fake) -> None:
    fake = use_fake(FakeGoogleMcp(tools=[mcp_tool("search_files")]))
    connector = GDriveConnector(credentials_path=str(tmp_path / "gdrive.json"))
    assert connector.agent_tools() == []
    assert fake.list_calls == 0


def test_connection_state_needs_an_access_token(tmp_path: Path) -> None:
    path = tmp_path / "gdrive.json"
    connector = GDriveConnector(credentials_path=str(path))
    assert connector.is_connected() is False
    path.write_text(json.dumps({"client_id": "cid"}))
    assert connector.is_connected() is False
    path.write_text(json.dumps({"access_token": "ya29.token"}))
    assert connector.is_connected() is True
    connector.disconnect()
    assert not path.exists()


def test_sync_reads_text_of_readable_files(creds: str, use_fake) -> None:
    fake = use_fake(
        FakeGoogleMcp(
            {
                "search_files": {"files": [_DOC, _PDF]},
                "read_file_content": lambda args: _content(
                    {"doc1": "# Roadmap\n\nShip it.", "pdf1": "Terms apply."}[
                        args["fileId"]
                    ]
                ),
            }
        )
    )

    docs = list(GDriveConnector(credentials_path=creds).sync())

    assert [d.doc_id for d in docs] == ["gdrive:doc1", "gdrive:pdf1"]
    roadmap, contract = docs
    assert roadmap.source == "gdrive"
    assert roadmap.source_id == "doc1"
    assert roadmap.doc_type == "document"
    assert roadmap.content == "# Roadmap\n\nShip it."
    assert roadmap.title == "Q3 Roadmap"
    assert roadmap.author == "Alice"
    assert roadmap.url == "https://docs.google.com/document/d/doc1/edit"
    assert roadmap.timestamp == datetime(2026, 11, 15, 10, 0, tzinfo=UTC)
    assert roadmap.metadata == {
        "file_id": "doc1",
        "mime_type": "application/vnd.google-apps.document",
        "owner": "alice@co.com",
        "modified_time": "2026-11-15T10:00:00+00:00",
    }
    # No display name without rich metadata: the owner's address is the author.
    assert contract.author == "bob@co.com"
    assert contract.content == "Terms apply."

    assert fake.args_of("search_files") == [
        {
            "query": "trashed = false and mimeType != "
            "'application/vnd.google-apps.folder'",
            "pageSize": 100,
            "orderBy": "modifiedTime desc",
            "excludeContentSnippets": True,
            "includeRichMetadata": True,
        }
    ]
    assert fake.args_of("read_file_content") == [{"fileId": "doc1"}, {"fileId": "pdf1"}]
    assert fake.closed is True


def test_sync_indexes_unreadable_files_by_their_metadata(creds: str, use_fake) -> None:
    fake = use_fake(
        FakeGoogleMcp(
            {
                "search_files": {"files": [_ZIP, {**_PDF, "id": "scan"}]},
                "read_file_content": _content("", textFormattingNotSupported=True),
            }
        )
    )

    docs = list(GDriveConnector(credentials_path=creds).sync())

    assert docs[0].content == "Title: photos.zip\nType: application/zip\nOwner: Bob"
    assert docs[1].content == (
        "Title: Contract.pdf\nType: application/pdf\nOwner: bob@co.com"
    )
    # A zip is never sent to read_file_content; the PDF is, and fails.
    assert fake.args_of("read_file_content") == [{"fileId": "scan"}]


def test_sync_since_lists_only_files_modified_after_it(creds: str, use_fake) -> None:
    fake = use_fake(FakeGoogleMcp({"search_files": {"files": []}}))
    since = datetime(2026, 11, 20, 9, 30, tzinfo=timezone(timedelta(hours=2)))

    list(GDriveConnector(credentials_path=creds).sync(since=since))

    assert fake.args_of("search_files")[0]["query"].endswith(
        "and modifiedTime > '2026-11-20T07:30:00Z'"
    )


def test_sync_accepts_a_naive_local_since(creds: str, use_fake) -> None:
    fake = use_fake(FakeGoogleMcp({"search_files": {"files": []}}))
    since = datetime(2026, 11, 20, 9, 30)

    list(GDriveConnector(credentials_path=creds).sync(since=since))

    expected = since.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    assert fake.args_of("search_files")[0]["query"].endswith(f"'{expected}'")


def test_sync_pages_and_reports_the_cursor_after_each_page(
    creds: str, use_fake
) -> None:
    fake = use_fake(
        FakeGoogleMcp(
            {
                "search_files": [
                    {"files": [_DOC], "nextPageToken": "p2"},
                    {"files": [_PDF]},
                ],
                "read_file_content": _content("text"),
            }
        )
    )
    connector = GDriveConnector(credentials_path=creds)
    cursors = []

    for _doc in connector.sync(cursor="p1"):
        cursors.append(connector.sync_status().cursor)

    assert cursors == [None, "p2"]
    assert connector.sync_status().cursor is None
    assert [args.get("pageToken") for args in fake.args_of("search_files")] == [
        "p1",
        "p2",
    ]


def test_a_file_google_cannot_read_is_skipped_not_replaced(
    creds: str, use_fake
) -> None:
    """Nothing is indexed in place of content that failed to load, so text an
    earlier sync stored is kept."""

    def read(args: dict) -> dict | Exception:
        if args["fileId"] == "doc1":
            return GoogleMcpToolError("Google Drive", "read_file_content", "too big")
        return _content("Terms apply.")

    use_fake(
        FakeGoogleMcp(
            {"search_files": {"files": [_DOC, _PDF]}, "read_file_content": read}
        )
    )

    docs = list(GDriveConnector(credentials_path=creds).sync())

    assert [d.doc_id for d in docs] == ["gdrive:pdf1"]


def test_setup_errors_stop_the_sync(creds: str, use_fake) -> None:
    use_fake(
        FakeGoogleMcp(
            {
                "search_files": {"files": [_DOC]},
                "read_file_content": SetupRequiredError("enable drivemcp"),
            }
        )
    )

    with pytest.raises(SetupRequiredError):
        list(GDriveConnector(credentials_path=creds).sync())


def test_rest_api_helpers_are_gone() -> None:
    for name in ("_GDRIVE_API_BASE", "_gdrive_api_list_files", "_gdrive_api_export"):
        assert not hasattr(gdrive_mod, name), name

"""Tests for GChatConnector: Google Chat through Google's Chat MCP server.

The MCP session is replaced with FakeGoogleMcp; no network access is needed.
Payload shapes follow the reference pages of ``search_messages`` and
``search_conversations`` on ``chatmcp.googleapis.com``.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest

import alp.connectors.gchat as gchat_mod
from alp.connectors.gchat import GChatConnector
from alp.connectors.google_mcp import GoogleMcpToolError, clear_agent_tool_cache
from alp.connectors.oauth import (
    OAUTH_PROVIDERS,
    ReconnectRequiredError,
    SetupRequiredError,
)
from alp.core.registry import ConnectorRegistry
from tests.connectors.google_mcp_fake import FakeGoogleMcp, mcp_tool

_CONVERSATIONS = {
    "conversations": [
        {
            "conversationId": "spaces/AAA",
            "displayName": "Launch team",
            "conversationType": "NAMED_SPACE",
            "lastActiveTimestamp": "2026-11-20T09:00:00Z",
        },
        {
            "conversationId": "spaces/DM1",
            "displayName": "",
            "conversationType": "DIRECT_MESSAGE",
        },
    ]
}


def _message(
    message_id: str,
    *,
    body: str | None = "Ship it on Friday.",
    created: str = "2026-11-20T10:00:00.123456789Z",
    thread: str = "spaces/AAA/threads/T1",
    sender: dict | None = None,
) -> dict:
    message: dict = {
        "messageId": message_id,
        "threadId": thread,
        "sender": sender
        if sender is not None
        else {
            "userId": "users/111",
            "displayName": "Alice Smith",
            "email": "Alice@Example.com",
            "userType": "HUMAN",
        },
        "createTime": created,
        "threadedReply": False,
        "attachments": [],
        "reactionSummaries": [],
    }
    if body is not None:
        message["plaintextBody"] = body
    return message


@pytest.fixture()
def creds(tmp_path: Path) -> str:
    path = tmp_path / "gchat.json"
    path.write_text(json.dumps({"access_token": "ya29.token"}), encoding="utf-8")
    return str(path)


@pytest.fixture()
def use_fake(monkeypatch: pytest.MonkeyPatch):
    def install(fake: FakeGoogleMcp) -> FakeGoogleMcp:
        opened: list[str] = []

        def factory(credentials_path: str) -> FakeGoogleMcp:
            opened.append(credentials_path)
            return fake

        monkeypatch.setattr(gchat_mod, "_chat_mcp", factory)
        fake.opened = opened  # type: ignore[attr-defined]
        return fake

    return install


# ---------------------------------------------------------------------------
# Identity and credentials
# ---------------------------------------------------------------------------


def test_registry_and_identity() -> None:
    ConnectorRegistry.register_value("gchat", GChatConnector)
    assert ConnectorRegistry.get("gchat") is GChatConnector
    connector = GChatConnector()
    assert connector.connector_id == "gchat"
    assert connector.display_name == "Google Chat"
    assert connector.auth_type == "oauth"
    assert connector.syncs is True
    assert connector.knowledge_sources() == ("gchat",)


def test_the_google_sign_in_covers_chat() -> None:
    provider = OAUTH_PROVIDERS["google"]
    assert "gchat" in provider.connector_ids
    assert "gchat.json" in provider.credential_files


def test_connection_state_and_disconnect(tmp_path: Path) -> None:
    path = tmp_path / "gchat.json"
    connector = GChatConnector(credentials_path=str(path))
    assert connector.is_connected() is False
    assert connector.auth_url() == "https://console.cloud.google.com/apis/credentials"
    path.write_text(json.dumps({"client_id": "cid"}))
    assert connector.is_connected() is False
    path.write_text(json.dumps({"access_token": "ya29.token"}))
    assert connector.is_connected() is True
    connector.disconnect()
    assert not path.exists()
    connector.disconnect()  # idempotent


def test_session_uses_the_chat_self_endpoint(creds: str) -> None:
    session = gchat_mod._chat_mcp(creds)
    assert session.server.url == "https://chatmcp.googleapis.com/mcp/v1self"


# ---------------------------------------------------------------------------
# Sync
# ---------------------------------------------------------------------------


def test_sync_yields_one_document_per_message(creds: str, use_fake) -> None:
    fake = use_fake(
        FakeGoogleMcp(
            {
                "search_conversations": _CONVERSATIONS,
                "search_messages": {
                    "messages": [
                        _message("spaces/AAA/messages/M1"),
                        _message(
                            "spaces/DM1/messages/M2",
                            body="Lunch?",
                            thread="",
                            sender={
                                "userId": "users/222",
                                "displayName": "Bob",
                                "email": "bob@example.com",
                                "userType": "HUMAN",
                            },
                        ),
                    ]
                },
            }
        )
    )

    connector = GChatConnector(credentials_path=creds)
    docs = list(connector.sync())

    assert [d.doc_id for d in docs] == [
        "gchat:spaces/AAA/messages/M1",
        "gchat:spaces/DM1/messages/M2",
    ]
    first, dm = docs
    assert first.source == "gchat"
    assert first.source_id == "spaces/AAA/messages/M1"
    assert first.doc_type == "message"
    assert first.content == "Ship it on Friday."
    assert first.title == "Launch team"
    assert first.channel == "Launch team"
    assert first.thread_id == "spaces/AAA/threads/T1"
    assert first.author == "Alice Smith <alice@example.com>"
    assert first.participants == ["alice@example.com"]
    assert first.participants_raw == ["Alice Smith <alice@example.com>"]
    assert first.timestamp == datetime(2026, 11, 20, 10, 0, 0, 123456, tzinfo=UTC)
    assert first.url is None
    assert first.metadata == {
        "message_id": "spaces/AAA/messages/M1",
        "conversation_id": "spaces/AAA",
        "conversation_type": "NAMED_SPACE",
        "sender_id": "users/111",
        "sender_type": "HUMAN",
        "threaded_reply": False,
        "attachments": [],
    }
    assert dm.channel == "Direct message"
    assert dm.thread_id is None
    assert connector.sync_status().items_synced == 2
    assert connector.sync_status().cursor is None
    assert fake.args_of("search_conversations") == [{"pageSize": 1000}]
    # A first sync asks from a fixed start, so its page tokens stay valid.
    assert fake.args_of("search_messages") == [
        {
            "searchParameters": {"startTime": "2000-01-01T00:00:00Z"},
            "pageSize": 100,
        }
    ]
    assert fake.closed is True


def test_messages_without_text_are_skipped(creds: str, use_fake) -> None:
    attachment_only = _message("spaces/AAA/messages/M3", body="  ")
    attachment_only["attachments"] = [
        {"attachmentId": "a1", "filename": "plan.pdf", "mimeType": "application/pdf"}
    ]
    use_fake(
        FakeGoogleMcp(
            {
                "search_conversations": _CONVERSATIONS,
                "search_messages": {
                    "messages": [
                        attachment_only,
                        _message("spaces/AAA/messages/M4", body=None),
                        {"plaintextBody": "no id"},
                        "not a message",
                    ]
                },
            }
        )
    )
    assert list(GChatConnector(credentials_path=creds).sync()) == []


def test_app_senders_without_email_have_no_participant(creds: str, use_fake) -> None:
    bot = _message(
        "spaces/AAA/messages/M5",
        sender={"userId": "users/app", "displayName": "Build bot", "userType": "APP"},
    )
    use_fake(
        FakeGoogleMcp(
            {
                "search_conversations": _CONVERSATIONS,
                "search_messages": {"messages": [bot]},
            }
        )
    )
    (doc,) = GChatConnector(credentials_path=creds).sync()
    assert doc.author == "Build bot"
    assert doc.participants == []
    assert doc.metadata["sender_type"] == "APP"


def test_sync_pages_and_reports_the_cursor_after_each_page(
    creds: str, use_fake
) -> None:
    fake = use_fake(
        FakeGoogleMcp(
            {
                "search_conversations": _CONVERSATIONS,
                "search_messages": [
                    {
                        "messages": [_message("spaces/AAA/messages/M1")],
                        "nextPageToken": "p2",
                    },
                    {"messages": [_message("spaces/AAA/messages/M2")]},
                ],
            }
        )
    )
    connector = GChatConnector(credentials_path=creds)
    cursors = []

    for _doc in connector.sync():
        cursors.append(connector.sync_status().cursor)

    # The page token is reported only once its page's documents are yielded.
    assert cursors == [None, "p2"]
    assert connector.sync_status().cursor is None
    pages = fake.args_of("search_messages")
    assert "pageToken" not in pages[0]
    assert pages[1]["pageToken"] == "p2"
    assert pages[0]["searchParameters"] == pages[1]["searchParameters"]


def test_sync_resumes_from_a_cursor(creds: str, use_fake) -> None:
    fake = use_fake(
        FakeGoogleMcp(
            {
                "search_conversations": _CONVERSATIONS,
                "search_messages": {"messages": [_message("spaces/AAA/messages/M2")]},
            }
        )
    )
    docs = list(GChatConnector(credentials_path=creds).sync(cursor="p2"))
    assert len(docs) == 1
    assert fake.args_of("search_messages")[0]["pageToken"] == "p2"


def test_a_repeated_page_token_stops_the_sync(creds: str, use_fake) -> None:
    use_fake(
        FakeGoogleMcp(
            {
                "search_conversations": _CONVERSATIONS,
                "search_messages": {"messages": [], "nextPageToken": "same"},
            }
        )
    )
    with pytest.raises(RuntimeError, match="same page twice"):
        list(GChatConnector(credentials_path=creds).sync())


@pytest.mark.parametrize(
    "since",
    [
        datetime(2026, 11, 20, 9, 30, tzinfo=UTC),
        datetime(2026, 11, 20, 11, 30, tzinfo=timezone(timedelta(hours=2))),
    ],
    ids=["aware-utc", "aware-offset"],
)
def test_since_becomes_the_start_time(creds: str, use_fake, since: datetime) -> None:
    fake = use_fake(
        FakeGoogleMcp(
            {
                "search_conversations": _CONVERSATIONS,
                "search_messages": {
                    "messages": [
                        _message("spaces/AAA/messages/NEW"),
                        # Older than since: the server should not send it, and
                        # the connector drops it if it does.
                        _message(
                            "spaces/AAA/messages/OLD", created="2026-11-20T09:00:00Z"
                        ),
                    ]
                },
            }
        )
    )

    docs = list(GChatConnector(credentials_path=creds).sync(since=since))

    assert [d.doc_id for d in docs] == ["gchat:spaces/AAA/messages/NEW"]
    assert fake.args_of("search_messages")[0]["searchParameters"] == {
        "startTime": "2026-11-20T09:30:00Z"
    }


def test_naive_since_is_local_time(creds: str, use_fake) -> None:
    """digest_collect passes naive local times; they must not raise."""
    fake = use_fake(
        FakeGoogleMcp(
            {
                "search_conversations": _CONVERSATIONS,
                "search_messages": {"messages": [_message("spaces/AAA/messages/M1")]},
            }
        )
    )
    naive = datetime(2026, 11, 20, 8, 0)

    docs = list(GChatConnector(credentials_path=creds).sync(since=naive))

    expected = naive.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    assert fake.args_of("search_messages")[0]["searchParameters"] == {
        "startTime": expected
    }
    assert all(d.timestamp.tzinfo is not None for d in docs)


def test_conversation_names_are_best_effort(creds: str, use_fake) -> None:
    use_fake(
        FakeGoogleMcp(
            {
                "search_conversations": GoogleMcpToolError(
                    "Google Chat", "search_conversations", "spaceNameQuery required"
                ),
                "search_messages": {"messages": [_message("spaces/AAA/messages/M1")]},
            }
        )
    )
    (doc,) = GChatConnector(credentials_path=creds).sync()
    assert doc.channel == "spaces/AAA"
    assert doc.title == "spaces/AAA"


@pytest.mark.parametrize(
    "error",
    [
        GoogleMcpToolError("Google Chat", "search_messages", "Invalid argument"),
        SetupRequiredError("Google refused the Google Chat request (HTTP 403)."),
        RuntimeError("Google Chat is rate limiting ALP (HTTP 429)."),
    ],
    ids=["tool-error", "403", "429"],
)
def test_search_errors_fail_the_sync(creds: str, use_fake, error: Exception) -> None:
    use_fake(
        FakeGoogleMcp(
            {"search_conversations": _CONVERSATIONS, "search_messages": error}
        )
    )
    with pytest.raises(type(error)):
        list(GChatConnector(credentials_path=creds).sync())


def test_sync_without_a_token_asks_to_reconnect(tmp_path: Path) -> None:
    connector = GChatConnector(credentials_path=str(tmp_path / "gchat.json"))
    with pytest.raises(ReconnectRequiredError, match="No Google Chat access token"):
        list(connector.sync())


# ---------------------------------------------------------------------------
# Agent tools
# ---------------------------------------------------------------------------


def test_agent_tools_are_the_chat_servers_tools(creds: str, use_fake) -> None:
    clear_agent_tool_cache()
    fake = use_fake(
        FakeGoogleMcp(
            {"mark_as_read": {}},
            tools=[
                mcp_tool("search_messages", read_only=True),
                mcp_tool("list_memberships", read_only=True),
                mcp_tool("mark_as_read", read_only=False),
                mcp_tool("update_notification_settings", read_only=False),
                # v1-only today; never offered should it appear on v1self.
                mcp_tool("send_message", read_only=False),
            ],
        )
    )

    tools = {
        t.spec.name: t for t in GChatConnector(credentials_path=creds).agent_tools()
    }

    assert {name: t.writes for name, t in tools.items()} == {
        "gchat_search_messages": False,
        "gchat_list_memberships": False,
        "gchat_mark_as_read": True,
        "gchat_update_notification_settings": True,
    }
    result = tools["gchat_mark_as_read"].execute(conversationId="spaces/AAA")
    assert result.success is True
    assert fake.calls == [("mark_as_read", {"conversationId": "spaces/AAA"}, False)]
    clear_agent_tool_cache()


def test_agent_tools_need_a_stored_token(tmp_path: Path, use_fake) -> None:
    fake = use_fake(FakeGoogleMcp(tools=[mcp_tool("search_messages")]))
    connector = GChatConnector(credentials_path=str(tmp_path / "gchat.json"))
    assert connector.agent_tools() == []
    assert fake.list_calls == 0

"""Tests for GmailConnector: Gmail through Google's Gmail MCP server.

The MCP session is replaced with FakeGoogleMcp; no network access is needed.
Payload shapes follow the ``outputSchema`` of ``search_threads``,
``get_thread`` and ``get_message`` on ``gmailmcp.googleapis.com``.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import pytest

import alp.connectors.gmail as gmail_mod
from alp.connectors._stubs import Document
from alp.connectors.gmail import GmailConnector
from alp.connectors.google_mcp import GoogleMcpToolError, clear_agent_tool_cache
from alp.connectors.oauth import ReconnectRequiredError
from alp.core.registry import ConnectorRegistry
from tests.connectors.google_mcp_fake import FakeGoogleMcp, mcp_tool

# ---------------------------------------------------------------------------
# Payloads
# ---------------------------------------------------------------------------


def _message(
    msg_id: str,
    *,
    thread_id: str = "thread1",
    sender: str = "alice@example.com",
    to: list[str] | None = None,
    cc: list[str] | None = None,
    subject: str = "Q3 Planning",
    date: str = "2026-11-02T10:00:00Z",
    arrived: str | None = None,
    labels: list[str] | None = None,
    body: str | None = "Hello world",
) -> dict:
    # Gmail's arrival time in epoch milliseconds: when it was sent by default.
    internal_date = int(datetime.fromisoformat(arrived or date).timestamp() * 1000)
    message = {
        "id": msg_id,
        "threadId": thread_id,
        "sender": sender,
        "toRecipients": to if to is not None else ["me@example.com"],
        "ccRecipients": cc or [],
        "subject": subject,
        "date": date,
        "internalDate": str(internal_date),
        "labelIds": labels if labels is not None else ["INBOX"],
        "snippet": "Hello",
        "historyId": "991",
        "sizeEstimate": 2048,
        "viewUrl": f"https://mail.google.com/mail/u/0/#all/{msg_id}",
        "addressDisplayNames": [
            {"emailAddress": "alice@example.com", "displayName": "Alice Smith"}
        ],
    }
    if body is not None:
        message["plaintextBody"] = body
    return message


def _thread(thread_id: str, *messages: dict) -> dict:
    return {
        "id": thread_id,
        "messageCount": len(messages),
        "messages": list(messages),
        "viewUrl": f"https://mail.google.com/mail/u/0/#all/{thread_id}",
    }


def _search(*thread_ids: str, next_page: str | None = None) -> dict:
    page: dict = {
        "threads": [{"id": tid} for tid in thread_ids],
        "resultCountEstimate": str(len(thread_ids)),
    }
    if next_page:
        page["nextPageToken"] = next_page
    return page


@pytest.fixture()
def creds(tmp_path: Path) -> str:
    path = tmp_path / "gmail.json"
    path.write_text(json.dumps({"access_token": "ya29.token"}), encoding="utf-8")
    return str(path)


@pytest.fixture()
def use_fake(monkeypatch: pytest.MonkeyPatch):
    """Route the connector's MCP session to a FakeGoogleMcp."""

    def install(fake: FakeGoogleMcp) -> FakeGoogleMcp:
        opened: list[str] = []

        def factory(credentials_path: str) -> FakeGoogleMcp:
            opened.append(credentials_path)
            return fake

        monkeypatch.setattr(gmail_mod, "_gmail_mcp", factory)
        fake.opened = opened  # type: ignore[attr-defined]
        return fake

    return install


# ---------------------------------------------------------------------------
# Identity and credentials
# ---------------------------------------------------------------------------


def test_registry() -> None:
    # The autouse conftest fixture clears the registry before each test.
    ConnectorRegistry.register_value("gmail", GmailConnector)
    assert ConnectorRegistry.get("gmail") is GmailConnector
    connector = GmailConnector()
    assert connector.connector_id == "gmail"
    assert connector.display_name == "Gmail"
    assert connector.auth_type == "oauth"
    assert connector.knowledge_sources() == ("gmail",)


def test_not_connected_without_credentials(tmp_path: Path) -> None:
    assert not GmailConnector(
        credentials_path=str(tmp_path / "gmail.json")
    ).is_connected()


def test_only_an_access_token_counts_as_connected(tmp_path: Path) -> None:
    path = tmp_path / "gmail.json"
    path.write_text(json.dumps({"client_id": "cid", "client_secret": "s"}))
    connector = GmailConnector(credentials_path=str(path))
    assert connector.is_connected() is False

    path.write_text(json.dumps({"access_token": "ya29.token"}))
    assert connector.is_connected() is True


def test_disconnect_deletes_the_credentials(creds: str) -> None:
    connector = GmailConnector(credentials_path=creds)
    connector.disconnect()
    assert not Path(creds).exists()
    connector.disconnect()  # idempotent


def test_auth_url_without_client_id_opens_the_console(tmp_path: Path) -> None:
    connector = GmailConnector(credentials_path=str(tmp_path / "gmail.json"))
    assert connector.auth_url() == "https://console.cloud.google.com/apis/credentials"


def test_auth_url_with_client_id_asks_for_every_google_scope(tmp_path: Path) -> None:
    from urllib.parse import parse_qs, urlsplit

    from alp.connectors.oauth import GOOGLE_ALL_SCOPES

    path = tmp_path / "gmail.json"
    path.write_text(json.dumps({"client_id": "cid.apps.googleusercontent.com"}))
    url = GmailConnector(credentials_path=str(path)).auth_url()

    query = parse_qs(urlsplit(url).query)
    assert url.startswith("https://accounts.google.com/o/oauth2/v2/auth?")
    assert query["client_id"] == ["cid.apps.googleusercontent.com"]
    assert query["scope"] == [" ".join(GOOGLE_ALL_SCOPES)]


@pytest.fixture()
def fresh_tool_cache():
    clear_agent_tool_cache()
    yield
    clear_agent_tool_cache()


def test_agent_tools_are_the_gmail_servers_tools(
    creds: str, use_fake, fresh_tool_cache
) -> None:
    fake = use_fake(
        FakeGoogleMcp(
            {"get_thread": {"id": "t1", "messages": []}},
            tools=[
                mcp_tool("search_threads", read_only=True),
                mcp_tool("get_thread", read_only=True),
                mcp_tool("label_message", read_only=False),
                # Not on /mcp/v1self today; never offered should it appear.
                mcp_tool("send_message", read_only=False),
            ],
        )
    )

    tools = {
        t.spec.name: t for t in GmailConnector(credentials_path=creds).agent_tools()
    }

    assert {name: t.writes for name, t in tools.items()} == {
        "gmail_search_threads": False,
        "gmail_get_thread": False,
        "gmail_label_message": True,
    }
    assert all(t.connector_id == "gmail" for t in tools.values())
    result = tools["gmail_get_thread"].execute(threadId="t1")
    assert result.success is True
    assert fake.calls == [("get_thread", {"threadId": "t1"}, True)]
    assert fake.opened == [creds, creds]  # tools/list, then the call


def test_agent_tools_need_a_stored_token(
    tmp_path: Path, use_fake, fresh_tool_cache
) -> None:
    fake = use_fake(FakeGoogleMcp(tools=[mcp_tool("search_threads")]))
    connector = GmailConnector(credentials_path=str(tmp_path / "gmail.json"))
    assert connector.agent_tools() == []
    assert fake.list_calls == 0


# ---------------------------------------------------------------------------
# Sync
# ---------------------------------------------------------------------------


def test_sync_yields_one_document_per_message(creds: str, use_fake) -> None:
    reply = _message(
        "msg2",
        sender="Bob <bob@example.com>",
        to=["alice@example.com"],
        cc=["Carol@Example.com"],
        subject="Re: Q3 Planning",
        date="2026-11-02T12:30:00Z",
        labels=["SENT"],
        body="Budget reply",
    )
    fake = use_fake(
        FakeGoogleMcp(
            {
                "search_threads": _search("thread1"),
                "get_thread": _thread("thread1", _message("msg1"), reply),
            }
        )
    )

    docs = list(GmailConnector(credentials_path=creds).sync())

    assert [d.doc_id for d in docs] == ["gmail:msg1", "gmail:msg2"]
    first, second = docs
    assert isinstance(first, Document)
    assert first.source == "gmail"
    assert first.source_id == "msg1"
    assert first.doc_type == "email"
    assert first.content == "Hello world"
    assert first.title == "Q3 Planning"
    assert first.author == "Alice Smith <alice@example.com>"
    assert first.participants == ["alice@example.com", "me@example.com"]
    assert first.participants_raw == [
        "Alice Smith <alice@example.com>",
        "me@example.com",
    ]
    assert first.timestamp == datetime(2026, 11, 2, 10, 0, tzinfo=UTC)
    assert first.thread_id == "thread1"
    assert first.channel == "INBOX"
    assert first.url == "https://mail.google.com/mail/u/0/#all/msg1"
    assert first.metadata == {
        "message_id": "msg1",
        "labels": ["INBOX"],
        "snippet": "Hello",
        "history_id": "991",
        "size_estimate": 2048,
    }
    assert second.author == "Bob <bob@example.com>"
    assert second.participants == [
        "bob@example.com",
        "alice@example.com",
        "carol@example.com",
    ]
    assert second.channel == "SENT"

    assert fake.args_of("search_threads") == [
        {"pageSize": 50, "view": "THREAD_VIEW_IDS_ONLY"}
    ]
    assert fake.args_of("get_thread") == [
        {"threadId": "thread1", "messageFormat": "PLAIN_TEXT"}
    ]
    assert fake.closed is True
    assert fake.opened == [creds]
    assert all(read_only for _, _, read_only in fake.calls)


def test_sync_since_asks_from_the_day_before_and_drops_older_messages(
    creds: str, use_fake
) -> None:
    since = datetime(2026, 11, 2, 11, 0, tzinfo=UTC)
    fake = use_fake(
        FakeGoogleMcp(
            {
                "search_threads": _search("thread1"),
                "get_thread": _thread(
                    "thread1",
                    _message("old", date="2026-11-02T10:59:59Z"),
                    _message("new", date="2026-11-02T11:00:00Z"),
                ),
            }
        )
    )

    docs = list(GmailConnector(credentials_path=creds).sync(since=since))

    assert [d.source_id for d in docs] == ["new"]
    assert fake.args_of("search_threads")[0]["query"] == "after:2026/11/01"


def test_mail_delivered_after_the_last_sync_is_indexed(
    creds: str, use_fake, index
) -> None:
    """Regression: ``since`` was compared with the message's own date, so mail
    a server had held back (sent before the last sync, delivered after it) was
    never indexed. Its document keeps the date it was sent."""
    now = datetime.now(UTC)
    sent = (now - timedelta(minutes=20)).isoformat()
    first = _message("a", subject="On time", date=sent)
    late = _message(
        "b",
        subject="Held back",
        date=sent,
        arrived=(now + timedelta(minutes=1)).isoformat(),
    )
    connector = GmailConnector(credentials_path=creds)
    for messages in ((first,), (first, late)):
        use_fake(
            FakeGoogleMcp(
                {
                    "search_threads": _search("thread1"),
                    "get_thread": _thread("thread1", *messages),
                }
            )
        )
        index.sync(connector)

    assert index.titles() == ["Held back", "On time"]
    (doc,) = [d for d in connector.sync(since=now)]
    assert doc.timestamp == datetime.fromisoformat(sent)


def test_sync_accepts_a_naive_local_since(creds: str, use_fake) -> None:
    """The digest passes naive local time; it must not raise TypeError."""
    since = datetime.now() - timedelta(hours=2)
    recent = (datetime.now(UTC) - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    use_fake(
        FakeGoogleMcp(
            {
                "search_threads": _search("thread1"),
                "get_thread": _thread(
                    "thread1",
                    _message("old", date="2020-01-01T00:00:00Z"),
                    _message("recent", date=recent),
                ),
            }
        )
    )

    docs = list(GmailConnector(credentials_path=creds).sync(since=since))

    assert [d.source_id for d in docs] == ["recent"]


def test_sync_unread_only_queries_and_filters_unread(creds: str, use_fake) -> None:
    fake = use_fake(
        FakeGoogleMcp(
            {
                "search_threads": _search("thread1"),
                "get_thread": _thread(
                    "thread1",
                    _message("read", labels=["INBOX"]),
                    _message("unread", labels=["INBOX", "UNREAD"]),
                ),
            }
        )
    )

    docs = list(GmailConnector(credentials_path=creds).sync(unread_only=True))

    assert [d.source_id for d in docs] == ["unread"]
    assert fake.args_of("search_threads")[0]["query"] == "is:unread"


def test_sync_skips_spam_and_trash_messages_in_a_thread(creds: str, use_fake) -> None:
    use_fake(
        FakeGoogleMcp(
            {
                "search_threads": _search("thread1"),
                "get_thread": _thread(
                    "thread1",
                    _message("kept"),
                    _message("trashed", labels=["TRASH"]),
                    _message("spam", labels=["SPAM"]),
                ),
            }
        )
    )

    docs = list(GmailConnector(credentials_path=creds).sync())

    assert [d.source_id for d in docs] == ["kept"]


def test_sync_reports_the_page_token_after_the_page(creds: str, use_fake) -> None:
    fake = use_fake(
        FakeGoogleMcp(
            {
                "search_threads": [
                    _search("thread1", next_page="page-2"),
                    _search("thread2"),
                ],
                "get_thread": [
                    _thread("thread1", _message("msg1")),
                    _thread("thread2", _message("msg2", thread_id="thread2")),
                ],
            }
        )
    )
    connector = GmailConnector(credentials_path=creds)
    cursors: list[str | None] = []

    for _doc in connector.sync():
        cursors.append(connector.sync_status().cursor)

    # msg1 is yielded before page 2 is requested, so no cursor yet.
    assert cursors == [None, "page-2"]
    assert connector.sync_status().cursor is None
    assert connector.sync_status().items_synced == 2
    assert fake.args_of("search_threads")[1]["pageToken"] == "page-2"


def test_sync_resumes_from_a_cursor(creds: str, use_fake) -> None:
    fake = use_fake(
        FakeGoogleMcp({"search_threads": _search(), "get_thread": _thread("unused")})
    )

    assert list(GmailConnector(credentials_path=creds).sync(cursor="page-7")) == []
    assert fake.args_of("search_threads")[0]["pageToken"] == "page-7"


def test_sync_reads_the_html_body_when_there_is_no_plain_text(
    creds: str, use_fake
) -> None:
    fake = use_fake(
        FakeGoogleMcp(
            {
                "search_threads": _search("thread1"),
                "get_thread": _thread("thread1", _message("msg1", body="")),
                "get_message": {
                    "id": "msg1",
                    "htmlBody": "<style>p{}</style><p>Sale <b>today</b></p>",
                },
            }
        )
    )

    docs = list(GmailConnector(credentials_path=creds).sync())

    assert docs[0].content == "Sale today"
    assert fake.args_of("get_message") == [
        {"messageId": "msg1", "messageFormat": "FULL_CONTENT"}
    ]


@pytest.mark.parametrize(
    ("labels", "channel"),
    [
        (["CATEGORY_UPDATES", "INBOX"], "INBOX"),
        (["SENT", "INBOX"], "SENT"),
        (["Label_42", "STARRED"], None),
    ],
)
def test_sync_channel_comes_from_the_system_labels(
    creds: str, use_fake, labels: list[str], channel: str | None
) -> None:
    use_fake(
        FakeGoogleMcp(
            {
                "search_threads": _search("thread1"),
                "get_thread": _thread("thread1", _message("msg1", labels=labels)),
            }
        )
    )

    (doc,) = GmailConnector(credentials_path=creds).sync()

    assert doc.channel == channel


def test_sync_falls_back_to_internal_date_and_a_built_url(creds: str, use_fake) -> None:
    message = _message("msg1", date="", arrived="2026-11-02T10:00:00Z")
    message.pop("viewUrl")
    use_fake(
        FakeGoogleMcp(
            {
                "search_threads": _search("thread1"),
                "get_thread": _thread("thread1", message),
            }
        )
    )

    (doc,) = GmailConnector(credentials_path=creds).sync()

    assert doc.timestamp == datetime.fromtimestamp(1793613600, tz=UTC)
    assert doc.url == "https://mail.google.com/mail/u/0/#all/msg1"


def test_sync_raises_errors_instead_of_ending_empty(creds: str, use_fake) -> None:
    use_fake(
        FakeGoogleMcp(
            {
                "search_threads": ReconnectRequiredError(
                    "Gmail", "No Gmail access token is stored."
                )
            }
        )
    )

    with pytest.raises(ReconnectRequiredError):
        list(GmailConnector(credentials_path=creds).sync())


def test_sync_raises_a_tool_error(creds: str, use_fake) -> None:
    use_fake(
        FakeGoogleMcp(
            {
                "search_threads": _search("thread1"),
                "get_thread": GoogleMcpToolError("Gmail", "get_thread", "boom"),
            }
        )
    )

    with pytest.raises(GoogleMcpToolError):
        list(GmailConnector(credentials_path=creds).sync())


# ---------------------------------------------------------------------------
# Mailbox actions
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("given", ["msg-1", "gmail:msg-1", " gmail:msg-1 "])
def test_delete_message_moves_it_to_trash(creds: str, use_fake, given: str) -> None:
    fake = use_fake(FakeGoogleMcp({"trash_message": {}}))

    GmailConnector(credentials_path=creds).delete_message(given)

    assert fake.calls == [("trash_message", {"messageId": "msg-1"}, False)]
    assert fake.closed is True


def test_archive_message_removes_the_inbox_label(creds: str, use_fake) -> None:
    fake = use_fake(FakeGoogleMcp({"unlabel_message": {}}))

    GmailConnector(credentials_path=creds).archive_message("gmail:msg-1")

    assert fake.calls == [
        ("unlabel_message", {"messageId": "msg-1", "labelIds": ["INBOX"]}, False)
    ]


@pytest.mark.parametrize("given", ["", "gmail:", "   "])
def test_actions_need_a_message_id(creds: str, use_fake, given: str) -> None:
    fake = use_fake(FakeGoogleMcp({}))
    connector = GmailConnector(credentials_path=creds)

    with pytest.raises(ValueError, match="message id"):
        connector.delete_message(given)
    with pytest.raises(ValueError, match="message id"):
        connector.archive_message(given)
    assert fake.calls == []


# ---------------------------------------------------------------------------
# handle_callback exchanges the code (it used to store it as the access token)
# ---------------------------------------------------------------------------


class _FakeResponse:
    def __init__(self, status_code: int, json_data: dict) -> None:
        self.status_code = status_code
        self._json = json_data

    def json(self) -> dict:
        return self._json

    def raise_for_status(self) -> None:
        return None


@pytest.fixture()
def google_connectors_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    import alp.connectors.oauth as oauth_mod

    conn_dir = tmp_path / "connectors"
    conn_dir.mkdir()
    monkeypatch.setattr(oauth_mod, "_CONNECTORS_DIR", conn_dir)
    monkeypatch.delenv("ALP_GOOGLE_CLIENT_ID", raising=False)
    monkeypatch.delenv("ALP_GOOGLE_CLIENT_SECRET", raising=False)
    return conn_dir


def test_handle_callback_exchanges_code_for_every_google_file(
    google_connectors_dir: Path,
) -> None:
    import stat

    from alp.connectors.oauth import OAUTH_PROVIDERS, save_client_credentials

    save_client_credentials(
        OAUTH_PROVIDERS["google"], "cid.apps.googleusercontent.com", "csecret"
    )
    posts: list[dict] = []

    def fake_post(url, *, data, headers, timeout):
        posts.append({"url": url, "data": dict(data)})
        return _FakeResponse(
            status_code=200,
            json_data={
                "access_token": "ya29.exchanged",
                "refresh_token": "1//refresh",
                "expires_in": 3599,
                "token_type": "Bearer",
            },
        )

    connector = GmailConnector(
        credentials_path=str(google_connectors_dir / "gmail.json")
    )
    with patch("httpx.post", side_effect=fake_post):
        connector.handle_callback(" 4/auth-code ")

    assert posts == [
        {
            "url": "https://oauth2.googleapis.com/token",
            "data": {
                "code": "4/auth-code",
                "redirect_uri": "http://127.0.0.1:8789/callback",
                "grant_type": "authorization_code",
                "client_id": "cid.apps.googleusercontent.com",
                "client_secret": "csecret",
            },
        }
    ]
    for filename in OAUTH_PROVIDERS["google"].credential_files:
        path = google_connectors_dir / filename
        stored = json.loads(path.read_text(encoding="utf-8"))
        assert stored["access_token"] == "ya29.exchanged"
        assert stored["refresh_token"] == "1//refresh"
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert connector.is_connected() is True


def test_handle_callback_rejects_client_pair_without_network(
    google_connectors_dir: Path,
) -> None:
    """A client pair the router did not recognize must not become a token."""
    connector = GmailConnector(
        credentials_path=str(google_connectors_dir / "gmail.json")
    )
    with (
        patch("httpx.post", side_effect=AssertionError("no network call")),
        pytest.raises(ValueError, match="authorization code"),
    ):
        connector.handle_callback("my-client-id:my-client-secret")

    assert list(google_connectors_dir.iterdir()) == []
    assert connector.is_connected() is False


def test_handle_callback_without_client_credentials_stores_nothing(
    google_connectors_dir: Path,
) -> None:
    connector = GmailConnector(
        credentials_path=str(google_connectors_dir / "gmail.json")
    )
    with (
        patch("httpx.post", side_effect=AssertionError("no network call")),
        pytest.raises(RuntimeError, match="client credentials are not configured"),
    ):
        connector.handle_callback("4/auth-code")

    assert connector.is_connected() is False


def test_rest_api_helpers_are_gone() -> None:
    """Gmail goes through gmailmcp.googleapis.com only."""
    for name in (
        "_GMAIL_API_BASE",
        "_gmail_api_list_messages",
        "_gmail_api_get_message",
        "_gmail_api_trash_message",
        "_gmail_api_modify_message",
        "_decode_body",
    ):
        assert not hasattr(gmail_mod, name), name

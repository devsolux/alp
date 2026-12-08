"""Tests for the Gmail (IMAP) connector's own behaviour.

The IMAP machinery it shares with the generic connector is covered in
``test_imap.py``.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

from alp.connectors.gmail_imap import GmailIMAPConnector
from alp.core.registry import ConnectorRegistry
from tests.connectors.imap_fake import (
    FakeIMAP,
    FakeMessage,
    message_bytes,
    write_credentials,
)


def _connector(tmp_path: Path) -> GmailIMAPConnector:
    return GmailIMAPConnector(
        credentials_path=write_credentials(
            tmp_path / "gmail_imap.json", host="imap.gmail.com"
        )
    )


def test_registered_with_the_gmail_source() -> None:
    ConnectorRegistry.register_value("gmail_imap", GmailIMAPConnector)
    cls = ConnectorRegistry.get("gmail_imap")
    assert cls.display_name == "Gmail (IMAP)"
    assert cls().knowledge_sources() == ("gmail",)


def test_agent_tools_are_prefixed_with_the_connector_id(tmp_path: Path) -> None:
    """``gmail_imap_*`` cannot collide with the Gmail (OAuth) connector's tools."""
    tools = _connector(tmp_path).agent_tools()
    names = {tool.spec.name: tool.spec.metadata["writes"] for tool in tools}
    assert names == {
        "gmail_imap_list_mailboxes": False,
        "gmail_imap_search": False,
        "gmail_imap_read_message": False,
        "gmail_imap_mark_read": True,
        "gmail_imap_flag": True,
        "gmail_imap_move": True,
        "gmail_imap_archive": True,
    }
    assert all(tool.spec.description.startswith("[Gmail (IMAP)]") for tool in tools)
    assert "Gmail labels appear as mailboxes" in tools[0].spec.description
    # Nothing sends mail.
    assert not any("send" in name or "reply" in name for name in names)


def test_archive_takes_messages_out_of_the_inbox_into_all_mail(tmp_path: Path) -> None:
    conn = _connector(tmp_path)
    fake = FakeIMAP(
        {
            "INBOX": {3: FakeMessage(message_bytes())},
            "[Gmail]/All Mail": {},
        },
        list_lines=[
            b'(\\HasNoChildren) "/" "INBOX"',
            b'(\\HasChildren \\Noselect) "/" "[Gmail]"',
            b'(\\All \\HasNoChildren) "/" "[Gmail]/All Mail"',
            b'(\\HasNoChildren \\Trash) "/" "[Gmail]/Trash"',
        ],
    )
    tools = {tool.spec.name: tool for tool in conn.agent_tools()}

    with patch.object(conn, "_make_imap_client", return_value=fake) as make_client:
        result = tools["gmail_imap_archive"].execute(uids=[3])

    assert result.success, result.content
    make_client.assert_called_once_with("imap.gmail.com", 993, "tls")
    assert json.loads(result.content)["to"] == "[Gmail]/All Mail"
    assert fake.sent("MOVE") == [("3", '"[Gmail]/All Mail"')]
    assert fake.mailboxes["INBOX"] == {}


def test_sync_documents_link_to_gmail_and_use_the_gmail_source(tmp_path: Path) -> None:
    conn = _connector(tmp_path)
    fake = FakeIMAP({"INBOX": {3: FakeMessage(message_bytes(message_id="<g@x>"))}})

    with patch.object(conn, "_make_imap_client", return_value=fake):
        (doc,) = list(conn.sync())

    assert doc.doc_id == "gmail:<g@x>"
    assert doc.source == "gmail"
    assert doc.url == "https://mail.google.com/mail/u/0/#inbox"

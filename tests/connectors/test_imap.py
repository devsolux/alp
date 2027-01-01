"""Tests for the generic IMAP connector and its network boundary."""

from __future__ import annotations

import json
import socket
from datetime import UTC, datetime
from imaplib import IMAP4
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from alp.connectors.imap import (
    IMAPConnector,
    _create_pinned_socket,
    resolve_imap_host,
    validate_imap_endpoint,
)
from alp.connectors.oauth import ReconnectRequiredError, load_tokens
from alp.core.registry import ConnectorRegistry
from tests.connectors.imap_fake import (
    FakeIMAP,
    FakeMessage,
    message_bytes,
    write_credentials,
)


def _message(
    *,
    subject: bytes = b"Test Email",
    message_id: bytes = b"<test123@test.com>",
) -> bytes:
    return (
        b"From: sender@test.com\r\n"
        b"To: user@example.org\r\n"
        b"Subject: " + subject + b"\r\n"
        b"Date: Mon, 01 Jan 2024 00:00:00 +0000\r\n"
        b"Message-ID: " + message_id + b"\r\n\r\n"
        b"Hello from IMAP test"
    )


def _authenticated_client(uidvalidity: int = 777) -> MagicMock:
    client = MagicMock()
    client.login.return_value = ("OK", [])
    client.select.return_value = ("OK", [])
    client.response.return_value = ("UIDVALIDITY", [str(uidvalidity).encode("ascii")])
    client.logout.return_value = ("OK", [])
    return client


def _sync_client(raw_email: bytes | None = None) -> MagicMock:
    client = _authenticated_client()
    raw_email = raw_email or _message()

    def uid(command: str, *args):
        if command == "SEARCH":
            return "OK", [b"41"]
        if command == "FETCH":
            assert args == (b"41", "(RFC822)")
            return "OK", [(b"41 (RFC822 {1})", raw_email)]
        raise AssertionError(f"Unexpected UID command: {command}")

    client.uid.side_effect = uid
    return client


def _connect(connector: IMAPConnector, client: MagicMock | None = None) -> MagicMock:
    client = client or _authenticated_client()
    with patch.object(connector, "_make_imap_client", return_value=client):
        connector.handle_callback("user@example.org:pass")
    return client


def test_imap_registered() -> None:
    ConnectorRegistry.register_value("imap", IMAPConnector)
    assert ConnectorRegistry.contains("imap")
    cls = ConnectorRegistry.get("imap")
    assert cls.connector_id == "imap"
    assert cls.display_name == "Email (IMAP)"


def test_resolve_known_provider_host() -> None:
    assert resolve_imap_host("user@gmail.com") == "imap.gmail.com"
    assert resolve_imap_host("user@fastmail.com") == "imap.fastmail.com"


_MICROSOFT_ADDRESSES = [
    "user@outlook.com",
    "user@Hotmail.com",
    "user@live.com",
    # Regression (known gap): these fell back to imap.<domain>.
    "user@msn.com",
    "user@hotmail.co.uk",
    "user@live.com.au",
    "user@outlook.de",
]


@pytest.mark.parametrize("address", _MICROSOFT_ADDRESSES)
def test_no_imap_host_is_detected_for_microsoft_addresses(address: str) -> None:
    """Regression: these addresses were sent to ``outlook.office365.com``,
    where Microsoft has turned off password sign-in for IMAP."""
    assert resolve_imap_host(address) == ""


@pytest.mark.parametrize("address", _MICROSOFT_ADDRESSES)
def test_microsoft_address_points_to_the_outlook_source(
    tmp_path: Path, address: str
) -> None:
    creds_path = str(tmp_path / "imap.json")
    conn = IMAPConnector(credentials_path=creds_path)

    with (
        patch.object(conn, "_make_imap_client") as make_client,
        pytest.raises(ValueError, match="Connect the Outlook connector instead"),
    ):
        conn.handle_callback(f"{address}:app-password")

    make_client.assert_not_called()
    assert load_tokens(creds_path) is None
    assert conn.is_connected() is False


def test_microsoft_address_with_an_entered_host_is_tried(tmp_path: Path) -> None:
    conn = IMAPConnector(credentials_path=str(tmp_path / "imap.json"))
    client = _authenticated_client()

    with patch.object(conn, "_make_imap_client", return_value=client) as make_client:
        conn.connect_with_credentials(
            "user@outlook.com", "app-password", imap_host="imap.example.net"
        )

    make_client.assert_called_once_with("imap.example.net", 993, "tls")
    assert conn.is_connected() is True


def test_resolve_unknown_domain_falls_back() -> None:
    assert resolve_imap_host("user@example.org") == "imap.example.org"
    assert resolve_imap_host("not-an-email") == ""


def test_callback_validates_before_persisting(tmp_path: Path) -> None:
    creds_path = str(tmp_path / "imap.json")
    conn = IMAPConnector(credentials_path=creds_path)
    client = _authenticated_client()

    with patch.object(conn, "_make_imap_client", return_value=client) as make_client:
        conn.handle_callback("user@example.org:mypassword123")

    make_client.assert_called_once_with("imap.example.org", 993, "tls")
    client.login.assert_called_once_with("user@example.org", "mypassword123")
    client.select.assert_called_once_with("INBOX", readonly=True)
    client.logout.assert_called_once()
    tokens = load_tokens(creds_path)
    assert tokens == {
        "email": "user@example.org",
        "password": "mypassword123",
        "imap_host": "imap.example.org",
        "imap_port": 993,
        "imap_security": "tls",
        "validated": True,
    }
    assert conn.is_connected() is True


def test_failed_login_is_not_persisted_or_connected(tmp_path: Path) -> None:
    creds_path = str(tmp_path / "imap.json")
    conn = IMAPConnector(credentials_path=creds_path)
    client = _authenticated_client()
    client.login.side_effect = IMAP4.error("bad credentials")

    with (
        patch.object(conn, "_make_imap_client", return_value=client),
        pytest.raises(IMAP4.error, match="bad credentials"),
    ):
        conn.handle_callback("user@example.org:wrong")

    assert load_tokens(creds_path) is None
    assert conn.is_connected() is False
    client.logout.assert_called_once()


def test_missing_uidvalidity_is_not_persisted_or_connected(tmp_path: Path) -> None:
    creds_path = str(tmp_path / "imap.json")
    conn = IMAPConnector(credentials_path=creds_path)
    client = _authenticated_client()
    client.response.return_value = ("UIDVALIDITY", [None])

    with (
        patch.object(conn, "_make_imap_client", return_value=client),
        pytest.raises(IMAP4.error, match="UIDVALIDITY"),
    ):
        conn.handle_callback("user@example.org:secret")

    assert load_tokens(creds_path) is None
    assert conn.is_connected() is False
    client.logout.assert_called_once()


def test_unvalidated_credentials_are_not_connected(tmp_path: Path) -> None:
    creds_path = tmp_path / "imap.json"
    creds_path.write_text(
        json.dumps({"email": "user@example.org", "password": "old"}),
        encoding="utf-8",
    )
    assert IMAPConnector(credentials_path=str(creds_path)).is_connected() is False


def test_direct_credentials_do_not_inherit_stored_host_or_validation(
    tmp_path: Path,
) -> None:
    creds_path = tmp_path / "imap.json"
    creds_path.write_text(
        json.dumps(
            {
                "email": "old@example.org",
                "password": "old",
                "imap_host": "old.example.org",
                "imap_port": 1143,
                "imap_security": "starttls",
                "validated": True,
            }
        ),
        encoding="utf-8",
    )
    conn = IMAPConnector(
        email_address="new@gmail.com",
        app_password="new",
        credentials_path=str(creds_path),
    )

    assert conn.is_connected() is False
    assert conn._resolve_connection()[2:5] == ("imap.gmail.com", 993, "tls")


def test_explicit_starttls_settings_are_validated_and_persisted(
    tmp_path: Path,
) -> None:
    conn = IMAPConnector(credentials_path=str(tmp_path / "imap.json"))
    client = _authenticated_client()

    with patch.object(conn, "_make_imap_client", return_value=client) as make_client:
        conn.connect_with_credentials(
            "user@custom.example",
            "secret",
            imap_host="mail.custom.example",
            imap_port=1143,
            imap_security="STARTTLS",
        )

    make_client.assert_called_once_with("mail.custom.example", 1143, "starttls")
    tokens = load_tokens(conn._credentials_path)
    assert tokens is not None
    assert tokens["imap_host"] == "mail.custom.example"
    assert tokens["imap_port"] == 1143
    assert tokens["imap_security"] == "starttls"


@pytest.mark.parametrize(
    ("port", "security", "message"),
    [
        (0, "tls", "port"),
        (65536, "tls", "port"),
        (993, "plaintext", "security"),
    ],
)
def test_invalid_transport_settings_fail_before_connecting(
    port: int, security: str, message: str, tmp_path: Path
) -> None:
    conn = IMAPConnector(credentials_path=str(tmp_path / "imap.json"))
    with (
        patch.object(conn, "_make_imap_client") as make_client,
        pytest.raises(ValueError, match=message),
    ):
        conn.connect_with_credentials(
            "user@example.org",
            "secret",
            imap_port=port,
            imap_security=security,
        )
    make_client.assert_not_called()


@pytest.mark.parametrize(
    ("host", "address"),
    [
        ("localhost", None),
        ("metadata.google.internal", None),
        ("mail.local", None),
        ("127.0.0.1", "127.0.0.1"),
        ("10.0.0.8", "10.0.0.8"),
        ("169.254.169.254", "169.254.169.254"),
        ("::1", "::1"),
        ("100.64.0.1", "100.64.0.1"),
        ("224.0.0.1", "224.0.0.1"),
        ("239.255.255.250", "239.255.255.250"),
        ("ff02::1", "ff02::1"),
        ("::ffff:224.0.0.1", "::ffff:224.0.0.1"),
        ("0.0.0.0", "0.0.0.0"),
        ("::", "::"),
        ("240.0.0.1", "240.0.0.1"),
    ],
)
def test_endpoint_policy_rejects_local_and_nonpublic_hosts(
    host: str, address: str | None
) -> None:
    if address is None:
        with pytest.raises(ValueError, match="Private|local"):
            validate_imap_endpoint(host, 993)
        return
    family = socket.AF_INET6 if ":" in address else socket.AF_INET
    sockaddr = (address, 993, 0, 0) if family == socket.AF_INET6 else (address, 993)
    with (
        patch(
            "alp.connectors.imap.socket.getaddrinfo",
            return_value=[(family, socket.SOCK_STREAM, 6, "", sockaddr)],
        ),
        pytest.raises(ValueError, match="non-public"),
    ):
        validate_imap_endpoint(host, 993)


def test_endpoint_policy_rejects_mixed_public_private_dns() -> None:
    answers = [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 993)),
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 993)),
    ]
    with (
        patch("alp.connectors.imap.socket.getaddrinfo", return_value=answers),
        pytest.raises(ValueError, match="non-public"),
    ):
        validate_imap_endpoint("mail.example.com", 993)


def test_endpoint_policy_returns_only_checked_public_addresses() -> None:
    answers = [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 993)),
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 993)),
        (
            socket.AF_INET6,
            socket.SOCK_STREAM,
            6,
            "",
            ("2606:2800:220:1:248:1893:25c8:1946", 993, 0, 0),
        ),
    ]
    with patch("alp.connectors.imap.socket.getaddrinfo", return_value=answers):
        assert validate_imap_endpoint("MAIL.Example.COM.", 993) == (
            "mail.example.com",
            ("93.184.216.34", "2606:2800:220:1:248:1893:25c8:1946"),
        )


def test_endpoint_policy_fails_closed_on_dns_error() -> None:
    with (
        patch(
            "alp.connectors.imap.socket.getaddrinfo",
            side_effect=socket.gaierror("no result"),
        ),
        pytest.raises(ValueError, match="Unable to resolve"),
    ):
        validate_imap_endpoint("mail.example.com", 993)


def test_pinned_socket_connects_to_checked_ip_not_hostname() -> None:
    sentinel = object()
    with patch(
        "alp.connectors.imap.socket.create_connection",
        return_value=sentinel,
    ) as create_connection:
        assert _create_pinned_socket("93.184.216.34", 993, 30) is sentinel
    create_connection.assert_called_once_with(("93.184.216.34", 993), 30)


def test_starttls_is_required_before_login() -> None:
    conn = IMAPConnector()
    client = _authenticated_client()
    client.starttls.return_value = ("OK", [])
    with (
        patch(
            "alp.connectors.imap.validate_imap_endpoint",
            return_value=("mail.example.com", ("93.184.216.34",)),
        ),
        patch("alp.connectors.imap._PinnedIMAP4", return_value=client),
    ):
        assert conn._make_imap_client("mail.example.com", 143, "starttls") is client
    client.starttls.assert_called_once()


def test_implicit_tls_uses_checked_ip_and_original_hostname() -> None:
    conn = IMAPConnector()
    client = _authenticated_client()
    context = MagicMock()
    with (
        patch(
            "alp.connectors.imap.validate_imap_endpoint",
            return_value=("mail.example.com", ("93.184.216.34",)),
        ),
        patch(
            "alp.connectors.imap.ssl.create_default_context",
            return_value=context,
        ),
        patch(
            "alp.connectors.imap._PinnedIMAP4SSL",
            return_value=client,
        ) as pinned_tls,
    ):
        assert conn._make_imap_client("mail.example.com", 993, "tls") is client

    pinned_tls.assert_called_once_with(
        "mail.example.com",
        993,
        "93.184.216.34",
        ssl_context=context,
        timeout=30,
    )


def test_sync_uses_uids_and_generic_document_identity(tmp_path: Path) -> None:
    conn = IMAPConnector(
        email_address="user@example.org",
        app_password="secret",
        credentials_path=str(tmp_path / "imap.json"),
    )
    client = _sync_client()

    with patch.object(conn, "_make_imap_client", return_value=client):
        docs = list(conn.sync())

    assert client.uid.call_args_list[0].args == ("SEARCH", None, "ALL")
    assert client.uid.call_args_list[1].args == ("FETCH", b"41", "(RFC822)")
    client.search.assert_not_called()
    client.fetch.assert_not_called()
    assert len(docs) == 1
    assert docs[0].source == "imap"
    assert docs[0].doc_id == "imap:<test123@test.com>"
    assert docs[0].metadata["imap_uid"] == "41"
    assert docs[0].metadata["imap_uidvalidity"] == "777"
    assert docs[0].title == "Test Email"
    assert docs[0].url == ""
    client.logout.assert_called_once()


def test_missing_message_id_falls_back_to_uid() -> None:
    conn = IMAPConnector(email_address="user@example.org", app_password="secret")
    raw = _message(message_id=b"")
    client = _sync_client(raw)
    with patch.object(conn, "_make_imap_client", return_value=client):
        docs = list(conn.sync())
    assert docs[0].doc_id == "imap:777:41"


def test_generator_close_logs_out() -> None:
    conn = IMAPConnector(
        email_address="user@example.org",
        app_password="secret",
        max_messages=1,
    )
    client = _sync_client()

    with patch.object(conn, "_make_imap_client", return_value=client):
        generator = conn.sync()
        next(generator)
        generator.close()

    client.logout.assert_called_once()


def test_sync_failed_login_closes_socket_and_marks_disconnected() -> None:
    conn = IMAPConnector(email_address="user@example.org", app_password="bad")
    client = _authenticated_client()
    client.login.side_effect = IMAP4.error("bad credentials")

    # Regression: a rejected login ended the sync with no documents, so the
    # Connectors page reported a complete sync.
    with patch.object(conn, "_make_imap_client", return_value=client):
        with pytest.raises(ReconnectRequiredError) as raised:
            list(conn.sync())

    assert "rejected the sign-in" in str(raised.value)
    assert "Disconnect Email (IMAP) and connect it again." in str(raised.value)
    assert "bad" not in str(raised.value)
    assert conn.is_connected() is False
    client.logout.assert_called_once()


@pytest.mark.parametrize(
    "error",
    [OSError("network is unreachable"), IMAP4.abort("socket error: EOF")],
)
def test_sync_network_error_fails_without_dropping_the_sign_in(
    tmp_path: Path, error: Exception
) -> None:
    conn = IMAPConnector(credentials_path=str(tmp_path / "imap.json"))
    _connect(conn)
    client = _authenticated_client()
    client.login.side_effect = error

    with patch.object(conn, "_make_imap_client", return_value=client):
        with pytest.raises(type(error)):
            list(conn.sync())

    assert conn.is_connected() is True


def test_sync_fails_when_the_server_cannot_list_the_inbox() -> None:
    conn = IMAPConnector(email_address="user@example.org", app_password="pass")
    client = _authenticated_client()
    client.uid.return_value = ("NO", [None])

    with patch.object(conn, "_make_imap_client", return_value=client):
        with pytest.raises(IMAP4.error, match="did not list the INBOX"):
            list(conn.sync())

    client.logout.assert_called_once()


def test_sync_fails_when_a_reconnect_is_refused() -> None:
    """A dropped connection whose reconnect is refused fails the sync instead
    of reporting the messages fetched so far as a complete sync."""
    conn = IMAPConnector(email_address="user@example.org", app_password="pass")
    first = _authenticated_client()

    def first_uid(command: str, *args):
        if command == "SEARCH":
            return "OK", [b"41"]
        raise OSError("connection dropped")

    first.uid.side_effect = first_uid
    second = _authenticated_client()
    second.login.side_effect = IMAP4.error("password changed")

    with patch.object(conn, "_make_imap_client", side_effect=[first, second]):
        with pytest.raises(ReconnectRequiredError):
            list(conn.sync())

    first.logout.assert_called_once()


def test_generic_imap_tools_use_their_own_prefix() -> None:
    """The generic mailbox's tools are ``imap_*``, never Gmail-branded."""
    tools = IMAPConnector().agent_tools()
    assert [tool.spec.name for tool in tools] == [
        "imap_list_mailboxes",
        "imap_search",
        "imap_read_message",
        "imap_mark_read",
        "imap_flag",
        "imap_move",
        "imap_archive",
    ]
    writes = {tool.spec.name: tool.spec.metadata["writes"] for tool in tools}
    assert [name for name, flag in writes.items() if flag] == [
        "imap_mark_read",
        "imap_flag",
        "imap_move",
        "imap_archive",
    ]
    assert all("Gmail" not in tool.spec.description for tool in tools)
    assert all(tool.connector_id == "imap" for tool in tools)


def test_generic_imap_owns_its_source() -> None:
    """Regression: the router counted and purged ``imap`` rows as ``gmail``."""
    assert IMAPConnector.indexed_sources == ("imap",)
    assert IMAPConnector().knowledge_sources() == ("imap",)


def test_sync_handles_raw_8bit_headers() -> None:
    conn = IMAPConnector(email_address="user@example.org", app_password="pass")
    raw_email = _message(subject=b"caf\xe9 meeting")
    client = _sync_client(raw_email)

    with patch.object(conn, "_make_imap_client", return_value=client):
        docs = list(conn.sync())

    assert len(docs) == 1
    document = docs[0]
    assert isinstance(document.author, str)
    assert isinstance(document.title, str)
    assert all(isinstance(participant, str) for participant in document.participants)
    json.dumps(
        {
            "author": document.author,
            "title": document.title,
            "participants": document.participants,
            **document.metadata,
        }
    )


def test_sync_reconnects_by_uid_on_dropped_connection() -> None:
    conn = IMAPConnector(email_address="user@example.org", app_password="pass")
    first = _authenticated_client()

    def first_uid(command: str, *args):
        if command == "SEARCH":
            return "OK", [b"41"]
        raise OSError("[SSL: BAD_LENGTH] bad length")

    first.uid.side_effect = first_uid
    second = _authenticated_client()

    def second_uid(command: str, *args):
        assert command == "FETCH"
        assert args == (b"41", "(RFC822)")
        return "OK", [(b"41 (RFC822 {1})", _message())]

    second.uid.side_effect = second_uid

    with patch.object(conn, "_make_imap_client", side_effect=[first, second]):
        docs = list(conn.sync())

    assert len(docs) == 1
    assert docs[0].metadata["imap_uid"] == "41"
    assert docs[0].metadata["imap_uidvalidity"] == "777"
    first.logout.assert_called_once()
    second.logout.assert_called_once()


def test_sync_fails_if_uidvalidity_changes_during_reconnect() -> None:
    """Regression: a replaced INBOX ended the sync as complete, which would
    move the ``since`` watermark past the messages it never read."""
    conn = IMAPConnector(email_address="user@example.org", app_password="pass")
    first = _authenticated_client(uidvalidity=777)

    def first_uid(command: str, *args):
        if command == "SEARCH":
            return "OK", [b"41"]
        raise OSError("connection dropped")

    first.uid.side_effect = first_uid
    second = _authenticated_client(uidvalidity=888)

    with patch.object(conn, "_make_imap_client", side_effect=[first, second]):
        with pytest.raises(IMAP4.error, match="UIDVALIDITY 777 became 888"):
            list(conn.sync())

    second.uid.assert_not_called()
    first.logout.assert_called_once()
    second.logout.assert_called_once()


def test_server_rejects_private_custom_host_without_saving_credentials(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fastapi = pytest.importorskip("fastapi")
    testclient = pytest.importorskip("fastapi.testclient")
    from alp.server import connectors_router

    class HermeticIMAPConnector(IMAPConnector):
        def __init__(self) -> None:
            super().__init__(credentials_path=str(tmp_path / "imap.json"))

    ConnectorRegistry.register_value("imap", HermeticIMAPConnector)
    connectors_router._instances.clear()
    monkeypatch.setattr(
        "alp.connectors.imap.socket.getaddrinfo",
        lambda *args, **kwargs: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 1993))
        ],
    )
    app = fastapi.FastAPI()
    app.include_router(connectors_router.create_connectors_router())

    try:
        response = testclient.TestClient(app).post(
            "/v1/connectors/imap/connect",
            json={
                "email": "user@example.org",
                "password": "secret",
                "host": "mail.attacker.example",
                "port": 1993,
                "security": "tls",
            },
        )
    finally:
        ConnectorRegistry.clear()
        connectors_router._instances.clear()

    assert response.status_code == 400
    assert "non-public" in response.json()["detail"]
    assert not (tmp_path / "imap.json").exists()


# ---------------------------------------------------------------------------
# Incremental sync and document fields
# ---------------------------------------------------------------------------


def _fake_inbox_connector(
    tmp_path: Path, fake: FakeIMAP
) -> tuple[IMAPConnector, MagicMock]:
    conn = IMAPConnector(
        credentials_path=write_credentials(tmp_path / "imap.json"),
    )
    patcher = patch.object(conn, "_make_imap_client", return_value=fake)
    return conn, patcher


@pytest.mark.parametrize("aware", [True, False], ids=["aware", "naive-local"])
def test_sync_since_fetches_only_mail_that_arrived_since(
    tmp_path: Path, aware: bool
) -> None:
    """Regression (known gap): every sync, and the digest, read the whole
    INBOX because ``since`` was ignored."""
    fake = FakeIMAP(
        {
            "INBOX": {
                40: FakeMessage(
                    message_bytes(message_id="<old@x>"),
                    internaldate="06-Jan-2026 11:59:00 +0000",
                ),
                41: FakeMessage(
                    message_bytes(message_id="<new@x>"),
                    # 13:30 in Vienna is 12:30 UTC: after ``since``.
                    internaldate="06-Jan-2026 13:30:00 +0100",
                ),
            }
        }
    )
    since = datetime(2026, 1, 6, 12, 0, tzinfo=UTC)
    if not aware:
        since = since.astimezone().replace(tzinfo=None)
    conn, patcher = _fake_inbox_connector(tmp_path, fake)

    with patcher:
        docs = list(conn.sync(since=since))

    # SEARCH SINCE takes a date, so the search starts a day early...
    assert fake.sent("SEARCH") == [(None, "SINCE", "5-Jan-2026")]
    # ...and the arrival times decide.
    assert fake.sent("FETCH")[0] == ("40:41", "(INTERNALDATE)")
    assert [doc.doc_id for doc in docs] == ["imap:<new@x>"]
    assert fake.sent("FETCH")[1:] == [(b"41", "(RFC822)")]


def test_sync_without_since_still_reads_everything(tmp_path: Path) -> None:
    fake = FakeIMAP({"INBOX": {7: FakeMessage(message_bytes())}})
    conn, patcher = _fake_inbox_connector(tmp_path, fake)
    with patcher:
        docs = list(conn.sync())
    assert fake.sent("SEARCH") == [(None, "ALL")]
    assert len(docs) == 1


def test_sync_documents_carry_normalized_participants_and_thread(
    tmp_path: Path,
) -> None:
    """Regression: participants were the raw To header split on commas (no
    sender, no Cc), and the thread was the parent message, not the root."""
    raw = message_bytes(
        sender='"Alice Example" <Alice@Example.org>',
        to="Bob <BOB@example.org>, user@example.org",
        cc="carol@example.org",
        date="Mon, 05 Jan 2026 09:30:00 -0000",
        extra_headers=(
            "References: <root@example.org> <parent@example.org>\r\n"
            "In-Reply-To: <parent@example.org>\r\n"
        ),
    )
    fake = FakeIMAP({"INBOX": {41: FakeMessage(raw)}})
    conn, patcher = _fake_inbox_connector(tmp_path, fake)

    with patcher:
        (doc,) = list(conn.sync())

    assert doc.participants == [
        "alice@example.org",
        "bob@example.org",
        "user@example.org",
        "carol@example.org",
    ]
    assert doc.participants_raw[0] == "Alice Example <Alice@Example.org>"
    assert doc.thread_id == "<root@example.org>"
    # ``-0000`` means "zone unknown": read as UTC, and always aware.
    assert doc.timestamp == datetime(2026, 1, 5, 9, 30, tzinfo=UTC)
    assert doc.source_id == "<m1@example.org>"


def test_sync_timestamp_without_date_is_aware(tmp_path: Path) -> None:
    raw = b"From: a@example.org\r\nSubject: no date\r\n\r\nbody"
    fake = FakeIMAP({"INBOX": {41: FakeMessage(raw)}})
    conn, patcher = _fake_inbox_connector(tmp_path, fake)
    with patcher:
        (doc,) = list(conn.sync())
    assert doc.timestamp.tzinfo is not None


def test_sync_decodes_the_declared_charset_and_converts_html(tmp_path: Path) -> None:
    """Regression: Latin-1 bodies were decoded as UTF-8 (mojibake), and
    HTML-only mail was indexed as raw markup."""
    latin1 = (
        b"From: a@example.org\r\nSubject: s\r\nMessage-ID: <l1@x>\r\n"
        b'Content-Type: text/plain; charset="iso-8859-1"\r\n\r\n'
        b"Gr\xfc\xdfe aus M\xfcnchen"
    )
    html_only = (
        b"From: a@example.org\r\nSubject: s\r\nMessage-ID: <h1@x>\r\n"
        b"Content-Type: text/html; charset=utf-8\r\n\r\n"
        b"<html><head><style>p{color:red}</style></head>"
        b"<body><p>Hello <b>there</b></p></body></html>"
    )
    fake = FakeIMAP({"INBOX": {1: FakeMessage(latin1), 2: FakeMessage(html_only)}})
    conn, patcher = _fake_inbox_connector(tmp_path, fake)

    with patcher:
        docs = {doc.doc_id: doc for doc in conn.sync()}

    assert docs["imap:<l1@x>"].content == "Grüße aus München"
    html_text = docs["imap:<h1@x>"].content
    assert "Hello" in html_text and "there" in html_text
    assert "<" not in html_text and "color" not in html_text


def test_text_attachment_is_not_taken_for_the_body() -> None:
    from email.message import EmailMessage

    from alp.connectors.gmail_imap import extract_text_body

    msg = EmailMessage()
    msg.set_content("The real body")
    msg.add_attachment(b"notes", maintype="text", subtype="plain", filename="a.txt")
    reordered = EmailMessage()
    reordered.make_mixed()
    for part in reversed(list(msg.iter_parts())):
        reordered.attach(part)

    assert extract_text_body(reordered) == "The real body\n"


# ---------------------------------------------------------------------------
# One broken message, or a refused one, and the rest of the mailbox
# ---------------------------------------------------------------------------


def _nested(depth: int) -> bytes:
    """A message whose multiparts are nested *depth* levels deep."""
    head = b"From: a@example.org\r\nSubject: nested\r\nMessage-ID: <bad@x>\r\n"
    opened = b"".join(
        b'Content-Type: multipart/mixed; boundary="b%d"\r\n\r\n--b%d\r\n' % (n, n)
        for n in range(depth)
    )
    return head + opened + b"Content-Type: text/plain\r\n\r\nhi\r\n"


def _mail(**headers: str) -> bytes:
    return message_bytes(message_id="<bad@x>", **headers)


def _charset(value: str) -> bytes:
    return _mail(subject="Kept", extra_headers=f"Content-Type: text/plain; {value}\r\n")


@pytest.mark.parametrize(
    ("raw", "title"),
    [
        (_mail(subject="=?utf-8?b?a?="), "=?utf-8?b?a?="),
        (_mail(subject="=?idna?q?Kept?="), "Kept"),
        (_mail(subject="=?undefined?q?Kept?="), "Kept"),
        (_mail(subject="=?a\0b?q?Kept?="), "Kept"),
        (_mail(subject="Kept =?utf-7?q?+2AA-?="), "Kept \ufffd"),
        (_mail(subject="Kept", sender="=?utf-7?q?+2AA-?= <a@example.org>"), "Kept"),
        (_mail(subject="Kept", sender="=?utf-8?b?a?= <a@example.org>"), "Kept"),
        (_charset("charset=idna"), "Kept"),
        (_charset("charset=undefined"), "Kept"),
        (_charset('charset="a\0b"'), "Kept"),
        (_charset("charset*=a\0b''utf-8"), "Kept"),
        (_mail(subject="Kept", date="Fri, 31 Dec 9999 23:59:59 -0100"), "Kept"),
    ],
    ids=[
        "subject-broken-base64",
        "subject-idna",
        "subject-undefined",
        "subject-charset-with-nul",
        "subject-lone-surrogate",
        "sender-lone-surrogate",
        "sender-broken-base64",
        "body-idna",
        "body-undefined",
        "body-charset-with-nul",
        "body-rfc2231-charset-with-nul",
        "date-past-year-9999",
    ],
)
def test_a_malformed_message_does_not_stop_the_mailbox(
    tmp_path: Path, index, raw: bytes, title: str
) -> None:
    """Regression: one such message, which anyone can send, failed every sync
    at the same place, so nothing older than it was ever indexed."""
    fake = FakeIMAP(
        {
            "INBOX": {
                1: FakeMessage(message_bytes(subject="Older", message_id="<1@x>")),
                2: FakeMessage(raw),
                3: FakeMessage(message_bytes(subject="Newer", message_id="<3@x>")),
            }
        }
    )
    conn, patcher = _fake_inbox_connector(tmp_path, fake)
    with patcher:
        index.sync(conn)

    assert index.titles() == sorted(["Newer", "Older", title])
    assert index.checkpoint("imap")["last_sync"] is not None


def test_a_message_nested_too_deeply_is_skipped(tmp_path: Path, index, caplog) -> None:
    fake = FakeIMAP(
        {
            "INBOX": {
                1: FakeMessage(message_bytes(subject="Older", message_id="<1@x>")),
                2: FakeMessage(_nested(3000)),
            }
        }
    )
    conn, patcher = _fake_inbox_connector(tmp_path, fake)
    with patcher:
        index.sync(conn)

    assert index.titles() == ["Older"]
    assert "nested too deeply" in caplog.text


class _RefusingIMAP(FakeIMAP):
    """Answers every message FETCH after the first with *refusal*."""

    def __init__(self, mailboxes: Any, refusal: Any) -> None:
        super().__init__(mailboxes)
        self.refusal = refusal

    def _uid_fetch(self, uid_set: object, items: str):
        if items == "(RFC822)" and len(self.sent("FETCH")) > 1:
            if isinstance(self.refusal, Exception):
                raise self.refusal
            return self.refusal
        return super()._uid_fetch(uid_set, items)


@pytest.mark.parametrize(
    "refusal",
    [
        ("NO", [b"[ALERT] Account exceeded command or bandwidth limits."]),
        # imaplib raises for a BAD response itself.
        IMAP4.error("UID command error: BAD [b'Account exceeded limits.']"),
    ],
    ids=["NO", "BAD"],
)
def test_a_refused_fetch_fails_the_sync_and_the_next_one_reads_the_rest(
    tmp_path: Path, index, refusal: Any
) -> None:
    """Regression: a refused FETCH was skipped like a deleted message. The sync
    counted as complete, and the next one started after the unread mail."""
    inbox = {
        uid: FakeMessage(message_bytes(subject=f"Mail {uid}", message_id=f"<{uid}@x>"))
        for uid in range(1, 5)
    }
    conn, patcher = _fake_inbox_connector(
        tmp_path, _RefusingIMAP({"INBOX": inbox}, refusal)
    )
    with patcher, pytest.raises(IMAP4.error, match="exceeded"):
        index.sync(conn)
    assert index.checkpoint("imap")["last_sync"] is None

    conn, patcher = _fake_inbox_connector(tmp_path, FakeIMAP({"INBOX": inbox}))
    with patcher:
        index.sync(conn)
    assert index.titles() == ["Mail 1", "Mail 2", "Mail 3", "Mail 4"]


def test_a_message_deleted_since_the_search_is_skipped(tmp_path: Path) -> None:
    """The server answers OK without a message; that is not a failure."""
    fake = FakeIMAP({"INBOX": {1: FakeMessage(message_bytes(message_id="<1@x>"))}})
    fake.search_results = [[1, 2]]
    conn, patcher = _fake_inbox_connector(tmp_path, fake)
    with patcher:
        docs = list(conn.sync())

    assert [doc.doc_id for doc in docs] == ["imap:<1@x>"]


# ---------------------------------------------------------------------------
# Protocol helpers
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "encoded"),
    [
        ("INBOX", "INBOX"),
        ("Tom & Jerry", "Tom &- Jerry"),
        ("Ärger", "&AMQ-rger"),
        ("日本語", "&ZeVnLIqe-"),
        ("[Gmail]/Alle Nachrichten", "[Gmail]/Alle Nachrichten"),
    ],
)
def test_modified_utf7_mailbox_names_round_trip(name: str, encoded: str) -> None:
    from alp.connectors.gmail_imap import _imap_utf7_decode, _imap_utf7_encode

    assert _imap_utf7_encode(name) == encoded
    assert _imap_utf7_decode(encoded) == name


def test_uid_sets_are_compressed() -> None:
    from alp.connectors.gmail_imap import _uid_set

    assert _uid_set([9, 3, 4, 5, 9, 11]) == "3:5,9,11"


# ---------------------------------------------------------------------------
# Agent tools
# ---------------------------------------------------------------------------


def _tools(conn: IMAPConnector) -> dict[str, Any]:
    return {tool.spec.name: tool for tool in conn.agent_tools()}


def _tool_connector(tmp_path: Path, fake: FakeIMAP) -> tuple[dict[str, Any], MagicMock]:
    conn = IMAPConnector(credentials_path=write_credentials(tmp_path / "imap.json"))
    patcher = patch.object(conn, "_make_imap_client", return_value=fake)
    return _tools(conn), patcher


def _mailbox() -> dict[int, FakeMessage]:
    return {
        10: FakeMessage(message_bytes(subject="Old", message_id="<a@x>"), {"\\Seen"}),
        11: FakeMessage(message_bytes(subject="Invoice", message_id="<b@x>")),
        12: FakeMessage(
            message_bytes(
                subject="=?utf-8?q?R=C3=A9sum=C3=A9?=",
                date="Tue, 06 Jan 2026 08:00:00 +0000",
                message_id="<c@x>",
            ),
            {"\\Seen", "\\Flagged"},
        ),
    }


def test_agent_tools_make_no_network_call(tmp_path: Path) -> None:
    conn = IMAPConnector(credentials_path=write_credentials(tmp_path / "imap.json"))
    with patch.object(
        conn, "_make_imap_client", side_effect=AssertionError("no network")
    ):
        assert len(conn.agent_tools()) == 7


def test_list_mailboxes_decodes_names_and_attributes(tmp_path: Path) -> None:
    fake = FakeIMAP(
        list_lines=[
            b'(\\HasNoChildren) "/" "INBOX"',
            b'(\\HasNoChildren \\Archive) "/" "Archive"',
            b'(\\Noselect \\HasChildren) "/" "&AMQ-rger"',
            (b'(\\HasNoChildren \\Trash) "/" {7}', b"Deleted"),
            b"",
        ]
    )
    tools, patcher = _tool_connector(tmp_path, fake)

    with patcher:
        result = tools["imap_list_mailboxes"].execute()

    assert result.success, result.content
    mailboxes = json.loads(result.content)["mailboxes"]
    assert [box["name"] for box in mailboxes] == [
        "INBOX",
        "Archive",
        "Ärger",
        "Deleted",
    ]
    assert mailboxes[1]["attributes"] == ["\\HasNoChildren", "\\Archive"]
    assert mailboxes[2]["selectable"] is False
    assert fake.logged_out


def test_search_builds_criteria_and_returns_newest_first(tmp_path: Path) -> None:
    fake = FakeIMAP({"INBOX": _mailbox()})
    tools, patcher = _tool_connector(tmp_path, fake)

    with patcher:
        result = tools["imap_search"].execute(
            **{
                "from": "alice@example.org",
                "subject": 'Invoice "Q1"',
                "since": "2026-01-05",
                "unread_only": True,
                "limit": 2,
            }
        )

    assert result.success, result.content
    payload = json.loads(result.content)
    assert fake.selects() == [('"INBOX"', True)]
    assert fake.sent("SEARCH") == [
        (
            "FROM",
            '"alice@example.org"',
            "SUBJECT",
            '"Invoice \\"Q1\\""',
            "SINCE",
            "5-Jan-2026",
            "UNSEEN",
        )
    ]
    # Headers only, without setting \Seen.
    assert fake.sent("FETCH") == [
        (
            "11:12",
            "(UID FLAGS BODY.PEEK[HEADER.FIELDS (FROM TO CC SUBJECT DATE MESSAGE-ID)])",
        )
    ]
    assert payload["uidvalidity"] == "777"
    assert payload["total_matches"] == 3
    assert [m["uid"] for m in payload["messages"]] == [12, 11]
    newest = payload["messages"][0]
    assert newest["subject"] == "Résumé"
    assert newest["date"] == "2026-01-06T08:00:00+00:00"
    assert (newest["unread"], newest["flagged"]) == (False, True)
    assert payload["messages"][1]["unread"] is True
    assert fake.logged_out


def test_search_reads_flags_sent_after_the_literal(tmp_path: Path) -> None:
    fake = FakeIMAP({"INBOX": _mailbox()}, flags_after_literal=True)
    tools, patcher = _tool_connector(tmp_path, fake)
    with patcher:
        result = tools["imap_search"].execute()
    messages = json.loads(result.content)["messages"]
    assert [(m["uid"], m["flagged"]) for m in messages] == [
        (12, True),
        (11, False),
        (10, False),
    ]


def test_search_sends_non_ascii_terms_as_utf8_literals(tmp_path: Path) -> None:
    fake = FakeIMAP({"INBOX": _mailbox()})
    fake.search_results = [[10, 11, 12], [11, 12]]
    tools, patcher = _tool_connector(tmp_path, fake)

    with patcher:
        result = tools["imap_search"].execute(
            query="Grüße", subject="Café", to="bob@example.org"
        )

    assert result.success, result.content
    assert fake.sent("SEARCH") == [
        ("CHARSET", "UTF-8", "TO", '"bob@example.org"', "TEXT"),
        ("CHARSET", "UTF-8", "TO", '"bob@example.org"', "SUBJECT"),
    ]
    assert fake.literals == ["Grüße".encode(), "Café".encode()]
    assert json.loads(result.content)["total_matches"] == 2


@pytest.mark.parametrize(
    ("params", "message"),
    [
        ({"since": "last week"}, "'since' must be a date"),
        ({"mailbox": "INBOX\r\nA1 LOGOUT"}, "control characters"),
        ({"subject": "x\ny"}, "control characters"),
        ({"limit": "many"}, "'limit' must be an integer"),
        ({"unread_only": "yes"}, "'unread_only' must be true or false"),
    ],
)
def test_search_rejects_bad_arguments_before_connecting(
    tmp_path: Path, params: dict, message: str
) -> None:
    fake = FakeIMAP()
    tools, patcher = _tool_connector(tmp_path, fake)
    with patcher as make_client:
        result = tools["imap_search"].execute(**params)
    assert result.success is False
    assert message in result.content
    make_client.assert_not_called()


def test_search_unknown_mailbox_points_to_the_list_tool(tmp_path: Path) -> None:
    fake = FakeIMAP()
    tools, patcher = _tool_connector(tmp_path, fake)
    with patcher:
        result = tools["imap_search"].execute(mailbox="Nope")
    assert result.success is False
    assert "Mailbox 'Nope' could not be opened" in result.content
    assert "imap_list_mailboxes" in result.content
    assert fake.logged_out


def test_read_message_returns_text_without_marking_it_read(tmp_path: Path) -> None:
    raw = (
        b"From: Alice <alice@example.org>\r\nTo: user@example.org\r\n"
        b"Subject: Report\r\nDate: Mon, 05 Jan 2026 09:30:00 +0000\r\n"
        b"Message-ID: <r@x>\r\nMIME-Version: 1.0\r\n"
        b'Content-Type: multipart/mixed; boundary="b"\r\n\r\n'
        b"--b\r\nContent-Type: text/html; charset=utf-8\r\n\r\n"
        b"<p>Quarterly <i>numbers</i></p>\r\n"
        b"--b\r\nContent-Type: application/pdf\r\n"
        b'Content-Disposition: attachment; filename="q1.pdf"\r\n\r\n'
        b"%PDF\r\n--b--\r\n"
    )
    fake = FakeIMAP({"Work": {5: FakeMessage(raw)}})
    tools, patcher = _tool_connector(tmp_path, fake)

    with patcher:
        result = tools["imap_read_message"].execute(uid=5, mailbox="Work")

    assert result.success, result.content
    message = json.loads(result.content)
    assert fake.selects() == [('"Work"', True)]
    assert fake.sent("FETCH") == [("5", "(UID FLAGS BODY.PEEK[])")]
    assert message["subject"] == "Report"
    assert "Quarterly" in message["body"] and "<p>" not in message["body"]
    assert message["attachments"] == [
        {"filename": "q1.pdf", "content_type": "application/pdf"}
    ]
    assert message["unread"] is True
    assert "\\Seen" not in fake.mailboxes["Work"][5].flags


def test_read_message_truncates_long_bodies(tmp_path: Path) -> None:
    fake = FakeIMAP({"INBOX": {5: FakeMessage(message_bytes(body="x" * 5000))}})
    tools, patcher = _tool_connector(tmp_path, fake)
    with patcher:
        result = tools["imap_read_message"].execute(uid="5", max_chars=300)
    message = json.loads(result.content)
    assert message["truncated"] is True
    assert len(message["body"]) == 301


def test_read_message_reports_a_missing_uid(tmp_path: Path) -> None:
    fake = FakeIMAP()
    tools, patcher = _tool_connector(tmp_path, fake)
    with patcher:
        missing = tools["imap_read_message"].execute(uid=99)
        invalid = tools["imap_read_message"].execute(uid=-1)
    assert missing.success is False
    assert "No message with UID 99" in missing.content
    assert invalid.success is False
    assert "positive integers" in invalid.content


@pytest.mark.parametrize(
    ("tool", "params", "operation", "flag"),
    [
        ("imap_mark_read", {}, "+FLAGS.SILENT", "(\\Seen)"),
        ("imap_mark_read", {"read": False}, "-FLAGS.SILENT", "(\\Seen)"),
        ("imap_flag", {}, "+FLAGS.SILENT", "(\\Flagged)"),
        ("imap_flag", {"flagged": False}, "-FLAGS.SILENT", "(\\Flagged)"),
    ],
)
def test_flag_tools_store_on_a_writable_mailbox(
    tmp_path: Path, tool: str, params: dict, operation: str, flag: str
) -> None:
    fake = FakeIMAP({"INBOX": _mailbox()})
    tools, patcher = _tool_connector(tmp_path, fake)

    with patcher:
        result = tools[tool].execute(uids=[11, 12, 10], uidvalidity="777", **params)

    assert result.success, result.content
    assert tools[tool].spec.metadata["writes"] is True
    assert fake.selects() == [('"INBOX"', False)]
    assert fake.sent("STORE") == [("10:12", operation, flag)]


def test_writes_refuse_uids_from_a_replaced_mailbox(tmp_path: Path) -> None:
    fake = FakeIMAP({"INBOX": _mailbox()}, uidvalidity=900)
    tools, patcher = _tool_connector(tmp_path, fake)
    with patcher:
        result = tools["imap_mark_read"].execute(uids=[11], uidvalidity="777")
    assert result.success is False
    assert "replaced since the search" in result.content
    assert fake.sent("STORE") == []


@pytest.mark.parametrize(
    "uids",
    [[], "eleven", [True], list(range(1, 102)), [0], [2**32]],
)
def test_writes_validate_uids(tmp_path: Path, uids: object) -> None:
    fake = FakeIMAP({"INBOX": _mailbox()})
    tools, patcher = _tool_connector(tmp_path, fake)
    with patcher as make_client:
        result = tools["imap_flag"].execute(uids=uids)
    assert result.success is False
    make_client.assert_not_called()


def test_move_uses_move_when_the_server_has_it(tmp_path: Path) -> None:
    fake = FakeIMAP({"INBOX": _mailbox(), "Trash": {}})
    tools, patcher = _tool_connector(tmp_path, fake)

    with patcher:
        result = tools["imap_move"].execute(uids=[11], destination="Trash")

    assert result.success, result.content
    assert fake.sent("MOVE") == [("11", '"Trash"')]
    assert sorted(fake.mailboxes["INBOX"]) == [10, 12]
    assert len(fake.mailboxes["Trash"]) == 1


def test_move_without_move_copies_and_expunges_only_those_uids(
    tmp_path: Path,
) -> None:
    fake = FakeIMAP(
        # The server knows mailbox names in modified UTF-7.
        {"INBOX": _mailbox(), "&AMQ-rger": {}},
        capabilities=b"IMAP4rev1 UIDPLUS",
    )
    # Someone else marked 10 deleted; a plain EXPUNGE would remove it too.
    fake.mailboxes["INBOX"][10].flags.add("\\Deleted")
    tools, patcher = _tool_connector(tmp_path, fake)

    with patcher:
        result = tools["imap_move"].execute(uids=[11, 12], destination="Ärger")

    assert result.success, result.content
    assert fake.sent("COPY") == [("11:12", '"&AMQ-rger"')]
    assert fake.sent("STORE") == [("11:12", "+FLAGS.SILENT", "(\\Deleted)")]
    assert fake.sent("EXPUNGE") == [("11:12",)]
    assert sorted(fake.mailboxes["INBOX"]) == [10]
    assert len(fake.mailboxes["&AMQ-rger"]) == 2


def test_move_is_refused_without_move_or_uidplus(tmp_path: Path) -> None:
    fake = FakeIMAP({"INBOX": _mailbox(), "Trash": {}}, capabilities=b"IMAP4rev1")
    tools, patcher = _tool_connector(tmp_path, fake)
    with patcher:
        result = tools["imap_move"].execute(uids=[11], destination="Trash")
    assert result.success is False
    assert "neither MOVE nor UIDPLUS" in result.content
    assert fake.sent("COPY") == fake.sent("STORE") == []


def test_move_reports_a_missing_destination(tmp_path: Path) -> None:
    fake = FakeIMAP({"INBOX": _mailbox()})
    tools, patcher = _tool_connector(tmp_path, fake)
    with patcher:
        missing = tools["imap_move"].execute(uids=[11], destination="Nowhere")
        same = tools["imap_move"].execute(uids=[11], destination="inbox")
    assert missing.success is False
    assert "TRYCREATE" in missing.content
    assert same.success is False
    assert "is the mailbox they are in" in same.content


def test_archive_moves_to_the_archive_mailbox(tmp_path: Path) -> None:
    fake = FakeIMAP(
        {"INBOX": _mailbox(), "Archives": {}},
        list_lines=[
            b'(\\HasNoChildren) "/" "INBOX"',
            b'(\\HasNoChildren \\Archive) "/" "Archives"',
        ],
    )
    tools, patcher = _tool_connector(tmp_path, fake)

    with patcher:
        result = tools["imap_archive"].execute(uids=[12])

    assert result.success, result.content
    assert json.loads(result.content) == {
        "archived": [12],
        "from": "INBOX",
        "to": "Archives",
    }
    assert fake.sent("MOVE") == [("12", '"Archives"')]


def test_archive_without_an_archive_mailbox_points_to_move(tmp_path: Path) -> None:
    fake = FakeIMAP({"INBOX": _mailbox()})
    tools, patcher = _tool_connector(tmp_path, fake)
    with patcher:
        result = tools["imap_archive"].execute(uids=[12])
    assert result.success is False
    assert "No mailbox is marked \\Archive" in result.content
    assert "imap_move" in result.content
    assert fake.sent("MOVE") == []


def test_refused_sign_in_asks_to_reconnect(tmp_path: Path) -> None:
    fake = FakeIMAP(login_error=IMAP4.error("AUTHENTICATIONFAILED"))
    tools, patcher = _tool_connector(tmp_path, fake)
    with patcher:
        result = tools["imap_search"].execute()
    assert result.success is False
    assert "rejected the sign-in" in result.content
    assert "Disconnect Email (IMAP) and connect it again." in result.content
    assert "app-password" not in result.content
    assert fake.logged_out


def test_tools_keep_the_private_host_check(tmp_path: Path) -> None:
    """A saved host that now resolves to a private address is refused."""
    conn = IMAPConnector(
        credentials_path=write_credentials(
            tmp_path / "imap.json", host="mail.example.org"
        )
    )
    tools = _tools(conn)
    with (
        patch(
            "alp.connectors.imap.socket.getaddrinfo",
            return_value=[
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.5", 993))
            ],
        ),
        patch("alp.connectors.imap._PinnedIMAP4SSL") as pinned,
    ):
        result = tools["imap_list_mailboxes"].execute()
    assert result.success is False
    assert "non-public" in result.content
    pinned.assert_not_called()


@pytest.mark.parametrize("host", ["outlook.office365.com", "IMAP-MAIL.outlook.com."])
def test_microsoft_imap_hosts_are_refused_before_connecting(
    tmp_path: Path, host: str
) -> None:
    """Regression (known gap): an entered Microsoft host was tried, though it
    refuses every password sign-in."""
    conn = IMAPConnector(credentials_path=str(tmp_path / "imap.json"))
    with (
        patch.object(conn, "_make_imap_client") as make_client,
        pytest.raises(ValueError, match="Connect the Outlook connector instead"),
    ):
        conn.connect_with_credentials("me@company.example", "pw", imap_host=host)
    make_client.assert_not_called()


@pytest.mark.parametrize(
    "address", ["user@outlook.example.com", "user@live.example", "user@mylive.com"]
)
def test_lookalike_domains_still_get_a_host(address: str) -> None:
    domain = address.split("@")[1]
    assert resolve_imap_host(address) == f"imap.{domain}"

"""Tests for the GmailChannel adapter."""

from __future__ import annotations

import base64
import os
import sys
from unittest.mock import MagicMock, patch

import pytest

from alp.channels._stubs import ChannelStatus
from alp.channels.gmail import GmailChannel
from alp.core.events import EventBus, EventType
from alp.core.registry import ChannelRegistry
from tests.channels.channel_test_helpers import make_common_channel_tests


@pytest.fixture(autouse=True)
def _register_gmail():
    """Re-register after any registry clear."""
    if not ChannelRegistry.contains("gmail"):
        ChannelRegistry.register_value("gmail", GmailChannel)


TestCommonChannel = make_common_channel_tests(GmailChannel, "gmail")
# Gmail overrides list_channels() to return ["inbox"], so remove the
# generic assertion and keep the channel-specific TestListChannels below.
del TestCommonChannel.test_list_channels


class TestNoCredentials:
    def test_gmail_no_credentials_status(self):
        ch = GmailChannel()
        ch.connect()
        assert ch.status() in (ChannelStatus.ERROR, ChannelStatus.DISCONNECTED)

    def test_gmail_send_no_credentials_returns_false(self):
        ch = GmailChannel()
        result = ch.send("recipient@example.com", "Hello!")
        assert result is False


class TestSend:
    def test_gmail_send_constructs_mime(self):
        ch = GmailChannel()
        mock_service = MagicMock()
        ch._service = mock_service
        ch._status = ChannelStatus.CONNECTED

        result = ch.send("recipient@example.com", "Hello Gmail!")
        assert result is True

        # Verify send was called
        mock_service.users().messages().send.assert_called_once()
        call_kwargs = mock_service.users().messages().send.call_args[1]
        assert call_kwargs["userId"] == "me"

        # Verify the body contains base64-encoded MIME message
        body = call_kwargs["body"]
        assert "raw" in body
        decoded = base64.urlsafe_b64decode(body["raw"]).decode("utf-8")
        assert "recipient@example.com" in decoded
        assert "Hello Gmail!" in decoded

    def test_gmail_send_with_thread_id(self):
        ch = GmailChannel()
        mock_service = MagicMock()
        ch._service = mock_service
        ch._status = ChannelStatus.CONNECTED

        result = ch.send(
            "recipient@example.com",
            "Thread reply",
            conversation_id="thread-abc123",
        )
        assert result is True

        call_kwargs = mock_service.users().messages().send.call_args[1]
        body = call_kwargs["body"]
        assert body["threadId"] == "thread-abc123"

    def test_gmail_send_with_subject_metadata(self):
        ch = GmailChannel()
        mock_service = MagicMock()
        ch._service = mock_service
        ch._status = ChannelStatus.CONNECTED

        result = ch.send(
            "recipient@example.com",
            "Body text",
            metadata={"subject": "Custom Subject"},
        )
        assert result is True

        call_kwargs = mock_service.users().messages().send.call_args[1]
        decoded = base64.urlsafe_b64decode(
            call_kwargs["body"]["raw"],
        ).decode("utf-8")
        assert "Custom Subject" in decoded

    def test_gmail_send_exception_returns_false(self):
        ch = GmailChannel()
        mock_service = MagicMock()
        mock_service.users().messages().send().execute.side_effect = RuntimeError(
            "API error"
        )
        ch._service = mock_service
        ch._status = ChannelStatus.CONNECTED

        result = ch.send("recipient@example.com", "Hello!")
        assert result is False


class TestListChannels:
    def test_gmail_list_channels(self):
        ch = GmailChannel()
        assert ch.list_channels() == ["inbox"]


class TestEventBus:
    def test_gmail_event_bus_integration(self):
        bus = EventBus(record_history=True)
        ch = GmailChannel(bus=bus)
        mock_service = MagicMock()
        ch._service = mock_service
        ch._status = ChannelStatus.CONNECTED

        ch.send("recipient@example.com", "Hello!")

        event_types = [e.event_type for e in bus.history]
        assert EventType.CHANNEL_MESSAGE_SENT in event_types


class TestStatus:
    def test_status_error_when_connected_but_no_service(self):
        ch = GmailChannel()
        ch._status = ChannelStatus.CONNECTED
        ch._service = None
        assert ch.status() == ChannelStatus.ERROR


class TestDisconnect:
    def test_disconnect(self):
        ch = GmailChannel()
        ch._service = MagicMock()
        ch._status = ChannelStatus.CONNECTED
        ch.disconnect()
        assert ch.status() == ChannelStatus.DISCONNECTED
        assert ch._service is None


class TestEnvVarFallback:
    def test_credentials_path_env_var(self):
        with patch.dict(os.environ, {"GMAIL_CREDENTIALS_PATH": "/tmp/creds.json"}):
            ch = GmailChannel()
            assert ch._credentials_path == "/tmp/creds.json"

    def test_token_path_env_var(self):
        with patch.dict(os.environ, {"GMAIL_TOKEN_PATH": "/tmp/token.json"}):
            ch = GmailChannel()
            assert ch._token_path == "/tmp/token.json"

    def test_constructor_overrides_env(self):
        with patch.dict(os.environ, {"GMAIL_CREDENTIALS_PATH": "/env/creds.json"}):
            ch = GmailChannel(credentials_path="/explicit/creds.json")
            assert ch._credentials_path == "/explicit/creds.json"


@pytest.mark.live_channel
class TestLive:
    def test_gmail_send_live(self):
        creds_path = os.environ.get("GMAIL_CREDENTIALS_PATH", "")
        token_path = os.environ.get("GMAIL_TOKEN_PATH", "")
        recipient = os.environ.get("GMAIL_TEST_RECIPIENT", "")

        if not creds_path and not token_path:
            pytest.skip("No Gmail credentials configured")
        if not recipient:
            pytest.skip("No GMAIL_TEST_RECIPIENT configured")

        ch = GmailChannel(
            credentials_path=creds_path,
            token_path=token_path,
        )
        ch.connect()
        if ch.status() != ChannelStatus.CONNECTED:
            pytest.skip("Gmail channel failed to connect")

        result = ch.send(
            recipient,
            "ALP Gmail channel test message",
            metadata={"subject": "ALP Test"},
        )
        assert result is True
        ch.disconnect()


class TestInbound:
    """The reply goes to the From address and threads on the Gmail thread."""

    @staticmethod
    def _service(messages: dict[str, dict]) -> MagicMock:
        service = MagicMock()
        api = service.users.return_value.messages.return_value
        api.list.return_value.execute.return_value = {
            "messages": [{"id": key} for key in messages]
        }
        api.get.side_effect = lambda **kw: MagicMock(
            execute=MagicMock(return_value=messages[kw["id"]])
        )
        return service

    @staticmethod
    def _message(frm: str, text: str, thread: str, labels: list[str]) -> dict:
        data = base64.urlsafe_b64encode(text.encode()).decode()
        return {
            "threadId": thread,
            "labelIds": labels,
            "payload": {
                "headers": [
                    {"name": "From", "value": frm},
                    {"name": "In-Reply-To", "value": "<forged@evil.example>"},
                ],
                "body": {"data": data},
            },
        }

    def _poll_once(self, ch: GmailChannel) -> None:
        ch._stop_event.wait = lambda *_: ch._stop_event.set() or True  # type: ignore[method-assign]
        ch._poll_loop()

    def test_sender_is_the_destination_and_own_mail_is_skipped(self):
        ch = GmailChannel()
        ch._service = self._service(
            {
                "m1": self._message(
                    "Friend <Friend@Example.com>", "hi", "t1", ["INBOX", "UNREAD"]
                ),
                "m2": self._message("me@example.com", "my reply", "t1", ["SENT"]),
            }
        )
        received = []
        ch.on_message(received.append)

        self._poll_once(ch)

        assert len(received) == 1
        cm = received[0]
        assert cm.conversation_id == "Friend@Example.com"
        assert cm.sender == "Friend@Example.com"
        assert cm.message_id == "t1"
        assert cm.metadata == {"gmail_message_id": "m1"}
        # Nobody answered it, so it stays unread in the owner's mailbox.
        ch._service.users.return_value.messages.return_value.modify.assert_not_called()

    def _received(self, payload: dict) -> list[str]:
        ch = GmailChannel()
        headers = [{"name": "From", "value": "friend@example.com"}]
        message = {"threadId": "t", "payload": {"headers": headers, **payload}}
        ch._service = self._service({"m1": message})
        contents: list[str] = []
        ch.on_message(lambda cm: contents.append(cm.content))
        self._poll_once(ch)
        return contents

    @staticmethod
    def _part(mime_type: str, text: str, **extra) -> dict:
        data = base64.urlsafe_b64encode(text.encode()).decode()
        return {"mimeType": mime_type, "body": {"data": data}, **extra}

    def test_the_text_of_a_mail_with_an_attachment_is_read(self):
        """Regression: only the top level was read, so the text was empty."""
        alternative = {
            "mimeType": "multipart/alternative",
            "parts": [
                self._part("text/plain", "See the report"),
                self._part("text/html", "<p>See the report</p>"),
            ],
        }
        report = self._part("text/plain", "1;2;3", filename="report.csv")
        for parts in ([alternative, report], [report, alternative]):
            payload = {"mimeType": "multipart/mixed", "parts": parts}
            assert self._received(payload) == ["See the report"]

    def test_html_only_mail_is_read_as_text(self):
        part = self._part("text/html", "<p>Can you call <b>Ada</b>?</p>")
        assert self._received(part) == ["Can you call Ada?"]

    def test_mail_without_text_is_not_answered(self):
        photo = {"mimeType": "image/png", "filename": "a.png", "body": {"size": 9}}
        payload = {"mimeType": "multipart/mixed", "parts": [photo]}
        assert self._received(payload) == []

    def test_only_an_answered_message_is_marked_as_read(self):
        """Regression: every unread message in the mailbox was marked as read."""
        ch = GmailChannel()
        ch._service = self._service(
            {
                "m1": self._message("stranger@evil.example", "hi", "t1", ["UNREAD"]),
                "m2": self._message("friend@example.com", "hi", "t2", ["UNREAD"]),
            }
        )
        received = []

        def handler(cm) -> None:
            received.append(cm.sender)
            if cm.sender == "friend@example.com":
                ch.send(cm.conversation_id, "answer", conversation_id=cm.message_id)

        ch.on_message(handler)
        polls = iter([False, True])
        ch._stop_event.wait = lambda *_: next(polls) and ch._stop_event.set()  # type: ignore[method-assign]
        ch._poll_loop()

        # Two polls: the message left unread is not handled a second time.
        assert received == ["stranger@evil.example", "friend@example.com"]
        modify = ch._service.users.return_value.messages.return_value.modify
        assert {c.kwargs["id"] for c in modify.call_args_list} == {"m2"}


class TestSavedToken:
    @pytest.mark.skipif(os.name == "nt", reason="POSIX permissions")
    @pytest.mark.parametrize("existing_mode", [None, 0o644])
    def test_the_token_is_readable_by_its_owner_only(self, tmp_path, existing_mode):
        """Regression: the refresh token was saved world-readable."""
        from alp.channels.gmail import _save_token

        tmp_path.chmod(0o755)
        path = tmp_path / "token.json"
        if existing_mode is not None:
            path.write_text("a much longer old token")
            path.chmod(existing_mode)

        _save_token(str(path), '{"refresh_token": "r"}')

        assert path.read_text() == '{"refresh_token": "r"}'
        assert path.stat().st_mode & 0o777 == 0o600
        # The user's own directory is left as it is.
        assert tmp_path.stat().st_mode & 0o777 == 0o755

    def test_signing_in_saves_the_token(self, tmp_path):
        credentials = tmp_path / "credentials.json"
        credentials.write_text("{}")
        token = tmp_path / "token.json"
        flow = MagicMock()
        installed = flow.InstalledAppFlow.from_client_secrets_file.return_value
        installed.run_local_server.return_value.to_json.return_value = '{"t": 1}'
        ch = GmailChannel(str(credentials), token_path=str(token))
        ch._poll_loop = lambda: None  # type: ignore[method-assign]
        with patch.dict(
            sys.modules,
            {
                "google": MagicMock(),
                "google.oauth2": MagicMock(),
                "google.oauth2.credentials": MagicMock(),
                "google_auth_oauthlib": MagicMock(),
                "google_auth_oauthlib.flow": flow,
                "googleapiclient": MagicMock(),
                "googleapiclient.discovery": MagicMock(),
            },
        ):
            ch.connect()
        ch.disconnect()
        assert token.read_text() == '{"t": 1}'
        if os.name != "nt":
            assert token.stat().st_mode & 0o777 == 0o600

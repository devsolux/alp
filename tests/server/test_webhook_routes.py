"""Tests for webhook routes."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
from unittest.mock import MagicMock, patch

import pytest

pytest.importorskip("fastapi", reason="alp[server] not installed")

from fastapi import FastAPI
from fastapi.testclient import TestClient

from alp.server.webhook_routes import create_webhook_router


@pytest.fixture
def mock_bridge():
    bridge = MagicMock()
    bridge.handle_incoming.return_value = "Got it!"
    return bridge


class TestTwilioWebhook:
    @pytest.fixture
    def twilio_app(self, mock_bridge):
        app = FastAPI()
        router = create_webhook_router(
            bridge=mock_bridge,
            twilio_auth_token="test_token",
        )
        app.include_router(router)
        return app

    @pytest.fixture
    def twilio_client(self, twilio_app):
        return TestClient(twilio_app)

    def test_valid_twilio_webhook(self, twilio_client, mock_bridge):
        with patch(
            "alp.server.webhook_routes._validate_twilio_signature",
            return_value=True,
        ):
            resp = twilio_client.post(
                "/webhooks/twilio",
                data={
                    "From": "+15551234567",
                    "Body": "hello alp",
                    "MessageSid": "SM123",
                },
            )
        assert resp.status_code == 200
        assert "<Response>" in resp.text  # TwiML

    def test_invalid_signature_rejected(self, twilio_client):
        with patch(
            "alp.server.webhook_routes._validate_twilio_signature",
            return_value=False,
        ):
            resp = twilio_client.post(
                "/webhooks/twilio",
                data={
                    "From": "+15551234567",
                    "Body": "hello",
                    "MessageSid": "SM123",
                },
            )
        assert resp.status_code == 403


class TestBlueBubblesWebhook:
    @pytest.fixture
    def bb_app(self, mock_bridge):
        app = FastAPI()
        router = create_webhook_router(
            bridge=mock_bridge,
            bluebubbles_password="bb_secret",
        )
        app.include_router(router)
        return app

    @pytest.fixture
    def bb_client(self, bb_app):
        return TestClient(bb_app)

    def test_valid_bluebubbles_webhook(self, bb_client, mock_bridge):
        resp = bb_client.post(
            "/webhooks/bluebubbles",
            json={
                "type": "new-message",
                "data": {
                    "handle": {"address": "user@icloud.com"},
                    "text": "hello from imessage",
                    "guid": "msg-123",
                },
            },
            headers={"Authorization": "bb_secret"},
        )
        assert resp.status_code == 200

    def test_wrong_password_rejected(self, bb_client):
        resp = bb_client.post(
            "/webhooks/bluebubbles",
            json={"type": "new-message", "data": {}},
            headers={"Authorization": "wrong_password"},
        )
        assert resp.status_code == 403


class TestWhatsAppWebhook:
    @pytest.fixture
    def wa_app(self, mock_bridge):
        app = FastAPI()
        router = create_webhook_router(
            bridge=mock_bridge,
            whatsapp_verify_token="wa_verify_123",
            whatsapp_app_secret="wa_secret",
        )
        app.include_router(router)
        return app

    @pytest.fixture
    def wa_client(self, wa_app):
        return TestClient(wa_app)

    def test_verification_challenge(self, wa_client):
        resp = wa_client.get(
            "/webhooks/whatsapp",
            params={
                "hub.mode": "subscribe",
                "hub.verify_token": "wa_verify_123",
                "hub.challenge": "challenge_string_42",
            },
        )
        assert resp.status_code == 200
        assert resp.text == "challenge_string_42"

    def test_verification_wrong_token(self, wa_client):
        resp = wa_client.get(
            "/webhooks/whatsapp",
            params={
                "hub.mode": "subscribe",
                "hub.verify_token": "wrong_token",
                "hub.challenge": "challenge_string_42",
            },
        )
        assert resp.status_code == 403

    def test_invalid_signature_rejected(self, wa_client):
        payload = {
            "entry": [
                {
                    "changes": [
                        {
                            "value": {
                                "messages": [
                                    {
                                        "from": "123",
                                        "text": {"body": "hi"},
                                        "id": "x",
                                        "type": "text",
                                    }
                                ]
                            }
                        }
                    ]
                }
            ]
        }
        body_bytes = json.dumps(payload).encode()
        resp = wa_client.post(
            "/webhooks/whatsapp",
            content=body_bytes,
            headers={
                "Content-Type": "application/json",
                "X-Hub-Signature-256": "sha256=invalid",
            },
        )
        assert resp.status_code == 403

    def test_valid_message_webhook(self, wa_client, mock_bridge):
        payload = {
            "entry": [
                {
                    "changes": [
                        {
                            "value": {
                                "messages": [
                                    {
                                        "from": "15551234567",
                                        "text": {"body": "hello wa"},
                                        "id": "wamid.abc123",
                                        "type": "text",
                                    }
                                ]
                            }
                        }
                    ]
                }
            ]
        }
        body_bytes = json.dumps(payload).encode()
        sig = hmac.new(b"wa_secret", body_bytes, hashlib.sha256).hexdigest()
        resp = wa_client.post(
            "/webhooks/whatsapp",
            content=body_bytes,
            headers={
                "Content-Type": "application/json",
                "X-Hub-Signature-256": f"sha256={sig}",
            },
        )
        assert resp.status_code == 200


class TestWebhooksFailClosed:
    """When a channel's secret/token is unset, webhooks must reject (403)."""

    def _client(self, mock_bridge, **kwargs):
        app = FastAPI()
        app.include_router(create_webhook_router(bridge=mock_bridge, **kwargs))
        return TestClient(app)

    def test_twilio_without_token_rejected(self, mock_bridge):
        c = self._client(mock_bridge)  # no twilio_auth_token
        resp = c.post(
            "/webhooks/twilio",
            data={"From": "+15551234567", "Body": "hi", "MessageSid": "SM1"},
        )
        assert resp.status_code == 403
        mock_bridge.handle_incoming.assert_not_called()

    def test_bluebubbles_without_password_rejected(self, mock_bridge):
        c = self._client(mock_bridge)  # no bluebubbles_password
        resp = c.post(
            "/webhooks/bluebubbles",
            json={"type": "new-message", "data": {}},
            headers={"Authorization": "anything"},
        )
        assert resp.status_code == 403

    def test_whatsapp_without_secret_rejected(self, mock_bridge):
        c = self._client(mock_bridge)  # no whatsapp_app_secret
        resp = c.post(
            "/webhooks/whatsapp",
            content=b"{}",
            headers={"Content-Type": "application/json"},
        )
        assert resp.status_code == 403

    @pytest.mark.parametrize("channel", ["whatsapp", "twilio"])
    @pytest.mark.parametrize("configured", [False, True])
    def test_an_unsigned_body_is_not_read_without_limit(
        self, mock_bridge, channel, configured
    ):
        """Regression: any caller could make the server hold a huge body."""
        secrets = {"whatsapp_app_secret": "wa_secret", "twilio_auth_token": "tok"}
        c = self._client(mock_bridge, **(secrets if configured else {}))
        chunk = b"a" * (1024 * 1024)
        sent = 0

        def body():
            nonlocal sent
            for _ in range(20):
                sent += 1
                yield chunk

        async def receive_all():
            """Run the ASGI app directly: TestClient reads the body up front."""
            chunks = body()
            status = []

            async def receive():
                data = next(chunks, None)
                return {
                    "type": "http.request",
                    "body": data or b"",
                    "more_body": data is not None,
                }

            async def send(message):
                if message["type"] == "http.response.start":
                    status.append(message["status"])

            scope = {
                "type": "http",
                "http_version": "1.1",
                "method": "POST",
                "scheme": "http",
                "path": f"/webhooks/{channel}",
                "raw_path": f"/webhooks/{channel}".encode(),
                "query_string": b"",
                "root_path": "",
                "headers": [(b"content-type", b"application/x-www-form-urlencoded")],
                "client": ("127.0.0.1", 1),
                "server": ("testserver", 80),
            }
            await c.app(scope, receive, send)
            return status

        assert asyncio.run(receive_all()) == [413 if configured else 403]
        assert sent == (4 if configured else 0)
        mock_bridge.handle_incoming.assert_not_called()

    def test_whatsapp_verify_without_token_rejected(self, mock_bridge):
        c = self._client(mock_bridge)  # no whatsapp_verify_token
        resp = c.get(
            "/webhooks/whatsapp",
            params={
                "hub.mode": "subscribe",
                "hub.verify_token": "",
                "hub.challenge": "x",
            },
        )
        assert resp.status_code == 403


class TestWebhookInputHardening:
    """Hostile or malformed webhook input yields 4xx, never an unhandled 500."""

    def _client(self, mock_bridge, **kwargs):
        app = FastAPI()
        app.include_router(create_webhook_router(bridge=mock_bridge, **kwargs))
        return TestClient(app, raise_server_exceptions=False)

    @staticmethod
    def _sendblue(secret: str = "sb_secret"):
        from alp.channels.sendblue import SendBlueChannel

        return SendBlueChannel(
            api_key_id="k", api_secret_key="s", webhook_secret=secret
        )

    def test_sendblue_authenticates_before_parsing_body(self, mock_bridge):
        c = self._client(mock_bridge, sendblue_channel=self._sendblue())
        resp = c.post(
            "/webhooks/sendblue",
            content=b"not json",
            headers={"Content-Type": "application/json"},
        )
        assert resp.status_code == 403

    def test_sendblue_non_ascii_secret_header_rejected(self, mock_bridge):
        c = self._client(mock_bridge, sendblue_channel=self._sendblue())
        resp = c.post(
            "/webhooks/sendblue",
            json={"from_number": "+1555", "content": "hi"},
            headers={"sb-signing-secret": "sb_secrét".encode("latin-1")},
        )
        assert resp.status_code == 403
        mock_bridge.handle_incoming.assert_not_called()

    @pytest.mark.parametrize("body", [b"[]", b'"text"', b"not json"])
    def test_sendblue_authenticated_non_object_body_is_400(self, mock_bridge, body):
        c = self._client(mock_bridge, sendblue_channel=self._sendblue())
        resp = c.post(
            "/webhooks/sendblue",
            content=body,
            headers={
                "Content-Type": "application/json",
                "sb-signing-secret": "sb_secret",
            },
        )
        assert resp.status_code == 400
        mock_bridge.handle_incoming.assert_not_called()

    def test_bluebubbles_non_ascii_password_rejected(self, mock_bridge):
        c = self._client(mock_bridge, bluebubbles_password="bb_secret")
        resp = c.post(
            "/webhooks/bluebubbles",
            json={"type": "new-message", "data": {}},
            headers={"Authorization": "bb_secrét".encode("latin-1")},
        )
        assert resp.status_code == 403

    @pytest.mark.parametrize(
        "payload",
        [
            [],
            {"type": "new-message", "data": "oops"},
            {"type": "new-message", "data": {"handle": "user@icloud.com"}},
        ],
    )
    def test_bluebubbles_malformed_payload_is_400(self, mock_bridge, payload):
        c = self._client(mock_bridge, bluebubbles_password="bb_secret")
        resp = c.post(
            "/webhooks/bluebubbles",
            json=payload,
            headers={"Authorization": "bb_secret"},
        )
        assert resp.status_code == 400
        mock_bridge.handle_incoming.assert_not_called()

    def test_whatsapp_non_ascii_signature_rejected(self, mock_bridge):
        c = self._client(mock_bridge, whatsapp_app_secret="wa_secret")
        resp = c.post(
            "/webhooks/whatsapp",
            content=b"{}",
            headers={
                "Content-Type": "application/json",
                "X-Hub-Signature-256": "sha256=é".encode("latin-1"),
            },
        )
        assert resp.status_code == 403

    @pytest.mark.parametrize(
        "payload",
        [
            [],
            {"entry": "oops"},
            {"entry": [{"changes": [{"value": {"messages": [{"type": "text"}]}}]}]},
            {"entry": [{"changes": [{"value": {"messages": ["oops"]}}]}]},
        ],
    )
    def test_whatsapp_malformed_signed_payload_is_400(self, mock_bridge, payload):
        c = self._client(mock_bridge, whatsapp_app_secret="wa_secret")
        body = json.dumps(payload).encode()
        sig = hmac.new(b"wa_secret", body, hashlib.sha256).hexdigest()
        resp = c.post(
            "/webhooks/whatsapp",
            content=body,
            headers={
                "Content-Type": "application/json",
                "X-Hub-Signature-256": f"sha256={sig}",
            },
        )
        assert resp.status_code == 400
        mock_bridge.handle_incoming.assert_not_called()

    def test_whatsapp_verify_non_ascii_token_rejected(self, mock_bridge):
        c = self._client(mock_bridge, whatsapp_verify_token="wa_verify")
        resp = c.get(
            "/webhooks/whatsapp",
            params={
                "hub.mode": "subscribe",
                "hub.verify_token": "wé",
                "hub.challenge": "x",
            },
        )
        assert resp.status_code == 403

    def test_sendblue_null_fields_are_ignored_not_rejected(self, mock_bridge):
        c = self._client(mock_bridge, sendblue_channel=self._sendblue())
        resp = c.post(
            "/webhooks/sendblue",
            json={"from_number": None, "content": None, "is_outbound": None},
            headers={"sb-signing-secret": "sb_secret"},
        )
        assert resp.status_code == 200
        mock_bridge.handle_incoming.assert_not_called()

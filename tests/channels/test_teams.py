"""Tests for the TeamsChannel adapter."""

from __future__ import annotations

import os
import time
from unittest.mock import patch

import httpx
import pytest

from alp.channels._stubs import ChannelStatus
from alp.channels.teams import TeamsChannel
from alp.core.events import EventBus, EventType
from alp.core.registry import ChannelRegistry
from tests.channels.channel_test_helpers import make_common_channel_tests


@pytest.fixture(autouse=True)
def _register_teams():
    """Re-register after any registry clear."""
    if not ChannelRegistry.contains("teams"):
        ChannelRegistry.register_value("teams", TeamsChannel)


TestCommonChannel = make_common_channel_tests(
    TeamsChannel,
    "teams",
    constructor_kwargs={"app_id": "test-id", "app_password": "test-pass"},
)


class TestInit:
    def test_defaults(self):
        ch = TeamsChannel()
        assert ch._app_id == ""
        assert ch._app_password == ""
        assert ch._status == ChannelStatus.DISCONNECTED

    def test_constructor_param(self):
        ch = TeamsChannel(app_id="test-id", app_password="test-pass")
        assert ch._app_id == "test-id"
        assert ch._app_password == "test-pass"

    def test_env_var_fallback(self):
        env = {
            "TEAMS_APP_ID": "env-id",
            "TEAMS_APP_PASSWORD": "env-pass",
        }
        with patch.dict(os.environ, env):
            ch = TeamsChannel()
            assert ch._app_id == "env-id"
            assert ch._app_password == "env-pass"

    def test_constructor_overrides_env(self):
        env = {
            "TEAMS_APP_ID": "env-id",
            "TEAMS_APP_PASSWORD": "env-pass",
        }
        with patch.dict(os.environ, env):
            ch = TeamsChannel(app_id="explicit-id", app_password="explicit-pass")
            assert ch._app_id == "explicit-id"
            assert ch._app_password == "explicit-pass"


class _Microsoft:
    """Microsoft's sign-in and the Bot Connector, which wants its token."""

    def __init__(self) -> None:
        self.posts: list[tuple[str, dict]] = []
        self.password = "test-pass"
        self.issued = 0

    def post(self, url, **kwargs) -> httpx.Response:
        self.posts.append((url, kwargs))
        request = httpx.Request("POST", url)
        if url.startswith("https://login.microsoftonline.com/"):
            if kwargs["data"]["client_secret"] != self.password:
                return httpx.Response(401, request=request)
            self.issued += 1
            token = {"access_token": f"token-{self.issued}", "expires_in": 3600}
            return httpx.Response(200, json=token, request=request)
        valid = kwargs["headers"]["Authorization"] == f"Bearer token-{self.issued}"
        return httpx.Response(201 if valid else 401, request=request)


@pytest.fixture
def microsoft(monkeypatch):
    service = _Microsoft()
    monkeypatch.setattr("httpx.post", service.post)
    return service


class TestSend:
    def test_it_signs_in_with_the_app_password(self, microsoft):
        """Regression: the password itself was sent as the token."""
        ch = TeamsChannel(app_id="test-id", app_password="test-pass")
        assert ch.send("19:abc@thread.tacv2;messageid=1", "Hello!") is True
        (login_url, login), (url, message) = microsoft.posts
        assert login_url == (
            "https://login.microsoftonline.com/botframework.com/oauth2/v2.0/token"
        )
        assert login["data"] == {
            "grant_type": "client_credentials",
            "client_id": "test-id",
            "client_secret": "test-pass",
            "scope": "https://api.botframework.com/.default",
        }
        assert url.endswith(
            "/v3/conversations/19:abc@thread.tacv2;messageid=1/activities"
        )
        assert message["json"] == {"type": "message", "text": "Hello!"}

    def test_a_single_tenant_bot_signs_in_at_its_tenant(self, microsoft):
        ch = TeamsChannel("test-id", app_password="test-pass", tenant_id="my-tenant")
        assert ch.send("general", "Hello!") is True
        assert microsoft.posts[0][0].startswith(
            "https://login.microsoftonline.com/my-tenant/"
        )

    def test_the_token_is_used_until_it_expires(self, microsoft, monkeypatch):
        now = time.time()
        monkeypatch.setattr("time.time", lambda: now)
        ch = TeamsChannel(app_id="test-id", app_password="test-pass")
        assert ch.send("general", "1") and ch.send("general", "2")
        assert microsoft.issued == 1
        now += 3590
        assert ch.send("general", "3")
        assert microsoft.issued == 2

    def test_a_refused_sign_in_is_a_failure(self, microsoft, caplog):
        ch = TeamsChannel(app_id="test-id", app_password="wrong-pass")
        assert ch.send("general", "Hello!") is False
        assert len(microsoft.posts) == 1
        assert "wrong-pass" not in caplog.text

    def test_a_conversation_cannot_change_the_address(self, microsoft):
        ch = TeamsChannel(app_id="test-id", app_password="test-pass")
        ch.send("../../other?x=#", "Hello!")
        assert "/conversations/..%2F..%2Fother%3Fx=%23/" in microsoft.posts[-1][0]

    def test_send_exception(self):
        ch = TeamsChannel(app_id="test-id", app_password="test-pass")

        with patch("httpx.post", side_effect=ConnectionError("refused")):
            result = ch.send("general", "Hello!")
            assert result is False

    def test_send_no_config(self):
        ch = TeamsChannel()
        result = ch.send("general", "Hello!")
        assert result is False

    def test_send_publishes_event(self, microsoft):
        bus = EventBus(record_history=True)
        ch = TeamsChannel(app_id="test-id", app_password="test-pass", bus=bus)
        ch.send("general", "Hello!")
        event_types = [e.event_type for e in bus.history]
        assert EventType.CHANNEL_MESSAGE_SENT in event_types


class TestStatus:
    def test_no_config_connect_error(self):
        ch = TeamsChannel()
        ch.connect()
        assert ch.status() == ChannelStatus.ERROR

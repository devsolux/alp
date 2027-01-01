"""Tests for the TwitterChannel adapter."""

from __future__ import annotations

import json
import os
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from alp.channels._stubs import ChannelStatus
from alp.channels.twitter_channel import TwitterChannel
from alp.core.events import EventBus, EventType
from alp.core.registry import ChannelRegistry


@pytest.fixture(autouse=True)
def _register_twitter():
    """Re-register after any registry clear."""
    if not ChannelRegistry.contains("twitter"):
        ChannelRegistry.register_value("twitter", TwitterChannel)


class TestRegistration:
    def test_registry_key(self):
        assert ChannelRegistry.contains("twitter")

    def test_channel_id(self):
        ch = TwitterChannel(bearer_token="test-bearer")
        assert ch.channel_id == "twitter"


class TestInit:
    def test_defaults(self):
        ch = TwitterChannel()
        assert ch._bearer == ""
        assert ch._api_key == ""
        assert ch._status == ChannelStatus.DISCONNECTED

    def test_constructor_bearer(self):
        ch = TwitterChannel(bearer_token="my-bearer")
        assert ch._bearer == "my-bearer"

    def test_env_var_fallback(self):
        env = {
            "TWITTER_BEARER_TOKEN": "env-bearer",
            "TWITTER_API_KEY": "env-key",
            "TWITTER_API_SECRET": "env-secret",
            "TWITTER_ACCESS_TOKEN": "env-access",
            "TWITTER_ACCESS_SECRET": "env-acc-secret",
            "TWITTER_BOT_USER_ID": "12345",
        }
        with patch.dict(os.environ, env):
            ch = TwitterChannel()
            assert ch._bearer == "env-bearer"
            assert ch._api_key == "env-key"
            assert ch._api_secret == "env-secret"
            assert ch._access_token == "env-access"
            assert ch._access_secret == "env-acc-secret"
            assert ch._bot_user_id == "12345"

    def test_constructor_overrides_env(self):
        with patch.dict(os.environ, {"TWITTER_BEARER_TOKEN": "env-bearer"}):
            ch = TwitterChannel(bearer_token="explicit-bearer")
            assert ch._bearer == "explicit-bearer"


class TestSend:
    def test_send_success(self):
        ch = TwitterChannel(
            bearer_token="b",
            api_key="ck",
            api_secret="cs",
            access_token="at",
            access_secret="as",
        )

        mock_response = MagicMock()
        mock_response.status_code = 201

        with patch("httpx.post", return_value=mock_response) as mock_post:
            result = ch.send("twitter", "Hello from ALP!")
            assert result is True
            mock_post.assert_called_once()
            call_args = mock_post.call_args
            url = call_args[0][0]
            assert "api.twitter.com/2/tweets" in url
            payload = call_args[1]["json"]
            assert payload["text"] == "Hello from ALP!"
            assert "reply" not in payload

    def test_send_as_reply(self):
        ch = TwitterChannel(
            bearer_token="b",
            api_key="ck",
            api_secret="cs",
            access_token="at",
            access_secret="as",
        )

        mock_response = MagicMock()
        mock_response.status_code = 201

        with patch("httpx.post", return_value=mock_response) as mock_post:
            result = ch.send(
                "twitter",
                "Replying!",
                conversation_id="9876543210",
            )
            assert result is True
            payload = mock_post.call_args[1]["json"]
            assert payload["reply"]["in_reply_to_tweet_id"] == "9876543210"

    def test_send_truncates_to_280(self):
        ch = TwitterChannel(
            bearer_token="b",
            api_key="ck",
            api_secret="cs",
            access_token="at",
            access_secret="as",
        )

        mock_response = MagicMock()
        mock_response.status_code = 201

        long_text = "A" * 300
        with patch("httpx.post", return_value=mock_response) as mock_post:
            ch.send("twitter", long_text)
            payload = mock_post.call_args[1]["json"]
            assert len(payload["text"]) == 280

    def test_send_failure(self):
        ch = TwitterChannel(
            bearer_token="b",
            api_key="ck",
            api_secret="cs",
            access_token="at",
            access_secret="as",
        )

        mock_response = MagicMock()
        mock_response.status_code = 403
        mock_response.text = "Forbidden"

        with patch("httpx.post", return_value=mock_response):
            result = ch.send("twitter", "Hello!")
            assert result is False

    def test_send_exception(self):
        ch = TwitterChannel(
            bearer_token="b",
            api_key="ck",
            api_secret="cs",
            access_token="at",
            access_secret="as",
        )

        with patch("httpx.post", side_effect=ConnectionError("refused")):
            result = ch.send("twitter", "Hello!")
            assert result is False

    def test_send_no_credentials(self):
        ch = TwitterChannel()
        result = ch.send("twitter", "Hello!")
        assert result is False

    def test_send_publishes_event(self):
        bus = EventBus(record_history=True)
        ch = TwitterChannel(
            bearer_token="b",
            api_key="ck",
            api_secret="cs",
            access_token="at",
            access_secret="as",
            bus=bus,
        )

        mock_response = MagicMock()
        mock_response.status_code = 201

        with patch("httpx.post", return_value=mock_response):
            ch.send("twitter", "Hello!")

        event_types = [e.event_type for e in bus.history]
        assert EventType.CHANNEL_MESSAGE_SENT in event_types


class TestListChannels:
    def test_list_channels(self):
        ch = TwitterChannel(bearer_token="b")
        assert ch.list_channels() == ["twitter"]


class TestStatus:
    def test_disconnected_initially(self):
        ch = TwitterChannel(bearer_token="b")
        assert ch.status() == ChannelStatus.DISCONNECTED

    def test_no_token_connect_error(self):
        ch = TwitterChannel()
        ch.connect()
        assert ch.status() == ChannelStatus.ERROR


class TestOnMessage:
    def test_on_message(self):
        ch = TwitterChannel(bearer_token="b")
        handler = MagicMock()
        ch.on_message(handler)
        assert handler in ch._handlers


class TestDisconnect:
    def test_disconnect(self):
        ch = TwitterChannel(bearer_token="b")
        ch._status = ChannelStatus.CONNECTED
        ch.disconnect()
        assert ch.status() == ChannelStatus.DISCONNECTED


class TestMentionsAcrossRestarts:
    """Each mention is answered once, also when ALP restarts."""

    @pytest.fixture
    def api(self, monkeypatch, tmp_path):
        """The mentions endpoint: newest first, filtered by since_id."""
        monkeypatch.setenv("ALP_HOME", str(tmp_path / "alp-home"))
        mentions: list[int] = []
        requests: list[dict] = []

        def get(_url, *, params, **_kwargs):
            requests.append(dict(params))
            if len(requests) in failing:
                return MagicMock(status_code=429, text="Too Many Requests")
            since = int(params.get("since_id", 0))
            size = int(params.get("max_results", 10))
            start = int(params.get("pagination_token", 0))
            new = [i for i in sorted(mentions, reverse=True) if i > since]
            response = MagicMock(status_code=200)
            response.json.return_value = {
                "data": [
                    {"id": str(i), "text": f"t{i}", "author_id": "u"}
                    for i in new[start : start + size]
                ],
                "meta": (
                    {"next_token": str(start + size)} if start + size < len(new) else {}
                ),
            }
            return response

        failing: set[int] = set()
        monkeypatch.setattr("httpx.get", get)
        return SimpleNamespace(mentions=mentions, requests=requests, failing=failing)

    @staticmethod
    def _start(polls: int = 1, bot: str = "42", between=lambda: None) -> list[str]:
        """Run a new channel for some polls; the IDs it handed to its handler."""
        ch = TwitterChannel(bearer_token="b", bot_user_id=bot)
        handled: list[str] = []
        ch.on_message(lambda cm: handled.append(cm.message_id))
        count = 0

        def wait(_seconds) -> None:
            nonlocal count
            count += 1
            between()
            if count == polls:
                ch._stop_event.set()

        ch._stop_event.wait = wait  # type: ignore[method-assign]
        ch._poll_mentions()
        return handled

    def test_the_first_start_answers_no_old_mentions(self, api):
        api.mentions += [100, 101]
        assert self._start() == []
        api.mentions += [102]
        assert self._start() == ["102"]

    def test_a_restart_repeats_nothing(self, api):
        """Regression: the last ID was in memory only."""
        self._start()
        api.mentions += [100, 101]
        assert self._start() == ["100", "101"]
        assert self._start() == []
        assert api.requests[-1]["since_id"] == "101"

    def test_mentions_on_later_pages_are_answered(self, api):
        """Regression: only the newest page was read, the rest was skipped."""
        api.mentions += [100]
        self._start()
        api.mentions += range(101, 351)
        assert self._start() == [str(i) for i in range(101, 351)]

    def test_a_page_that_fails_is_read_again(self, api):
        api.mentions += [100]
        self._start()
        api.mentions += range(101, 351)
        api.failing.add(3)  # the second page of the next poll
        assert self._start(polls=2) == [str(i) for i in range(101, 351)]

    def test_ids_are_compared_as_numbers(self, api):
        """Regression: "1000" sorts before "999"."""
        api.mentions += [998]
        self._start()
        api.mentions += [999, 1000]
        assert self._start(polls=2) == ["999", "1000"]
        assert self._start() == []

    def test_a_first_mention_ever_is_answered(self, api):
        arrivals = iter([[7], []])
        handled = self._start(
            polls=2, between=lambda: api.mentions.extend(next(arrivals))
        )
        assert handled == ["7"]
        # The API is not asked for mentions since a made-up ID.
        assert all("since_id" not in request for request in api.requests)

    def test_each_bot_account_has_its_own_position(self, api):
        api.mentions += [100]
        self._start(bot="42")
        self._start(bot="43")
        api.mentions += [101]
        assert self._start(bot="42") == ["101"]
        assert self._start(bot="43") == ["101"]

    def test_a_damaged_file_counts_as_a_first_start(self, api, tmp_path):
        path = TwitterChannel._state_path()
        path.parent.mkdir(parents=True)
        path.write_text("{oops")
        api.mentions += [100]
        assert self._start() == []
        assert json.loads(path.read_text()) == {"42": "100"}

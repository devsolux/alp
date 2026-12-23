"""Tests for the digest_collect tool."""

from __future__ import annotations

import importlib
import time
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest

from alp.connectors._stubs import Document
from alp.core.registry import ConnectorRegistry, ToolRegistry


def test_digest_collect_registered():
    from alp.tools import digest_collect

    # The registry fixture clears entries, while Python caches imported modules.
    if not ToolRegistry.contains("digest_collect"):
        importlib.reload(digest_collect)
    assert ToolRegistry.get("digest_collect") is digest_collect.DigestCollectTool


def test_digest_collect_executes():
    from alp.tools.digest_collect import DigestCollectTool

    tool = DigestCollectTool()

    mock_docs = [
        Document(
            doc_id="test-1",
            source="gmail",
            doc_type="email",
            content="Meeting at 3pm",
            title="Team standup",
            author="alice@example.com",
            timestamp=datetime(2026, 4, 1, 10, 0),
        )
    ]

    mock_connector = MagicMock()
    mock_connector.return_value.is_connected.return_value = True
    mock_connector.return_value.sync.return_value = mock_docs

    with patch.object(ConnectorRegistry, "contains", return_value=True):
        with patch.object(ConnectorRegistry, "get", return_value=mock_connector):
            result = tool.execute(sources=["gmail"], hours_back=24)

    assert result.success is True
    assert "=== MESSAGES ===" in result.content
    assert "[gmail id=test-1] From: alice@example.com" in result.content
    assert "Team standup" in result.content
    assert result.metadata["total_items"] == 1


def test_digest_collect_missing_connector():
    from alp.tools.digest_collect import DigestCollectTool

    tool = DigestCollectTool()

    with patch.object(ConnectorRegistry, "contains", return_value=False):
        result = tool.execute(sources=["nonexistent"])

    assert result.success is True  # Partial success
    assert "not available" in result.content


def test_digest_collect_shows_calendar_start_time():
    from alp.tools.digest_collect import DigestCollectTool

    tool = DigestCollectTool()

    mock_docs = [
        Document(
            doc_id="evt-1",
            source="gcalendar",
            doc_type="event",
            content="When: 2026-04-01T09:05:00 – 2026-04-01T10:35:00",
            title="Design review",
            timestamp=datetime(2026, 4, 1, 9, 5),
        )
    ]

    mock_connector = MagicMock()
    mock_connector.return_value.is_connected.return_value = True
    mock_connector.return_value.sync.return_value = mock_docs

    with patch.object(ConnectorRegistry, "contains", return_value=True):
        with patch.object(ConnectorRegistry, "get", return_value=mock_connector):
            result = tool.execute(sources=["gcalendar"], hours_back=24)

    expected = "[gcalendar id=evt-1] 9:05 AM — Design review (1 hour 30 min)"
    assert expected in result.content


def test_oura_line_without_day_uses_timestamp_date():
    from alp.tools.digest_collect import _format_doc

    doc = Document(
        doc_id="sleep-1",
        source="oura",
        doc_type="sleep",
        content='{"score": 82}',
        timestamp=datetime(2026, 4, 1, 7, 0),
        metadata={"data_type": "sleep"},
    )

    assert _format_doc("oura", doc).startswith("[oura] Sleep — April 1: score 82")


def test_slack_line_names_the_channel():
    # Regression: the digest read metadata["channel"], which the Slack
    # connector never sets, so the channel was never shown.
    from alp.tools.digest_collect import _format_doc

    doc = Document(
        doc_id="slack:T1:C1:1712000000.000100",
        source="slack",
        doc_type="message",
        content="Deploy is done",
        author="Ada",
        channel="eng",
        timestamp=datetime(2026, 4, 1, 7, 0),
        metadata={"channel_name": "eng"},
    )

    assert _format_doc("slack", doc).startswith("[slack] #eng Ada (")


def test_weather_line_shows_the_readings():
    # Regression: the digest parsed the text content as JSON and showed "?°F".
    from alp.tools.digest_collect import _format_doc

    doc = Document(
        doc_id="weather-current-Paris,FR",
        source="weather",
        doc_type="current",
        content="Temperature: 61.2°F, Conditions: light rain, Humidity: 80%",
        title="Current Weather — Paris,FR",
        timestamp=datetime(2026, 4, 1, 7, 0),
        metadata={"temp": 61.2, "conditions": "light rain", "humidity": 80},
    )

    assert _format_doc("weather", doc) == (
        "[weather] Current: 61.2°F, light rain, humidity 80%"
    )


@pytest.fixture(params=["Europe/Istanbul", "America/Los_Angeles", "UTC"])
def local_zone(request, monkeypatch):
    if not hasattr(time, "tzset"):
        pytest.skip("this platform cannot change the time zone of a process")
    monkeypatch.setenv("TZ", request.param)
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def test_age_does_not_depend_on_the_local_time_zone(local_zone):
    # Regression: UTC times were compared with the local clock.
    from alp.tools.digest_collect import _time_ago

    now = datetime.now(UTC)
    assert _time_ago(now - timedelta(minutes=10)) == "10m ago"
    assert _time_ago(now - timedelta(hours=5)) == "5h ago"
    # A naive time is local time.
    assert _time_ago(datetime.now() - timedelta(minutes=10)) == "10m ago"


class TestIMessageDigest:
    """The connector yields the oldest message first (regression)."""

    @staticmethod
    def _collect(docs, **params):
        from alp.tools.digest_collect import DigestCollectTool

        connector = MagicMock()
        connector.return_value.is_connected.return_value = True
        connector.return_value.sync.return_value = iter(docs)
        with (
            patch.object(ConnectorRegistry, "contains", return_value=True),
            patch.object(ConnectorRegistry, "get", return_value=connector),
        ):
            return DigestCollectTool().execute(sources=["imessage"], **params)

    @staticmethod
    def _message(number, age_minutes, *, chat="Family", author="+15550000000"):
        return Document(
            doc_id=f"imessage:{number}",
            source="imessage",
            doc_type="message",
            content=f"msg{number}.",
            title=chat,
            author=author,
            timestamp=datetime.now(UTC) - timedelta(minutes=age_minutes),
        )

    def test_shows_the_newest_messages_in_order(self):
        docs = [self._message(n, 20 * (40 - n)) for n in range(40)]
        result = self._collect(docs)
        lines = [line for line in result.content.splitlines() if "[imessage]" in line]
        assert [line.rpartition(": ")[2] for line in lines] == [
            f"msg{n}." for n in range(25, 40)
        ]

    def test_unanswered_threads_come_from_the_whole_window(self):
        docs = [
            self._message(0, 900, chat="Ada", author="Ada"),
            self._message(1, 800, chat="Bob", author="Bob"),
            *(self._message(n, 700 - n) for n in range(2, 30)),
            self._message(30, 10, chat="Bob", author="me"),
        ]
        result = self._collect(docs, unacted_only=True)
        assert "msg0." in result.content  # Ada still waits for an answer
        assert "msg29." in result.content  # only the last message of a thread
        assert "Bob" not in result.content  # answered
        assert result.metadata["total_items"] == 2

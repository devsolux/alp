"""Tests for HackerNewsConnector — HN Firebase API."""

from __future__ import annotations

from unittest.mock import patch

import pytest

from alp.connectors import _local_access
from alp.connectors._stubs import Document
from alp.core.registry import ConnectorRegistry


def test_hackernews_registered():
    """HackerNewsConnector is discoverable via ConnectorRegistry."""
    from alp.connectors.hackernews import HackerNewsConnector

    ConnectorRegistry.register_value("hackernews", HackerNewsConnector)
    assert ConnectorRegistry.contains("hackernews")
    cls = ConnectorRegistry.get("hackernews")
    assert cls.connector_id == "hackernews"
    assert cls.auth_type == "local"


_TOP_STORY_IDS = [101, 102, 103, 104, 105, 106, 107]

_STORY_ITEMS = {
    101: {
        "id": 101,
        "title": "Show HN: A new Rust web framework",
        "score": 350,
        "descendants": 120,
        "url": "https://example.com/rust-framework",
        "by": "rustdev",
        "time": 1743523200,
    },
    102: {
        "id": 102,
        "title": "Why SQLite is the future of edge computing",
        "score": 210,
        "descendants": 85,
        "url": "https://example.com/sqlite-edge",
        "by": "dbfan",
        "time": 1743523300,
    },
    103: {
        "id": 103,
        "title": "Launch HN: AI agent startup",
        "score": 180,
        "descendants": 60,
        "url": "",
        "by": "founder",
        "time": 1743523400,
    },
    104: {
        "id": 104,
        "title": "Understanding memory-mapped files",
        "score": 95,
        "descendants": 30,
        "url": "https://example.com/mmap",
        "by": "sysprog",
        "time": 1743523500,
    },
    105: {
        "id": 105,
        "title": "Open-source LLM benchmarks are broken",
        "score": 420,
        "descendants": 200,
        "url": "https://example.com/llm-benchmarks",
        "by": "mlresearcher",
        "time": 1743523600,
    },
}


@pytest.fixture(autouse=True)
def _not_connected():
    _local_access.revoke("hackernews")
    yield
    _local_access.revoke("hackernews")


@pytest.fixture()
def connector():
    from alp.connectors.hackernews import HackerNewsConnector

    return HackerNewsConnector()


def test_is_connected_only_once_the_user_connects_it(connector):
    """Regression: Hacker News was always connected, so its stories joined
    every digest and its tools every agent without the user asking."""
    assert connector.is_connected() is False
    _local_access.grant("hackernews")
    assert connector.is_connected() is True


def test_sync_yields_top_five(connector):
    """Sync returns Documents for the top 5 stories."""

    def mock_item(item_id):
        return _STORY_ITEMS[item_id]

    with (
        patch(
            "alp.connectors.hackernews._hn_top_story_ids",
            return_value=_TOP_STORY_IDS,
        ),
        patch(
            "alp.connectors.hackernews._hn_item",
            side_effect=mock_item,
        ),
    ):
        docs = list(connector.sync())

    assert len(docs) == 5
    assert all(isinstance(d, Document) for d in docs)

    first = docs[0]
    assert first.source == "hackernews"
    assert first.doc_type == "story"
    assert first.title == "Show HN: A new Rust web framework"
    assert "Score: 350" in first.content
    assert "Comments: 120" in first.content
    assert first.author == "rustdev"
    assert first.url == "https://example.com/rust-framework"

    # Story with empty URL should have url=None
    third = docs[2]
    assert third.url is None


def test_disconnect_forgets_the_opt_in(connector):
    _local_access.grant("hackernews")
    connector.disconnect()
    assert connector.is_connected() is False
    connector.disconnect()  # idempotent


def test_sync_timestamps_are_aware_utc(connector):
    """Regression: story times were naive local datetimes."""
    from datetime import UTC, datetime

    with (
        patch("alp.connectors.hackernews._hn_top_story_ids", return_value=[101]),
        patch("alp.connectors.hackernews._hn_item", return_value=_STORY_ITEMS[101]),
    ):
        (doc,) = list(connector.sync())
    assert doc.timestamp == datetime.fromtimestamp(1743523200, tz=UTC)
    assert connector.sync_status().last_sync.tzinfo is not None


def test_sync_raises_on_http_errors(connector):
    import httpx

    request = httpx.Request("GET", "https://hacker-news.firebaseio.com/v0/x.json")
    error = httpx.HTTPStatusError(
        "Server error '503'", request=request, response=httpx.Response(503)
    )
    with (
        patch("alp.connectors.hackernews._hn_top_story_ids", side_effect=error),
        pytest.raises(httpx.HTTPStatusError, match="503"),
    ):
        list(connector.sync())


# ---------------------------------------------------------------------------
# Agent tools
# ---------------------------------------------------------------------------


def _hn_tools(connector) -> dict:
    return {tool.spec.name: tool for tool in connector.agent_tools()}


def _hn_json(result) -> dict:
    import json

    assert result.success, result.content
    return json.loads(result.content)


def test_agent_tools_are_read_only_and_fetch_nothing(connector):
    with (
        patch("alp.connectors.hackernews._hn_story_ids", side_effect=AssertionError),
        patch("alp.connectors.hackernews._hn_item", side_effect=AssertionError),
    ):
        tools = _hn_tools(connector)
    assert {name: tool.spec.metadata["writes"] for name, tool in tools.items()} == {
        "hackernews_stories": False,
        "hackernews_read_story": False,
    }


def test_stories_reads_the_chosen_list_in_order(connector):
    items = {**_STORY_ITEMS, 106: {"id": 106, "deleted": True}}
    with (
        patch(
            "alp.connectors.hackernews._hn_story_ids",
            return_value=[105, 106, 101, 102],
        ) as ids,
        patch("alp.connectors.hackernews._hn_item", side_effect=items.get),
    ):
        result = _hn_json(
            _hn_tools(connector)["hackernews_stories"].execute(list="best", limit=3)
        )

    ids.assert_called_once_with("beststories")
    assert result["list"] == "best"
    assert [s["id"] for s in result["stories"]] == [105, 101]
    first = result["stories"][0]
    assert first["discussion"] == "https://news.ycombinator.com/item?id=105"
    assert first["comments"] == 200
    assert first["time"] == "2025-04-01T16:06:40+00:00"


def test_read_story_returns_text_and_live_top_comments(connector):
    story = {
        "id": 200,
        "type": "story",
        "title": "Ask HN: What are you reading?",
        "text": "<p>Books &amp; papers</p>",
        "kids": [201, 202, 203],
        "score": 50,
        "descendants": 3,
        "by": "asker",
        "time": 1743523200,
    }
    comments = {
        201: {"id": 201, "by": "a", "text": "Dune<p>Again", "time": 1743523300},
        202: {"id": 202, "dead": True, "text": "spam"},
        203: {"id": 203, "by": "c", "text": "SICP", "kids": [204], "time": 1},
    }

    def item(item_id):
        return story if item_id == 200 else comments[item_id]

    with patch("alp.connectors.hackernews._hn_item", side_effect=item) as fetched:
        result = _hn_json(
            _hn_tools(connector)["hackernews_read_story"].execute(id="200", comments=2)
        )

    assert result["title"] == "Ask HN: What are you reading?"
    assert result["text"] == "Books & papers"
    assert result["url"] is None
    assert [c["id"] for c in result["top_comments"]] == [201]
    assert "Dune" in result["top_comments"][0]["text"]
    assert "<p>" not in result["top_comments"][0]["text"]
    # Only the requested number of comments is fetched.
    assert sorted(c.args[0] for c in fetched.call_args_list) == [200, 201, 202]


@pytest.mark.parametrize(
    ("tool", "params", "message"),
    [
        ("hackernews_stories", {"list": "jobs"}, "'list' must be one of"),
        ("hackernews_stories", {"limit": "lots"}, "'limit' must be an integer"),
        ("hackernews_read_story", {}, "'id' must be a positive integer"),
        ("hackernews_read_story", {"id": True}, "'id' must be a positive integer"),
    ],
)
def test_tools_reject_bad_arguments_without_a_request(connector, tool, params, message):
    with (
        patch("alp.connectors.hackernews._hn_story_ids") as ids,
        patch("alp.connectors.hackernews._hn_item") as item,
    ):
        result = _hn_tools(connector)[tool].execute(**params)
    assert result.success is False
    assert message in result.content
    ids.assert_not_called()
    item.assert_not_called()


def test_read_story_reports_a_missing_item(connector):
    with patch("alp.connectors.hackernews._hn_item", return_value=None):
        result = _hn_tools(connector)["hackernews_read_story"].execute(id=1)
    assert result.success is False
    assert "Hacker News has no item 1" in result.content


def test_tool_reports_http_errors(connector):
    import httpx

    request = httpx.Request("GET", "https://hacker-news.firebaseio.com/v0/x.json")
    error = httpx.HTTPStatusError(
        "Client error '429 Too Many Requests'",
        request=request,
        response=httpx.Response(429),
    )
    with patch("alp.connectors.hackernews._hn_story_ids", side_effect=error):
        result = _hn_tools(connector)["hackernews_stories"].execute()
    assert result.success is False
    assert "429" in result.content

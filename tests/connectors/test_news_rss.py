"""Tests for NewsRSSConnector — RSS/Atom feed aggregator."""

from __future__ import annotations

import os
import socket
import stat
from datetime import UTC, datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest

from alp.connectors._stubs import Document
from alp.core.registry import ConnectorRegistry


def test_news_rss_registered():
    """NewsRSSConnector is discoverable via ConnectorRegistry."""
    from alp.connectors.news_rss import NewsRSSConnector

    ConnectorRegistry.register_value("news_rss", NewsRSSConnector)
    assert ConnectorRegistry.contains("news_rss")
    cls = ConnectorRegistry.get("news_rss")
    assert cls.connector_id == "news_rss"
    assert cls.auth_type == "local"


_SAMPLE_RSS = """\
<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <title>Test Feed</title>
    <item>
      <title>Article One</title>
      <description>First article about AI advancements in 2026.</description>
      <link>https://example.com/article-one</link>
      <pubDate>Wed, 01 Apr 2026 10:00:00 GMT</pubDate>
    </item>
    <item>
      <title>Article Two</title>
      <description>Second article about quantum computing breakthroughs.</description>
      <link>https://example.com/article-two</link>
      <pubDate>Wed, 01 Apr 2026 12:00:00 GMT</pubDate>
    </item>
    <item>
      <title>Article Three</title>
      <description>Third article about open source projects.</description>
      <link>https://example.com/article-three</link>
      <pubDate>Wed, 01 Apr 2026 14:00:00 GMT</pubDate>
    </item>
  </channel>
</rss>
"""

_SAMPLE_ATOM = """\
<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <title>Atom Feed</title>
  <entry>
    <title>Atom Entry</title>
    <summary>An atom feed entry about distributed systems.</summary>
    <link href="https://example.com/atom-entry" />
    <updated>2026-04-01T15:00:00Z</updated>
  </entry>
</feed>
"""


@pytest.fixture()
def connector(tmp_path):
    """NewsRSSConnector with fake config file."""
    import json

    from alp.connectors.news_rss import NewsRSSConnector

    config_path = tmp_path / "news_rss.json"
    config_path.write_text(
        json.dumps(
            {
                "feeds": [
                    {"name": "Test Feed", "url": "https://example.com/rss.xml"},
                ]
            }
        ),
        encoding="utf-8",
    )
    return NewsRSSConnector(config_path=str(config_path))


def test_is_connected(connector):
    assert connector.is_connected() is True


def test_is_connected_no_file(tmp_path):
    from alp.connectors.news_rss import NewsRSSConnector

    c = NewsRSSConnector(config_path=str(tmp_path / "missing.json"))
    assert c.is_connected() is False


def test_is_connected_empty_feeds(tmp_path):
    from alp.connectors.news_rss import NewsRSSConnector

    config_path = tmp_path / "news_rss.json"
    config_path.write_text('{"feeds": []}', encoding="utf-8")
    c = NewsRSSConnector(config_path=str(config_path))
    assert c.is_connected() is False


def test_sync_rss_feed(connector):
    """Sync parses RSS XML and returns Documents."""
    with patch(
        "alp.connectors.news_rss._fetch_feed",
        return_value=_SAMPLE_RSS,
    ):
        docs = list(connector.sync())

    assert len(docs) == 3
    assert all(isinstance(d, Document) for d in docs)

    first = docs[0]
    assert first.source == "news_rss"
    assert first.doc_type == "article"
    assert first.title == "Article One"
    assert "AI advancements" in first.content
    assert first.url == "https://example.com/article-one"
    assert first.metadata["feed_name"] == "Test Feed"


def test_sync_atom_feed(tmp_path):
    """Sync parses Atom XML and returns Documents."""
    import json

    from alp.connectors.news_rss import NewsRSSConnector

    config_path = tmp_path / "news_rss.json"
    config_path.write_text(
        json.dumps(
            {
                "feeds": [
                    {"name": "Atom Feed", "url": "https://example.com/atom.xml"},
                ]
            }
        ),
        encoding="utf-8",
    )
    c = NewsRSSConnector(config_path=str(config_path))

    with patch(
        "alp.connectors.news_rss._fetch_feed",
        return_value=_SAMPLE_ATOM,
    ):
        docs = list(c.sync())

    assert len(docs) == 1
    assert docs[0].title == "Atom Entry"
    assert "distributed systems" in docs[0].content


def test_sync_filters_by_since(connector):
    """Items older than `since` are excluded when date is parseable."""
    with patch(
        "alp.connectors.news_rss._fetch_feed",
        return_value=_SAMPLE_RSS,
    ):
        # Only items after April 1 11:00 UTC should come through
        docs = list(connector.sync(since=datetime(2026, 4, 1, 11, 0, tzinfo=UTC)))

    assert len(docs) == 2
    assert docs[0].title == "Article Two"
    assert docs[1].title == "Article Three"


@pytest.mark.parametrize(
    "since",
    [
        # The sync engine passes aware UTC; another zone means the same instant.
        datetime(2026, 4, 1, 13, 0, tzinfo=timezone(timedelta(hours=2))),
        # The digest collector passes naive local time.
        datetime(2026, 4, 1, 11, 0, tzinfo=UTC).astimezone().replace(tzinfo=None),
    ],
)
def test_sync_since_accepts_aware_and_naive_values(connector, since):
    """Incremental syncs used to raise TypeError comparing naive and aware."""
    with patch("alp.connectors.news_rss._fetch_feed", return_value=_SAMPLE_RSS):
        docs = list(connector.sync(since=since))

    assert [d.title for d in docs] == ["Article Two", "Article Three"]
    assert all(d.timestamp.tzinfo is not None for d in docs)


def _rss(*items: str) -> str:
    return (
        f"<rss><channel>{''.join(f'<item>{i}</item>' for i in items)}</channel></rss>"
    )


def _doc_ids(connector, xml: str) -> list[str]:
    with patch("alp.connectors.news_rss._fetch_feed", return_value=xml):
        return [doc.doc_id for doc in connector.sync()]


def test_items_whose_titles_start_alike_are_all_indexed(connector, tmp_path):
    """Regression: the id was the first 40 characters of the title, so of
    three advisories with a common prefix only one was stored."""
    from alp.connectors.pipeline import IngestionPipeline
    from alp.connectors.store import KnowledgeStore

    prefix = "Security update for the Linux kernel, live patch"
    xml = _rss(
        *(
            f"<title>{prefix} {i}</title><description>zebra{i}</description>"
            f"<link>https://example.com/{i}</link>"
            for i in range(3)
        )
    )
    with (
        patch("alp.connectors.news_rss._fetch_feed", return_value=xml),
        KnowledgeStore(db_path=tmp_path / "knowledge.db") as store,
    ):
        IngestionPipeline(store).ingest(connector.sync())

        assert [len(store.retrieve(f"zebra{i}")) for i in range(3)] == [1, 1, 1]


@pytest.mark.parametrize(
    "item",
    [
        "<guid>42</guid><link>https://example.com/{n}</link><title>T{n}</title>",
        "<link>https://example.com/a</link><title>T{n}</title>",
        "<title>T</title><description>{n}</description>",
    ],
    ids=["guid", "link", "title"],
)
def test_an_item_keeps_its_id_when_the_feed_edits_it(connector, item):
    """The guid identifies an item, else its link, else its title and date."""
    first = _doc_ids(connector, _rss(item.replace("{n}", "1")))
    edited = _doc_ids(connector, _rss(item.replace("{n}", "2")))

    assert first == edited
    assert first[0].startswith("news_rss:")


def test_atom_entries_are_identified_by_their_id(connector):
    entry = "<entry><id>urn:{id}</id><title>{title}</title></entry>"
    ids = [
        _doc_ids(
            connector,
            '<feed xmlns="http://www.w3.org/2005/Atom">'
            + entry.replace("{id}", key).replace("{title}", title)
            + "</feed>",
        )
        for key, title in (("1", "A"), ("1", "B"), ("2", "A"))
    ]

    assert ids[0] == ids[1] != ids[2]


def test_the_same_guid_in_two_feeds_is_two_documents(tmp_path):
    """A guid only has to be unique in its feed; the id never shows the feed
    URL, which can hold a key."""
    ids = _doc_ids(_two_feed_connector(tmp_path), _rss("<guid>1</guid>"))

    assert len(set(ids)) == 2
    assert not any("s3cret" in doc_id for doc_id in ids)


def test_disconnect(connector):
    connector.disconnect()
    assert connector.is_connected() is False


def test_configure_rejects_private_network_feed(tmp_path):
    from alp.connectors.news_rss import NewsRSSConnector

    connector = NewsRSSConnector(config_path=str(tmp_path / "feeds.json"))
    with pytest.raises(ValueError, match="not allowed"):
        connector.configure([{"url": "http://127.0.0.1:8080/private.xml"}])
    assert not (tmp_path / "feeds.json").exists()


def test_fetch_feed_rechecks_redirect_target():
    from alp.connectors.news_rss import _fetch_feed

    redirect = MagicMock()
    redirect.status_code = 302
    redirect.headers = {"location": "http://169.254.169.254/latest/meta-data"}

    with (
        patch(
            "alp.connectors.news_rss._validate_feed_url",
            side_effect=[MagicMock(), ValueError("RSS feed URL is not allowed")],
        ),
        patch(
            "alp.connectors.news_rss._request_feed",
            return_value=redirect,
        ) as request_feed,
        pytest.raises(ValueError, match="not allowed"),
    ):
        _fetch_feed("https://example.com/feed.xml")

    request_feed.assert_called_once()


def test_fetch_feed_pins_the_verified_address_against_dns_rebinding():
    from alp.connectors.news_rss import _fetch_feed

    public_answer = [
        (
            socket.AF_INET,
            socket.SOCK_STREAM,
            6,
            "",
            ("93.184.216.34", 80),
        )
    ]
    rebound_private_answer = [
        (
            socket.AF_INET,
            socket.SOCK_STREAM,
            6,
            "",
            ("127.0.0.1", 80),
        )
    ]
    calls: list[dict[str, object]] = []

    class _Response:
        status = 200

        def read(self, _limit):
            return _SAMPLE_RSS.encode()

        def getheaders(self):
            return [("Content-Type", "application/rss+xml; charset=utf-8")]

    class _Connection:
        def __init__(self, host, port, *, pinned_ip, timeout):
            calls.append(
                {
                    "host": host,
                    "port": port,
                    "pinned_ip": pinned_ip,
                    "timeout": timeout,
                }
            )

        def request(self, method, target, *, headers):
            calls[-1].update(method=method, target=target, headers=headers)

        def getresponse(self):
            return _Response()

        def close(self):
            pass

    with (
        patch("alp.security.ssrf.check_ssrf", return_value=None),
        patch(
            "alp.connectors.news_rss.socket.getaddrinfo",
            side_effect=[public_answer, rebound_private_answer],
        ) as resolve,
        patch(
            "alp.connectors.news_rss._PinnedHTTPConnection",
            _Connection,
        ),
    ):
        xml = _fetch_feed("http://feeds.example/rss.xml")

    assert "Test Feed" in xml
    assert resolve.call_count == 1
    assert calls[0]["host"] == "feeds.example"
    assert calls[0]["pinned_ip"] == "93.184.216.34"
    assert calls[0]["headers"]["Host"] == "feeds.example"


def test_fetch_feed_rejects_private_answer_after_initial_ssrf_check():
    from alp.connectors.news_rss import _fetch_feed

    private_answer = [
        (
            socket.AF_INET,
            socket.SOCK_STREAM,
            6,
            "",
            ("127.0.0.1", 80),
        )
    ]
    with (
        patch("alp.security.ssrf.check_ssrf", return_value=None),
        patch(
            "alp.connectors.news_rss.socket.getaddrinfo",
            return_value=private_answer,
        ),
        patch("alp.connectors.news_rss._PinnedHTTPConnection") as connection,
        pytest.raises(ValueError, match="non-public IP"),
    ):
        _fetch_feed("http://feeds.example/rss.xml")

    connection.assert_not_called()


def test_https_connection_uses_url_hostname_for_tls_sni():
    from alp.connectors.news_rss import _PinnedHTTPSConnection

    raw_socket = MagicMock()
    tls_socket = MagicMock()
    ssl_context = MagicMock()
    ssl_context.wrap_socket.return_value = tls_socket

    with patch(
        "alp.connectors.news_rss.socket.create_connection",
        return_value=raw_socket,
    ) as create_connection:
        connection = _PinnedHTTPSConnection(
            "feeds.example",
            443,
            pinned_ip="93.184.216.34",
            timeout=30.0,
            context=ssl_context,
        )
        connection.connect()

    create_connection.assert_called_once_with(
        ("93.184.216.34", 443),
        30.0,
        None,
    )
    ssl_context.wrap_socket.assert_called_once_with(
        raw_socket,
        server_hostname="feeds.example",
    )
    assert connection.sock is tls_socket


def test_configure_writes_private_atomic_config(tmp_path):
    from alp.connectors.news_rss import NewsRSSConnector

    path = tmp_path / "feeds.json"
    connector = NewsRSSConnector(config_path=str(path))
    with (
        patch("alp.security.ssrf.check_ssrf", return_value=None),
        patch(
            "alp.connectors.news_rss._resolve_host_addresses",
            return_value=("93.184.216.34",),
        ),
    ):
        connector.configure([{"url": "https://example.com/feed.xml"}])

    assert connector.is_connected()
    if os.name != "nt":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


# The stdlib parser is used on untrusted feeds (semgrep use-defused-xml is
# suppressed on that basis). These pin that it refuses entity attacks.


def _entity_bomb(root: str) -> str:
    entities = ['<!ENTITY e0 "lol">'] + [
        f'<!ENTITY e{i} "{f"&e{i - 1};" * 10}">' for i in range(1, 10)
    ]
    return f'<?xml version="1.0"?><!DOCTYPE {root} [{"".join(entities)}]>' + (
        f"<{root}><channel><item><title>&e9;</title></item></channel></{root}>"
    )


def test_parse_rss_items_refuses_entity_expansion_bomb():
    import xml.etree.ElementTree as ET

    from alp.connectors.news_rss import _parse_rss_items

    with pytest.raises(ET.ParseError, match="amplification"):
        _parse_rss_items(_entity_bomb("rss"))


def test_parse_rss_items_does_not_load_external_entities(tmp_path):
    import xml.etree.ElementTree as ET

    from alp.connectors.news_rss import _parse_rss_items

    secret = tmp_path / "secret.txt"
    secret.write_text("TOP-SECRET")
    feed = (
        '<?xml version="1.0"?>'
        f'<!DOCTYPE rss [<!ENTITY xxe SYSTEM "{secret.as_uri()}">]>'
        "<rss><channel><item><title>&xxe;</title></item></channel></rss>"
    )

    with pytest.raises(ET.ParseError, match="undefined entity"):
        _parse_rss_items(feed)


# ---------------------------------------------------------------------------
# Feed parsing and failures
# ---------------------------------------------------------------------------


def _two_feed_connector(tmp_path):
    import json

    from alp.connectors.news_rss import NewsRSSConnector

    config_path = tmp_path / "news_rss.json"
    config_path.write_text(
        json.dumps(
            {
                "feeds": [
                    {"name": "Tech", "url": "https://tech.example/rss?key=s3cret"},
                    {"name": "World", "url": "https://world.example/atom.xml"},
                ]
            }
        ),
        encoding="utf-8",
    )
    return NewsRSSConnector(config_path=str(config_path))


def _status_error(status: int):
    import httpx

    request = httpx.Request("GET", "https://tech.example/rss?key=s3cret")
    return httpx.HTTPStatusError(
        f"Client error '{status}' for url '{request.url}'",
        request=request,
        response=httpx.Response(status, request=request),
    )


def test_html_summaries_become_text():
    """Regression: HTML descriptions were indexed as markup, cut mid-tag."""
    from alp.connectors.news_rss import _parse_rss_items

    xml = (
        "<rss><channel><item><title>T</title><description>"
        "&lt;p&gt;Big &lt;b&gt;news&lt;/b&gt; today&lt;/p&gt;"
        "&lt;img src='x.png'&gt;</description></item></channel></rss>"
    )
    assert _parse_rss_items(xml)[0]["description"] == "Big news today"


def test_atom_link_is_the_alternate_page():
    """Regression: the first <link> was taken, often rel="self" or "replies"."""
    from alp.connectors.news_rss import _parse_rss_items

    xml = """<feed xmlns="http://www.w3.org/2005/Atom"><entry>
      <title>E</title>
      <link rel="replies" href="https://example.com/e/comments"/>
      <link rel="alternate" href="https://example.com/e"/>
      <content type="html">&lt;p&gt;Body text&lt;/p&gt;</content>
      <published>2026-04-01T15:00:00+02:00</published>
    </entry></feed>"""
    (item,) = _parse_rss_items(xml)
    assert item["link"] == "https://example.com/e"
    assert item["description"] == "Body text"
    assert item["pubDate"] == "2026-04-01T15:00:00+02:00"


def test_timestamps_are_utc(connector):
    rss = _SAMPLE_RSS.replace("10:00:00 GMT", "12:00:00 +0200")
    with patch("alp.connectors.news_rss._fetch_feed", return_value=rss):
        docs = list(connector.sync())
    assert docs[0].timestamp == datetime(2026, 4, 1, 10, 0, tzinfo=UTC)
    assert docs[0].timestamp.utcoffset() == timedelta(0)


def test_one_failing_feed_is_reported_without_its_url(tmp_path):
    """Regression: a failing feed was skipped silently, and a feed that
    returned HTML instead of XML aborted the whole sync."""
    connector = _two_feed_connector(tmp_path)

    def fetch(url):
        if "tech" in url:
            raise _status_error(404)
        return _SAMPLE_ATOM

    with patch("alp.connectors.news_rss._fetch_feed", side_effect=fetch):
        docs = list(connector.sync())

    assert [doc.title for doc in docs] == ["Atom Entry"]
    error = connector.sync_status().error
    assert error == "Could not fetch Tech: HTTP 404"
    assert "s3cret" not in error

    # A later sync that works clears the error.
    with patch("alp.connectors.news_rss._fetch_feed", return_value=_SAMPLE_ATOM):
        list(connector.sync())
    assert connector.sync_status().error is None


def test_a_feed_that_is_not_xml_does_not_stop_the_others(tmp_path):
    connector = _two_feed_connector(tmp_path)

    def fetch(url):
        return "<html><body>Moved" if "tech" in url else _SAMPLE_ATOM

    with patch("alp.connectors.news_rss._fetch_feed", side_effect=fetch):
        docs = list(connector.sync())

    assert [doc.title for doc in docs] == ["Atom Entry"]
    assert "Tech: is not a valid RSS or Atom feed" in connector.sync_status().error


def test_sync_raises_when_every_feed_fails(tmp_path):
    """Regression: a sync whose feeds all failed reported success, empty."""
    connector = _two_feed_connector(tmp_path)
    with (
        patch("alp.connectors.news_rss._fetch_feed", side_effect=_status_error(429)),
        pytest.raises(RuntimeError, match="HTTP 429") as raised,
    ):
        list(connector.sync())
    assert "s3cret" not in str(raised.value)


def test_items_of_a_feed_that_was_down_are_indexed_later(tmp_path, index, monkeypatch):
    """Regression: an item published while its feed was down was older than the
    sync that missed it, so no later sync indexed it."""
    import alp.connectors.news_rss as module

    connector = _two_feed_connector(tmp_path)
    index.set_clock(monkeypatch)
    article = (
        "<title>{0}</title><description>News</description>"
        "<link>https://e.example/{0}</link><pubDate>{1}</pubDate>"
    )
    world = _rss(article.format("World", "Wed, 01 Apr 2026 08:00:00 GMT"))
    tech = _rss(article.format("Tech", "Wed, 01 Apr 2026 10:00:00 GMT"))
    down = {"tech"}

    def fetch(url):
        if "tech" in url and down:
            raise _status_error(503)
        return tech if "tech" in url else world

    monkeypatch.setattr(module, "_fetch_feed", fetch)
    index.now = datetime(2026, 4, 1, 12, 0, tzinfo=UTC)
    index.sync(connector)
    assert index.titles() == ["World"]

    down.clear()
    index.now = datetime(2026, 4, 1, 13, 0, tzinfo=UTC)
    index.sync(connector)
    assert index.titles() == ["Tech", "World"]
    assert index.sync(connector) == 0


def test_a_sync_whose_feeds_all_failed_keeps_its_position(tmp_path, index, monkeypatch):
    """The failed run must not bring the comparison with the last sync back."""
    import alp.connectors.news_rss as module

    connector = _two_feed_connector(tmp_path)
    monkeypatch.setattr(module, "_fetch_feed", lambda url: _rss())
    index.sync(connector)
    monkeypatch.setattr(
        module, "_fetch_feed", MagicMock(side_effect=_status_error(503))
    )
    with pytest.raises(RuntimeError):
        index.sync(connector)
    monkeypatch.setattr(module, "_fetch_feed", lambda url: _SAMPLE_ATOM)
    index.sync(connector)

    assert "Atom Entry" in index.titles()


# ---------------------------------------------------------------------------
# Agent tools
# ---------------------------------------------------------------------------


def _rss_tools(connector) -> dict:
    return {tool.spec.name: tool for tool in connector.agent_tools()}


def _rss_json(result) -> dict:
    import json

    assert result.success, result.content
    return json.loads(result.content)


def test_agent_tools_are_read_only_and_fetch_nothing(tmp_path):
    connector = _two_feed_connector(tmp_path)
    with patch(
        "alp.connectors.news_rss._fetch_feed",
        side_effect=AssertionError("no network"),
    ):
        tools = _rss_tools(connector)
    assert {name: tool.spec.metadata["writes"] for name, tool in tools.items()} == {
        "news_rss_list_feeds": False,
        "news_rss_latest": False,
        "news_rss_search": False,
    }
    # No tool takes a URL: they only read the feeds the user configured.
    for tool in tools.values():
        assert "url" not in tool.spec.parameters["properties"]


def test_list_feeds_shows_hosts_not_urls(tmp_path):
    feeds = _rss_json(
        _rss_tools(_two_feed_connector(tmp_path))["news_rss_list_feeds"].execute()
    )
    assert feeds == {
        "feeds": [
            {"name": "Tech", "host": "tech.example"},
            {"name": "World", "host": "world.example"},
        ]
    }


def test_latest_merges_feeds_newest_first(tmp_path):
    tools = _rss_tools(_two_feed_connector(tmp_path))

    def fetch(url):
        return _SAMPLE_RSS if "tech" in url else _SAMPLE_ATOM

    with patch("alp.connectors.news_rss._fetch_feed", side_effect=fetch) as fetched:
        everything = _rss_json(tools["news_rss_latest"].execute(limit=2))
        one = _rss_json(tools["news_rss_latest"].execute(feed="world"))

    assert [(i["feed"], i["title"]) for i in everything["items"]] == [
        ("World", "Atom Entry"),
        ("Tech", "Article Two"),
        ("Tech", "Article One"),
    ]
    assert everything["items"][0]["published"] == "2026-04-01T15:00:00+00:00"
    assert [i["title"] for i in one["items"]] == ["Atom Entry"]
    assert [c.args[0] for c in fetched.call_args_list] == [
        "https://tech.example/rss?key=s3cret",
        "https://world.example/atom.xml",
        "https://world.example/atom.xml",
    ]


def test_search_matches_title_and_summary(tmp_path):
    tools = _rss_tools(_two_feed_connector(tmp_path))
    with patch("alp.connectors.news_rss._fetch_feed", return_value=_SAMPLE_RSS):
        result = _rss_json(
            tools["news_rss_search"].execute(query="QUANTUM", feed="Tech")
        )
    assert result["total_matches"] == 1
    assert result["items"][0]["title"] == "Article Two"


def test_tool_failures_name_the_feed_not_the_url(tmp_path):
    tools = _rss_tools(_two_feed_connector(tmp_path))

    def fetch(url):
        if "tech" in url:
            raise _status_error(403)
        return _SAMPLE_ATOM

    with patch("alp.connectors.news_rss._fetch_feed", side_effect=fetch):
        partial = _rss_json(tools["news_rss_latest"].execute())
    assert partial["failed_feeds"] == ["Tech: HTTP 403"]

    with patch("alp.connectors.news_rss._fetch_feed", side_effect=_status_error(403)):
        failed = tools["news_rss_latest"].execute(feed="Tech")
    assert failed.success is False
    assert "Tech: HTTP 403" in failed.content
    assert "s3cret" not in failed.content


@pytest.mark.parametrize(
    ("tool", "params", "message"),
    [
        ("news_rss_latest", {"feed": "Sports"}, "No followed feed is named 'Sports'"),
        ("news_rss_search", {}, "'query' must be a non-empty string"),
        ("news_rss_search", {"query": "x", "limit": "all"}, "'limit' must be"),
    ],
)
def test_tools_reject_bad_arguments_without_fetching(tmp_path, tool, params, message):
    tools = _rss_tools(_two_feed_connector(tmp_path))
    with patch("alp.connectors.news_rss._fetch_feed") as fetched:
        result = tools[tool].execute(**params)
    assert result.success is False
    assert message in result.content
    fetched.assert_not_called()

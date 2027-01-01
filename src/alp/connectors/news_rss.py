"""News/RSS connector — aggregate headlines from RSS and Atom feeds.

Uses stdlib xml.etree.ElementTree for parsing (no extra dependencies).
Config file lists feeds to follow. All HTTP calls are in module-level
functions for easy mocking in tests. While connected it gives agents tools
that read and search the configured feeds live; they never fetch any other
URL.
"""

from __future__ import annotations

import hashlib
import http.client
import ipaddress
import json
import logging
import socket

# ElementTree never fetches external entities or DTDs, and expat >= 2.4.1
# (bundled with Python 3.13+) caps entity expansion. Tests pin this.
# nosemgrep: use-defused-xml
import xml.etree.ElementTree as ET
from collections.abc import Iterator
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urljoin, urlparse

import httpx

from alp.connectors._read_items import items_cursor, read_items
from alp.connectors._stubs import BaseConnector, Document, SyncStatus, to_utc
from alp.connectors.agent_tools import (
    ConnectorTool,
    ConnectorToolError,
    bounded_int,
    optional_str,
    require_str,
)
from alp.connectors.html_text import html_to_text
from alp.core.config import DEFAULT_CONFIG_DIR
from alp.core.registry import ConnectorRegistry

if TYPE_CHECKING:
    from alp.tools._stubs import BaseTool

logger = logging.getLogger(__name__)

_DEFAULT_CONFIG_PATH = str(DEFAULT_CONFIG_DIR / "connectors" / "news_rss.json")
_MAX_REDIRECTS = 5
_MAX_FEED_BYTES = 10 * 1024 * 1024
_ATOM = "{http://www.w3.org/2005/Atom}"
_SUMMARY_CHARS = 200
# Items a tool reads per feed when it searches.
_SEARCH_ITEMS_PER_FEED = 200


@dataclass(frozen=True)
class _FeedTarget:
    """A validated URL plus the exact public addresses it may connect to."""

    scheme: str
    hostname: str
    port: int
    request_target: str
    host_header: str
    addresses: tuple[str, ...]


def _resolve_host_addresses(hostname: str, port: int) -> tuple[str, ...]:
    """Resolve once, reject every non-global answer, and return pinned IPs."""
    from alp.security.ssrf import is_private_ip

    try:
        results = socket.getaddrinfo(
            hostname,
            port,
            socket.AF_UNSPEC,
            socket.SOCK_STREAM,
        )
    except socket.gaierror as exc:
        raise ValueError(
            f"RSS feed hostname could not be resolved: {hostname}"
        ) from exc

    addresses: list[str] = []
    for _family, _type, _proto, _canonname, sockaddr in results:
        raw_ip = sockaddr[0].split("%", 1)[0]
        try:
            address = ipaddress.ip_address(raw_ip)
        except ValueError as exc:
            raise ValueError(f"RSS feed resolved to an invalid IP: {raw_ip}") from exc
        # ``is_global`` closes gaps outside the project's original RFC1918
        # list (CGNAT, benchmarking, documentation, and other special ranges).
        if not address.is_global or is_private_ip(str(address)):
            raise ValueError(f"RSS feed resolved to a non-public IP: {address}")
        normalized = str(address)
        if normalized not in addresses:
            addresses.append(normalized)

    if not addresses:
        raise ValueError(f"RSS feed hostname returned no addresses: {hostname}")
    return tuple(addresses)


def _validate_feed_url(url: str) -> _FeedTarget:
    """Reject malformed/private targets and pin the addresses just checked."""
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("Each RSS feed must be an http(s) URL")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("RSS feed URLs must not contain user credentials")
    hostname = parsed.hostname
    if not hostname:
        raise ValueError("Each RSS feed must include a hostname")
    try:
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
    except ValueError as exc:
        raise ValueError("RSS feed URL contains an invalid port") from exc

    from alp.security.ssrf import check_ssrf

    error = check_ssrf(url)
    if error:
        raise ValueError(f"RSS feed URL is not allowed: {error}")

    # IDNA is used consistently for DNS, HTTP Host, TLS SNI, and certificate
    # verification. IP literals are already ASCII and remain unchanged.
    try:
        ipaddress.ip_address(hostname)
        connection_hostname = hostname
    except ValueError:
        try:
            connection_hostname = hostname.encode("idna").decode("ascii")
        except UnicodeError as exc:
            raise ValueError("RSS feed hostname is not valid IDNA") from exc

    addresses = _resolve_host_addresses(connection_hostname, port)
    default_port = 443 if parsed.scheme == "https" else 80
    displayed_host = (
        f"[{connection_hostname}]"
        if ":" in connection_hostname
        else connection_hostname
    )
    host_header = displayed_host if port == default_port else f"{displayed_host}:{port}"
    request_target = parsed.path or "/"
    if parsed.query:
        request_target = f"{request_target}?{parsed.query}"

    return _FeedTarget(
        scheme=parsed.scheme,
        hostname=connection_hostname,
        port=port,
        request_target=request_target,
        host_header=host_header,
        addresses=addresses,
    )


class _PinnedConnectionMixin:
    """Connect to a verified IP while retaining the URL host for HTTP/TLS."""

    def __init__(self, host: str, port: int, *, pinned_ip: str, **kwargs: Any) -> None:
        self._pinned_ip = pinned_ip
        super().__init__(host, port, **kwargs)
        # HTTPConnection.__init__ deliberately installs socket.create_connection
        # as an instance attribute, so replace that hook after initialization.
        self._create_connection = self._create_pinned_connection

    def _create_pinned_connection(self, address, timeout, source_address):
        # Ignore ``address[0]`` so http.client never performs a second DNS
        # lookup. HTTPSConnection still uses ``self.host`` as TLS SNI and for
        # certificate hostname verification.
        return socket.create_connection(
            (self._pinned_ip, address[1]),
            timeout,
            source_address,
        )


class _PinnedHTTPConnection(_PinnedConnectionMixin, http.client.HTTPConnection):
    pass


class _PinnedHTTPSConnection(_PinnedConnectionMixin, http.client.HTTPSConnection):
    pass


def _request_feed(url: str, target: _FeedTarget) -> httpx.Response:
    """GET *url* using only the already-validated addresses in *target*."""
    request = httpx.Request("GET", url)
    last_error: Exception | None = None

    for address in target.addresses:
        connection_cls = (
            _PinnedHTTPSConnection
            if target.scheme == "https"
            else _PinnedHTTPConnection
        )
        connection = connection_cls(
            target.hostname,
            target.port,
            pinned_ip=address,
            timeout=30.0,
        )
        try:
            connection.request(
                "GET",
                target.request_target,
                headers={
                    "Host": target.host_header,
                    "Accept": (
                        "application/rss+xml, application/atom+xml, "
                        "application/xml, text/xml;q=0.9, */*;q=0.1"
                    ),
                    "User-Agent": "ALP-RSS/1.0",
                    "Connection": "close",
                },
            )
            raw_response = connection.getresponse()
            body = raw_response.read(_MAX_FEED_BYTES + 1)
            if len(body) > _MAX_FEED_BYTES:
                raise ValueError(f"RSS feed exceeded {_MAX_FEED_BYTES} response bytes")
            return httpx.Response(
                raw_response.status,
                headers=raw_response.getheaders(),
                content=body,
                request=request,
            )
        except (OSError, http.client.HTTPException) as exc:
            last_error = exc
        finally:
            connection.close()

    raise httpx.RequestError(
        f"Unable to fetch RSS feed from its verified addresses: {last_error}",
        request=request,
    ) from last_error


def _fetch_feed(url: str) -> str:
    """Download feed XML while validating every redirect target."""
    current_url = url
    for _ in range(_MAX_REDIRECTS + 1):
        target = _validate_feed_url(current_url)
        resp = _request_feed(current_url, target)
        if resp.status_code not in {301, 302, 303, 307, 308}:
            resp.raise_for_status()
            return resp.text
        location = resp.headers.get("location", "")
        if not location:
            resp.raise_for_status()
            return resp.text
        current_url = urljoin(current_url, location)
    raise ValueError(f"RSS feed exceeded {_MAX_REDIRECTS} redirects")


def _summary(raw: str) -> str:
    """Item text without markup, cut to ``_SUMMARY_CHARS``.

    Feeds often put HTML in ``description`` and ``summary``; it is converted
    before it is cut, so no half tag is left.
    """
    text = html_to_text(raw) if "<" in raw else raw
    return " ".join(text.split())[:_SUMMARY_CHARS]


def _atom_link(entry: ET.Element) -> str:
    """The entry's page: the ``alternate`` link (a link without ``rel`` is one)."""
    links = entry.findall(f"{_ATOM}link")
    for link in links:
        if link.get("rel", "alternate") == "alternate" and link.get("href"):
            return link.get("href", "").strip()
    return ""


def _parse_rss_items(xml_text: str, max_items: int = 5) -> list[dict[str, str]]:
    """Parse RSS or Atom XML and return up to *max_items* entries."""
    root = ET.fromstring(xml_text)
    items: list[dict[str, str]] = []

    # RSS 2.0: <rss><channel><item>
    for item_el in root.iter("item"):
        if len(items) >= max_items:
            break
        items.append(
            {
                "title": (item_el.findtext("title") or "").strip(),
                "description": _summary(item_el.findtext("description") or ""),
                "link": (item_el.findtext("link") or "").strip(),
                "pubDate": (item_el.findtext("pubDate") or "").strip(),
                "guid": (item_el.findtext("guid") or "").strip(),
            }
        )

    # Atom: <feed><entry>
    if not items:
        for entry_el in root.iter(f"{_ATOM}entry"):
            if len(items) >= max_items:
                break
            summary = (
                entry_el.findtext(f"{_ATOM}summary")
                or entry_el.findtext(f"{_ATOM}content")
                or ""
            )
            updated = (
                entry_el.findtext(f"{_ATOM}updated")
                or entry_el.findtext(f"{_ATOM}published")
                or ""
            )
            items.append(
                {
                    "title": (entry_el.findtext(f"{_ATOM}title") or "").strip(),
                    "description": _summary(summary),
                    "link": _atom_link(entry_el),
                    "pubDate": updated.strip(),
                    "guid": (entry_el.findtext(f"{_ATOM}id") or "").strip(),
                }
            )

    return items


def _doc_id(feed_url: str, item: dict[str, str]) -> str:
    """A stable id for *item*: its feed plus its guid, or else its link.

    An item without either is told apart by its title and date. The feed is
    part of the id because a guid only has to be unique within its feed; it is
    hashed because a private feed's URL can hold a key.
    """
    key = item.get("guid") or item["link"] or f"{item['title']}\n{item['pubDate']}"
    digest = hashlib.sha256(f"{feed_url}\n{key}".encode()).hexdigest()
    return f"news_rss:{digest[:32]}"


def _item_version(item: dict[str, str]) -> str:
    """A hash of everything the feed says about *item*; an edit changes it."""
    return hashlib.sha256(json.dumps(item, sort_keys=True).encode()).hexdigest()[:16]


def _parse_pub_date(date_str: str) -> datetime | None:
    """Best-effort parse of an RSS pubDate or Atom updated timestamp.

    Returns an aware datetime; a date without a zone is read as UTC.
    """
    if not date_str:
        return None
    try:
        parsed = parsedate_to_datetime(date_str)
    except (ValueError, TypeError):
        try:
            parsed = datetime.fromisoformat(date_str.replace("Z", "+00:00"))
        except (ValueError, TypeError):
            return None
    return (parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)).astimezone(UTC)


def _feed_failure(exc: Exception) -> str:
    """Why a feed failed, without its URL: a private feed's URL can hold a key."""
    if isinstance(exc, httpx.HTTPStatusError):
        return f"HTTP {exc.response.status_code}"
    if isinstance(exc, httpx.RequestError):
        return "could not be reached"
    if isinstance(exc, ET.ParseError):
        return "is not a valid RSS or Atom feed"
    if isinstance(exc, ValueError):
        return str(exc)
    return type(exc).__name__


def _read_feed(url: str, max_items: int) -> list[dict[str, str]]:
    """Fetch and parse one feed."""
    return _parse_rss_items(_fetch_feed(url), max_items=max_items)


@ConnectorRegistry.register("news_rss")
class NewsRSSConnector(BaseConnector):
    """Aggregate headlines from configured RSS/Atom feeds."""

    connector_id = "news_rss"
    display_name = "News / RSS"
    auth_type = "local"
    cursor_expires = False
    public_source = True

    def __init__(self, *, config_path: str = _DEFAULT_CONFIG_PATH) -> None:
        self._config_path = Path(config_path)
        self._status = SyncStatus()

    def _load_config(self) -> list[dict[str, str]]:
        """Load feed list from disk."""
        data = json.loads(self._config_path.read_text(encoding="utf-8"))
        return data.get("feeds", [])

    def configure(self, feeds: list[dict[str, Any]]) -> None:
        """Validate and persist RSS feed configuration from the connect UI."""
        normalized: list[dict[str, str]] = []
        for feed in feeds:
            if not isinstance(feed, dict):
                continue
            url = str(feed.get("url", "")).strip()
            _validate_feed_url(url)
            parsed = urlparse(url)
            name = str(feed.get("name", "")).strip() or parsed.netloc
            normalized.append({"name": name, "url": url})
        if not normalized:
            raise ValueError("At least one RSS feed URL is required")
        from alp.security.file_utils import secure_write_json

        secure_write_json(self._config_path, {"feeds": normalized})

    def is_connected(self) -> bool:
        if not self._config_path.exists():
            return False
        try:
            feeds = self._load_config()
            return len(feeds) > 0
        except (json.JSONDecodeError, OSError):
            return False

    def disconnect(self) -> None:
        if self._config_path.exists():
            self._config_path.unlink()

    def sync(
        self, *, since: datetime | None = None, cursor: str | None = None
    ) -> Iterator[Document]:
        """Yield Documents for recent items across all configured feeds.

        *cursor* lists the items the last sync read. Every other item in a feed
        is read, however old its date is: a feed that was down then, or that
        publishes late, still holds items no sync has read. Without a cursor
        (the digest), *since* skips items dated before it.

        A feed that fails is skipped and named in ``sync_status().error``;
        when every feed fails the sync raises instead of reporting success.
        """
        feeds = self._load_config()
        read = read_items(cursor)
        in_feeds: dict[str, str] = {}
        since_utc = to_utc(since) if since is not None else None
        self._status.error = None
        failures: list[str] = []
        attempted = 0

        for feed in feeds:
            feed_name = feed.get("name", "Unknown Feed")
            feed_url = feed.get("url", "")
            if not feed_url:
                continue

            attempted += 1
            try:
                items = _read_feed(feed_url, max_items=5)
            except (httpx.HTTPError, ValueError, ET.ParseError) as exc:
                failures.append(f"{feed_name}: {_feed_failure(exc)}")
                logger.warning("RSS feed %s failed: %s", feed_name, failures[-1])
                continue

            for item in items:
                pub_dt = _parse_pub_date(item["pubDate"])
                doc_id = _doc_id(feed_url, item)
                version = _item_version(item)

                if cursor is not None:
                    if read.get(doc_id) == version:
                        in_feeds[doc_id] = version
                        continue
                # Filter by since if the date is parseable
                elif since_utc and pub_dt and pub_dt < since_utc:
                    continue

                title = item["title"] or "Untitled"

                yield Document(
                    doc_id=doc_id,
                    source="news_rss",
                    doc_type="article",
                    content=item["description"],
                    title=title,
                    timestamp=pub_dt or datetime.now(UTC),
                    url=item["link"] or None,
                    metadata={"feed_name": feed_name},
                )
                in_feeds[doc_id] = version

        if failures:
            message = "Could not fetch " + "; ".join(failures)
            if len(failures) == attempted:
                raise RuntimeError(message)
            self._status.error = message
        self._last_cursor = items_cursor(in_feeds)
        self._status.state = "idle"
        self._status.last_sync = datetime.now(UTC)

    def sync_status(self) -> SyncStatus:
        return replace(self._status, cursor=self._last_cursor)

    # ------------------------------------------------------------------
    # Agent tools (read only)
    # ------------------------------------------------------------------

    def agent_tools(self) -> list[BaseTool]:
        """Read and search the configured feeds. Nothing is fetched here."""
        feed = {
            "type": "string",
            "description": (
                "Only this feed: its name as news_rss_list_feeds returns it. "
                "Defaults to every configured feed."
            ),
        }

        def tool(
            name: str,
            description: str,
            handler: Any,
            properties: dict[str, Any] | None = None,
            required: tuple[str, ...] = (),
        ) -> ConnectorTool:
            parameters: dict[str, Any] = {
                "type": "object",
                "properties": properties or {},
                "additionalProperties": False,
            }
            if required:
                parameters["required"] = list(required)
            return ConnectorTool(
                connector_id=self.connector_id,
                connector_name=self.display_name,
                name=name,
                description=description,
                handler=handler,
                parameters=parameters,
                timeout_seconds=120.0,
            )

        return [
            tool(
                "news_rss_list_feeds",
                "List the RSS and Atom feeds the user follows (name and host).",
                self._tool_list_feeds,
            ),
            tool(
                "news_rss_latest",
                "Fetch the latest items of the followed feeds, or of one feed, "
                "newest first: title, summary, link and date.",
                self._tool_latest,
                {
                    "feed": feed,
                    "limit": {
                        "type": "integer",
                        "description": "Items per feed (default 10, at most 50).",
                    },
                },
            ),
            tool(
                "news_rss_search",
                "Search the current items of the followed feeds for text in "
                "their title or summary (case-insensitive), newest first.",
                self._tool_search,
                {
                    "query": {"type": "string", "description": "Text to find."},
                    "feed": feed,
                    "limit": {
                        "type": "integer",
                        "description": "Maximum items (default 20, at most 50).",
                    },
                },
                ("query",),
            ),
        ]

    def _tool_feeds(self, name: str | None) -> list[dict[str, str]]:
        try:
            feeds = [
                feed
                for feed in self._load_config()
                if isinstance(feed, dict) and feed.get("url")
            ]
        except (OSError, json.JSONDecodeError, AttributeError):
            raise ConnectorToolError("The feed list could not be read.") from None
        if name is None:
            return feeds
        wanted = name.casefold()
        chosen = [f for f in feeds if str(f.get("name", "")).casefold() == wanted]
        if not chosen:
            names = ", ".join(str(f.get("name", "")) for f in feeds)
            raise ConnectorToolError(
                f"No followed feed is named {name!r}. Feeds: {names}."
            )
        return chosen

    def _tool_items(
        self, feeds: list[dict[str, str]], max_items: int
    ) -> tuple[list[dict[str, Any]], list[str]]:
        """Fetch *feeds*; return their items and the failures, newest first."""
        items: list[dict[str, Any]] = []
        failures: list[str] = []
        for feed in feeds:
            name = str(feed.get("name") or "Unknown Feed")
            try:
                parsed = _read_feed(str(feed["url"]), max_items=max_items)
            except (httpx.HTTPError, ValueError, ET.ParseError) as exc:
                failures.append(f"{name}: {_feed_failure(exc)}")
                continue
            for item in parsed:
                published = _parse_pub_date(item["pubDate"])
                items.append(
                    {
                        "feed": name,
                        "title": item["title"],
                        "summary": item["description"],
                        "link": item["link"],
                        "published": published.isoformat() if published else None,
                    }
                )
        if failures and not items:
            raise ConnectorToolError("Could not fetch " + "; ".join(failures))
        # ISO dates in UTC sort as text; undated items go last.
        items.sort(key=lambda item: item["published"] or "", reverse=True)
        return items, failures

    def _tool_list_feeds(self, **_params: Any) -> dict[str, Any]:
        return {
            "feeds": [
                {
                    "name": str(feed.get("name", "")),
                    "host": urlparse(str(feed["url"])).hostname or "",
                }
                for feed in self._tool_feeds(None)
            ]
        }

    def _tool_latest(self, **params: Any) -> dict[str, Any]:
        feeds = self._tool_feeds(optional_str(params, "feed", max_len=500))
        limit = bounded_int(params, "limit", default=10, low=1, high=50)
        items, failures = self._tool_items(feeds, max_items=limit)
        return {"items": items, "failed_feeds": failures}

    def _tool_search(self, **params: Any) -> dict[str, Any]:
        query = require_str(params, "query", max_len=500).casefold()
        feeds = self._tool_feeds(optional_str(params, "feed", max_len=500))
        limit = bounded_int(params, "limit", default=20, low=1, high=50)
        items, failures = self._tool_items(feeds, max_items=_SEARCH_ITEMS_PER_FEED)
        matches = [
            item
            for item in items
            if query in item["title"].casefold() or query in item["summary"].casefold()
        ]
        return {
            "total_matches": len(matches),
            "items": matches[:limit],
            "failed_feeds": failures,
        }

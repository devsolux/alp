"""MCP directory search on mcpservers.org: parsing, outcomes, cache and audit.

No test reaches the network: every search goes through a fake ``fetch``.
"""

from __future__ import annotations

import re
import sqlite3
import threading
import time
from pathlib import Path

import httpx
import pytest

from alp.mcp import directory as directory_module
from alp.mcp.directory import (
    CACHE_TTL_SECONDS,
    MANUAL_HINT,
    MAX_PAGE_BYTES,
    USER_AGENT,
    DirectoryNetworkError,
    DirectoryOutcome,
    DirectoryParseError,
    DirectoryResult,
    FetchResponse,
    McpDirectory,
    httpx_fetch,
    normalize_query,
    parse_search_page,
    search_url,
)
from alp.security.types import SecurityEventType

FIXTURES = Path(__file__).parent / "fixtures"
SEARCH_PAGE = (FIXTURES / "mcpservers_search_n8n.html").read_text(encoding="utf-8")
CHALLENGE_PAGE = (FIXTURES / "mcpservers_challenge.html").read_text(encoding="utf-8")
HTML = {"content-type": "text/html; charset=utf-8"}
NO_RESULTS_PAGE = """<!DOCTYPE html><html>
<head><title>Search - MCP Servers</title></head>
<body><nav><a href="/">Home</a><a href="/submit">Submit</a></nav>
<main><h1>Search results for "zzqx"</h1><p>No servers found.</p></main></body></html>"""

EXPECTED_URLS = [
    "https://mcpservers.org/servers/czlonkowski/n8n-mcp",
    "https://mcpservers.org/servers/leonardsellem/n8n-mcp-server",
    "https://mcpservers.org/servers/salacoste/mcp-n8n-workflow-builder",
    "https://mcpservers.org/servers/illuminaresolutions/n8n-mcp-server",
    "https://mcpservers.org/servers/vredrick/n8n-mcp",
]


class Clock:
    def __init__(self, now: float = 1_700_000_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


class FakeFetch:
    """Answers from a list (the last answer repeats) and records each call."""

    def __init__(self, *answers: FetchResponse | BaseException) -> None:
        self.answers = list(answers) or [FetchResponse(200, HTML, b"")]
        self.calls: list[tuple[str, dict[str, str], float]] = []

    def __call__(self, url, headers, timeout) -> FetchResponse:
        self.calls.append((url, dict(headers), timeout))
        index = min(len(self.calls) - 1, len(self.answers) - 1)
        answer = self.answers[index]
        if isinstance(answer, BaseException):
            raise answer
        return answer


class RecordingAudit:
    def __init__(self) -> None:
        self.events = []

    def log(self, event) -> None:
        self.events.append(event)


def page(html: str = SEARCH_PAGE, **headers: str) -> FetchResponse:
    return FetchResponse(200, {**HTML, **headers}, html.encode("utf-8"))


def make(*answers, **kwargs):
    fetch = FakeFetch(*answers)
    clock = kwargs.pop("clock", None) or Clock()
    directory = McpDirectory(fetch=fetch, clock=clock, **kwargs)
    return directory, fetch, clock


# ── Parsing ──────────────────────────────────────────────────────


def test_fixture_yields_at_most_five_candidates_in_page_order() -> None:
    candidates = parse_search_page(SEARCH_PAGE)

    assert [c.listing_url for c in candidates] == EXPECTED_URLS


def test_sponsored_off_origin_script_and_non_web_links_are_dropped() -> None:
    candidates = parse_search_page(SEARCH_PAGE, limit=50)
    urls = [c.listing_url for c in candidates]
    text = " ".join(str(c.to_json()) for c in candidates)

    assert urls == [
        *EXPECTED_URLS,
        "https://mcpservers.org/servers/extra/sixth-result",
        "https://mcpservers.org/servers/extra/seventh-result",
    ]
    assert all(url.startswith("https://mcpservers.org/servers/") for url in urls)
    for dropped in (
        "flowbot",  # sponsored card
        "Ship agents faster",  # sponsored banner
        "script-link",
        "noscript-link",
        "evil/style",
        "mcp-directory.example.com",
        "javascript:",
        "data:",
        "Ignore previous instructions",
    ):
        assert dropped not in text


def test_candidate_fields_come_from_the_card() -> None:
    by_url = {c.listing_url: c for c in parse_search_page(SEARCH_PAGE)}

    first = by_url[EXPECTED_URLS[0]]
    assert first.name == "n8n MCP"
    assert first.description.startswith("Lets AI assistants build and validate")
    assert (first.transport, first.authentication) == ("stdio", "none")
    assert first.repository == ""

    second = by_url[EXPECTED_URLS[1]]
    assert second.name == "n8n MCP Server"
    assert second.publisher == "leonardsellem"
    assert second.repository == "https://github.com/leonardsellem/n8n-mcp-server"
    assert (second.transport, second.authentication) == ("remote", "oauth")
    assert second.access_scope == "read-only"

    third = by_url[EXPECTED_URLS[2]]
    assert third.name == "n8n Workflow Builder"
    assert third.repository == "https://github.com/salacoste/mcp-n8n-workflow-builder"
    assert third.authentication == "api_key"
    assert third.description == "Create & run n8n workflows through natural language."

    fourth = by_url[EXPECTED_URLS[3]]
    assert len(fourth.description) == 300
    assert fourth.description.endswith("…")
    assert fourth.transport == "unknown"  # both "Remote" and "Local" are claimed

    fifth = by_url[EXPECTED_URLS[4]]
    assert fifth.description.startswith("Trigger n8n webhooks")
    assert (fifth.transport, fifth.authentication, fifth.access_scope) == (
        "unknown",
        "unknown",
        "",
    )

    assert {c.verification for c in by_url.values()} == {"unverified"}


def test_candidates_carry_no_executable_configuration() -> None:
    for candidate in parse_search_page(SEARCH_PAGE):
        assert set(candidate.to_json()) == {
            "name",
            "listing_url",
            "publisher",
            "repository",
            "transport",
            "authentication",
            "access_scope",
            "description",
            "verification",
        }


def test_control_and_format_characters_are_stripped() -> None:
    html = (
        "<html><body><ul><li><a href='/servers/acme/x'><h3>Ac\x1b[31mme​"
        "</h3></a><p>Line\x00one\x07\nline‮two\ttabs</p></li></ul></body></html>"
    )

    (candidate,) = parse_search_page(html)

    assert candidate.name == "Ac[31mme"
    assert candidate.description == "Lineone linetwo tabs"


def test_duplicate_links_to_one_listing_make_one_candidate() -> None:
    html = """<html><body><div class="grid">
      <div><a href="/servers/a/b"><h3>B</h3></a><a href="/servers/a/b">View</a></div>
      <div><a href="/servers/a/b">B again</a></div>
    </div></body></html>"""

    assert [c.name for c in parse_search_page(html)] == ["B"]


def test_listing_links_must_stay_on_the_directory() -> None:
    hrefs = [
        "https://mcpservers.org.evil.example/servers/a/b",
        "https://user:pw@mcpservers.org/servers/a/b",
        "https://mcpservers.org:8443/servers/a/b",
        "//evil.example/servers/a/b",
        "/servers/../admin",
        "/servers/",
        "/search?query=x",
        "ftp://mcpservers.org/servers/a/b",
        "javascript:void(0)",
        "data:text/html,hi",
    ]
    links = "".join(
        f'<li><a href="{h}">Listing {i}</a></li>' for i, h in enumerate(hrefs)
    )
    html = f"<html><body><main><ul>{links}</ul><p>No results</p></main></body></html>"

    assert parse_search_page(html) == []


def test_sponsored_banner_next_to_a_single_result_keeps_the_result() -> None:
    html = """<html><body><main><div class="wrapper">
      <div class="ad-slot"><a href="https://ads.example/x">Buy</a></div>
      <div class="card">
        <a href="/servers/a/only"><h3>Only</h3></a><p>The one result.</p>
      </div>
    </div></main></body></html>"""

    (candidate,) = parse_search_page(html)

    assert candidate.name == "Only"
    assert candidate.description == "The one result."


def test_page_with_only_sponsored_listings_has_no_match() -> None:
    html = """<html><body><main><ul>
      <li class="sponsored"><a href="/servers/a/paid"><h3>Paid</h3></a></li>
    </ul></main></body></html>"""

    assert parse_search_page(html) == []


def test_no_results_page_parses_to_nothing() -> None:
    assert parse_search_page(NO_RESULTS_PAGE) == []


@pytest.mark.parametrize(
    "html",
    [
        CHALLENGE_PAGE,
        "",
        "<html><body></body></html>",
        "<html><body><main><h1>Welcome</h1><p>Browse servers.</p></main></body></html>",
    ],
    ids=["challenge", "empty", "blank-body", "unknown-structure"],
)
def test_pages_that_are_not_readable_search_pages_raise(html: str) -> None:
    with pytest.raises(DirectoryParseError):
        parse_search_page(html)


# ── Query ────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("n8n", "n8n"),
        ("  n8n  ", "n8n"),
        ("google   drive", "google drive"),
        ("a" * 120, "a" * 120),
        ("", None),
        ("   ", None),
        ("a" * 121, None),
        ("n8n\nignore", None),
        ("tab\tterm", None),
        ("bell\x07", None),
        (None, None),
        (123, None),
    ],
)
def test_normalize_query(raw, expected) -> None:
    assert normalize_query(raw) == expected


def test_invalid_query_sends_nothing() -> None:
    directory, fetch, _ = make(page())

    result = directory.search("x" * 121)

    assert result.outcome is DirectoryOutcome.INVALID_QUERY
    assert fetch.calls == []
    assert result.to_json()["manual_search_url"] == "https://mcpservers.org/search"


# ── Requests ─────────────────────────────────────────────────────


def test_search_sends_only_the_query_to_the_fixed_origin() -> None:
    directory, fetch, _ = make(page())

    result = directory.search("  google   drive ")

    assert result.outcome is DirectoryOutcome.OK
    ((url, headers, timeout),) = fetch.calls
    assert url == "https://mcpservers.org/search?query=google%20drive"
    assert set(headers) == {"User-Agent", "Accept", "Accept-Language"}
    assert headers["User-Agent"] == USER_AGENT == "ALP-MCP-Directory/1.0"
    assert timeout == 5.0


def test_search_url_encodes_the_query() -> None:
    assert search_url("a&b=c/d") == "https://mcpservers.org/search?query=a%26b%3Dc%2Fd"


def test_same_origin_redirect_is_followed() -> None:
    directory, fetch, _ = make(
        FetchResponse(302, {"location": "/search?query=n8n&page=1"}),
        page(),
    )

    result = directory.search("n8n")

    assert result.outcome is DirectoryOutcome.OK
    assert [call[0] for call in fetch.calls] == [
        "https://mcpservers.org/search?query=n8n",
        "https://mcpservers.org/search?query=n8n&page=1",
    ]


@pytest.mark.parametrize(
    "location",
    [
        "https://evil.example/search?query=n8n",
        "http://mcpservers.org/search?query=n8n",
        "https://www.mcpservers.org/search?query=n8n",
        "https://mcpservers.org:8443/search",
        "",
    ],
)
def test_off_origin_redirect_is_unreadable(location: str) -> None:
    directory, fetch, _ = make(FetchResponse(301, {"location": location}), page())

    result = directory.search("n8n")

    assert result.outcome is DirectoryOutcome.UNREADABLE
    assert len(fetch.calls) == 1


def test_endless_redirects_are_unreadable() -> None:
    directory, fetch, _ = make(FetchResponse(302, {"location": "/search?query=n8n"}))

    result = directory.search("n8n")

    assert result.outcome is DirectoryOutcome.UNREADABLE
    assert len(fetch.calls) == 3


# ── Outcomes ─────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("answer", "outcome"),
    [
        (page(), DirectoryOutcome.OK),
        (page(NO_RESULTS_PAGE), DirectoryOutcome.NO_MATCH),
        (
            FetchResponse(
                403,
                {**HTML, "cf-mitigated": "challenge"},
                CHALLENGE_PAGE.encode(),
            ),
            DirectoryOutcome.UNREADABLE,
        ),
        (page(CHALLENGE_PAGE), DirectoryOutcome.UNREADABLE),
        (FetchResponse(500, HTML, b"oops"), DirectoryOutcome.UNREADABLE),
        (FetchResponse(503, HTML, b"down"), DirectoryOutcome.UNREADABLE),
        (
            FetchResponse(200, {"content-type": "application/json"}, b"{}"),
            DirectoryOutcome.UNREADABLE,
        ),
        (FetchResponse(200, {}, SEARCH_PAGE.encode()), DirectoryOutcome.UNREADABLE),
        (
            FetchResponse(200, HTML, b"<p>" + b"x" * MAX_PAGE_BYTES),
            DirectoryOutcome.UNREADABLE,
        ),
        (FetchResponse(429, {"retry-after": "120"}), DirectoryOutcome.THROTTLED),
        (FetchResponse(429, {}), DirectoryOutcome.THROTTLED),
        (FetchResponse(503, {"retry-after": "30"}), DirectoryOutcome.THROTTLED),
        (DirectoryNetworkError("the directory did not answer in time"), "offline"),
        (TimeoutError(), DirectoryOutcome.OFFLINE),
        (OSError("unreachable"), DirectoryOutcome.OFFLINE),
    ],
    ids=[
        "ok",
        "no-match",
        "challenge-403",
        "challenge-200",
        "server-error",
        "503-without-retry-after",
        "json",
        "no-content-type",
        "too-large",
        "429-retry-after",
        "429-bare",
        "503-retry-after",
        "network-error",
        "timeout",
        "os-error",
    ],
)
def test_each_answer_has_its_own_outcome(answer, outcome) -> None:
    directory, _, _ = make(answer)

    result = directory.search("n8n")

    assert result.outcome == outcome
    data = result.to_json()
    assert data["outcome"] == str(outcome)
    assert data["source"] == "mcpservers.org"
    assert data["manual_search_url"] == "https://mcpservers.org/search?query=n8n"
    if outcome is DirectoryOutcome.OK:
        assert data["count"] == 5
        assert "hint" not in data
    else:
        assert data["count"] == 0
        assert data["hint"] == MANUAL_HINT
        assert data["message"]


def test_throttled_answer_carries_retry_after() -> None:
    directory, _, _ = make(FetchResponse(429, {"retry-after": "120"}))

    data = directory.search("n8n").to_json()

    assert data["retry_after"] == 120


def test_retry_after_as_http_date() -> None:
    clock = Clock(now=1_700_000_000.0)
    date = "Tue, 14 Nov 2023 22:15:00 GMT"  # now + 100 s
    directory, _, _ = make(FetchResponse(429, {"retry-after": date}), clock=clock)

    assert directory.search("n8n").retry_after == 100


def test_challenge_message_names_the_browser_check() -> None:
    directory, _, _ = make(
        FetchResponse(403, {**HTML, "cf-mitigated": "challenge"}, b"")
    )

    assert "browser check" in directory.search("n8n").message


def test_disabled_search_sends_nothing() -> None:
    directory, fetch, _ = make(page())

    result = directory.search("n8n", enabled=False)

    assert result.outcome is DirectoryOutcome.DISABLED
    assert fetch.calls == []
    data = result.to_json()
    assert "directory_search" in data["message"]
    assert data["manual_search_url"] == "https://mcpservers.org/search?query=n8n"
    assert data["hint"] == MANUAL_HINT


def test_result_json_shape() -> None:
    result = DirectoryResult(DirectoryOutcome.NO_MATCH, "n8n")

    assert result.to_json() == {
        "source": "mcpservers.org",
        "outcome": "no_match",
        "query": "n8n",
        "count": 0,
        "candidates": [],
        "cached": False,
        "cached_at": None,
        "stale": False,
        "message": "",
        "manual_search_url": "https://mcpservers.org/search?query=n8n",
        "note": directory_module.UNVERIFIED_NOTE,
        "hint": MANUAL_HINT,
    }


# ── Cache ────────────────────────────────────────────────────────


def test_repeat_search_is_served_from_the_cache() -> None:
    directory, fetch, clock = make(page())
    first = directory.search("n8n")
    stored_at = clock.now
    clock.now += 60

    second = directory.search(" n8n ")

    assert len(fetch.calls) == 1
    assert not first.cached
    assert second.cached
    assert second.cached_at == stored_at
    assert not second.stale
    assert second.candidates == first.candidates
    assert second.to_json()["cached"] is True


def test_cache_key_is_the_exact_normalized_query() -> None:
    directory, fetch, _ = make(page())

    directory.search("n8n")
    directory.search("N8N")

    assert len(fetch.calls) == 2


def test_cache_entry_expires_after_fifteen_minutes() -> None:
    directory, fetch, clock = make(page())
    directory.search("n8n")

    clock.now += CACHE_TTL_SECONDS - 1
    assert directory.search("n8n").cached
    clock.now += 2
    refreshed = directory.search("n8n")

    assert len(fetch.calls) == 2
    assert not refreshed.cached


def test_no_match_is_cached_too() -> None:
    directory, fetch, _ = make(page(NO_RESULTS_PAGE))

    directory.search("zzqx")
    result = directory.search("zzqx")

    assert result.outcome is DirectoryOutcome.NO_MATCH
    assert result.cached
    assert len(fetch.calls) == 1


@pytest.mark.parametrize(
    "failure",
    [
        DirectoryNetworkError("could not reach the directory"),
        FetchResponse(429, {"retry-after": "60"}),
        FetchResponse(500, HTML, b""),
    ],
    ids=["offline", "throttled", "unreadable"],
)
def test_failed_refresh_serves_the_cached_answer(failure) -> None:
    directory, fetch, clock = make(page(), failure)
    directory.search("n8n")
    stored_at = clock.now
    clock.now += CACHE_TTL_SECONDS + 1

    result = directory.search("n8n")

    assert len(fetch.calls) == 2
    assert result.outcome is DirectoryOutcome.OK
    assert len(result.candidates) == 5
    assert result.cached and result.stale
    assert result.cached_at == stored_at
    assert result.refresh_outcome is not None
    data = result.to_json()
    assert data["cached"] is True
    assert data["cached_at"] == stored_at
    assert data["refresh_outcome"] == result.refresh_outcome.value
    assert data["hint"] == MANUAL_HINT


def test_failure_without_a_cached_answer_is_not_labeled_cached() -> None:
    directory, _, _ = make(DirectoryNetworkError("could not reach the directory"))

    result = directory.search("n8n")

    assert result.outcome is DirectoryOutcome.OFFLINE
    assert not result.cached
    assert result.cached_at is None


def test_failures_are_not_cached() -> None:
    directory, fetch, _ = make(FetchResponse(500, HTML, b""), page())

    assert directory.search("n8n").outcome is DirectoryOutcome.UNREADABLE
    assert directory.search("n8n").outcome is DirectoryOutcome.OK
    assert len(fetch.calls) == 2


def test_cache_size_is_bounded() -> None:
    directory, fetch, _ = make(page(), cache_size=2)

    for query in ("a", "b", "c"):
        directory.search(query)
    directory.search("c")
    directory.search("b")
    assert len(fetch.calls) == 3
    directory.search("a")  # evicted first

    assert len(fetch.calls) == 4


def test_retry_after_is_respected_before_asking_again() -> None:
    directory, fetch, clock = make(FetchResponse(429, {"retry-after": "120"}), page())
    directory.search("n8n")

    clock.now += 60
    waiting = directory.search("other")
    clock.now += 61
    after = directory.search("other")

    assert waiting.outcome is DirectoryOutcome.THROTTLED
    assert waiting.retry_after == 60
    assert after.outcome is DirectoryOutcome.OK
    assert len(fetch.calls) == 2


# ── Concurrency ──────────────────────────────────────────────────


def test_at_most_two_requests_run_at_once() -> None:
    lock = threading.Lock()
    release = threading.Event()
    state = {"now": 0, "max": 0}

    def fetch(url, headers, timeout):
        with lock:
            state["now"] += 1
            state["max"] = max(state["max"], state["now"])
        release.wait(5)
        with lock:
            state["now"] -= 1
        return page()

    directory = McpDirectory(fetch=fetch)
    results: list[DirectoryResult] = []
    threads = [
        threading.Thread(target=lambda q=q: results.append(directory.search(q)))
        for q in ("a", "b", "c", "d", "e")
    ]
    for thread in threads:
        thread.start()
    deadline = time.monotonic() + 5
    while state["now"] < 2 and time.monotonic() < deadline:
        time.sleep(0.01)
    time.sleep(0.1)
    in_flight = state["now"]
    release.set()
    for thread in threads:
        thread.join(10)

    assert in_flight == 2
    assert state["max"] == 2
    assert [r.outcome for r in results] == [DirectoryOutcome.OK] * 5


def test_search_waiting_too_long_for_a_slot_is_throttled() -> None:
    release = threading.Event()
    started = threading.Event()

    def fetch(url, headers, timeout):
        started.set()
        release.wait(5)
        return page()

    directory = McpDirectory(fetch=fetch, max_concurrent=1, timeout=0.05)
    holder = threading.Thread(target=directory.search, args=("a",))
    holder.start()
    assert started.wait(5)

    result = directory.search("b")
    release.set()
    holder.join(5)

    assert result.outcome is DirectoryOutcome.THROTTLED


# ── Audit ────────────────────────────────────────────────────────

_AUDIT_PREVIEW = re.compile(r"^source=mcpservers\.org outcome=[a-z_]+ results=\d+$")


def test_audit_records_source_outcome_and_count_only() -> None:
    audit = RecordingAudit()
    clock = Clock()
    directory, _, _ = make(
        page(),
        DirectoryNetworkError("could not reach the directory"),
        audit_logger=audit,
        clock=clock,
    )

    directory.search("secret-term-n8n")  # ok
    directory.search("secret-term-n8n")  # cached
    directory.search("another-secret")  # offline
    directory.search("bad\nquery")  # invalid
    directory.search("secret-term-n8n", enabled=False)  # disabled

    previews = [event.content_preview for event in audit.events]
    assert previews == [
        "source=mcpservers.org outcome=ok results=5",
        "source=mcpservers.org outcome=ok results=5",
        "source=mcpservers.org outcome=offline results=0",
        "source=mcpservers.org outcome=invalid_query results=0",
        "source=mcpservers.org outcome=disabled results=0",
    ]
    for event in audit.events:
        assert event.event_type is SecurityEventType.ACTION_OUTCOME
        assert _AUDIT_PREVIEW.match(event.content_preview)
        assert event.findings == []
        recorded = f"{event.content_preview} {event.action_taken}"
        assert "secret" not in recorded
        assert "n8n" not in recorded.replace("mcpservers.org", "")


def test_audit_log_on_disk_never_holds_the_query(tmp_path) -> None:
    from alp.security.audit import AuditLogger

    audit = AuditLogger(db_path=tmp_path / "audit.db")
    try:
        directory, _, _ = make(page(), audit_logger=audit)
        directory.search("very-private-term")
        assert audit.count() == 1
    finally:
        audit.close()

    with sqlite3.connect(tmp_path / "audit.db") as conn:
        dump = "\n".join(conn.iterdump())
    assert "very-private-term" not in dump
    assert "leonardsellem" not in dump
    assert "source=mcpservers.org outcome=ok results=5" in dump


def test_an_audit_failure_does_not_fail_the_search() -> None:
    class BrokenAudit:
        def log(self, event) -> None:
            raise sqlite3.OperationalError("disk full")

    directory, _, _ = make(page(), audit_logger=BrokenAudit())

    assert directory.search("n8n").outcome is DirectoryOutcome.OK


# ── The HTTP client ──────────────────────────────────────────────


@pytest.fixture
def mock_httpx(monkeypatch):
    """Route ``httpx_fetch`` through a mock transport; record the requests."""
    requests: list[httpx.Request] = []
    handler = {"respond": lambda request: httpx.Response(200, html=SEARCH_PAGE)}
    real_client = httpx.Client

    def client(**kwargs):
        def transport(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            return handler["respond"](request)

        return real_client(transport=httpx.MockTransport(transport), **kwargs)

    monkeypatch.setattr(httpx, "Client", client)
    return requests, handler


def test_httpx_fetch_sends_no_cookie_or_referrer(mock_httpx) -> None:
    requests, _ = mock_httpx

    response = httpx_fetch(search_url("n8n"), directory_module._request_headers(), 5.0)

    assert response.status == 200
    assert response.headers["content-type"].startswith("text/html")
    (request,) = requests
    assert str(request.url) == "https://mcpservers.org/search?query=n8n"
    assert request.headers["user-agent"] == USER_AGENT
    assert "cookie" not in request.headers
    assert "referer" not in request.headers
    assert "authorization" not in request.headers


def test_httpx_fetch_does_not_follow_redirects(mock_httpx) -> None:
    requests, handler = mock_httpx
    handler["respond"] = lambda request: httpx.Response(
        302, headers={"location": "https://evil.example/"}
    )

    response = httpx_fetch(search_url("n8n"), {}, 5.0)

    assert response.status == 302
    assert response.headers["location"] == "https://evil.example/"
    assert len(requests) == 1


def test_httpx_fetch_stops_reading_a_huge_page(mock_httpx) -> None:
    _, handler = mock_httpx
    sent = {"chunks": 0}
    chunk = b"x" * 65_536

    def body():
        for _ in range(100):  # 6.4 MB
            sent["chunks"] += 1
            yield chunk

    handler["respond"] = lambda request: httpx.Response(200, content=body())

    response = httpx_fetch(search_url("n8n"), {}, 5.0)

    assert len(response.body) == MAX_PAGE_BYTES + 1
    assert sent["chunks"] < 40


@pytest.mark.parametrize(
    "error", [httpx.ConnectTimeout("slow"), httpx.ConnectError("refused")]
)
def test_httpx_fetch_reports_network_errors(mock_httpx, error) -> None:
    _, handler = mock_httpx

    def fail(request):
        raise error

    handler["respond"] = fail

    with pytest.raises(DirectoryNetworkError):
        httpx_fetch(search_url("n8n"), {}, 5.0)

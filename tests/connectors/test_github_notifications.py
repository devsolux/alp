"""Tests for GitHubNotificationsConnector — GitHub REST API."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from unittest.mock import patch

import pytest

from alp.connectors._stubs import Document
from alp.core.registry import ConnectorRegistry


def test_github_notifications_registered():
    """GitHubNotificationsConnector is discoverable via ConnectorRegistry."""
    from alp.connectors.github_notifications import (
        GitHubNotificationsConnector,
    )

    ConnectorRegistry.register_value(
        "github_notifications", GitHubNotificationsConnector
    )
    assert ConnectorRegistry.contains("github_notifications")
    cls = ConnectorRegistry.get("github_notifications")
    assert cls.connector_id == "github_notifications"
    assert cls.auth_type == "token"


_NOTIFICATIONS_RESPONSE = [
    {
        "id": "1001",
        "reason": "review_requested",
        "updated_at": "2026-04-01T10:00:00Z",
        "subject": {
            "title": "Add caching layer to inference engine",
            "type": "PullRequest",
            "url": "https://api.github.com/repos/org/repo/pulls/42",
        },
        "repository": {"full_name": "org/repo"},
    },
    {
        "id": "1002",
        "reason": "mention",
        "updated_at": "2026-04-01T11:30:00Z",
        "subject": {
            "title": "Bug: memory leak in long sessions",
            "type": "Issue",
            "url": "https://api.github.com/repos/org/repo/issues/99",
        },
        "repository": {"full_name": "org/repo"},
    },
]


@pytest.fixture()
def connector(tmp_path):
    """GitHubNotificationsConnector with fake token file."""
    from alp.connectors.github_notifications import (
        GitHubNotificationsConnector,
    )

    token_path = tmp_path / "github.json"
    token_path.write_text('{"token": "ghp_fake123"}', encoding="utf-8")
    return GitHubNotificationsConnector(token_path=str(token_path))


def test_is_connected(connector):
    assert connector.is_connected() is True


def test_is_connected_no_file(tmp_path):
    from alp.connectors.github_notifications import (
        GitHubNotificationsConnector,
    )

    c = GitHubNotificationsConnector(token_path=str(tmp_path / "missing.json"))
    assert c.is_connected() is False


@pytest.mark.parametrize(
    "since",
    [
        datetime(2026, 4, 1, 0, 0, tzinfo=UTC),
        datetime(2026, 4, 1, 2, 0, tzinfo=timezone(timedelta(hours=2))),
        datetime(2026, 4, 1, 0, 0, tzinfo=UTC).astimezone().replace(tzinfo=None),
    ],
)
def test_since_is_sent_as_utc(connector, since):
    """An aware ``since`` used to become ``...+00:00Z``, which GitHub rejects."""
    with patch(
        "alp.connectors.github_notifications._github_api_get", return_value=[]
    ) as api:
        list(connector.sync(since=since))

    assert api.call_args.kwargs["params"] == {
        "per_page": "50",
        "since": "2026-04-01T00:00:00Z",
        "page": "1",
    }


def test_sync_yields_documents(connector):
    """Sync returns Documents for each notification."""
    with patch(
        "alp.connectors.github_notifications._github_api_get",
        return_value=_NOTIFICATIONS_RESPONSE,
    ):
        docs = list(connector.sync(since=datetime(2026, 4, 1)))

    assert len(docs) == 2
    assert all(isinstance(d, Document) for d in docs)

    pr_doc = docs[0]
    assert pr_doc.source == "github_notifications"
    assert pr_doc.title == "Add caching layer to inference engine"
    assert "review_requested" in pr_doc.content
    assert pr_doc.metadata["repo"] == "org/repo"
    assert pr_doc.metadata["type"] == "PullRequest"

    issue_doc = docs[1]
    assert issue_doc.title == "Bug: memory leak in long sessions"
    assert issue_doc.metadata["reason"] == "mention"


def test_disconnect(connector):
    connector.disconnect()
    assert connector.is_connected() is False


def test_documents_link_to_github_pages(connector):
    """Regression: ``url`` was the API address (api.github.com/repos/...),
    which a browser cannot open."""
    with patch(
        "alp.connectors.github_notifications._github_api_get",
        return_value=[
            *_NOTIFICATIONS_RESPONSE,
            {
                "id": "1003",
                "reason": "subscribed",
                "updated_at": "2026-04-01T12:00:00Z",
                "subject": {"title": "v2.0", "type": "Release", "url": None},
                "repository": {
                    "full_name": "org/repo",
                    "html_url": "https://github.com/org/repo",
                },
            },
        ],
    ):
        docs = list(connector.sync())

    assert [d.url for d in docs] == [
        "https://github.com/org/repo/pull/42",
        "https://github.com/org/repo/issues/99",
        "https://github.com/org/repo",
    ]
    assert docs[0].timestamp == datetime(2026, 4, 1, 10, 0, tzinfo=UTC)


def test_sync_follows_pages(connector):
    """Regression: only the first page (50 notifications) was synced."""
    page = [{**_NOTIFICATIONS_RESPONSE[0], "id": str(n)} for n in range(50)]
    with patch(
        "alp.connectors.github_notifications._github_api_get",
        side_effect=[page, _NOTIFICATIONS_RESPONSE],
    ) as api:
        docs = list(connector.sync())

    assert len(docs) == 52
    assert [c.kwargs["params"]["page"] for c in api.call_args_list] == ["1", "2"]


def test_missing_timestamp_is_aware_utc(connector):
    with patch(
        "alp.connectors.github_notifications._github_api_get",
        return_value=[{**_NOTIFICATIONS_RESPONSE[0], "updated_at": ""}],
    ):
        (doc,) = list(connector.sync())
    assert doc.timestamp.tzinfo is UTC


def _github_error(status: int, message: str = "") -> Exception:
    import httpx

    request = httpx.Request("GET", "https://api.github.com/notifications")
    response = httpx.Response(status, request=request, json={"message": message})
    return httpx.HTTPStatusError(f"HTTP {status}", request=request, response=response)


def test_rejected_token_asks_to_reconnect(connector):
    from alp.connectors.oauth import ReconnectRequiredError

    with patch(
        "alp.connectors.github_notifications._github_api_get",
        side_effect=_github_error(401, "Bad credentials"),
    ):
        with pytest.raises(ReconnectRequiredError) as info:
            list(connector.sync())
    assert "ghp_fake123" not in str(info.value)
    assert str(info.value).endswith(
        "Disconnect GitHub Notifications and connect it again."
    )


@pytest.mark.parametrize("status", [403, 429])
def test_other_errors_propagate(connector, status):
    import httpx

    with patch(
        "alp.connectors.github_notifications._github_api_get",
        side_effect=_github_error(status),
    ):
        with pytest.raises(httpx.HTTPStatusError, match=str(status)):
            list(connector.sync())


def test_sync_without_a_token_asks_to_reconnect(tmp_path):
    from alp.connectors.github_notifications import GitHubNotificationsConnector
    from alp.connectors.oauth import ReconnectRequiredError

    c = GitHubNotificationsConnector(token_path=str(tmp_path / "missing.json"))
    with pytest.raises(ReconnectRequiredError, match="No GitHub"):
        list(c.sync())


def test_requests_pin_the_api_version(respx_mock):
    from alp.connectors.github_notifications import _github_api_get

    route = respx_mock.get("https://api.github.com/notifications").respond(200, json=[])

    assert _github_api_get("ghp_t", params={"per_page": "1"}) == []
    headers = route.calls[0].request.headers
    assert headers["X-GitHub-Api-Version"] == "2022-11-28"
    assert headers["Accept"] == "application/vnd.github+json"
    assert headers["Authorization"] == "Bearer ghp_t"


# ---------------------------------------------------------------------------
# Agent tools
# ---------------------------------------------------------------------------


def _tool(connector, name: str):
    return next(t for t in connector.agent_tools() if t.spec.name == name)


def test_agent_tools(connector, respx_mock):
    assert [(t.spec.name, t.writes) for t in connector.agent_tools()] == [
        ("github_notifications_list", False),
        ("github_notifications_mark_read", True),
    ]
    assert not respx_mock.calls


def test_list_tool(connector):
    import json

    with patch(
        "alp.connectors.github_notifications._github_api_get",
        return_value=[{**_NOTIFICATIONS_RESPONSE[0], "unread": True}],
    ) as api:
        result = _tool(connector, "github_notifications_list").execute(
            all=True, repo="org/repo", since="2026-04-01T02:00:00+02:00", limit=5
        )

    assert result.success, result.content
    assert api.call_args.kwargs == {
        "params": {"per_page": "5", "all": "true", "since": "2026-04-01T00:00:00Z"},
        "path": "/repos/org/repo/notifications",
    }
    assert json.loads(result.content) == {
        "notifications": [
            {
                "thread_id": "1001",
                "repo": "org/repo",
                "type": "PullRequest",
                "title": "Add caching layer to inference engine",
                "reason": "review_requested",
                "unread": True,
                "updated_at": "2026-04-01T10:00:00Z",
                "url": "https://github.com/org/repo/pull/42",
            }
        ]
    }


@pytest.mark.parametrize(
    ("params", "message"),
    [
        ({"repo": "../../user"}, "owner/name"),
        ({"since": "yesterday"}, "ISO 8601"),
        ({"all": "yes"}, "true or false"),
    ],
)
def test_list_tool_bad_arguments(connector, params, message):
    with patch("alp.connectors.github_notifications._github_api_get") as api:
        result = _tool(connector, "github_notifications_list").execute(**params)
    assert not result.success
    assert message in result.content
    api.assert_not_called()


def test_mark_read_tool(connector, respx_mock):
    route = respx_mock.patch("https://api.github.com/notifications/threads/1001")
    route.respond(205)

    result = _tool(connector, "github_notifications_mark_read").execute(
        thread_id="1001"
    )

    assert result.success, result.content
    assert route.calls[0].request.headers["Authorization"] == "Bearer ghp_fake123"


def test_mark_read_tool_rejects_bad_ids(connector, respx_mock):
    result = _tool(connector, "github_notifications_mark_read").execute(
        thread_id="1/../x"
    )
    assert not result.success
    assert not respx_mock.calls


def test_mark_read_tool_reports_github_errors(connector, respx_mock):
    respx_mock.patch("https://api.github.com/notifications/threads/1001").respond(
        403, json={"message": "Resource not accessible by personal access token"}
    )

    result = _tool(connector, "github_notifications_mark_read").execute(
        thread_id="1001"
    )

    assert not result.success
    assert "Resource not accessible" in result.content
    assert "notifications (or repo) scope" in result.content

"""GitHub Notifications connector — notifications via the GitHub REST API.

Uses a classic Personal Access Token with the ``notifications`` (or ``repo``)
scope, stored in the connector config dir; GitHub's notifications API does not
accept fine-grained tokens. All API calls are in module-level functions for
easy mocking in tests.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterator, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx

from alp.connectors._stubs import BaseConnector, Document, SyncStatus, to_utc
from alp.connectors.agent_tools import (
    ConnectorTool,
    ConnectorToolError,
    bounded_int,
    optional_bool,
    optional_str,
    require_str,
)
from alp.connectors.oauth import ReconnectRequiredError
from alp.core.config import DEFAULT_CONFIG_DIR
from alp.core.registry import ConnectorRegistry

if TYPE_CHECKING:
    from alp.tools._stubs import BaseTool

_DEFAULT_TOKEN_PATH = str(DEFAULT_CONFIG_DIR / "connectors" / "github.json")
_GITHUB_API_BASE = "https://api.github.com"
# The REST API version GitHub uses for requests without the header; pinned so
# a newer default cannot change the responses.
_GITHUB_API_VERSION = "2022-11-28"
# Notifications per page (GitHub's maximum is 50) and pages per sync.
_PER_PAGE = 50
_MAX_PAGES = 20
_REJECTED_TOKEN_PROBLEM = (
    "GitHub rejected the stored personal access token: it expired or was revoked."
)


def _github_headers(token: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": _GITHUB_API_VERSION,
    }


def _github_api_get(
    token: str,
    params: dict[str, str] | None = None,
    *,
    path: str = "/notifications",
) -> list[dict[str, Any]]:
    """GET a list of notifications (``/notifications`` or a repository's)."""
    resp = httpx.get(
        f"{_GITHUB_API_BASE}{path}",
        headers=_github_headers(token),
        params=params or {},
        timeout=30.0,
    )
    resp.raise_for_status()
    data = resp.json()
    if not isinstance(data, list):
        raise RuntimeError("GitHub returned a response that is not a list")
    return data


def _github_api_mark_thread_read(token: str, thread_id: str) -> None:
    """``PATCH /notifications/threads/{id}``: mark one thread as read (205)."""
    resp = httpx.patch(
        f"{_GITHUB_API_BASE}/notifications/threads/{thread_id}",
        headers=_github_headers(token),
        timeout=30.0,
    )
    resp.raise_for_status()


_API_SUBJECT_RE = re.compile(
    r"^https://api\.github\.com/repos/([^/]+/[^/]+)/(issues|pulls|commits)/([^/?#]+)$"
)
_WEB_KIND = {"issues": "issues", "pulls": "pull", "commits": "commit"}


def _web_url(notif: Mapping[str, Any]) -> str | None:
    """The github.com page of a notification's subject.

    ``subject.url`` is an API address; issues, pull requests and commits map
    to their web pages, anything else to the repository's page.
    """
    subject = notif.get("subject")
    api_url = subject.get("url") if isinstance(subject, Mapping) else None
    if isinstance(api_url, str):
        match = _API_SUBJECT_RE.match(api_url)
        if match:
            repo, kind, ref = match.groups()
            return f"https://github.com/{repo}/{_WEB_KIND[kind]}/{ref}"
    repository = notif.get("repository")
    html_url = repository.get("html_url") if isinstance(repository, Mapping) else None
    return html_url if isinstance(html_url, str) and html_url else None


def _github_error_text(exc: httpx.HTTPStatusError) -> str:
    status = exc.response.status_code
    try:
        body = exc.response.json()
    except ValueError:
        body = None
    message = body.get("message") if isinstance(body, dict) else None
    text = f"GitHub answered HTTP {status}"
    if isinstance(message, str) and message:
        text += f": {message}"
    if status == 403:
        text += (
            " The token needs the notifications (or repo) scope of a classic "
            "personal access token."
        )
    return text + "."


_REPO_RE = re.compile(r"^[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}$")
_THREAD_ID_RE = re.compile(r"^\d{1,20}$")


def _utc_param(raw: str, key: str) -> str:
    try:
        value = datetime.fromisoformat(raw)
    except ValueError:
        raise ConnectorToolError(
            f"'{key}' must be an ISO 8601 time such as 2026-12-01T09:00:00Z."
        ) from None
    return to_utc(value).strftime("%Y-%m-%dT%H:%M:%SZ")


@ConnectorRegistry.register("github_notifications")
class GitHubNotificationsConnector(BaseConnector):
    """Sync unread notifications from GitHub."""

    connector_id = "github_notifications"
    display_name = "GitHub Notifications"
    auth_type = "token"

    def __init__(self, *, token_path: str = _DEFAULT_TOKEN_PATH) -> None:
        self._token_path = Path(token_path)
        self._status = SyncStatus()

    def _load_token(self) -> str:
        """Load the GitHub PAT from disk."""
        data = json.loads(self._token_path.read_text(encoding="utf-8"))
        return data["token"]

    def _require_token(self) -> str:
        try:
            token = self._load_token()
        except (OSError, KeyError, TypeError, json.JSONDecodeError):
            token = ""
        if not isinstance(token, str) or not token.strip():
            raise ReconnectRequiredError(
                self.display_name, "No GitHub personal access token is stored."
            )
        return token.strip()

    def _call[T](self, api_fn: Callable[[], T]) -> T:
        """Run *api_fn*; turn a 401 into :class:`ReconnectRequiredError`."""
        try:
            return api_fn()
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code != 401:
                raise
        raise ReconnectRequiredError(self.display_name, _REJECTED_TOKEN_PROBLEM)

    def set_token(self, token: str) -> None:
        """Validate and persist a PAT supplied on the Connectors page."""
        token = token.strip()
        if not token:
            raise ValueError("A GitHub personal access token is required")
        # Do not create/overwrite a credential file until GitHub accepts the
        # token for the exact API this connector consumes.
        _github_api_get(token, params={"per_page": "1"})
        from alp.security.file_utils import secure_write_json

        secure_write_json(self._token_path, {"token": token})

    def is_connected(self) -> bool:
        try:
            return bool(self._load_token())
        except (OSError, KeyError, TypeError, json.JSONDecodeError):
            return False

    def disconnect(self) -> None:
        if self._token_path.exists():
            self._token_path.unlink()

    def sync(
        self, *, since: datetime | None = None, cursor: str | None = None
    ) -> Iterator[Document]:
        """Yield Documents for each unread GitHub notification.

        Follows the pages of ``GET /notifications`` (50 per page, at most
        ``_MAX_PAGES``). *since* (naive values are local time) limits them to
        notifications updated after it. A rejected token raises
        :class:`ReconnectRequiredError`.
        """
        token = self._require_token()
        params: dict[str, str] = {"per_page": str(_PER_PAGE)}
        if since is not None:
            # GitHub wants ISO 8601 in UTC: YYYY-MM-DDTHH:MM:SSZ.
            params["since"] = to_utc(since).strftime("%Y-%m-%dT%H:%M:%SZ")

        for page in range(1, _MAX_PAGES + 1):
            notifications = self._call(
                lambda page=page: _github_api_get(
                    token, params={**params, "page": str(page)}
                )
            )
            for notif in notifications:
                yield self._document(notif)
            if len(notifications) < _PER_PAGE:
                break

        self._status.state = "idle"
        self._status.last_sync = datetime.now(UTC)

    @staticmethod
    def _document(notif: Mapping[str, Any]) -> Document:
        subject = notif.get("subject") or {}
        repo = (notif.get("repository") or {}).get("full_name", "")
        reason = notif.get("reason", "")
        notif_type = subject.get("type", "")
        title = subject.get("title", "")
        notif_id = notif.get("id", "")
        updated_at = notif.get("updated_at", "")

        content = f"Reason: {reason}, Repository: {repo}"
        ts = datetime.now(UTC)
        if updated_at:
            try:
                ts = datetime.fromisoformat(updated_at).astimezone(UTC)
            except ValueError:
                pass

        return Document(
            doc_id=f"github-notification-{notif_id}",
            source="github_notifications",
            doc_type="notification",
            content=content,
            title=title,
            timestamp=ts,
            url=_web_url(notif),
            metadata={
                "reason": reason,
                "repo": repo,
                "type": notif_type,
            },
        )

    def sync_status(self) -> SyncStatus:
        return self._status

    # ------------------------------------------------------------------
    # Agent tools
    # ------------------------------------------------------------------

    def _tool_call[T](self, api_fn: Callable[[str], T]) -> T:
        """Run *api_fn(token)* for a tool; GitHub's refusals become tool errors."""
        token = self._require_token()
        try:
            return self._call(lambda: api_fn(token))
        except httpx.HTTPStatusError as exc:
            raise ConnectorToolError(_github_error_text(exc)) from None

    def _tool_list(self, **params: Any) -> dict[str, Any]:
        include_read = optional_bool(params, "all", default=False)
        participating = optional_bool(params, "participating", default=False)
        repo = optional_str(params, "repo", max_len=150)
        if repo is not None and not _REPO_RE.match(repo):
            raise ConnectorToolError("'repo' must be 'owner/name'.")
        limit = bounded_int(params, "limit", default=20, low=1, high=_PER_PAGE)
        raw_since = optional_str(params, "since", max_len=64)
        query: dict[str, str] = {"per_page": str(limit)}
        if include_read:
            query["all"] = "true"
        if participating:
            query["participating"] = "true"
        if raw_since:
            query["since"] = _utc_param(raw_since, "since")
        path = f"/repos/{repo}/notifications" if repo else "/notifications"
        notifications = self._tool_call(
            lambda token: _github_api_get(token, params=query, path=path)
        )
        return {
            "notifications": [
                {
                    "thread_id": str(n.get("id", "")),
                    "repo": (n.get("repository") or {}).get("full_name", ""),
                    "type": (n.get("subject") or {}).get("type", ""),
                    "title": (n.get("subject") or {}).get("title", ""),
                    "reason": n.get("reason", ""),
                    "unread": bool(n.get("unread")),
                    "updated_at": n.get("updated_at"),
                    "url": _web_url(n),
                }
                for n in notifications
                if isinstance(n, Mapping)
            ]
        }

    def _tool_mark_read(self, **params: Any) -> dict[str, Any]:
        thread_id = require_str(params, "thread_id", max_len=20)
        if not _THREAD_ID_RE.match(thread_id):
            raise ConnectorToolError(
                "'thread_id' must be the numeric thread_id from "
                "github_notifications_list."
            )
        self._tool_call(lambda token: _github_api_mark_thread_read(token, thread_id))
        return {"marked_read": True, "thread_id": thread_id}

    def agent_tools(self) -> list[BaseTool]:
        """Live tools: list notifications and mark a thread as read.

        Marking read uses the same token scope as reading (``notifications``
        or ``repo`` on a classic personal access token).
        """
        return [
            ConnectorTool(
                connector_id=self.connector_id,
                connector_name=self.display_name,
                name="github_notifications_list",
                description=(
                    "List the user's GitHub notifications (unread by default), "
                    "newest first, with their thread_id, repository, reason "
                    "and link."
                ),
                handler=self._tool_list,
                parameters={
                    "type": "object",
                    "properties": {
                        "all": {
                            "type": "boolean",
                            "description": "Include read notifications too.",
                        },
                        "participating": {
                            "type": "boolean",
                            "description": (
                                "Only threads the user takes part in or is "
                                "mentioned in."
                            ),
                        },
                        "repo": {
                            "type": "string",
                            "description": "Only this repository, as owner/name.",
                        },
                        "since": {
                            "type": "string",
                            "description": "Only notifications updated after "
                            "this ISO 8601 time.",
                        },
                        "limit": {
                            "type": "integer",
                            "description": "Maximum notifications (default 20, "
                            "max 50).",
                        },
                    },
                },
            ),
            ConnectorTool(
                connector_id=self.connector_id,
                connector_name=self.display_name,
                name="github_notifications_mark_read",
                description="Mark one GitHub notification thread as read.",
                handler=self._tool_mark_read,
                parameters={
                    "type": "object",
                    "properties": {
                        "thread_id": {
                            "type": "string",
                            "description": "thread_id from github_notifications_list.",
                        },
                    },
                    "required": ["thread_id"],
                },
                writes=True,
            ),
        ]

"""Google Tasks connector: task sync through Google's Tasks MCP server.

The connector talks to ``tasksmcp.googleapis.com`` (see
:mod:`alp.connectors.google_mcp`) with the shared Google OAuth token:

- ``list_task_lists`` names the lists.
- ``list_tasks`` with ``state: ALL`` lists the open and completed tasks of
  every list, 100 a page. The server has no "changed since" filter, so after
  the first sync the tasks last modified before *since* are dropped here.

Each task becomes one ``task`` document, ``google_tasks:<task id>``. Task ids
from the MCP server are not those of the Google Tasks REST API. Agents get
the server's own tools (``gtasks_<tool>``, see
:func:`~alp.connectors.google_mcp.google_agent_tools`).
All MCP calls go through :func:`_tasks_mcp`, which tests replace.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator, Mapping
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from alp.connectors._stubs import BaseConnector, Document, SyncStatus, to_utc
from alp.connectors.google_auth import (
    exchange_google_code,
    google_auth_url,
    google_connected,
)
from alp.connectors.google_mcp import GoogleMcpSession, google_agent_tools
from alp.connectors.oauth import delete_tokens
from alp.core.config import DEFAULT_CONFIG_DIR
from alp.core.registry import ConnectorRegistry

if TYPE_CHECKING:
    from alp.tools._stubs import BaseTool

logger = logging.getLogger(__name__)

_DEFAULT_CREDENTIALS_PATH = str(DEFAULT_CONFIG_DIR / "connectors" / "google_tasks.json")
# list_task_lists and list_tasks return at most 100 items a call.
_PAGE_SIZE = 100
_DEFAULT_LIST_TITLE = "Tasks"


def _tasks_mcp(credentials_path: str) -> GoogleMcpSession:
    """Open a session with Google's Tasks MCP server."""
    return GoogleMcpSession(
        "tasks", credentials_path=credentials_path, display_name="Google Tasks"
    )


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _last_modified(task: Mapping[str, Any]) -> datetime | None:
    raw = _text(task.get("lastModified"))
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return parsed.astimezone(UTC) if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _format_task(task: Mapping[str, Any], list_title: str) -> str:
    """Return a human-readable text representation of a task."""
    lines = [f"Task: {_text(task.get('title')) or '(untitled)'}", f"List: {list_title}"]
    lines.append(f"Status: {'completed' if task.get('completed') is True else 'open'}")
    scheduled = _text(task.get("scheduledDate"))
    if scheduled:
        time_of_day = _text(task.get("scheduledTime"))
        lines.append(f"Scheduled: {scheduled} {time_of_day}".rstrip())
    deadline = _text(task.get("deadlineDate"))
    if deadline:
        lines.append(f"Deadline: {deadline}")
    description = _text(task.get("description"))
    if description:
        lines.append(f"Notes: {description}")
    return "\n".join(lines)


@ConnectorRegistry.register("google_tasks")
class GoogleTasksConnector(BaseConnector):
    """Sync open and completed tasks through Google's Tasks MCP server.

    Parameters
    ----------
    credentials_path:
        The Google OAuth token file. Defaults to
        ``<config dir>/connectors/google_tasks.json``.
    """

    connector_id = "google_tasks"
    display_name = "Google Tasks"
    auth_type = "oauth"

    def __init__(self, credentials_path: str = "") -> None:
        self._credentials_path = credentials_path or _DEFAULT_CREDENTIALS_PATH
        self._items_synced: int = 0
        self._last_sync: datetime | None = None
        self._last_cursor: str | None = None

    def is_connected(self) -> bool:
        """Whether an access token is stored (a client ID alone is not a sign-in)."""
        return google_connected(self._credentials_path)

    def disconnect(self) -> None:
        """Delete the stored credentials file."""
        delete_tokens(self._credentials_path)

    def auth_url(self) -> str:
        """Return the Google consent URL for every Google connector's scopes."""
        return google_auth_url(self._credentials_path)

    def handle_callback(self, code: str) -> None:
        """Exchange a Google authorization code for tokens and save them.

        The code must come from a consent page that redirected to the CLI
        callback (``http://127.0.0.1:8789/callback``); see
        :func:`~alp.connectors.google_auth.exchange_google_code`.
        """
        exchange_google_code(self.connector_id, code, self._credentials_path)

    def agent_tools(self) -> list[BaseTool]:
        """The Tasks MCP server's tools (``gtasks_<tool>``) while connected."""
        if not self.is_connected():
            return []
        return google_agent_tools(
            "tasks",
            credentials_path=self._credentials_path,
            connector_id=self.connector_id,
            connector_name=self.display_name,
            session_factory=lambda path: _tasks_mcp(path),
        )

    def sync(
        self, *, since: datetime | None = None, cursor: str | None = None
    ) -> Iterator[Document]:
        """Yield one ``task`` document per task.

        Parameters
        ----------
        since:
            Only tasks modified at or after this time. Naive values are local
            time.
        cursor:
            A ``list_tasks`` page token from an interrupted sync. The query
            never changes, so a token stays valid between runs.
        """
        since_utc = to_utc(since) if since is not None else None
        page_token = cursor
        synced = 0

        with _tasks_mcp(self._credentials_path) as tasks_mcp:
            list_titles = self._list_titles(tasks_mcp)
            while True:
                arguments: dict[str, Any] = {
                    "filter": {"state": "ALL"},
                    "pageSize": _PAGE_SIZE,
                }
                if page_token:
                    arguments["pageToken"] = page_token
                page = tasks_mcp.call("list_tasks", arguments)

                tasks = page.get("tasks")
                for task in tasks if isinstance(tasks, list) else []:
                    if not isinstance(task, dict) or task.get("deleted") is True:
                        continue
                    modified = _last_modified(task)
                    if (
                        since_utc is not None
                        and modified is not None
                        and modified < since_utc
                    ):
                        continue
                    doc = _task_document(task, list_titles, modified)
                    if doc is None:
                        continue
                    synced += 1
                    yield doc

                next_page = page.get("nextPageToken")
                if not isinstance(next_page, str) or not next_page:
                    self._last_cursor = None
                    break
                page_token = next_page
                self._last_cursor = next_page

        self._items_synced = synced
        self._last_sync = datetime.now(UTC)

    @staticmethod
    def _list_titles(tasks_mcp: GoogleMcpSession) -> dict[str, str]:
        page = tasks_mcp.call("list_task_lists", {"pageSize": _PAGE_SIZE})
        titles: dict[str, str] = {}
        task_lists = page.get("taskLists")
        for item in task_lists if isinstance(task_lists, list) else []:
            if not isinstance(item, dict):
                continue
            list_id = _text(item.get("id"))
            if list_id:
                titles[list_id] = _text(item.get("title")) or _DEFAULT_LIST_TITLE
        if page.get("hasMoreItems") is True:
            logger.info(
                "Google Tasks: more than %d task lists; the rest show as %r",
                _PAGE_SIZE,
                _DEFAULT_LIST_TITLE,
            )
        return titles

    def sync_status(self) -> SyncStatus:
        """Return sync progress from the most recent :meth:`sync` call."""
        return SyncStatus(
            state="idle",
            items_synced=self._items_synced,
            last_sync=self._last_sync,
            cursor=self._last_cursor,
        )


def _task_document(
    task: Mapping[str, Any], list_titles: Mapping[str, str], modified: datetime | None
) -> Document | None:
    task_id = _text(task.get("id"))
    if not task_id:
        return None
    list_id = _text(task.get("taskListId"))
    list_title = list_titles.get(list_id, _DEFAULT_LIST_TITLE)
    deadline = _text(task.get("deadlineDate"))
    scheduled = _text(task.get("scheduledDate"))
    link = _text(task.get("link"))
    return Document(
        doc_id=f"google_tasks:{task_id}",
        source="google_tasks",
        source_id=task_id,
        doc_type="task",
        content=_format_task(task, list_title),
        title=_text(task.get("title")) or "Untitled Task",
        timestamp=modified or datetime.now(UTC),
        url=link if link.startswith("https://") else None,
        metadata={
            "task_list": list_title,
            "task_list_id": list_id,
            "status": "completed" if task.get("completed") is True else "needsAction",
            "due": deadline or scheduled,
            "deadline_date": deadline,
            "scheduled_date": scheduled,
        },
    )

"""Hacker News connector — top stories from the HN Firebase API.

No authentication required. All API calls are in module-level functions
for easy mocking in tests. Agents get read tools for the story lists and
for a story with its top comments.
"""

from __future__ import annotations

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import httpx

from alp.connectors import _local_access
from alp.connectors._stubs import BaseConnector, Document, SyncStatus
from alp.connectors.agent_tools import ConnectorTool, ConnectorToolError, bounded_int
from alp.connectors.html_text import html_to_text
from alp.core.registry import ConnectorRegistry

if TYPE_CHECKING:
    from alp.tools._stubs import BaseTool

_HN_API_BASE = "https://hacker-news.firebaseio.com/v0"
_HN_ITEM_URL = "https://news.ycombinator.com/item?id={}"
# Story lists the API serves as ``/<name>.json``.
_HN_LISTS = {
    "top": "topstories",
    "new": "newstories",
    "best": "beststories",
    "ask": "askstories",
    "show": "showstories",
}
# Parallel item requests of one tool call.
_FETCH_WORKERS = 8


def _hn_story_ids(list_name: str) -> list[int]:
    """Fetch the IDs of one story list, such as ``topstories``."""
    resp = httpx.get(f"{_HN_API_BASE}/{list_name}.json", timeout=30.0)
    resp.raise_for_status()
    return resp.json()


def _hn_top_story_ids() -> list[int]:
    """Fetch the list of top story IDs."""
    return _hn_story_ids("topstories")


def _hn_item(item_id: int) -> dict[str, Any]:
    """Fetch a single HN item by ID."""
    resp = httpx.get(f"{_HN_API_BASE}/item/{item_id}.json", timeout=30.0)
    resp.raise_for_status()
    return resp.json()


def _item_time(item: dict[str, Any]) -> datetime | None:
    value = item.get("time")
    if isinstance(value, int | float) and not isinstance(value, bool):
        try:
            return datetime.fromtimestamp(value, tz=UTC)
        except (OverflowError, OSError, ValueError):
            return None
    return None


def _live(item: object) -> bool:
    """Whether *item* exists and was neither deleted nor killed."""
    return isinstance(item, dict) and not item.get("deleted") and not item.get("dead")


def _fetch_items(item_ids: list[int]) -> list[dict[str, Any] | None]:
    """Fetch items in parallel, keeping the order of *item_ids*."""
    if not item_ids:
        return []
    with ThreadPoolExecutor(max_workers=min(_FETCH_WORKERS, len(item_ids))) as pool:
        return list(pool.map(_hn_item, item_ids))


def _story_json(item: dict[str, Any]) -> dict[str, Any]:
    when = _item_time(item)
    return {
        "id": item.get("id"),
        "title": item.get("title", ""),
        "url": item.get("url") or None,
        "discussion": _HN_ITEM_URL.format(item.get("id")),
        "score": item.get("score", 0),
        "comments": item.get("descendants", 0),
        "by": item.get("by", ""),
        "time": when.isoformat() if when else None,
    }


@ConnectorRegistry.register("hackernews")
class HackerNewsConnector(BaseConnector):
    """Fetch the current top stories from Hacker News."""

    connector_id = "hackernews"
    display_name = "Hacker News"
    auth_type = "local"
    public_source = True

    def __init__(self) -> None:
        self._status = SyncStatus()

    def is_connected(self) -> bool:
        """True once the user connected Hacker News (it takes no credential)."""
        return _local_access.granted(self.connector_id)

    def disconnect(self) -> None:
        """Forget the opt-in."""
        _local_access.revoke(self.connector_id)

    def sync(
        self, *, since: datetime | None = None, cursor: str | None = None
    ) -> Iterator[Document]:
        """Yield Documents for the top 5 Hacker News stories."""
        top_ids = _hn_top_story_ids()

        for story_id in top_ids[:5]:
            item = _hn_item(story_id)
            if item is None:
                continue

            title = item.get("title", "")
            score = item.get("score", 0)
            descendants = item.get("descendants", 0)
            url = item.get("url", "")
            by = item.get("by", "")

            yield Document(
                doc_id=f"hn-{story_id}",
                source="hackernews",
                doc_type="story",
                content=f"Score: {score}, Comments: {descendants}",
                title=title,
                author=by,
                timestamp=_item_time(item) or datetime.now(UTC),
                url=url or None,
                metadata={
                    "story_id": story_id,
                    "score": score,
                    "descendants": descendants,
                },
            )

        self._status.state = "idle"
        self._status.last_sync = datetime.now(UTC)

    def sync_status(self) -> SyncStatus:
        return self._status

    # ------------------------------------------------------------------
    # Agent tools (read only; Hacker News needs no account)
    # ------------------------------------------------------------------

    def agent_tools(self) -> list[BaseTool]:
        return [
            ConnectorTool(
                connector_id=self.connector_id,
                connector_name=self.display_name,
                name="hackernews_stories",
                description=(
                    "List Hacker News stories from the top, new, best, Ask HN or "
                    "Show HN list, in the list's order: title, link, score, "
                    "comment count, author and time."
                ),
                handler=self._tool_stories,
                parameters={
                    "type": "object",
                    "properties": {
                        "list": {
                            "type": "string",
                            "enum": sorted(_HN_LISTS),
                            "description": "Which list (default top).",
                        },
                        "limit": {
                            "type": "integer",
                            "description": "Maximum stories (default 10, at most 30).",
                        },
                    },
                    "additionalProperties": False,
                },
            ),
            ConnectorTool(
                connector_id=self.connector_id,
                connector_name=self.display_name,
                name="hackernews_read_story",
                description=(
                    "Read a Hacker News story (or Ask HN text) with its top-level "
                    "comments in the order Hacker News ranks them."
                ),
                handler=self._tool_read_story,
                parameters={
                    "type": "object",
                    "properties": {
                        "id": {
                            "type": "integer",
                            "description": "Story id from hackernews_stories.",
                        },
                        "comments": {
                            "type": "integer",
                            "description": "Top comments (default 10, at most 30).",
                        },
                    },
                    "required": ["id"],
                    "additionalProperties": False,
                },
            ),
        ]

    def _tool_stories(self, **params: Any) -> dict[str, Any]:
        list_key = params.get("list") or "top"
        if list_key not in _HN_LISTS:
            raise ConnectorToolError(
                f"'list' must be one of: {', '.join(sorted(_HN_LISTS))}."
            )
        limit = bounded_int(params, "limit", default=10, low=1, high=30)
        ids = _hn_story_ids(_HN_LISTS[list_key])
        if not isinstance(ids, list):
            raise ConnectorToolError("Hacker News returned no story list.")
        items = _fetch_items([i for i in ids[:limit] if isinstance(i, int)])
        return {
            "list": list_key,
            "stories": [_story_json(item) for item in items if _live(item)],
        }

    def _tool_read_story(self, **params: Any) -> dict[str, Any]:
        story_id = params.get("id")
        if isinstance(story_id, str) and story_id.strip().isdecimal():
            story_id = int(story_id.strip())
        if isinstance(story_id, bool) or not isinstance(story_id, int) or story_id < 1:
            raise ConnectorToolError("'id' must be a positive integer story id.")
        count = bounded_int(params, "comments", default=10, low=0, high=30)
        item = _hn_item(story_id)
        if not _live(item):
            raise ConnectorToolError(f"Hacker News has no item {story_id}.")
        kids = [k for k in item.get("kids") or [] if isinstance(k, int)]
        comments = []
        for comment in _fetch_items(kids[:count]):
            if not _live(comment):
                continue
            when = _item_time(comment)
            comments.append(
                {
                    "id": comment.get("id"),
                    "by": comment.get("by", ""),
                    "time": when.isoformat() if when else None,
                    "text": html_to_text(comment.get("text") or ""),
                    "replies": len(comment.get("kids") or []),
                }
            )
        return {
            **_story_json(item),
            "type": item.get("type", ""),
            "text": html_to_text(item.get("text") or ""),
            "top_comments": comments,
        }

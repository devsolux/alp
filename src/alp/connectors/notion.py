"""Notion connector — syncs pages via the Notion REST API.

Uses a Notion internal integration token stored locally.  All network calls
are isolated in module-level functions (``_notion_api_*``) to make them
trivially mockable in tests.

Users create an internal integration at https://www.notion.so/my-integrations
and paste the generated token to authenticate.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Iterator, Mapping
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import httpx

from alp.connectors._stubs import BaseConnector, Document, SyncStatus, to_utc
from alp.connectors.agent_tools import (
    ConnectorTool,
    ConnectorToolError,
    bounded_int,
    optional_str,
    require_str,
)
from alp.connectors.oauth import (
    ReconnectRequiredError,
    delete_tokens,
    load_tokens,
    save_tokens,
)
from alp.core.config import DEFAULT_CONFIG_DIR
from alp.core.registry import ConnectorRegistry

if TYPE_CHECKING:
    from alp.tools._stubs import BaseTool

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_NOTION_API_BASE = "https://api.notion.com/v1"
_NOTION_VERSION = "2022-06-28"
_DEFAULT_CREDENTIALS_PATH = str(DEFAULT_CONFIG_DIR / "connectors" / "notion.json")
# Retries after HTTP 429; Notion sends Retry-After (seconds).
_NOTION_MAX_RETRIES = 2
_MAX_RETRY_WAIT = 30.0
# Notion's request limits: a text object holds at most 2,000 characters and
# one request appends at most 100 blocks.
_RICH_TEXT_LIMIT = 2000
_MAX_BLOCKS_PER_REQUEST = 100
_EXPIRED_SECRET_PROBLEM = (
    "Notion rejected the stored integration secret: it was regenerated or the "
    "integration was deleted."
)

# ---------------------------------------------------------------------------
# Module-level API functions (easy to patch in tests)
# ---------------------------------------------------------------------------


def _notion_headers(token: str) -> dict[str, str]:
    """Build the standard Notion API request headers."""
    return {
        "Authorization": f"Bearer {token}",
        "Notion-Version": _NOTION_VERSION,
        "Content-Type": "application/json",
    }


def _retry_after_seconds(resp: httpx.Response) -> float:
    """The wait a 429 asks for, between 1 second and ``_MAX_RETRY_WAIT``."""
    try:
        wait = float(resp.headers.get("Retry-After", "1"))
    except ValueError:
        wait = 1.0
    return max(1.0, min(_MAX_RETRY_WAIT, wait))


def _notion_request(
    method: str,
    path: str,
    token: str,
    *,
    json: Mapping[str, Any] | None = None,
    params: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Send one Notion API request and return its JSON object.

    A 429 is retried after ``Retry-After`` (twice at most); the last one and
    every other HTTP error raise :class:`httpx.HTTPStatusError`.
    """
    for attempt in range(_NOTION_MAX_RETRIES + 1):
        resp = httpx.request(
            method,
            f"{_NOTION_API_BASE}{path}",
            headers=_notion_headers(token),
            json=dict(json) if json is not None else None,
            params=dict(params) if params is not None else None,
            timeout=30.0,
        )
        if resp.status_code == 429 and attempt < _NOTION_MAX_RETRIES:
            time.sleep(_retry_after_seconds(resp))
            continue
        resp.raise_for_status()
        data = resp.json()
        if not isinstance(data, dict):
            raise RuntimeError("Notion returned a response that is not an object")
        return data
    raise AssertionError("unreachable")  # pragma: no cover


class NotionTokenError(ValueError):
    """A pasted Notion integration secret was refused or could not be checked.

    The message is written for the user and never contains the secret.
    """


def _notion_api_check_token(token: str) -> None:
    """Check an integration secret with ``GET /v1/users/me`` (its bot user).

    Notion answers 401 ``unauthorized`` for a secret that is not valid and
    403 ``restricted_resource`` for one whose integration lacks a content
    capability. Raises :class:`NotionTokenError` for those and for any other
    failure, so a secret that does not work never reaches disk.
    """
    try:
        resp = httpx.get(
            f"{_NOTION_API_BASE}/users/me",
            headers=_notion_headers(token),
            timeout=30.0,
        )
    except httpx.HTTPError as exc:
        raise NotionTokenError(
            f"Could not reach Notion to check the secret ({type(exc).__name__})."
        ) from exc
    status = resp.status_code
    if status == 401:
        raise NotionTokenError(
            "Notion rejected the integration secret. Copy the current Internal "
            "Integration Secret from https://www.notion.so/profile/integrations."
        )
    if status == 403:
        raise NotionTokenError(
            "Notion refused the integration secret (HTTP 403). Give the "
            "integration the Read content capability."
        )
    if status == 429:
        raise NotionTokenError(
            "Notion is rate limiting requests (HTTP 429). Wait a minute and try again."
        )
    if status >= 400:
        raise NotionTokenError(
            f"Could not check the Notion secret: Notion answered HTTP {status}."
        )


def _notion_api_search(
    token: str,
    *,
    cursor: str | None = None,
    query: str | None = None,
    object_type: str | None = None,
    page_size: int = 100,
) -> dict[str, Any]:
    """Call ``POST /v1/search``: the pages and databases shared with the
    integration, matching *query* by title when given.

    *object_type* (``"page"`` or ``"database"``) adds Notion's object
    filter; the sync passes none, so databases are listed too.
    """
    body: dict[str, Any] = {"page_size": page_size}
    if query:
        body["query"] = query
    if object_type:
        body["filter"] = {"property": "object", "value": object_type}
    if cursor:
        body["start_cursor"] = cursor
    return _notion_request("POST", "/search", token, json=body)


def _notion_api_query_database(
    token: str,
    database_id: str,
    *,
    cursor: str | None = None,
    page_size: int = 100,
) -> dict[str, Any]:
    """Query rows belonging to a Notion database via ``/v1/databases/{id}/query``.

    Returns the raw response: row pages in ``results``, plus ``has_more``
    and ``next_cursor``.
    """
    body: dict[str, Any] = {"page_size": page_size}
    if cursor:
        body["start_cursor"] = cursor
    return _notion_request("POST", f"/databases/{database_id}/query", token, json=body)


def _notion_api_get_blocks(
    token: str, block_id: str, *, max_blocks: int | None = None
) -> list[dict[str, Any]]:
    """Fetch the child blocks of a page (or block), following pagination.

    ``GET /v1/blocks/{id}/children`` returns 100 blocks per page; the
    ``start_cursor`` of each next page comes from ``next_cursor``. Stops
    after *max_blocks* when given.
    """
    blocks: list[dict[str, Any]] = []
    cursor: str | None = None
    seen: set[str] = set()
    while True:
        params: dict[str, Any] = {"page_size": 100}
        if cursor:
            params["start_cursor"] = cursor
        data = _notion_request(
            "GET", f"/blocks/{block_id}/children", token, params=params
        )
        blocks.extend(b for b in data.get("results") or [] if isinstance(b, dict))
        if max_blocks is not None and len(blocks) >= max_blocks:
            return blocks[:max_blocks]
        next_cursor = data.get("next_cursor")
        if not data.get("has_more"):
            return blocks
        if not isinstance(next_cursor, str) or not next_cursor or next_cursor in seen:
            raise ValueError("Notion returned an invalid block pagination cursor")
        seen.add(next_cursor)
        cursor = next_cursor


def _notion_api_get_page(token: str, page_id: str) -> dict[str, Any]:
    """``GET /v1/pages/{id}``: a page's properties (not its content)."""
    return _notion_request("GET", f"/pages/{page_id}", token)


def _notion_api_create_page(token: str, body: Mapping[str, Any]) -> dict[str, Any]:
    """``POST /v1/pages``: create a page (needs the Insert content capability)."""
    return _notion_request("POST", "/pages", token, json=body)


def _notion_api_append_blocks(
    token: str, block_id: str, children: list[dict[str, Any]]
) -> dict[str, Any]:
    """``PATCH /v1/blocks/{id}/children``: append up to 100 blocks."""
    return _notion_request(
        "PATCH", f"/blocks/{block_id}/children", token, json={"children": children}
    )


# ---------------------------------------------------------------------------
# Block-to-markdown renderer
# ---------------------------------------------------------------------------


def _extract_rich_text(block_data: dict[str, Any]) -> str:
    """Concatenate plain_text from all rich_text entries in *block_data*."""
    rich_text: list[dict[str, Any]] = block_data.get("rich_text", [])
    return "".join(entry.get("plain_text", "") for entry in rich_text)


def _render_blocks_to_markdown(blocks: list[dict[str, Any]]) -> str:
    """Convert a list of Notion block objects to a markdown string.

    Supported block types:
    - ``paragraph`` → plain text
    - ``heading_1`` → ``# text``
    - ``heading_2`` → ``## text``
    - ``heading_3`` → ``### text``
    - ``bulleted_list_item`` → ``- text``
    - ``numbered_list_item`` → ``1. text``
    - ``to_do`` → ``- [ ] text`` or ``- [x] text``
    - ``code`` → fenced code block
    - ``quote`` → ``> text``
    - ``divider`` → ``---``
    - ``toggle`` → rendered as plain heading + content
    - Everything else → extract rich_text if available, skip otherwise
    """
    lines: list[str] = []

    for block in blocks:
        block_type: str = block.get("type", "")
        block_data: dict[str, Any] = block.get(block_type, {})

        if block_type == "paragraph":
            text = _extract_rich_text(block_data)
            lines.append(text)

        elif block_type == "heading_1":
            text = _extract_rich_text(block_data)
            lines.append(f"# {text}")

        elif block_type == "heading_2":
            text = _extract_rich_text(block_data)
            lines.append(f"## {text}")

        elif block_type == "heading_3":
            text = _extract_rich_text(block_data)
            lines.append(f"### {text}")

        elif block_type == "bulleted_list_item":
            text = _extract_rich_text(block_data)
            lines.append(f"- {text}")

        elif block_type == "numbered_list_item":
            text = _extract_rich_text(block_data)
            lines.append(f"1. {text}")

        elif block_type == "to_do":
            text = _extract_rich_text(block_data)
            checked: bool = block_data.get("checked", False)
            checkbox = "x" if checked else " "
            lines.append(f"- [{checkbox}] {text}")

        elif block_type == "code":
            text = _extract_rich_text(block_data)
            language: str = block_data.get("language", "")
            lines.append(f"```{language}")
            lines.append(text)
            lines.append("```")

        elif block_type == "quote":
            text = _extract_rich_text(block_data)
            lines.append(f"> {text}")

        elif block_type == "divider":
            lines.append("---")

        elif block_type == "toggle":
            text = _extract_rich_text(block_data)
            lines.append(text)

        elif block_type == "child_database":
            title = block_data.get("title", "")
            if title:
                lines.append(f"## {title}")

        elif block_type == "child_page":
            title = block_data.get("title", "")
            if title:
                lines.append(f"[Page: {title}]")

        else:
            # Generic fallback: extract rich_text if the block data has it
            if "rich_text" in block_data:
                text = _extract_rich_text(block_data)
                if text:
                    lines.append(text)

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Title extractor
# ---------------------------------------------------------------------------


def _extract_page_title(page: dict[str, Any]) -> str:
    """Extract the plain-text title from a Notion page or database object."""
    # Notion databases store their title in a top-level "title" list.
    db_title_items: list[dict[str, Any]] = page.get("title", [])
    if isinstance(db_title_items, list) and db_title_items:
        title_str = "".join(
            item.get("plain_text", "")
            for item in db_title_items
            if isinstance(item, dict)
        )
        if title_str.strip():
            return title_str.strip()

    properties: dict[str, Any] = page.get("properties", {})

    # The title property can be named "title", "Name", or any custom name.
    # Notion always marks the title property with type "title".
    for _prop_name, prop_value in properties.items():
        if not isinstance(prop_value, dict):
            continue
        title_items: list[dict[str, Any]] = prop_value.get("title", [])
        if title_items:
            return "".join(item.get("plain_text", "") for item in title_items)

    return "(Untitled)"


def _extract_property_value(prop_spec: Any) -> str:
    """Extract a human-readable string representation of a Notion property value."""
    if not isinstance(prop_spec, dict):
        return ""
    ptype = prop_spec.get("type")
    if ptype in ("title", "rich_text"):
        items = prop_spec.get(ptype, [])
        if isinstance(items, list):
            return "".join(
                x.get("plain_text", "") for x in items if isinstance(x, dict)
            ).strip()
    elif ptype == "status":
        status_obj = prop_spec.get("status")
        if isinstance(status_obj, dict):
            return status_obj.get("name", "")
    elif ptype == "select":
        sel = prop_spec.get("select")
        if isinstance(sel, dict):
            return sel.get("name", "")
    elif ptype == "multi_select":
        ms = prop_spec.get("multi_select", [])
        if isinstance(ms, list):
            return ", ".join(
                x.get("name", "") for x in ms if isinstance(x, dict) and x.get("name")
            )
    elif ptype == "date":
        d = prop_spec.get("date")
        if isinstance(d, dict):
            start = d.get("start", "")
            end = d.get("end")
            return f"{start} -> {end}" if end else start
    elif ptype == "checkbox":
        return "Yes" if prop_spec.get("checkbox") else "No"
    elif ptype == "number":
        num = prop_spec.get("number")
        return str(num) if num is not None else ""
    elif ptype == "url":
        return prop_spec.get("url") or ""
    elif ptype == "email":
        return prop_spec.get("email") or ""
    elif ptype == "phone_number":
        return prop_spec.get("phone_number") or ""
    elif ptype == "people":
        ppl = prop_spec.get("people", [])
        if isinstance(ppl, list):
            return ", ".join(
                x.get("name", "") for x in ppl if isinstance(x, dict) and x.get("name")
            )
    return ""


def _parse_iso_datetime(dt_str: str) -> datetime:
    """Parse an ISO 8601 datetime string (as returned by Notion) into a datetime."""
    if not dt_str:
        return datetime.now(tz=UTC)
    try:
        return datetime.fromisoformat(dt_str)
    except (ValueError, AttributeError):
        return datetime.now(tz=UTC)


# ---------------------------------------------------------------------------
# Page content, text blocks and agent tool helpers
# ---------------------------------------------------------------------------


def _properties_markdown(item: Mapping[str, Any]) -> str:
    """The non-title properties of a page as a ``## Properties`` list."""
    details: list[str] = []
    for p_name, p_data in (item.get("properties") or {}).items():
        if isinstance(p_data, dict) and p_data.get("type") != "title":
            val = _extract_property_value(p_data)
            if val:
                details.append(f"- {p_name}: {val}")
    return "## Properties\n" + "\n".join(details) if details else ""


def _page_markdown(
    token: str, item: Mapping[str, Any], *, max_blocks: int | None = None
) -> str:
    """A page's properties and block content as markdown."""
    if max_blocks is None:
        blocks = _notion_api_get_blocks(token, str(item.get("id", "")))
    else:
        blocks = _notion_api_get_blocks(
            token, str(item.get("id", "")), max_blocks=max_blocks
        )
    block_content = _render_blocks_to_markdown(blocks)
    props = _properties_markdown(item)
    if props:
        return f"{props}\n\n{block_content}".strip() if block_content else props
    return block_content


_NOTION_ID_RE = re.compile(
    r"([0-9a-fA-F]{8})-?([0-9a-fA-F]{4})-?([0-9a-fA-F]{4})-?([0-9a-fA-F]{4})-?"
    r"([0-9a-fA-F]{12})"
)


def _notion_id_arg(params: Mapping[str, Any], key: str) -> str:
    """A page or database ID (dashed or not), or a Notion URL that ends in one."""
    raw = require_str(params, key, max_len=2000)
    matches = list(_NOTION_ID_RE.finditer(raw.split("?", 1)[0]))
    if not matches:
        raise ConnectorToolError(
            f"'{key}' must be a Notion ID (32 hexadecimal digits) or a Notion URL."
        )
    return "-".join(matches[-1].groups()).lower()


def _rich_text(text: str) -> list[dict[str, Any]]:
    """*text* as Notion text objects of at most 2,000 characters each."""
    return [
        {"type": "text", "text": {"content": text[i : i + _RICH_TEXT_LIMIT]}}
        for i in range(0, len(text), _RICH_TEXT_LIMIT)
    ]


def _block(block_type: str, text: str, **extra: Any) -> dict[str, Any]:
    return {
        "object": "block",
        "type": block_type,
        block_type: {"rich_text": _rich_text(text), **extra},
    }


def _text_blocks(text: str) -> list[dict[str, Any]]:
    """Plain text or simple markdown as Notion blocks.

    ``#``/``##``/``###`` lines become headings, ``- [ ]``/``- [x]`` lines
    to-dos, ``-``/``*`` lines bullets; runs of other lines become one
    paragraph each, split at blank lines.
    """
    blocks: list[dict[str, Any]] = []
    paragraph: list[str] = []

    def flush() -> None:
        if paragraph:
            blocks.append(_block("paragraph", "\n".join(paragraph)))
            paragraph.clear()

    for raw_line in text.splitlines():
        line = raw_line.rstrip()
        if not line.strip():
            flush()
            continue
        for prefix, block_type in (
            ("### ", "heading_3"),
            ("## ", "heading_2"),
            ("# ", "heading_1"),
        ):
            if line.startswith(prefix):
                flush()
                blocks.append(_block(block_type, line[len(prefix) :].strip()))
                break
        else:
            lowered = line.lstrip().lower()
            if lowered.startswith(("- [ ] ", "- [x] ")):
                flush()
                blocks.append(
                    _block(
                        "to_do",
                        line.lstrip()[6:].strip(),
                        checked=lowered.startswith("- [x]"),
                    )
                )
            elif lowered.startswith(("- ", "* ")):
                flush()
                blocks.append(_block("bulleted_list_item", line.lstrip()[2:].strip()))
            else:
                paragraph.append(line)
    flush()
    return blocks


def _notion_error_text(exc: httpx.HTTPStatusError, *, writes: bool = False) -> str:
    """Notion's error ``code`` and ``message`` for the model, plus a hint."""
    status = exc.response.status_code
    code = message = ""
    try:
        body = exc.response.json()
    except ValueError:
        body = None
    if isinstance(body, dict):
        code = str(body.get("code") or "")
        message = str(body.get("message") or "")
    text = f"Notion answered HTTP {status}"
    if code:
        text += f" ({code})"
    if message:
        text += f": {message}"
    if status == 403 and writes:
        text += (
            " The ALP integration needs the Insert content capability in "
            "Notion's integration settings to create pages and add text."
        )
    elif status == 404:
        text += " The page must exist and be shared with the ALP integration."
    elif status == 429:
        text += " Try again in a minute."
    return text


def _search_result(item: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "id": item.get("id", ""),
        "object": item.get("object", ""),
        "title": _extract_page_title(dict(item)),
        "url": item.get("url"),
        "last_edited_time": item.get("last_edited_time"),
    }


# ---------------------------------------------------------------------------
# NotionConnector
# ---------------------------------------------------------------------------


@ConnectorRegistry.register("notion")
class NotionConnector(BaseConnector):
    """Connector that syncs pages from Notion via the REST API.

    Authentication uses a Notion internal integration token.  Users create
    an integration at https://www.notion.so/my-integrations and paste the
    generated secret token.

    Parameters
    ----------
    token:
        Notion integration token.  If provided, it takes priority over any
        stored credentials file.
    credentials_path:
        Path to the JSON file where the token is stored.  Defaults to
        ``<config dir>/connectors/notion.json``.
    """

    connector_id = "notion"
    display_name = "Notion"
    auth_type = "oauth"  # token-based, same pattern as OAuth connectors

    def __init__(
        self,
        token: str = "",
        credentials_path: str = "",
    ) -> None:
        self._token: str = token
        self._credentials_path: str = credentials_path or _DEFAULT_CREDENTIALS_PATH
        self._items_synced: int = 0
        self._items_total: int = 0
        self._last_sync: datetime | None = None
        self._last_cursor: str | None = None

    # ------------------------------------------------------------------
    # Internal token resolution
    # ------------------------------------------------------------------

    def _resolve_token(self) -> str:
        """Return the active token — direct > file."""
        if self._token:
            return self._token
        tokens = load_tokens(self._credentials_path)
        if tokens:
            return tokens.get("token", "")
        return ""

    def _require_token(self) -> str:
        token = self._resolve_token()
        if not token:
            raise ReconnectRequiredError(
                self.display_name, "No Notion integration secret is stored."
            )
        return token

    def _call[T](self, api_fn: Callable[[], T]) -> T:
        """Run *api_fn*; turn a 401 into :class:`ReconnectRequiredError`.

        An integration secret cannot be refreshed: only a new one helps.
        """
        try:
            return api_fn()
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code != 401:
                raise
        raise ReconnectRequiredError(self.display_name, _EXPIRED_SECRET_PROBLEM)

    # ------------------------------------------------------------------
    # BaseConnector interface
    # ------------------------------------------------------------------

    def is_connected(self) -> bool:
        """Return ``True`` if a valid token is available."""
        return bool(self._resolve_token())

    def disconnect(self) -> None:
        """Clear the in-memory token and delete the stored credentials file."""
        self._token = ""
        delete_tokens(self._credentials_path)

    def auth_url(self) -> str:
        """Return the URL where users can create a Notion integration token."""
        return "https://www.notion.so/my-integrations"

    def handle_callback(self, code: str) -> None:
        """Check the pasted integration secret, then save it.

        The *code* parameter holds the secret. One ``GET /v1/users/me`` call
        checks it before anything is written, so a refused secret raises
        :class:`NotionTokenError` and leaves a saved one in place.
        """
        token = code.strip()
        if not token:
            raise NotionTokenError("A Notion integration secret is required.")
        _notion_api_check_token(token)
        save_tokens(self._credentials_path, {"token": token})

    def sync(
        self,
        *,
        since: datetime | None = None,
        cursor: str | None = None,
    ) -> Iterator[Document]:
        """Yield :class:`Document` objects for Notion pages and databases.

        Paginates through ``/v1/search`` and fetches content for each page
        or database, rendering it to markdown.

        A rejected secret raises :class:`ReconnectRequiredError`; other HTTP
        errors raise :class:`httpx.HTTPStatusError`.

        Parameters
        ----------
        since:
            If provided, skip pages whose ``last_edited_time`` is before this
            datetime.
        cursor:
            ``next_cursor`` from a previous sync to resume pagination.
        """
        token = self._require_token()

        page_cursor: str | None = cursor
        synced = 0

        while True:
            search_resp = self._call(
                lambda: _notion_api_search(token, cursor=page_cursor)
            )
            results: list[dict[str, Any]] = search_resp.get("results", [])

            for item in results:
                item_id: str = item.get("id", "")
                if not item_id:
                    continue

                obj_type: str = item.get("object", "page")
                if obj_type not in ("page", "database"):
                    continue

                last_edited_str: str = item.get("last_edited_time", "")
                timestamp = _parse_iso_datetime(last_edited_str)

                # A database row can change independently of its container.
                # Refresh database contents even when the container is old.
                if since is not None and obj_type == "page":
                    if to_utc(timestamp) < to_utc(since):
                        continue

                title = _extract_page_title(item)
                url: str | None = item.get("url")

                if obj_type == "database":
                    content, timestamp = self._database_markdown(
                        token, item, title, timestamp
                    )
                else:
                    content = self._call(lambda item=item: _page_markdown(token, item))

                doc = Document(
                    doc_id=f"notion:{item_id}",
                    source="notion",
                    doc_type="document",
                    content=content,
                    title=title,
                    timestamp=timestamp,
                    url=url,
                    metadata={"page_id": item_id, "object": obj_type},
                )
                synced += 1
                yield doc

            has_more: bool = search_resp.get("has_more", False)
            if not has_more:
                self._last_cursor = None
                break
            page_cursor = search_resp.get("next_cursor")
            self._last_cursor = page_cursor

        self._items_synced = synced
        self._last_sync = datetime.now(tz=UTC)

    def _database_markdown(
        self,
        token: str,
        item: Mapping[str, Any],
        title: str,
        timestamp: datetime,
    ) -> tuple[str, datetime]:
        """A database's description, schema and rows, and its newest edit."""
        item_id = str(item.get("id", ""))
        lines: list[str] = [f"# {title}"]
        desc_items: list[dict[str, Any]] = item.get("description", [])
        if desc_items:
            desc = "".join(
                x.get("plain_text", "") for x in desc_items if isinstance(x, dict)
            ).strip()
            if desc:
                lines.append(desc)

        # List database schema properties
        props = item.get("properties", {})
        if props:
            prop_lines = ["## Properties"]
            for prop_name, prop_spec in props.items():
                p_type = (
                    prop_spec.get("type", "") if isinstance(prop_spec, dict) else ""
                )
                prop_lines.append(
                    f"- {prop_name} ({p_type})" if p_type else f"- {prop_name}"
                )
            lines.append("\n".join(prop_lines))

        row_cursor = None
        seen_cursors: set[str] = set()
        row_lines: list[str] = []
        while True:
            query_resp = self._call(
                lambda: (
                    _notion_api_query_database(token, item_id, cursor=row_cursor)
                    if row_cursor
                    else _notion_api_query_database(token, item_id)
                )
            )
            rows: list[dict[str, Any]] = query_resp.get("results", [])
            for row in rows:
                edited = row.get("last_edited_time")
                if edited:
                    timestamp = max(timestamp, _parse_iso_datetime(edited))
                row_title = _extract_page_title(row)
                row_details: list[str] = []
                for p_name, p_data in row.get("properties", {}).items():
                    if isinstance(p_data, dict) and p_data.get("type") != "title":
                        val = _extract_property_value(p_data)
                        if val:
                            row_details.append(f"{p_name}: {val}")
                if row_details:
                    row_lines.append(f"- **{row_title}** ({', '.join(row_details)})")
                else:
                    row_lines.append(f"- {row_title}")
            if not query_resp.get("has_more", False):
                break
            next_cursor = query_resp.get("next_cursor")
            if (
                not isinstance(next_cursor, str)
                or not next_cursor
                or next_cursor in seen_cursors
            ):
                raise ValueError(
                    "Notion database returned an invalid pagination cursor"
                )
            seen_cursors.add(next_cursor)
            row_cursor = next_cursor
        if row_lines:
            lines.append("## Rows\n" + "\n".join(row_lines))
        return "\n\n".join(lines), timestamp

    def sync_status(self) -> SyncStatus:
        """Return sync progress from the most recent :meth:`sync` call."""
        return SyncStatus(
            state="idle",
            items_synced=self._items_synced,
            last_sync=self._last_sync,
            cursor=self._last_cursor,
        )

    # ------------------------------------------------------------------
    # Agent tools
    # ------------------------------------------------------------------

    def _tool_call[T](self, api_fn: Callable[[str], T], *, writes: bool = False) -> T:
        """Run *api_fn(token)* for a tool; Notion's refusals become tool errors."""
        token = self._require_token()
        try:
            return self._call(lambda: api_fn(token))
        except httpx.HTTPStatusError as exc:
            raise ConnectorToolError(_notion_error_text(exc, writes=writes)) from None

    def _tool_search(self, **params: Any) -> dict[str, Any]:
        query = optional_str(params, "query", max_len=500)
        object_type = optional_str(params, "type", max_len=20)
        if object_type not in (None, "page", "database"):
            raise ConnectorToolError("'type' must be 'page' or 'database'.")
        limit = bounded_int(params, "limit", default=10, low=1, high=50)
        cursor = optional_str(params, "cursor", max_len=500)
        resp = self._tool_call(
            lambda token: _notion_api_search(
                token,
                cursor=cursor,
                query=query,
                object_type=object_type,
                page_size=limit,
            )
        )
        results = [
            _search_result(item)
            for item in resp.get("results") or []
            if isinstance(item, Mapping) and item.get("object") in ("page", "database")
        ]
        return {
            "results": results,
            "next_cursor": resp.get("next_cursor") if resp.get("has_more") else None,
        }

    def _tool_read_page(self, **params: Any) -> str:
        page_id = _notion_id_arg(params, "page_id")
        max_chars = bounded_int(
            params, "max_chars", default=15_000, low=500, high=19_000
        )

        def read(token: str) -> str:
            page = _notion_api_get_page(token, page_id)
            body = _page_markdown(token, page, max_blocks=1000)
            header = [f"# {_extract_page_title(page)}"]
            if page.get("url"):
                header.append(f"URL: {page['url']}")
            if page.get("last_edited_time"):
                header.append(f"Last edited: {page['last_edited_time']}")
            return "\n".join(header) + "\n\n" + body

        text = self._tool_call(read)
        if len(text) > max_chars:
            text = text[:max_chars] + "\n\n[Truncated: the page is longer.]"
        return text

    def _tool_query_database(self, **params: Any) -> dict[str, Any]:
        database_id = _notion_id_arg(params, "database_id")
        limit = bounded_int(params, "limit", default=20, low=1, high=100)
        cursor = optional_str(params, "cursor", max_len=500)
        resp = self._tool_call(
            lambda token: _notion_api_query_database(
                token, database_id, cursor=cursor, page_size=limit
            )
        )
        rows: list[dict[str, Any]] = []
        for row in resp.get("results") or []:
            if not isinstance(row, Mapping):
                continue
            properties = {
                name: _extract_property_value(value)
                for name, value in (row.get("properties") or {}).items()
                if isinstance(value, dict) and value.get("type") != "title"
            }
            rows.append(
                {
                    "id": row.get("id", ""),
                    "title": _extract_page_title(dict(row)),
                    "url": row.get("url"),
                    "last_edited_time": row.get("last_edited_time"),
                    "properties": {k: v for k, v in properties.items() if v},
                }
            )
        return {
            "rows": rows,
            "next_cursor": resp.get("next_cursor") if resp.get("has_more") else None,
        }

    def _tool_create_page(self, **params: Any) -> dict[str, Any]:
        parent_id = _notion_id_arg(params, "parent_page_id")
        title = require_str(params, "title", max_len=_RICH_TEXT_LIMIT)
        content = optional_str(params, "content", max_len=50_000) or ""
        blocks = _text_blocks(content)

        def create(token: str) -> dict[str, Any]:
            body: dict[str, Any] = {
                "parent": {"page_id": parent_id},
                "properties": {"title": {"title": _rich_text(title)}},
            }
            if blocks:
                body["children"] = blocks[:_MAX_BLOCKS_PER_REQUEST]
            page = _notion_api_create_page(token, body)
            page_id = str(page.get("id") or "")
            for start in range(
                _MAX_BLOCKS_PER_REQUEST, len(blocks), _MAX_BLOCKS_PER_REQUEST
            ):
                _notion_api_append_blocks(
                    token, page_id, blocks[start : start + _MAX_BLOCKS_PER_REQUEST]
                )
            return page

        page = self._tool_call(create, writes=True)
        return {
            "created": True,
            "id": page.get("id", ""),
            "url": page.get("url"),
            "title": title,
            "blocks": len(blocks),
        }

    def _tool_append_text(self, **params: Any) -> dict[str, Any]:
        page_id = _notion_id_arg(params, "page_id")
        text = require_str(params, "text", max_len=50_000)
        blocks = _text_blocks(text)
        if not blocks:
            raise ConnectorToolError("'text' has no content to add.")

        def append(token: str) -> None:
            for start in range(0, len(blocks), _MAX_BLOCKS_PER_REQUEST):
                _notion_api_append_blocks(
                    token, page_id, blocks[start : start + _MAX_BLOCKS_PER_REQUEST]
                )

        self._tool_call(append, writes=True)
        return {"appended": True, "page_id": page_id, "blocks": len(blocks)}

    def agent_tools(self) -> list[BaseTool]:
        """Live tools over the pages shared with the ALP integration.

        The write tools need the integration's Insert content capability;
        without it Notion answers 403 and the tool reports Notion's error.
        """
        cursor_param = {
            "type": "string",
            "description": "next_cursor from an earlier call, for the next page.",
        }
        id_description = "Notion ID (with or without dashes) or the page's URL."

        def tool(
            name: str,
            description: str,
            handler: Any,
            parameters: Any,
            *,
            writes: bool = False,
        ) -> Any:
            return ConnectorTool(
                connector_id=self.connector_id,
                connector_name=self.display_name,
                name=name,
                description=description,
                handler=handler,
                parameters=parameters,
                writes=writes,
            )

        return [
            tool(
                "notion_search",
                "Search the Notion pages and databases shared with ALP by "
                "title. Without a query, lists them by last edit.",
                self._tool_search,
                {
                    "type": "object",
                    "properties": {
                        "query": {
                            "type": "string",
                            "description": "Words in the title.",
                        },
                        "type": {
                            "type": "string",
                            "enum": ["page", "database"],
                            "description": "Only pages or only databases.",
                        },
                        "limit": {
                            "type": "integer",
                            "description": "Maximum results (default 10, at most 50).",
                        },
                        "cursor": cursor_param,
                    },
                },
            ),
            tool(
                "notion_read_page",
                "Read a Notion page as markdown: title, properties and text. "
                "For a database use notion_query_database.",
                self._tool_read_page,
                {
                    "type": "object",
                    "properties": {
                        "page_id": {"type": "string", "description": id_description},
                        "max_chars": {
                            "type": "integer",
                            "description": "Maximum characters (default 15000).",
                        },
                    },
                    "required": ["page_id"],
                },
            ),
            tool(
                "notion_query_database",
                "List the rows of a Notion database with their properties.",
                self._tool_query_database,
                {
                    "type": "object",
                    "properties": {
                        "database_id": {
                            "type": "string",
                            "description": "Database ID or URL.",
                        },
                        "limit": {
                            "type": "integer",
                            "description": "Maximum rows (default 20, at most 100).",
                        },
                        "cursor": cursor_param,
                    },
                    "required": ["database_id"],
                },
            ),
            tool(
                "notion_create_page",
                "Create a Notion page under a parent page shared with ALP. "
                "content may use # headings, - bullets and - [ ] to-dos.",
                self._tool_create_page,
                {
                    "type": "object",
                    "properties": {
                        "parent_page_id": {
                            "type": "string",
                            "description": f"Parent page: {id_description}",
                        },
                        "title": {"type": "string", "description": "Page title."},
                        "content": {
                            "type": "string",
                            "description": "Page text (optional).",
                        },
                    },
                    "required": ["parent_page_id", "title"],
                },
                writes=True,
            ),
            tool(
                "notion_append_text",
                "Add text to the end of a Notion page. Lines starting with # "
                "become headings, - bullets, - [ ] to-dos.",
                self._tool_append_text,
                {
                    "type": "object",
                    "properties": {
                        "page_id": {"type": "string", "description": id_description},
                        "text": {"type": "string", "description": "Text to add."},
                    },
                    "required": ["page_id", "text"],
                },
                writes=True,
            ),
        ]

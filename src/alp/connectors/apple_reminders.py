"""Apple Reminders connector: reminders through Reminders.app scripting (JXA).

Reminders keeps its data in a Core Data store under
``~/Library/Group Containers/group.com.apple.reminders`` that macOS shields
even from ``ls`` without Full Disk Access, so this connector talks to
Reminders.app through ``osascript -l JavaScript`` instead. Each property is
read for a whole list in one Apple event (``list.reminders.name()``).

The properties used are those of the ``reminder`` class in Reminders'
scripting dictionary (``sdef /System/Applications/Reminders.app``): ``id``
(``x-apple-reminder://<UUID>``), ``name``, ``body``, ``completed``,
``completion date``, ``due date``, ``allday due date``, ``priority`` (0 none,
1-4 high, 5 medium, 6-9 low), ``flagged``, ``creation date`` and
``modification date``.

Needs macOS and the Automation permission for Reminders (System Settings >
Privacy & Security > Automation), which macOS asks for on first use.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from typing import Any

from alp.connectors import _apple, _local_access
from alp.connectors._read_items import items_cursor, read_items
from alp.connectors._stubs import BaseConnector, Document, SyncStatus, to_utc
from alp.core.registry import ConnectorRegistry

logger = logging.getLogger(__name__)

_APP = "Reminders"
_ID_PREFIX = "x-apple-reminder://"
_ID_RE = re.compile(r"^[0-9A-Za-z-]{8,64}$")

_PRIORITY_VALUES = {"none": 0, "high": 1, "medium": 5, "low": 9}
_NOTES_MAX = 20_000

# ---------------------------------------------------------------------------
# JXA scripts (static; values arrive as JSON in argv[0])
# ---------------------------------------------------------------------------

_JS_LISTS = r"""
function run(argv) {
  var R = Application("Reminders");
  var defaultId = R.defaultList().id();
  var lists = R.lists();
  var out = [];
  for (var i = 0; i < lists.length; i++) {
    var list = lists[i];
    out.push({
      id: list.id(),
      name: list.name(),
      open: list.reminders.whose({completed: false}).length,
      is_default: list.id() === defaultId
    });
  }
  return JSON.stringify(out);
}
"""

_JS_REMINDERS = r"""
function run(argv) {
  var p = JSON.parse(argv[0]);
  var R = Application("Reminders");
  var lists = R.lists();
  var out = [];
  for (var i = 0; i < lists.length; i++) {
    var list = lists[i];
    var listName = list.name();
    var rs = list.reminders;
    if (p.completed === true || p.completed === false) {
      rs = rs.whose({completed: p.completed});
    }
    var ids = rs.id();
    if (!ids.length) continue;
    var cols = {
      name: rs.name(),
      body: rs.body(),
      completed: rs.completed(),
      completion_date: rs.completionDate(),
      due_date: rs.dueDate(),
      allday_due_date: rs.alldayDueDate(),
      priority: rs.priority(),
      flagged: rs.flagged(),
      creation_date: rs.creationDate(),
      modification_date: rs.modificationDate()
    };
    for (var key in cols) {
      if (cols[key].length !== ids.length) {
        throw new Error("ALP:Reminders changed while ALP read them. Try again.");
      }
    }
    for (var j = 0; j < ids.length; j++) {
      var row = {id: ids[j], list: listName};
      for (var k in cols) row[k] = cols[k][j];
      out.push(row);
    }
  }
  return JSON.stringify(out);
}
"""

_JS_COMMON = r"""
function findList(R, name) {
  var hits = R.lists.whose({name: name})();
  if (!hits.length) {
    throw new Error("ALP:No Reminders list is named " + JSON.stringify(name) + ".");
  }
  return hits[0];
}
function findReminder(R, id) {
  var r = R.reminders.byId(id);
  try { r.name(); } catch (e) {
    throw new Error("ALP:No reminder has the id " + JSON.stringify(id) + ".");
  }
  return r;
}
function dueDate(d) {
  return d.date ? new Date(d.date[0], d.date[1] - 1, d.date[2]) : new Date(d.ms);
}
function summary(r) {
  return {id: r.id(), title: r.name(), list: r.container().name(),
          completed: r.completed()};
}
"""

_JS_CREATE = (
    _JS_COMMON
    + r"""
function run(argv) {
  var p = JSON.parse(argv[0]);
  var R = Application("Reminders");
  var list = p.list ? findList(R, p.list) : R.defaultList();
  var props = {name: p.title};
  if (p.notes) props.body = p.notes;
  if (p.priority !== undefined) props.priority = p.priority;
  if (p.flagged !== undefined) props.flagged = p.flagged;
  if (p.due) {
    if (p.due.date) props.alldayDueDate = dueDate(p.due);
    else props.dueDate = dueDate(p.due);
  }
  var r = R.Reminder(props);
  list.reminders.push(r);
  return JSON.stringify(summary(r));
}
"""
)

_JS_UPDATE = (
    _JS_COMMON
    + r"""
function run(argv) {
  var p = JSON.parse(argv[0]);
  var R = Application("Reminders");
  var r = findReminder(R, p.id);
  if (p.title !== undefined) r.name = p.title;
  if (p.notes !== undefined) r.body = p.notes;
  if (p.priority !== undefined) r.priority = p.priority;
  if (p.flagged !== undefined) r.flagged = p.flagged;
  if (p.clear_due) {
    r.dueDate = null;
  } else if (p.due) {
    if (p.due.date) r.alldayDueDate = dueDate(p.due);
    else r.dueDate = dueDate(p.due);
  }
  if (p.completed !== undefined) r.completed = p.completed;
  return JSON.stringify(summary(r));
}
"""
)

ALL_SCRIPTS = {
    "lists": _JS_LISTS,
    "reminders": _JS_REMINDERS,
    "create": _JS_CREATE,
    "update": _JS_UPDATE,
}


def _reminders_api(
    action: str,
    payload: dict[str, Any] | None = None,
    *,
    timeout: float = _apple.TOOL_TIMEOUT,
) -> Any:
    """Run the Reminders script for *action* (patched in tests)."""
    return _apple.run_jxa(ALL_SCRIPTS[action], payload, app=_APP, timeout=timeout)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _native_id(raw: Any) -> str:
    """Return the UUID of a reminder id (``x-apple-reminder://<UUID>``)."""
    text = str(raw or "")
    return text[len(_ID_PREFIX) :] if text.startswith(_ID_PREFIX) else text


def _priority_label(value: Any) -> str:
    try:
        number = int(value or 0)
    except (TypeError, ValueError):
        return "none"
    if 1 <= number <= 4:
        return "high"
    if number == 5:
        return "medium"
    if 6 <= number <= 9:
        return "low"
    return "none"


class _Reminder:
    """One reminder as the scripts return it."""

    __slots__ = (
        "uuid",
        "title",
        "notes",
        "list",
        "completed",
        "completed_at",
        "due",
        "all_day",
        "priority",
        "flagged",
        "created",
        "modified",
    )

    def __init__(self, row: dict[str, Any]) -> None:
        self.uuid = _native_id(row.get("id"))
        self.title = str(row.get("name") or "")
        self.notes = str(row.get("body") or "")
        self.list = str(row.get("list") or "")
        self.completed = bool(row.get("completed"))
        self.completed_at = _apple.parse_js_date(row.get("completion_date"))
        allday = _apple.parse_js_date(row.get("allday_due_date"))
        self.all_day = allday is not None
        self.due = allday or _apple.parse_js_date(row.get("due_date"))
        self.priority = _priority_label(row.get("priority"))
        self.flagged = bool(row.get("flagged"))
        self.created = _apple.parse_js_date(row.get("creation_date"))
        self.modified = _apple.parse_js_date(row.get("modification_date"))

    def due_text(self) -> str | None:
        if self.due is None:
            return None
        if self.all_day:
            return self.due.astimezone().date().isoformat()
        return _apple.local_iso(self.due)

    def as_result(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            "id": self.uuid,
            "title": self.title,
            "list": self.list,
            "due": self.due_text(),
            "all_day": self.all_day,
            "priority": self.priority,
            "flagged": self.flagged,
            "completed": self.completed,
        }
        if self.completed_at:
            result["completed_at"] = _apple.local_iso(self.completed_at)
        if self.notes:
            result["notes"] = self.notes[:1000]
        return result

    def content(self) -> str:
        lines = [self.title, f"List: {self.list}"]
        due = self.due_text()
        if due:
            lines.append(f"Due: {due}{' (all day)' if self.all_day else ''}")
        if self.priority != "none":
            lines.append(f"Priority: {self.priority}")
        if self.flagged:
            lines.append("Flagged: yes")
        if self.completed:
            done = _apple.local_iso(self.completed_at)
            lines.append(f"Status: completed{f' on {done}' if done else ''}")
        else:
            lines.append("Status: open")
        if self.notes.strip():
            lines.append(f"Notes: {self.notes.strip()}")
        return "\n".join(lines)


def _due_payload(value: datetime | date) -> dict[str, Any]:
    if isinstance(value, datetime):
        return {"ms": int(value.timestamp() * 1000)}
    return {"date": [value.year, value.month, value.day]}


def _priority_arg(params: dict[str, Any]) -> int | None:
    value = params.get("priority")
    if value is None or value == "":
        return None
    if not isinstance(value, str) or value.lower() not in _PRIORITY_VALUES:
        raise _apple.tool_error("'priority' must be none, low, medium or high.")
    return _PRIORITY_VALUES[value.lower()]


def _reminder_id_arg(params: dict[str, Any]) -> str:
    at = _apple.agent_tools_module()
    raw = _native_id(at.require_str(params, "id", max_len=200))
    if not _ID_RE.match(raw):
        raise _apple.tool_error(
            "'id' must be a reminder id from apple_reminders_search."
        )
    return _ID_PREFIX + raw


# ---------------------------------------------------------------------------
# AppleRemindersConnector
# ---------------------------------------------------------------------------


@ConnectorRegistry.register("apple_reminders")
class AppleRemindersConnector(BaseConnector):
    """Sync and manage reminders in Reminders.app (macOS)."""

    connector_id = "apple_reminders"
    display_name = "Apple Reminders"
    auth_type = "local"
    cursor_expires = False

    def __init__(self) -> None:
        self._status = SyncStatus()

    # ------------------------------------------------------------------
    # BaseConnector interface
    # ------------------------------------------------------------------

    def is_connected(self) -> bool:
        """True once the user connected Reminders, on a Mac with the app.

        Reads the opt-in and makes two ``stat`` calls; runs no script.
        """
        return (
            _local_access.granted(self.connector_id)
            and _apple.is_macos()
            and _apple.app_installed(_APP)
        )

    def disconnect(self) -> None:
        """Forget the opt-in; macOS keeps the Automation permission."""
        _local_access.revoke(self.connector_id)

    def local_setup_problem(self) -> str | None:
        return _apple.app_problem(self.display_name, _APP)

    def _fetch(
        self, *, completed: bool | None = None, timeout: float
    ) -> list[_Reminder]:
        payload: dict[str, Any] = {}
        if completed is not None:
            payload["completed"] = completed
        rows = _reminders_api("reminders", payload, timeout=timeout) or []
        return [_Reminder(row) for row in rows if isinstance(row, dict)]

    def sync(
        self,
        *,
        since: datetime | None = None,
        cursor: str | None = None,
    ) -> Iterator[Document]:
        """Yield every reminder, open and completed, as a ``task`` document.

        *cursor* lists the reminders the last sync read, with their
        modification date. Every other reminder is read, however old its date
        is: iCloud can deliver a change long after it was made on the phone.
        Without a cursor, *since* skips reminders modified before it.

        Raises :class:`~alp.connectors._apple.AppleError` when Reminders
        cannot be read (no Automation permission, not macOS, no answer).
        """
        self._status = SyncStatus(state="syncing")
        since_utc = to_utc(since) if since is not None else None
        try:
            reminders = self._fetch(timeout=_apple.SYNC_TIMEOUT)
        except Exception as exc:
            self._status.state = "error"
            self._status.error = str(exc)
            raise
        self._status.items_total = len(reminders)
        read = read_items(cursor)
        in_lists: dict[str, str] = {}
        synced = 0
        for reminder in reminders:
            if not reminder.uuid:
                continue
            changed = reminder.modified or reminder.created
            version = changed.isoformat() if changed else ""
            if cursor is not None:
                if version and read.get(reminder.uuid) == version:
                    in_lists[reminder.uuid] = version
                    continue
            elif since_utc is not None and changed is not None and changed < since_utc:
                continue
            metadata: dict[str, Any] = {
                "list": reminder.list,
                "due": reminder.due_text(),
                "all_day": reminder.all_day,
                "priority": reminder.priority,
                "flagged": reminder.flagged,
                "completed": reminder.completed,
            }
            if reminder.completed_at:
                metadata["completed_at"] = reminder.completed_at.isoformat()
            yield Document(
                doc_id=f"apple_reminders:{reminder.uuid}",
                source="apple_reminders",
                doc_type="task",
                content=reminder.content(),
                title=reminder.title,
                timestamp=changed or datetime.now(UTC),
                channel=reminder.list or None,
                metadata=metadata,
                source_id=reminder.uuid,
            )
            in_lists[reminder.uuid] = version
            synced += 1
            self._status.items_synced = synced
        self._last_cursor = items_cursor(in_lists)
        self._status.state = "idle"
        self._status.error = None
        self._status.last_sync = datetime.now(UTC)

    def sync_status(self) -> SyncStatus:
        return replace(self._status, cursor=self._last_cursor)

    # ------------------------------------------------------------------
    # Agent tools
    # ------------------------------------------------------------------

    def agent_tools(self) -> list[Any]:
        tool = _apple.connector_tool
        schema = _apple.schema
        due_doc = (
            "A date (YYYY-MM-DD) for an all-day reminder, or an ISO 8601 time "
            "(local time when it has no offset)."
        )
        priority = {
            "type": "string",
            "enum": ["none", "low", "medium", "high"],
            "description": "Priority.",
        }
        return [
            tool(
                self,
                "apple_reminders_list_lists",
                "List the Reminders lists with their number of open reminders.",
                self._tool_list_lists,
            ),
            tool(
                self,
                "apple_reminders_search",
                "Find reminders by text, list, completion and due date. Returns "
                "ids for apple_reminders_update and apple_reminders_complete.",
                self._tool_search,
                schema(
                    {
                        "query": {
                            "type": "string",
                            "description": "Text in the title or notes.",
                        },
                        "list": {"type": "string", "description": "List name."},
                        "completed": {
                            "type": "boolean",
                            "description": "true: completed reminders only; "
                            "false (default): open ones only.",
                        },
                        "due_after": {
                            "type": "string",
                            "description": "Due on or after this date or time.",
                        },
                        "due_before": {
                            "type": "string",
                            "description": "Due on or before this date or time.",
                        },
                        "limit": {
                            "type": "integer",
                            "description": "Maximum results (default 50, at most 200).",
                        },
                    }
                ),
            ),
            tool(
                self,
                "apple_reminders_create",
                "Create a reminder.",
                self._tool_create,
                schema(
                    {
                        "title": {"type": "string", "description": "Title."},
                        "notes": {"type": "string", "description": "Notes."},
                        "list": {
                            "type": "string",
                            "description": "List name (default: the default list).",
                        },
                        "due": {"type": "string", "description": due_doc},
                        "priority": priority,
                        "flagged": {"type": "boolean", "description": "Flag it."},
                    },
                    ("title",),
                ),
                writes=True,
            ),
            tool(
                self,
                "apple_reminders_update",
                "Change a reminder's title, notes, due date, priority or flag.",
                self._tool_update,
                schema(
                    {
                        "id": {"type": "string", "description": "Reminder id."},
                        "title": {"type": "string", "description": "New title."},
                        "notes": {"type": "string", "description": "New notes."},
                        "due": {"type": "string", "description": due_doc},
                        "clear_due": {
                            "type": "boolean",
                            "description": "Remove the due date.",
                        },
                        "priority": priority,
                        "flagged": {"type": "boolean", "description": "Flag state."},
                    },
                    ("id",),
                ),
                writes=True,
            ),
            tool(
                self,
                "apple_reminders_complete",
                "Mark a reminder completed, or open again with completed=false.",
                self._tool_complete,
                schema(
                    {
                        "id": {"type": "string", "description": "Reminder id."},
                        "completed": {
                            "type": "boolean",
                            "description": "true (default) to complete, false to "
                            "reopen.",
                        },
                    },
                    ("id",),
                ),
                writes=True,
            ),
        ]

    def _tool_list_lists(self) -> Any:
        rows = _reminders_api("lists") or []
        return [
            {
                "name": row.get("name"),
                "open_reminders": row.get("open"),
                "default": bool(row.get("is_default")),
            }
            for row in rows
            if isinstance(row, dict)
        ]

    def _tool_search(self, **params: Any) -> Any:
        at = _apple.agent_tools_module()
        query = at.optional_str(params, "query", max_len=500)
        list_name = at.optional_str(params, "list", max_len=500)
        completed = at.optional_bool(params, "completed", default=False)
        after = _apple.parse_when(params, "due_after")
        before = _apple.parse_when(params, "due_before")
        limit = at.bounded_int(params, "limit", default=50, low=1, high=200)
        after_utc = _apple.day_start(after) if after is not None else None
        if before is None:
            before_utc = None
        elif isinstance(before, datetime):
            before_utc = before + timedelta(microseconds=1)
        else:
            before_utc = _apple.day_start(before + timedelta(days=1))
        needle = query.casefold() if query else None
        matches: list[_Reminder] = []
        for reminder in self._fetch(completed=completed, timeout=_apple.TOOL_TIMEOUT):
            if list_name and reminder.list.casefold() != list_name.casefold():
                continue
            if needle and needle not in (
                f"{reminder.title}\n{reminder.notes}".casefold()
            ):
                continue
            if after_utc is not None or before_utc is not None:
                if reminder.due is None:
                    continue
                if after_utc is not None and reminder.due < after_utc:
                    continue
                if before_utc is not None and reminder.due >= before_utc:
                    continue
            matches.append(reminder)
        far = datetime.max.replace(tzinfo=UTC)
        matches.sort(key=lambda r: (r.due or far, r.title.casefold()))
        return {
            "count": len(matches),
            "reminders": [reminder.as_result() for reminder in matches[:limit]],
        }

    def _change_payload(self, params: dict[str, Any]) -> dict[str, Any]:
        at = _apple.agent_tools_module()
        payload: dict[str, Any] = {}
        notes = params.get("notes")
        if notes is not None:
            if not isinstance(notes, str) or len(notes) > _NOTES_MAX:
                raise _apple.tool_error(
                    f"'notes' must be text of at most {_NOTES_MAX} characters."
                )
            payload["notes"] = notes
        due = _apple.parse_when(params, "due")
        if due is not None:
            payload["due"] = _due_payload(due)
        priority = _priority_arg(params)
        if priority is not None:
            payload["priority"] = priority
        if params.get("flagged") is not None:
            payload["flagged"] = at.optional_bool(params, "flagged", default=False)
        return payload

    def _tool_create(self, **params: Any) -> Any:
        at = _apple.agent_tools_module()
        payload = {"title": at.require_str(params, "title", max_len=1000)}
        list_name = at.optional_str(params, "list", max_len=500)
        if list_name:
            payload["list"] = list_name
        payload.update(self._change_payload(params))
        result = _reminders_api("create", payload) or {}
        return {**result, "id": _native_id(result.get("id"))}

    def _tool_update(self, **params: Any) -> Any:
        at = _apple.agent_tools_module()
        payload: dict[str, Any] = {"id": _reminder_id_arg(params)}
        title = at.optional_str(params, "title", max_len=1000)
        if title:
            payload["title"] = title
        payload.update(self._change_payload(params))
        if at.optional_bool(params, "clear_due", default=False):
            if "due" in payload:
                raise _apple.tool_error("Pass either 'due' or 'clear_due', not both.")
            payload["clear_due"] = True
        if len(payload) == 1:
            raise _apple.tool_error("Nothing to change: pass at least one field.")
        result = _reminders_api("update", payload) or {}
        return {**result, "id": _native_id(result.get("id"))}

    def _tool_complete(self, **params: Any) -> Any:
        at = _apple.agent_tools_module()
        payload = {
            "id": _reminder_id_arg(params),
            "completed": at.optional_bool(params, "completed", default=True),
        }
        result = _reminders_api("update", payload) or {}
        return {**result, "id": _native_id(result.get("id"))}

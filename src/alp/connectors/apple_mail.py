"""Apple Mail connector: messages through Mail.app scripting (JXA).

Mail keeps its index (``~/Library/Mail/V*/MailData/Envelope Index``) and the
``.emlx`` files where macOS allows reads only with Full Disk Access, and that
schema is private. This connector asks Mail.app instead, through
``osascript -l JavaScript``, using the classes of Mail's scripting dictionary
(``sdef /System/Applications/Mail.app``): ``message`` (``id``, ``message id``,
``subject``, ``sender``, ``date received``, ``date sent``, ``read status``,
``flagged status``, ``content``, ``to recipient``/``cc recipient`` elements,
``mailbox``), ``mailbox`` (``name``, ``account``), the application's
``inbox``/``sent mailbox``/``drafts mailbox``, and ``outgoing message``, which
responds to ``save`` (store as a draft).

The sync indexes the Inbox and Sent mailboxes of every account, the last
``days_back`` days. ``date received`` is when the mail server got a message, not
when Mail downloaded it, so a later sync lists those days again and reads the
messages no sync has read.

Agent tools search, read, flag and mark messages and save drafts. No tool
sends mail: no script here calls ``send``.

Needs macOS, a set-up Mail and the Automation permission for Mail (System
Settings > Privacy & Security > Automation). Scripting Mail opens it.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from email.utils import getaddresses, parseaddr
from pathlib import Path
from typing import Any
from urllib.parse import quote

from alp.connectors import _apple, _local_access
from alp.connectors._read_items import items_cursor, read_items
from alp.connectors._stubs import BaseConnector, Document, SyncStatus, to_utc
from alp.core.registry import ConnectorRegistry

logger = logging.getLogger(__name__)

_APP = "Mail"
_DEFAULT_DAYS_BACK = 90
_WINDOW = timedelta(days=7)
_MIN_WINDOW = timedelta(hours=1)
_WINDOW_LIMIT = 400
# Ids of read messages passed to one script: an argument list holds 1 MB.
_KNOWN_LIMIT = 50_000
_BODY_MAX_CHARS = 100_000
_READ_MAX_CHARS = 50_000
_MAX_RECIPIENTS = 50
_ADDRESS_RE = re.compile(r"^[^@\s<>\"',;]+@[^@\s<>\"',;]+\.[^@\s<>\"',;]+$")

# ---------------------------------------------------------------------------
# JXA scripts (static; values arrive as JSON in argv[0])
# ---------------------------------------------------------------------------

_JS_COMMON = r"""
function pickMailbox(M, p) {
  var name = p.mailbox || "inbox";
  var lower = name.toLowerCase();
  if (!p.account) {
    if (lower === "inbox") return M.inbox();
    if (lower === "sent") return M.sentMailbox();
    if (lower === "drafts") return M.draftsMailbox();
  }
  var accounts = p.account ? M.accounts.whose({name: p.account})() : M.accounts();
  if (p.account && !accounts.length) {
    throw new Error("ALP:No Mail account is named " + JSON.stringify(p.account) + ".");
  }
  for (var i = 0; i < accounts.length; i++) {
    var hits = accounts[i].mailboxes.whose({name: name})();
    if (hits.length) return hits[0];
  }
  if (!p.account) {
    var local = M.mailboxes.whose({name: name})();
    if (local.length) return local[0];
  }
  throw new Error("ALP:No mailbox is named " + JSON.stringify(name) + ".");
}
function describe(m, withBody, cap) {
  var box = m.mailbox();
  var account = null;
  try { account = box.account().name(); } catch (e) {}
  var row = {
    id: m.id(),
    message_id: m.messageId(),
    subject: m.subject(),
    sender: m.sender(),
    date_received: m.dateReceived(),
    date_sent: m.dateSent(),
    read: m.readStatus(),
    flagged: m.flaggedStatus(),
    mailbox: box.name(),
    account: account,
    to: m.toRecipients.address(),
    cc: m.ccRecipients.address()
  };
  if (withBody) {
    var c = m.content() || "";
    row.truncated = c.length > cap;
    row.content = row.truncated ? c.slice(0, cap) : c;
  }
  return row;
}
function findMessage(M, p) {
  var scoped = !!(p.mailbox || p.account);
  var boxes = scoped ? [pickMailbox(M, p)]
                     : [M.inbox(), M.sentMailbox(), M.draftsMailbox()];
  for (var i = 0; i < boxes.length; i++) {
    var hits = boxes[i].messages.whose({id: p.id})();
    if (hits.length) return hits[0];
  }
  if (!scoped) {
    var accounts = M.accounts();
    for (var a = 0; a < accounts.length; a++) {
      var all = accounts[a].mailboxes();
      for (var b = 0; b < all.length; b++) {
        var found = all[b].messages.whose({id: p.id})();
        if (found.length) return found[0];
      }
    }
  }
  throw new Error("ALP:No message has the id " + p.id +
                  ". Pass the mailbox and account apple_mail_search returned.");
}
"""

_JS_WINDOW = (
    _JS_COMMON
    + r"""
function run(argv) {
  var p = JSON.parse(argv[0]);
  var M = Application("Mail");
  var box = p.box === "sent" ? M.sentMailbox() : M.inbox();
  var spec = box.messages.whose({_and: [
    {dateReceived: {_greaterThan: new Date(p.start_ms)}},
    {dateReceived: {_lessThanEquals: new Date(p.end_ms)}}
  ]});
  var msgs = spec();
  if (msgs.length && p.known.length) {
    var known = {};
    p.known.forEach(function (id) { known[id] = true; });
    var ids = spec.id();
    // Unless mail arrived between the two reads, both are in the same order.
    if (ids.length === msgs.length) {
      msgs = msgs.filter(function (m, i) { return !known[ids[i]]; });
    }
  }
  if (msgs.length > p.limit) {
    return JSON.stringify({truncated: true, count: msgs.length, messages: []});
  }
  var out = [];
  var skipped = 0;
  for (var i = 0; i < msgs.length; i++) {
    try { out.push(describe(msgs[i], true, p.max_chars)); } catch (e) { skipped++; }
  }
  return JSON.stringify({truncated: false, messages: out, skipped: skipped});
}
"""
)

_JS_SEARCH = (
    _JS_COMMON
    + r"""
function run(argv) {
  var p = JSON.parse(argv[0]);
  var M = Application("Mail");
  var box = pickMailbox(M, p);
  var conds = [];
  if (p.query) {
    conds.push({_or: [{subject: {_contains: p.query}},
                      {sender: {_contains: p.query}}]});
  }
  if (p.unread_only) conds.push({readStatus: false});
  if (p.after_ms) conds.push({dateReceived: {_greaterThan: new Date(p.after_ms)}});
  if (p.before_ms) conds.push({dateReceived: {_lessThan: new Date(p.before_ms)}});
  var spec = box.messages;
  if (conds.length === 1) spec = spec.whose(conds[0]);
  else if (conds.length > 1) spec = spec.whose({_and: conds});
  var msgs = spec();
  var dates = spec.dateReceived();
  var order = [];
  for (var i = 0; i < msgs.length && i < dates.length; i++) order.push(i);
  order.sort(function (a, b) {
    return (dates[b] ? dates[b].getTime() : 0) - (dates[a] ? dates[a].getTime() : 0);
  });
  var out = [];
  for (var j = 0; j < order.length && out.length < p.limit; j++) {
    try { out.push(describe(msgs[order[j]], false, 0)); } catch (e) {}
  }
  return JSON.stringify({count: msgs.length, messages: out});
}
"""
)

_JS_READ = (
    _JS_COMMON
    + r"""
function run(argv) {
  var p = JSON.parse(argv[0]);
  var M = Application("Mail");
  return JSON.stringify(describe(findMessage(M, p), true, p.max_chars));
}
"""
)

_JS_SET_STATUS = (
    _JS_COMMON
    + r"""
function run(argv) {
  var p = JSON.parse(argv[0]);
  var M = Application("Mail");
  var m = findMessage(M, p);
  if (p.read !== undefined) m.readStatus = p.read;
  if (p.flagged !== undefined) m.flaggedStatus = p.flagged;
  return JSON.stringify(describe(m, false, 0));
}
"""
)

# Saves a draft; there is deliberately no way to send from ALP.
_JS_DRAFT = r"""
function run(argv) {
  var p = JSON.parse(argv[0]);
  var M = Application("Mail");
  var props = {subject: p.subject, content: p.body, visible: false};
  if (p.sender) props.sender = p.sender;
  var msg = M.OutgoingMessage(props);
  M.outgoingMessages.push(msg);
  p.to.forEach(function (a) { msg.toRecipients.push(M.ToRecipient({address: a})); });
  p.cc.forEach(function (a) { msg.ccRecipients.push(M.CcRecipient({address: a})); });
  p.bcc.forEach(function (a) { msg.bccRecipients.push(M.BccRecipient({address: a})); });
  msg.save();
  return JSON.stringify({subject: msg.subject(), saved_to: "Drafts", sent: false});
}
"""

ALL_SCRIPTS = {
    "window": _JS_WINDOW,
    "search": _JS_SEARCH,
    "read": _JS_READ,
    "set_status": _JS_SET_STATUS,
    "draft": _JS_DRAFT,
}


def _mail_api(
    action: str,
    payload: dict[str, Any] | None = None,
    *,
    timeout: float = _apple.TOOL_TIMEOUT,
) -> Any:
    """Run the Mail script for *action* (patched in tests)."""
    return _apple.run_jxa(ALL_SCRIPTS[action], payload, app=_APP, timeout=timeout)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _addresses(values: Any) -> list[str]:
    if not isinstance(values, list):
        return []
    return [str(value) for value in values if isinstance(value, str) and value]


def _normalized(raw: str) -> str:
    return parseaddr(raw)[1].strip().lower()


def _message_url(message_id: str) -> str | None:
    if not message_id:
        return None
    bare = message_id.strip().strip("<>")
    return f"message://{quote(f'<{bare}>', safe='')}"


def _recipients_arg(params: dict[str, Any], key: str) -> list[str]:
    value = params.get(key)
    if value is None or value == "" or value == []:
        return []
    if isinstance(value, str):
        items = [address for _name, address in getaddresses([value])]
    elif isinstance(value, list) and all(isinstance(item, str) for item in value):
        items = [parseaddr(item)[1] for item in value]
    else:
        raise _apple.tool_error(f"'{key}' must be an address or a list of addresses.")
    addresses = [item.strip() for item in items if item and item.strip()]
    if len(addresses) > _MAX_RECIPIENTS:
        raise _apple.tool_error(f"'{key}' has more than {_MAX_RECIPIENTS} addresses.")
    for address in addresses:
        if not _ADDRESS_RE.match(address):
            raise _apple.tool_error(f"'{key}' has an invalid address: {address!r}.")
    return addresses


def _message_ref(params: dict[str, Any]) -> dict[str, Any]:
    at = _apple.agent_tools_module()
    value = params.get("message_id")
    if isinstance(value, bool) or not isinstance(value, int | str):
        raise _apple.tool_error(
            "'message_id' must be the id apple_mail_search returned."
        )
    try:
        message_id = int(value)
    except ValueError:
        raise _apple.tool_error(
            "'message_id' must be the id apple_mail_search returned."
        ) from None
    payload: dict[str, Any] = {"id": message_id}
    mailbox = at.optional_str(params, "mailbox", max_len=500)
    account = at.optional_str(params, "account", max_len=500)
    if mailbox:
        payload["mailbox"] = mailbox
    if account:
        payload["account"] = account
    return payload


def _summary(row: dict[str, Any]) -> dict[str, Any]:
    received = _apple.parse_js_date(row.get("date_received"))
    return {
        "message_id": row.get("id"),
        "mailbox": row.get("mailbox"),
        "account": row.get("account"),
        "subject": row.get("subject") or "",
        "from": row.get("sender") or "",
        "to": _addresses(row.get("to")),
        "date": _apple.local_iso(received),
        "read": bool(row.get("read")),
        "flagged": bool(row.get("flagged")),
    }


# ---------------------------------------------------------------------------
# AppleMailConnector
# ---------------------------------------------------------------------------


@ConnectorRegistry.register("apple_mail")
class AppleMailConnector(BaseConnector):
    """Index and work with the mail in Mail.app (macOS)."""

    connector_id = "apple_mail"
    display_name = "Apple Mail"
    auth_type = "local"
    cursor_expires = False

    def __init__(
        self,
        *,
        mail_dir: str = "",
        days_back: int = _DEFAULT_DAYS_BACK,
    ) -> None:
        self._mail_dir = (
            Path(mail_dir) if mail_dir else Path.home() / "Library" / "Mail"
        )
        self._days_back = max(1, int(days_back))
        self._status = SyncStatus()

    # ------------------------------------------------------------------
    # BaseConnector interface
    # ------------------------------------------------------------------

    def is_connected(self) -> bool:
        """True once the user connected Mail, on a Mac where Mail is set up.

        Reads the opt-in and makes ``stat`` calls; runs no script.
        """
        return (
            _local_access.granted(self.connector_id)
            and _apple.is_macos()
            and _apple.app_installed(_APP)
            and self._mail_set_up()
        )

    def _mail_set_up(self) -> bool:
        try:
            return self._mail_dir.is_dir()
        except OSError:
            return False

    def disconnect(self) -> None:
        """Forget the opt-in; macOS keeps the Automation permission."""
        _local_access.revoke(self.connector_id)

    def local_setup_problem(self) -> str | None:
        problem = _apple.app_problem(self.display_name, _APP)
        if problem is None and not self._mail_set_up():
            problem = (
                "Mail is not set up on this Mac. Add your account in Mail, then "
                "connect again."
            )
        return problem

    def _window(
        self, box: str, start: datetime, end: datetime, read: dict[str, int]
    ) -> Iterator[dict[str, Any]]:
        """Yield the messages of *box* received in ``(start, end]``.

        Messages in *read* (Mail's id to the second it was received) are not
        opened again.
        """
        first, last = int(start.timestamp()), end.timestamp()
        known = [key for key, received in read.items() if first <= received <= last]
        splits = end - start > _MIN_WINDOW
        result: dict[str, Any] = {"truncated": True}
        if len(known) <= _KNOWN_LIMIT or not splits:
            payload = {
                "box": box,
                "start_ms": int(start.timestamp() * 1000),
                "end_ms": int(end.timestamp() * 1000),
                "known": known,
                "limit": _WINDOW_LIMIT if splits else 1_000_000,
                "max_chars": _BODY_MAX_CHARS,
            }
            result = _mail_api("window", payload, timeout=_apple.SYNC_TIMEOUT) or {}
        if result.get("truncated"):
            middle = start + (end - start) / 2
            yield from self._window(box, start, middle, read)
            yield from self._window(box, middle, end, read)
            return
        if result.get("skipped"):
            logger.info(
                "Apple Mail: %d message(s) in %s could not be read",
                result["skipped"],
                box,
            )
        for row in result.get("messages") or []:
            if isinstance(row, dict):
                yield row

    def _document(self, row: dict[str, Any]) -> Document | None:
        mail_id = row.get("id")
        message_id = str(row.get("message_id") or "").strip().strip("<>")
        native = message_id or (f"mail-{mail_id}" if mail_id is not None else "")
        if not native:
            return None
        received = _apple.parse_js_date(row.get("date_received"))
        sent = _apple.parse_js_date(row.get("date_sent"))
        sender = str(row.get("sender") or "")
        to = _addresses(row.get("to"))
        cc = _addresses(row.get("cc"))
        subject = str(row.get("subject") or "")
        body = str(row.get("content") or "")
        header = [f"From: {sender}"]
        if to:
            header.append(f"To: {', '.join(to)}")
        if cc:
            header.append(f"Cc: {', '.join(cc)}")
        when = received or sent
        if when:
            header.append(f"Date: {_apple.local_iso(when)}")
        header.append(f"Subject: {subject}")
        raw = [value for value in [sender, *to, *cc] if value]
        participants: list[str] = []
        for value in raw:
            address = _normalized(value)
            if address and address not in participants:
                participants.append(address)
        metadata: dict[str, Any] = {
            "account": row.get("account"),
            "mailbox": row.get("mailbox"),
            "read": bool(row.get("read")),
            "flagged": bool(row.get("flagged")),
            "mail_id": mail_id,
        }
        if row.get("truncated"):
            metadata["body_truncated"] = True
        return Document(
            doc_id=f"apple_mail:{native}",
            source="apple_mail",
            doc_type="email",
            content="\n".join(header) + "\n\n" + body,
            title=subject,
            author=sender,
            participants=participants,
            participants_raw=raw,
            timestamp=when or datetime.now(UTC),
            url=_message_url(message_id),
            channel=str(row.get("mailbox") or "") or None,
            metadata=metadata,
            source_id=native,
        )

    def sync(
        self,
        *,
        since: datetime | None = None,
        cursor: str | None = None,
    ) -> Iterator[Document]:
        """Yield the Inbox and Sent messages of the last ``days_back`` days.

        *cursor* lists the messages earlier syncs read. Every other one is
        read, also when the server got it before the last sync: Mail may have
        downloaded it later, or the user moved it to the Inbox. A gap since
        the last sync that is longer than ``days_back`` is covered too.
        Without a cursor, *since* limits the sync to mail received after it.

        Raises :class:`~alp.connectors._apple.AppleError` when Mail cannot be
        scripted.
        """
        self._status = SyncStatus(state="syncing")
        now = datetime.now(UTC)
        start = now - timedelta(days=self._days_back)
        if since is not None:
            start = to_utc(since) if cursor is None else min(start, to_utc(since))
        first = int(start.timestamp())
        read: dict[str, int] = {
            key: received
            for key, received in read_items(cursor).items()
            if received >= first
        }
        # The first sync reads bodies in short windows. Later ones ask once
        # for the few new messages: Mail looks at the whole box for each query.
        step = now - start if read else _WINDOW
        seen: set[str] = set()
        synced = 0
        try:
            for box in ("inbox", "sent"):
                window_start = start
                while window_start < now:
                    window_end = min(window_start + step, now)
                    for row in self._window(box, window_start, window_end, read):
                        document = self._document(row)
                        if document is not None and document.doc_id not in seen:
                            seen.add(document.doc_id)
                            synced += 1
                            self._status.items_synced = synced
                            yield document
                        received = _apple.parse_js_date(row.get("date_received"))
                        if received is not None and row.get("id") is not None:
                            read[str(row["id"])] = int(received.timestamp())
                    self._last_cursor = items_cursor(read)
                    window_start = window_end
        except Exception as exc:
            self._status.state = "error"
            self._status.error = str(exc)
            raise
        self._status.items_total = synced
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
        where = {
            "mailbox": {
                "type": "string",
                "description": "inbox (default), sent, drafts, or a mailbox name.",
            },
            "account": {
                "type": "string",
                "description": "Account name, to pick a mailbox of one account.",
            },
        }
        ref = {
            "message_id": {
                "type": "integer",
                "description": "The message_id apple_mail_search returned.",
            },
            **where,
        }
        return [
            tool(
                self,
                "apple_mail_search",
                "Search a Mail mailbox by subject or sender, newest first.",
                self._tool_search,
                schema(
                    {
                        "query": {
                            "type": "string",
                            "description": "Text in the subject or sender.",
                        },
                        **where,
                        "unread_only": {
                            "type": "boolean",
                            "description": "Only unread messages.",
                        },
                        "after": {
                            "type": "string",
                            "description": "Received after this date or time.",
                        },
                        "before": {
                            "type": "string",
                            "description": "Received before this date or time.",
                        },
                        "limit": {
                            "type": "integer",
                            "description": "Maximum results (default 20, at most 100).",
                        },
                    }
                ),
            ),
            tool(
                self,
                "apple_mail_read_message",
                "Read one message with its body.",
                self._tool_read,
                schema(ref, ("message_id",)),
            ),
            tool(
                self,
                "apple_mail_create_draft",
                "Save a new message in Mail's Drafts for the user to review and "
                "send. It is never sent.",
                self._tool_draft,
                schema(
                    {
                        "to": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "Recipient addresses.",
                        },
                        "cc": {"type": "array", "items": {"type": "string"}},
                        "bcc": {"type": "array", "items": {"type": "string"}},
                        "subject": {"type": "string"},
                        "body": {"type": "string", "description": "Plain text."},
                        "sender": {
                            "type": "string",
                            "description": "From address of one of the user's "
                            "accounts (default: Mail's choice).",
                        },
                    },
                    ("subject", "body"),
                ),
                writes=True,
            ),
            tool(
                self,
                "apple_mail_set_status",
                "Mark a message read or unread, flagged or unflagged.",
                self._tool_set_status,
                schema(
                    {
                        **ref,
                        "read": {"type": "boolean", "description": "Read state."},
                        "flagged": {"type": "boolean", "description": "Flag state."},
                    },
                    ("message_id",),
                ),
                writes=True,
            ),
        ]

    def _tool_search(self, **params: Any) -> Any:
        at = _apple.agent_tools_module()
        payload: dict[str, Any] = {
            "limit": at.bounded_int(params, "limit", default=20, low=1, high=100)
        }
        for key in ("query", "mailbox", "account"):
            value = at.optional_str(params, key, max_len=500)
            if value:
                payload[key] = value
        if at.optional_bool(params, "unread_only", default=False):
            payload["unread_only"] = True
        for key, field in (("after", "after_ms"), ("before", "before_ms")):
            value = _apple.parse_when(params, key)
            if value is not None:
                payload[field] = int(_apple.day_start(value).timestamp() * 1000)
        result = _mail_api("search", payload) or {}
        return {
            "count": result.get("count", 0),
            "messages": [
                _summary(row)
                for row in result.get("messages") or []
                if isinstance(row, dict)
            ],
        }

    def _tool_read(self, **params: Any) -> Any:
        payload = {**_message_ref(params), "max_chars": _READ_MAX_CHARS}
        row = _mail_api("read", payload) or {}
        return {
            **_summary(row),
            "cc": _addresses(row.get("cc")),
            "body": row.get("content") or "",
            "body_truncated": bool(row.get("truncated")),
        }

    def _tool_draft(self, **params: Any) -> Any:
        at = _apple.agent_tools_module()
        payload: dict[str, Any] = {
            "subject": at.require_str(params, "subject", max_len=1000),
            "to": _recipients_arg(params, "to"),
            "cc": _recipients_arg(params, "cc"),
            "bcc": _recipients_arg(params, "bcc"),
        }
        body = params.get("body")
        if not isinstance(body, str) or len(body) > _BODY_MAX_CHARS:
            raise _apple.tool_error(
                f"'body' must be text of at most {_BODY_MAX_CHARS} characters."
            )
        payload["body"] = body
        sender = at.optional_str(params, "sender", max_len=500)
        if sender:
            if not _ADDRESS_RE.match(parseaddr(sender)[1]):
                raise _apple.tool_error("'sender' must be an email address.")
            payload["sender"] = sender
        result = _mail_api("draft", payload) or {}
        return {
            **result,
            "note": "Saved in Mail's Drafts. It was not sent; the user sends it.",
        }

    def _tool_set_status(self, **params: Any) -> Any:
        at = _apple.agent_tools_module()
        payload = _message_ref(params)
        if params.get("read") is not None:
            payload["read"] = at.optional_bool(params, "read", default=True)
        if params.get("flagged") is not None:
            payload["flagged"] = at.optional_bool(params, "flagged", default=True)
        if "read" not in payload and "flagged" not in payload:
            raise _apple.tool_error("Pass 'read', 'flagged' or both.")
        return _summary(_mail_api("set_status", payload) or {})

"""A small in-memory IMAP server for the IMAP connector tests.

It answers the imaplib calls the connectors make with the shapes imaplib
returns (``(status, data)``, FETCH literals as ``(metadata, bytes)`` tuples)
and records every command, so tests can assert what was sent.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path


def message_bytes(
    *,
    subject: str = "Hello",
    sender: str = "Alice Example <alice@example.org>",
    to: str = "user@example.org",
    cc: str = "",
    date: str = "Mon, 05 Jan 2026 09:30:00 +0100",
    message_id: str = "<m1@example.org>",
    body: str = "Plain body",
    extra_headers: str = "",
) -> bytes:
    lines = [
        f"From: {sender}",
        f"To: {to}",
        *([f"Cc: {cc}"] if cc else []),
        f"Subject: {subject}",
        f"Date: {date}",
        f"Message-ID: {message_id}",
    ]
    head = "\r\n".join(lines) + "\r\n" + extra_headers
    return (head + "\r\n" + body).encode("utf-8")


@dataclass
class FakeMessage:
    raw: bytes
    flags: set[str] = field(default_factory=set)
    internaldate: str = "05-Jan-2026 09:30:00 +0100"


def _unquote(value: object) -> str:
    text = value.decode() if isinstance(value, bytes) else str(value)
    if len(text) >= 2 and text[0] == text[-1] == '"':
        text = text[1:-1].replace('\\"', '"').replace("\\\\", "\\")
    return text


def expand_uid_set(value: object) -> list[int]:
    text = value.decode() if isinstance(value, bytes) else str(value)
    uids: list[int] = []
    for part in text.split(","):
        if ":" in part:
            low, high = part.split(":")
            uids.extend(range(int(low), int(high) + 1))
        else:
            uids.append(int(part))
    return uids


class FakeIMAP:
    """Enough of ``imaplib.IMAP4`` for the connector's sync and tools."""

    def __init__(
        self,
        mailboxes: dict[str, dict[int, FakeMessage]] | None = None,
        *,
        capabilities: bytes = b"IMAP4rev1 UIDPLUS MOVE",
        uidvalidity: int = 777,
        list_lines: list[object] | None = None,
        login_error: Exception | None = None,
        flags_after_literal: bool = False,
    ) -> None:
        self.mailboxes = mailboxes if mailboxes is not None else {"INBOX": {}}
        self.capability_line = capabilities
        self.uidvalidity = uidvalidity
        self.list_lines = list_lines
        self.login_error = login_error
        self.flags_after_literal = flags_after_literal
        self.calls: list[tuple[object, ...]] = []
        self.literal: bytes | None = None
        self.literals: list[bytes] = []
        self.search_results: list[list[int]] = []
        self.selected: str | None = None
        self.readonly: bool | None = None
        self.logged_out = False

    # -- session ---------------------------------------------------------

    def login(self, user: str, password: str):
        self.calls.append(("LOGIN", user))
        if self.login_error is not None:
            raise self.login_error
        return "OK", [b"LOGIN completed"]

    def capability(self):
        self.calls.append(("CAPABILITY",))
        return "OK", [self.capability_line]

    def list(self):
        self.calls.append(("LIST",))
        if self.list_lines is not None:
            return "OK", list(self.list_lines)
        return "OK", [
            b'(\\HasNoChildren) "/" ' + json.dumps(name).encode()
            for name in self.mailboxes
        ]

    def select(self, mailbox: str, readonly: bool = False):
        self.calls.append(("SELECT", mailbox, readonly))
        name = _unquote(mailbox)
        if name not in self.mailboxes:
            return "NO", [b"[NONEXISTENT] Unknown Mailbox"]
        self.selected, self.readonly = name, readonly
        return "OK", [str(len(self.mailboxes[name])).encode()]

    def response(self, code: str):
        return "UIDVALIDITY", [str(self.uidvalidity).encode()]

    def logout(self):
        self.logged_out = True
        return "BYE", [b"Logging out"]

    def shutdown(self) -> None:
        self.logged_out = True

    # -- UID commands ----------------------------------------------------

    def uid(self, command: str, *args: object):
        literal, self.literal = self.literal, None
        if literal is not None:
            self.literals.append(literal)
        self.calls.append(("UID", command, *args))
        return getattr(self, f"_uid_{command.lower()}")(*args)

    def selects(self) -> list[tuple[object, ...]]:
        """``(mailbox, readonly)`` of every SELECT or EXAMINE sent so far."""
        return [call[1:] for call in self.calls if call[0] == "SELECT"]

    def sent(self, command: str) -> list[tuple[object, ...]]:
        """The arguments of every ``UID <command>`` sent so far."""
        return [call[2:] for call in self.calls if call[:2] == ("UID", command)]

    @property
    def _box(self) -> dict[int, FakeMessage]:
        assert self.selected is not None, "no mailbox selected"
        return self.mailboxes[self.selected]

    def _uid_search(self, *_criteria: object):
        result = (
            self.search_results.pop(0) if self.search_results else sorted(self._box)
        )
        return "OK", [" ".join(str(uid) for uid in result).encode()]

    def _uid_fetch(self, uid_set: object, items: str):
        out: list[object] = []
        for seq, uid in enumerate(expand_uid_set(uid_set), start=1):
            message = self._box.get(uid)
            if message is None:
                continue
            flags = " ".join(sorted(message.flags))
            if items == "(INTERNALDATE)":
                out.append(
                    f'{seq} (UID {uid} INTERNALDATE "{message.internaldate}")'.encode()
                )
                continue
            if "HEADER.FIELDS" in items:
                payload = message.raw.split(b"\r\n\r\n", 1)[0] + b"\r\n\r\n"
                section = "BODY[HEADER.FIELDS (FROM TO CC SUBJECT DATE MESSAGE-ID)]"
            elif "BODY.PEEK[]" in items:
                payload, section = message.raw, "BODY[]"
            else:
                payload, section = message.raw, "RFC822"
            if self.flags_after_literal:
                head = f"{seq} (UID {uid} {section} {{{len(payload)}}}"
                out += [(head.encode(), payload), f" FLAGS ({flags}))".encode()]
            else:
                head = f"{seq} (UID {uid} FLAGS ({flags}) {section} {{{len(payload)}}}"
                out += [(head.encode(), payload), b")"]
        return "OK", out

    def _uid_store(self, uid_set: object, operation: str, flags: str):
        names = set(flags.strip("()").split())
        for uid in expand_uid_set(uid_set):
            message = self._box.get(uid)
            if message is None:
                continue
            if operation.startswith("+"):
                message.flags |= names
            else:
                message.flags -= names
        return "OK", [b"STORE completed"]

    def _move_or_copy(self, uid_set: object, mailbox: object, *, remove: bool):
        target = _unquote(mailbox)
        if target not in self.mailboxes:
            return "NO", [b"[TRYCREATE] No such mailbox"]
        for uid in expand_uid_set(uid_set):
            message = self._box.pop(uid) if remove else self._box.get(uid)
            if message is not None:
                new_uid = max(self.mailboxes[target], default=0) + 1
                self.mailboxes[target][new_uid] = FakeMessage(
                    message.raw, set(message.flags), message.internaldate
                )
        return "OK", [b"done"]

    def _uid_move(self, uid_set: object, mailbox: object):
        return self._move_or_copy(uid_set, mailbox, remove=True)

    def _uid_copy(self, uid_set: object, mailbox: object):
        return self._move_or_copy(uid_set, mailbox, remove=False)

    def _uid_expunge(self, uid_set: object):
        for uid in expand_uid_set(uid_set):
            message = self._box.get(uid)
            if message is not None and "\\Deleted" in message.flags:
                del self._box[uid]
        return "OK", [b"EXPUNGE completed"]


def write_credentials(path: Path, *, host: str = "imap.example.org") -> str:
    """Save a validated sign-in the way ``connect_with_credentials`` does."""
    path.write_text(
        json.dumps(
            {
                "email": "user@example.org",
                "password": "app-password",
                "imap_host": host,
                "imap_port": 993,
                "imap_security": "tls",
                "validated": True,
            }
        ),
        encoding="utf-8",
    )
    return str(path)

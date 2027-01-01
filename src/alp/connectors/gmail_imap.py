"""Gmail IMAP connector — reads email via IMAP with app password.

Simpler alternative to the OAuth-based Gmail connector.
Uses Python's built-in imaplib + email modules (no dependencies).

While connected it gives agents live mailbox tools: list mailboxes, search,
read a message, and the writes mark read or unread, flag, move and archive.
No tool sends mail.

Setup: generate an app password at https://myaccount.google.com/apppasswords
"""

from __future__ import annotations

import base64
import email as email_lib
import imaplib
import logging
import re
import ssl
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta, timezone
from email.errors import HeaderParseError
from email.header import decode_header
from email.message import Message
from email.utils import getaddresses, parsedate_to_datetime
from imaplib import IMAP4
from typing import TYPE_CHECKING, Any

from alp.connectors._stubs import BaseConnector, Document, SyncStatus, to_utc
from alp.connectors.agent_tools import (
    ConnectorTool,
    ConnectorToolError,
    bounded_int,
    optional_bool,
    optional_str,
)
from alp.connectors.html_text import html_to_text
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

logger = logging.getLogger(__name__)

_DEFAULT_CREDENTIALS_PATH = str(DEFAULT_CONFIG_DIR / "connectors" / "gmail_imap.json")
_IMAP_TIMEOUT_SECONDS = 30
_SECURITY_TLS = "tls"
_SECURITY_STARTTLS = "starttls"
_UIDVALIDITY_ATTRIBUTE = "_alp_uidvalidity"

# IMAP dates (RFC 3501 ``date``) always use these English month names.
_MONTHS = tuple("Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split())
_UID_MAX = 0xFFFFFFFF
# UIDs per FETCH or STORE command, so a command line stays short.
_UID_CHUNK = 500
# Messages one write tool call may change.
_MAX_TOOL_UIDS = 100
_SUMMARY_HEADERS = "FROM TO CC SUBJECT DATE MESSAGE-ID"

_DIGITS_RE = re.compile(r"[0-9]{1,10}")
_MESSAGE_ID_RE = re.compile(r"<[^<>\s]+>")
# The start of one message's FETCH response: ``<seq> (``.
_FETCH_START_RE = re.compile(rb"^\s*\d+\s+\(")
_UID_RE = re.compile(rb"\bUID\s+(\d+)", re.IGNORECASE)
_FLAGS_RE = re.compile(rb"\bFLAGS\s+\(([^)]*)\)", re.IGNORECASE)
_INTERNALDATE_RE = re.compile(
    rb'INTERNALDATE\s+"\s*(\d{1,2})-([A-Za-z]{3})-(\d{4})\s+'
    rb'(\d{2}):(\d{2}):(\d{2})\s+([+-])(\d{2})(\d{2})"',
    re.IGNORECASE,
)
# ``(<attributes>) <delimiter> <name>`` of a LIST response line.
_LIST_RE = re.compile(
    rb'^\((?P<attributes>[^)]*)\)\s+(?P<delimiter>"(?:[^"\\]|\\.)*"|NIL)\s+'
    rb"(?P<name>.*)$",
    re.IGNORECASE,
)


def _normalize_imap_security(value: str) -> str:
    """Normalize an explicit encrypted IMAP transport mode."""
    normalized = (value or _SECURITY_TLS).strip().lower().replace("-", "")
    if normalized in {"tls", "ssl", "implicit", "implicittls"}:
        return _SECURITY_TLS
    if normalized == "starttls":
        return _SECURITY_STARTTLS
    raise ValueError("IMAP security must be 'tls' or 'starttls'")


def _normalize_imap_port(value: object, security: str) -> int:
    """Return a valid port, defaulting from the selected transport mode."""
    if value is None or value == "":
        return 993 if security == _SECURITY_TLS else 143
    if isinstance(value, bool):
        raise ValueError("IMAP port must be an integer between 1 and 65535")
    try:
        port = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("IMAP port must be an integer between 1 and 65535") from exc
    if not 1 <= port <= 65535:
        raise ValueError("IMAP port must be an integer between 1 and 65535")
    return port


def _decode_header(raw: object) -> str:
    """Decode an email header (str or Header) to a safe plain string.

    Real mail can carry raw 8-bit bytes in headers, which makes ``msg.get()``
    return an ``email.header.Header`` (not JSON serializable) and yields bogus
    charsets like ``unknown-8bit``. Coerce to a string, replacing what can't be
    decoded. A header whose encoded words are broken is returned as written.
    """
    if not raw:
        return ""
    text = raw if isinstance(raw, str) else str(raw)
    try:
        parts = decode_header(text)
    except HeaderParseError:
        return text
    return "".join(
        _decode_bytes(part, enc) if isinstance(part, bytes) else part
        for part, enc in parts
    )


def _decode_bytes(raw: bytes, charset: str | None) -> str:
    """Decode *raw* with the charset the sender named, else as UTF-8.

    The name can be anything: unknown (``LookupError``), a codec that refuses
    ``errors="replace"`` such as ``idna`` (``UnicodeError``), or a string that
    is no name at all (``ValueError``, which covers ``UnicodeError``).
    """
    try:
        return raw.decode(charset or "utf-8", errors="replace")
    except (LookupError, ValueError):
        return raw.decode("utf-8", errors="replace")


def _part_text(part: Message) -> str:
    """Decode one MIME part with the charset it declares (UTF-8 if none)."""
    payload = part.get_payload(decode=True)
    if not isinstance(payload, bytes) or not payload:
        return ""
    try:
        charset = part.get_content_charset()
    except ValueError:  # an RFC 2231 charset parameter that is no codec name
        charset = None
    return _decode_bytes(payload, charset)


def extract_text_body(msg: Message) -> str:
    """Return the readable text of *msg*.

    The first ``text/plain`` part that is not an attachment wins. A message
    with only HTML has its HTML converted to text: indexing raw markup would
    bury the words in tags and styles.
    """
    parts = list(msg.walk()) if msg.is_multipart() else [msg]
    for content_type in ("text/plain", "text/html"):
        for part in parts:
            if (
                part.get_content_type() != content_type
                or part.get_content_disposition() == "attachment"
            ):
                continue
            text = _part_text(part)
            if text.strip():
                return html_to_text(text) if content_type == "text/html" else text
    return ""


def _header_datetime(value: object) -> datetime | None:
    """Parse an RFC 5322 date as aware UTC; ``None`` when unreadable.

    A date that says it has no zone (``-0000``) is read as UTC. One that UTC
    moves past the year 9999 (``OverflowError``) is unreadable too.
    """
    if not value:
        return None
    try:
        parsed = parsedate_to_datetime(str(value))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        return parsed.astimezone(UTC)
    except (TypeError, ValueError, IndexError, OverflowError):
        return None


def _parse_date(msg: Message) -> datetime:
    """The Date header as aware UTC, falling back to now."""
    return _header_datetime(msg.get("Date", "")) or datetime.now(UTC)


def _addresses(msg: Message, *headers: str) -> tuple[list[str], list[str]]:
    """Return the lowercase addresses and the raw entries of *headers*.

    Each address appears once, in header order.
    """
    raw_values = [
        str(value) for header in headers for value in (msg.get_all(header) or [])
    ]
    addresses: list[str] = []
    raw: list[str] = []
    for name, address in getaddresses(raw_values):
        address = address.strip()
        if "@" not in address or address.lower() in addresses:
            continue
        addresses.append(address.lower())
        display = _decode_header(name).strip()
        raw.append(f"{display} <{address}>" if display else address)
    return addresses, raw


def _thread_root(msg: Message) -> str | None:
    """The Message-ID that starts *msg*'s thread, from References or In-Reply-To."""
    for header in ("References", "In-Reply-To"):
        found = _MESSAGE_ID_RE.findall(_decode_header(msg.get(header, "")))
        if found:
            return found[0]
    return None


def _read_uidvalidity(imap: imaplib.IMAP4) -> str:
    """Read the UID generation for the currently selected mailbox."""
    response_type, data = imap.response("UIDVALIDITY")
    if isinstance(response_type, bytes):
        response_type = response_type.decode("ascii", errors="replace")
    if str(response_type).upper() != "UIDVALIDITY" or not data:
        raise IMAP4.error("IMAP server did not provide UIDVALIDITY")

    raw_value = data[-1]
    if isinstance(raw_value, bytes):
        text = raw_value.decode("ascii", errors="strict").strip()
    else:
        text = str(raw_value).strip()
    try:
        value = int(text)
    except (TypeError, ValueError) as exc:
        raise IMAP4.error("IMAP server provided invalid UIDVALIDITY") from exc
    if value <= 0:
        raise IMAP4.error("IMAP server provided invalid UIDVALIDITY")
    return str(value)


# ---------------------------------------------------------------------------
# IMAP protocol helpers
# ---------------------------------------------------------------------------


def _imap_date(day: date) -> str:
    """Format *day* as an IMAP search date, such as ``5-Jan-2026``."""
    return f"{day.day}-{_MONTHS[day.month - 1]}-{day.year}"


def _imap_utf7_encode(name: str) -> str:
    """Encode a mailbox name in IMAP's modified UTF-7 (RFC 3501 5.1.3)."""
    out: list[str] = []
    pending: list[str] = []

    def flush() -> None:
        if pending:
            raw = "".join(pending).encode("utf-16-be")
            encoded = base64.b64encode(raw).decode("ascii").rstrip("=")
            out.append("&" + encoded.replace("/", ",") + "-")
            pending.clear()

    for char in name:
        if 0x20 <= ord(char) <= 0x7E:
            flush()
            out.append("&-" if char == "&" else char)
        else:
            pending.append(char)
    flush()
    return "".join(out)


def _imap_utf7_decode(name: str) -> str:
    """Decode a modified UTF-7 mailbox name; malformed runs stay as written."""
    out: list[str] = []
    index = 0
    while index < len(name):
        start = name.find("&", index)
        if start == -1:
            out.append(name[index:])
            break
        out.append(name[index:start])
        end = name.find("-", start + 1)
        if end == -1:
            out.append(name[start:])
            break
        chunk = name[start + 1 : end]
        if not chunk:
            out.append("&")
        else:
            encoded = chunk.replace(",", "/")
            encoded += "=" * (-len(encoded) % 4)
            try:
                out.append(base64.b64decode(encoded).decode("utf-16-be"))
            except (ValueError, UnicodeDecodeError):
                out.append(name[start : end + 1])
        index = end + 1
    return "".join(out)


def _quote(value: str) -> str:
    """Return *value* as an IMAP quoted string."""
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _unquote(raw: bytes) -> bytes:
    raw = raw.strip()
    if len(raw) >= 2 and raw.startswith(b'"') and raw.endswith(b'"'):
        return re.sub(rb"\\(.)", rb"\1", raw[1:-1])
    return raw


def _mailbox_arg(name: str) -> str:
    """The quoted, modified UTF-7 form of a mailbox name for a command."""
    return _quote(_imap_utf7_encode(name))


def _uid_set(uids: Iterable[int]) -> str:
    """Compress UIDs into an IMAP sequence set such as ``3:5,9``."""
    ordered = sorted(set(uids))
    if not ordered:
        raise ValueError("A UID set needs at least one UID")
    ranges: list[str] = []
    start = previous = ordered[0]
    for uid in ordered[1:]:
        if uid == previous + 1:
            previous = uid
            continue
        ranges.append(str(start) if start == previous else f"{start}:{previous}")
        start = previous = uid
    ranges.append(str(start) if start == previous else f"{start}:{previous}")
    return ",".join(ranges)


def _chunks(items: list[int], size: int = _UID_CHUNK) -> Iterator[list[int]]:
    for offset in range(0, len(items), size):
        yield items[offset : offset + size]


def _server_text(data: object) -> str:
    """The first line a server sent with a refusal, printable and short."""
    for item in data if isinstance(data, list) else []:
        if isinstance(item, bytes) and item.strip():
            text = item.decode("utf-8", errors="replace")
            cleaned = " ".join(
                "".join(c if c.isprintable() else " " for c in text).split()
            )
            return cleaned[:200]
    return "no reason given"


def _fetch_records(data: object) -> list[tuple[bytes, bytes | None]]:
    """Group a FETCH response into one ``(metadata, literal)`` pair per message.

    imaplib returns a message with a literal as a ``(metadata, literal)``
    tuple, followed by the rest of its line (``b')'`` or, on some servers,
    ``b' FLAGS (\\Seen))'``); a message without a literal is one bytes line.
    """
    records: list[list[Any]] = []
    for item in data if isinstance(data, list) else []:
        if isinstance(item, tuple) and item:
            meta = item[0] if isinstance(item[0], bytes) else b""
            literal = item[1] if len(item) > 1 and isinstance(item[1], bytes) else None
            records.append([meta, literal])
        elif isinstance(item, bytes):
            if _FETCH_START_RE.match(item) or not records:
                records.append([item, None])
            else:
                records[-1][0] = records[-1][0] + b" " + item
    return [(meta, literal) for meta, literal in records]


def _record_uid(meta: bytes) -> int | None:
    match = _UID_RE.search(meta)
    return int(match.group(1)) if match else None


def _record_flags(meta: bytes) -> list[str]:
    match = _FLAGS_RE.search(meta)
    if not match:
        return []
    return match.group(1).decode("ascii", errors="replace").split()


def _internal_date(meta: bytes) -> datetime | None:
    """The INTERNALDATE (arrival time) in a FETCH response, as aware UTC."""
    match = _INTERNALDATE_RE.search(meta)
    if not match:
        return None
    day, month_name, year, hour, minute, second, sign, off_h, off_m = match.groups()
    try:
        month = _MONTHS.index(month_name.decode("ascii").title()) + 1
        offset = timedelta(hours=int(off_h), minutes=int(off_m))
        zone = timezone(-offset if sign == b"-" else offset)
        return datetime(
            int(year),
            month,
            int(day),
            int(hour),
            int(minute),
            int(second),
            tzinfo=zone,
        ).astimezone(UTC)
    except ValueError:
        return None


def _parse_mailbox_list(data: object) -> list[dict[str, Any]]:
    """Parse LIST responses into ``{"name", "attributes", "selectable"}``."""
    mailboxes: list[dict[str, Any]] = []
    for entry in data if isinstance(data, list) else []:
        literal: bytes | None = None
        if isinstance(entry, tuple) and entry:
            line = entry[0]
            if len(entry) > 1 and isinstance(entry[1], bytes):
                literal = entry[1]
        else:
            line = entry
        if not isinstance(line, bytes):
            continue
        match = _LIST_RE.match(line.strip())
        if match is None:
            continue
        raw_name = literal if literal is not None else _unquote(match["name"])
        attributes = match["attributes"].decode("ascii", errors="replace").split()
        mailboxes.append(
            {
                "name": _imap_utf7_decode(raw_name.decode("utf-8", errors="replace")),
                "attributes": attributes,
                "selectable": not any(
                    attribute.lower() in {"\\noselect", "\\nonexistent"}
                    for attribute in attributes
                ),
            }
        )
    return mailboxes


def _capabilities(imap: imaplib.IMAP4) -> set[str]:
    """Ask the server for its capabilities after login.

    Servers such as Gmail announce MOVE and UIDPLUS only once signed in, so
    the list imaplib read on connect is not enough.
    """
    try:
        status, data = imap.capability()
    except IMAP4.error:
        return set()
    if status != "OK":
        return set()
    names: set[str] = set()
    for item in data if isinstance(data, list) else []:
        if isinstance(item, bytes):
            names.update(item.decode("ascii", errors="replace").upper().split())
    return names


# ---------------------------------------------------------------------------
# Tool argument helpers
# ---------------------------------------------------------------------------


def _no_control_characters(value: str, key: str) -> str:
    if any(ord(char) < 0x20 or ord(char) == 0x7F for char in value):
        raise ConnectorToolError(f"'{key}' must not contain control characters.")
    return value


def _mailbox_param(params: Mapping[str, Any], key: str = "mailbox") -> str:
    value = optional_str(params, key, max_len=500) or "INBOX"
    return _no_control_characters(value, key)


def _search_param(params: Mapping[str, Any], key: str) -> str | None:
    value = optional_str(params, key, max_len=500)
    return _no_control_characters(value, key) if value else None


def _date_param(params: Mapping[str, Any], key: str) -> date | None:
    value = optional_str(params, key, max_len=40)
    if value is None:
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        raise ConnectorToolError(f"'{key}' must be a date like 2026-01-31.") from None


def _uid_value(value: object, key: str) -> int:
    if isinstance(value, str) and _DIGITS_RE.fullmatch(value.strip()):
        value = int(value.strip())
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or not (1 <= value <= _UID_MAX)
    ):
        raise ConnectorToolError(
            f"'{key}' must hold message UIDs (positive integers) from the search tool."
        )
    return value


def _uids_param(params: Mapping[str, Any]) -> list[int]:
    value = params.get("uids")
    if isinstance(value, int | str) and not isinstance(value, bool):
        value = [value]
    if not isinstance(value, list) or not value:
        raise ConnectorToolError(
            "'uids' must be a non-empty list of message UIDs from the search tool."
        )
    if len(value) > _MAX_TOOL_UIDS:
        raise ConnectorToolError(f"At most {_MAX_TOOL_UIDS} UIDs per call.")
    uids: list[int] = []
    for item in value:
        uid = _uid_value(item, "uids")
        if uid not in uids:
            uids.append(uid)
    return uids


def _uidvalidity_param(params: Mapping[str, Any]) -> str | None:
    value = params.get("uidvalidity")
    if value is None or value == "":
        return None
    text = str(value).strip() if isinstance(value, int | str) else ""
    if isinstance(value, bool) or not _DIGITS_RE.fullmatch(text):
        raise ConnectorToolError(
            "'uidvalidity' must be the number the search tool returned."
        )
    return str(int(text))


def _require_ok(status: object, data: object, what: str) -> None:
    if status != "OK":
        raise ConnectorToolError(f"{what}: {_server_text(data)}")


def _message_summary(uid: int, flags: list[str], headers: Message) -> dict[str, Any]:
    when = _header_datetime(headers.get("Date", ""))
    lowered = {flag.lower() for flag in flags}
    return {
        "uid": uid,
        "date": when.isoformat() if when else _decode_header(headers.get("Date", "")),
        "from": _decode_header(headers.get("From", "")),
        "to": _decode_header(headers.get("To", "")),
        "subject": _decode_header(headers.get("Subject", "")),
        "message_id": _decode_header(headers.get("Message-ID", "")),
        "unread": "\\seen" not in lowered,
        "flagged": "\\flagged" in lowered,
    }


@ConnectorRegistry.register("gmail_imap")
class GmailIMAPConnector(BaseConnector):
    """Gmail connector using IMAP + app password.

    No OAuth needed — just an email address and app password.
    """

    connector_id = "gmail_imap"
    display_name = "Gmail (IMAP)"
    auth_type = "oauth"  # Reuses credential storage pattern
    # Gmail over IMAP indexes the same mailbox as the Gmail OAuth connector,
    # so both write ``source="gmail"``. Subclasses for other providers set
    # their own: the first entry names the documents they write.
    indexed_sources = ("gmail",)
    _default_imap_host = "imap.gmail.com"
    # Provider name in tool descriptions, and the web link stored on each
    # document ("" when the provider has no link that fits every account).
    _mailbox_label = "Gmail"
    _mailbox_url = "https://mail.google.com/mail/u/0/#inbox"
    # The special-use attributes (RFC 6154) of the mailbox the archive tool
    # moves messages to, in order of preference. Gmail archives by taking a
    # message out of the inbox, which leaves it in All Mail.
    _archive_attributes: tuple[str, ...] = ("\\All",)
    _tool_notes = (
        " Gmail labels appear as mailboxes; [Gmail]/All Mail holds every message."
    )

    def __init__(
        self,
        email_address: str = "",
        app_password: str = "",
        credentials_path: str = "",
        *,
        imap_host: str = "",
        imap_port: int | None = None,
        imap_security: str = "",
        max_messages: int | None = None,
    ) -> None:
        self._email = email_address
        self._password = app_password
        self._credentials_path = credentials_path or _DEFAULT_CREDENTIALS_PATH
        self._imap_host = imap_host or self._default_imap_host
        self._imap_port = imap_port
        self._imap_security = imap_security
        # None means "use the persisted validation marker". Direct credentials
        # are not considered connected until a real LOGIN + SELECT succeeds.
        self._credentials_validated: bool | None = None
        # ``None`` means "no cap" — the full inbox is indexed. A positive
        # value is still honored for tests that want a bounded scan.
        self._max_messages = max_messages
        self._items_synced = 0
        self._items_total = 0

    def _document_source(self) -> str:
        """The KnowledgeStore ``source`` and ``doc_id`` prefix of this connector."""
        return self.knowledge_sources()[0]

    def _resolve_credentials(self) -> tuple[str, str]:
        """Return (email, password) — direct args take priority."""
        email_address, password, _, _, _, _ = self._resolve_connection()
        return email_address, password

    def _host_for_email(self, email_address: str) -> str:
        """Return the connector's provider host for *email_address*."""
        return self._default_imap_host

    def _resolve_connection(self) -> tuple[str, str, str, int, str, bool]:
        """Resolve credentials and transport settings from args or storage."""
        tokens = load_tokens(self._credentials_path) or {}
        using_direct_credentials = bool(self._email and self._password)
        if using_direct_credentials:
            email_address, password = self._email, self._password
            stored_host = ""
            stored_security = ""
            stored_port = None
        else:
            email_address = str(tokens.get("email", ""))
            password = str(tokens.get("password", ""))
            stored_host = str(tokens.get("imap_host", ""))
            stored_security = str(tokens.get("imap_security", ""))
            stored_port = tokens.get("imap_port")

        host = (
            self._imap_host or stored_host or self._host_for_email(email_address)
        ).strip()
        security = _normalize_imap_security(self._imap_security or stored_security)
        port = _normalize_imap_port(
            self._imap_port if self._imap_port is not None else stored_port,
            security,
        )
        if self._credentials_validated is not None:
            validated = self._credentials_validated
        elif using_direct_credentials:
            validated = False
        else:
            validated = tokens.get("validated") is True
        return email_address, password, host, port, security, validated

    def is_connected(self) -> bool:
        em, pw, host, _, _, validated = self._resolve_connection()
        return bool(em and pw and host and validated)

    def disconnect(self) -> None:
        self._email = ""
        self._password = ""
        self._credentials_validated = False
        delete_tokens(self._credentials_path)

    def auth_url(self) -> str:
        return "https://myaccount.google.com/apppasswords"

    def handle_callback(self, code: str) -> None:
        # code format: "email:password"
        if ":" not in code:
            raise ValueError("Expected credentials in 'email:password' format")
        em, pw = code.split(":", 1)
        self.connect_with_credentials(em, pw)

    def connect_with_credentials(
        self,
        email_address: str,
        app_password: str,
        *,
        imap_host: str = "",
        imap_port: int | None = None,
        imap_security: str = "",
    ) -> None:
        """Validate LOGIN + INBOX access, then persist the connection."""
        email_address = email_address.strip()
        app_password = app_password.strip()
        if not email_address or not app_password:
            raise ValueError("Email address and app password are required")

        host = (imap_host or self._host_for_email(email_address)).strip()
        if not host:
            raise ValueError("An IMAP host is required")
        security = _normalize_imap_security(imap_security)
        port = _normalize_imap_port(imap_port, security)

        imap = self._open_authenticated_imap(
            email_address,
            app_password,
            host,
            port,
            security,
        )
        self._close_imap(imap)

        save_tokens(
            self._credentials_path,
            {
                "email": email_address,
                "password": app_password,
                "imap_host": host,
                "imap_port": port,
                "imap_security": security,
                "validated": True,
            },
        )
        self._email = email_address
        self._password = app_password
        self._imap_host = host
        self._imap_port = port
        self._imap_security = security
        self._credentials_validated = True

    def _make_imap_client(self, host: str, port: int, security: str) -> imaplib.IMAP4:
        """Create a TLS or STARTTLS IMAP client."""
        tls_context = ssl.create_default_context()
        if security == _SECURITY_TLS:
            return imaplib.IMAP4_SSL(
                host,
                port,
                ssl_context=tls_context,
                timeout=_IMAP_TIMEOUT_SECONDS,
            )

        imap = imaplib.IMAP4(host, port, timeout=_IMAP_TIMEOUT_SECONDS)
        try:
            status, _ = imap.starttls(ssl_context=tls_context)
            if status != "OK":
                raise IMAP4.error("IMAP server rejected STARTTLS")
            return imap
        except Exception:
            self._close_imap(imap)
            raise

    def _open_authenticated_imap(
        self,
        email_address: str,
        password: str,
        host: str,
        port: int,
        security: str,
    ) -> imaplib.IMAP4:
        """Open, authenticate, and select INBOX on one IMAP connection."""
        imap = self._make_imap_client(host, port, security)
        try:
            status, _ = imap.login(email_address, password)
            if status != "OK":
                raise IMAP4.error("IMAP login rejected")
            status, _ = imap.select("INBOX", readonly=True)
            if status != "OK":
                raise IMAP4.error("Unable to select INBOX read-only")
            # A UID is meaningful only together with this mailbox generation.
            # Store it on the selected connection so reconnects cannot reuse an
            # old UID against a reset or replaced mailbox.
            setattr(imap, _UIDVALIDITY_ATTRIBUTE, _read_uidvalidity(imap))
            return imap
        except Exception:
            self._close_imap(imap)
            raise

    def _open_imap(self) -> imaplib.IMAP4:
        """Open an authenticated, INBOX-selected IMAP connection."""
        em, pw, host, port, security, _ = self._resolve_connection()
        if not em or not pw or not host:
            raise ValueError("Complete IMAP credentials are required")
        imap = self._open_authenticated_imap(em, pw, host, port, security)
        self._credentials_validated = True
        return imap

    def _sign_in_refused(self) -> ReconnectRequiredError:
        """Return the error for a refused sign-in and stop counting as connected."""
        self._credentials_validated = False
        return ReconnectRequiredError(
            self.display_name,
            f"The {self._mailbox_label} server rejected the sign-in.",
        )

    def _open_imap_for_sync(self) -> imaplib.IMAP4:
        """Open the sync connection; a refused sign-in asks for a reconnect.

        A dropped connection (``IMAP4.abort``), a network error or a DNS
        error propagates unchanged and leaves the saved sign-in in place.
        """
        try:
            return self._open_imap()
        except IMAP4.abort:
            raise
        except IMAP4.error as exc:
            raise self._sign_in_refused() from exc

    @staticmethod
    def _close_imap(imap: imaplib.IMAP4 | None) -> None:
        """Best-effort logout for normal, failed, and cancelled syncs."""
        if imap is None:
            return
        try:
            imap.logout()
        except Exception:
            try:
                imap.shutdown()
            except Exception:
                pass

    def _received_since(
        self, imap: imaplib.IMAP4, uids: list[bytes], since: datetime
    ) -> list[bytes]:
        """Keep the UIDs whose arrival time (INTERNALDATE) is not before *since*.

        A message whose arrival time the server does not report is kept.
        """
        arrived: dict[int, datetime] = {}
        numbers = [int(uid) for uid in uids]
        for chunk in _chunks(numbers):
            status, data = imap.uid("FETCH", _uid_set(chunk), "(INTERNALDATE)")
            if status != "OK":
                raise IMAP4.error(
                    f"The {self._mailbox_label} server did not report when the "
                    "new messages arrived."
                )
            for meta, _ in _fetch_records(data):
                uid = _record_uid(meta)
                when = _internal_date(meta)
                if uid is not None and when is not None:
                    arrived[uid] = when
        return [
            uid
            for uid, number in zip(uids, numbers, strict=True)
            if arrived.get(number, since) >= since
        ]

    def sync(
        self,
        *,
        since: datetime | None = None,
        cursor: str | None = None,
    ) -> Iterator[Document]:
        """Yield the INBOX newest first.

        Without *since* every message is read; the pipeline's hash check
        skips unchanged ones. With *since* (naive local or aware) only the
        messages that arrived from then on are fetched.
        """
        em, pw = self._resolve_credentials()
        if not em or not pw:
            return
        since_utc = to_utc(since) if since is not None else None

        # Failures raise instead of ending the sync early, so the sync is
        # reported as failed rather than as complete with nothing new.
        imap = self._open_imap_for_sync()

        synced = 0
        try:
            uidvalidity = str(getattr(imap, _UIDVALIDITY_ATTRIBUTE))
            if since_utc is None:
                # A full scan: pipeline dedup makes it safe, and it leaves no
                # gap after an interrupted backfill (SyncEngine passes no
                # ``since`` until a sync has completed).
                criteria: tuple[str, ...] = ("ALL",)
            else:
                # SEARCH SINCE compares dates only, in the server's zone:
                # start a day early, then compare arrival times exactly.
                criteria = ("SINCE", _imap_date((since_utc - timedelta(days=1)).date()))
            status, data = imap.uid("SEARCH", None, *criteria)
            if status != "OK" or not data or data[0] is None:
                raise IMAP4.error(
                    f"The {self._mailbox_label} server did not list the INBOX."
                )
            message_uids = data[0].split() if data[0] else []
            if since_utc is not None and message_uids:
                message_uids = self._received_since(imap, message_uids, since_utc)
            self._items_total = len(message_uids)
            ordered = list(reversed(message_uids))
            if self._max_messages is not None and self._max_messages > 0:
                ordered = ordered[: self._max_messages]

            max_reconnects = 5
            consecutive_reconnects = 0
            index = 0
            while index < len(ordered):
                message_uid = ordered[index]
                try:
                    status, msg_data = imap.uid("FETCH", message_uid, "(RFC822)")
                    message_record = next(
                        (
                            item
                            for item in msg_data or []
                            if isinstance(item, tuple)
                            and len(item) > 1
                            and isinstance(item[1], bytes)
                        ),
                        None,
                    )
                except (IMAP4.abort, OSError) as exc:
                    if consecutive_reconnects >= max_reconnects:
                        logger.error(
                            "IMAP sync stopping after %d reconnect attempts: %s",
                            consecutive_reconnects,
                            exc,
                        )
                        raise
                    consecutive_reconnects += 1
                    logger.warning(
                        "IMAP connection dropped (%s); reconnecting %d/%d",
                        exc,
                        consecutive_reconnects,
                        max_reconnects,
                    )
                    self._close_imap(imap)
                    imap = None
                    imap = self._open_imap_for_sync()
                    reconnected_uidvalidity = str(getattr(imap, _UIDVALIDITY_ATTRIBUTE))
                    if reconnected_uidvalidity != uidvalidity:
                        # The old UIDs now name other messages, or none. Fail
                        # instead of completing: a completed sync would move
                        # the ``since`` watermark past the unread rest.
                        raise IMAP4.error(
                            f"The {self._mailbox_label} INBOX was replaced during "
                            f"the sync (UIDVALIDITY {uidvalidity} became "
                            f"{reconnected_uidvalidity}). Sync again."
                        )
                    continue
                if status != "OK":
                    # Refused, often for a quota or bandwidth limit. Skipping
                    # it would complete the sync and move ``since`` past mail
                    # that was never read.
                    raise IMAP4.error(
                        f"The {self._mailbox_label} server refused to send a "
                        f"message: {_server_text(msg_data)}"
                    )
                index += 1
                consecutive_reconnects = 0
                if message_record is None:
                    continue  # Deleted since the search: OK without a message.
                try:
                    doc = self._message_document(
                        message_record[1], message_uid, uidvalidity
                    )
                except RecursionError:
                    # Only a message built to do this nests its parts deeper
                    # than Python recurses. It must not stop the mailbox.
                    logger.warning(
                        "%s: skipped a message whose parts are nested too deeply",
                        self.display_name,
                    )
                    continue
                synced += 1
                yield doc
        finally:
            self._close_imap(imap)
            self._items_synced = synced

    def _message_document(
        self, raw: bytes, message_uid: bytes, uidvalidity: str
    ) -> Document:
        """Build the document of one message from its RFC 822 bytes."""
        source = self._document_source()
        msg = email_lib.message_from_bytes(raw)
        uid_text = message_uid.decode("ascii", errors="replace")
        header_id = _decode_header(msg.get("Message-ID", "")).strip()
        message_id = header_id or f"{uidvalidity}:{uid_text}"
        participants, participants_raw = _addresses(msg, "From", "To", "Cc")
        return Document(
            doc_id=f"{source}:{message_id}",
            source=source,
            doc_type="email",
            content=extract_text_body(msg),
            title=_decode_header(msg.get("Subject", "")),
            author=_decode_header(msg.get("From", "")),
            participants=participants,
            participants_raw=participants_raw,
            timestamp=_parse_date(msg),
            thread_id=_thread_root(msg) or header_id or None,
            url=self._mailbox_url,
            source_id=message_id,
            channel="INBOX",
            metadata={
                "message_id": message_id,
                "imap_uid": uid_text,
                "imap_uidvalidity": uidvalidity,
            },
        )

    def sync_status(self) -> SyncStatus:
        return SyncStatus(
            state="idle",
            items_synced=self._items_synced,
            items_total=self._items_total,
        )

    # ------------------------------------------------------------------
    # Agent tools
    # ------------------------------------------------------------------

    def agent_tools(self) -> list[BaseTool]:
        """Live mailbox tools, prefixed with the connector id. No network here."""
        prefix = self.connector_id
        label = self._mailbox_label
        mailbox = {
            "type": "string",
            "description": (
                f"Mailbox (folder) name as {prefix}_list_mailboxes returns it. "
                "Defaults to INBOX."
            ),
        }
        uids = {
            "type": "array",
            "items": {"type": "integer"},
            "description": f"Message UIDs from {prefix}_search (at most 100).",
        }
        uidvalidity = {
            "type": "string",
            "description": (
                f"The uidvalidity {prefix}_search returned with these UIDs. "
                "When given, the call fails if the mailbox was replaced since."
            ),
        }

        def tool(
            action: str,
            description: str,
            handler: Any,
            properties: dict[str, Any] | None = None,
            required: tuple[str, ...] = (),
            *,
            writes: bool = False,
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
                name=f"{prefix}_{action}",
                description=description,
                handler=handler,
                parameters=parameters,
                writes=writes,
            )

        return [
            tool(
                "list_mailboxes",
                f"List the {label} mailboxes (folders) with their attributes, "
                "such as \\Sent, \\Trash, \\Junk or \\Archive." + self._tool_notes,
                self._tool_list_mailboxes,
            ),
            tool(
                "search",
                f"Search {label} messages in one mailbox, newest first. Returns "
                "UIDs with sender, recipients, subject, date and read and flag "
                "state, plus the mailbox's uidvalidity. Without criteria it "
                "lists the newest messages.",
                self._tool_search,
                {
                    "mailbox": mailbox,
                    "query": {
                        "type": "string",
                        "description": "Text anywhere in the message.",
                    },
                    "from": {"type": "string", "description": "Text in From."},
                    "to": {"type": "string", "description": "Text in To."},
                    "subject": {"type": "string", "description": "Text in Subject."},
                    "since": {
                        "type": "string",
                        "description": "Received on or after this date (YYYY-MM-DD).",
                    },
                    "before": {
                        "type": "string",
                        "description": "Received before this date (YYYY-MM-DD).",
                    },
                    "unread_only": {"type": "boolean"},
                    "flagged_only": {"type": "boolean"},
                    "limit": {
                        "type": "integer",
                        "description": "Maximum messages (default 10, at most 50).",
                    },
                },
            ),
            tool(
                "read_message",
                f"Read one {label} message as text: headers, attachment names "
                "and body. Does not mark it read.",
                self._tool_read_message,
                {
                    "uid": {
                        "type": "integer",
                        "description": f"Message UID from {prefix}_search.",
                    },
                    "mailbox": mailbox,
                    "max_chars": {
                        "type": "integer",
                        "description": "Body length cap (default 8000).",
                    },
                },
                ("uid",),
            ),
            tool(
                "mark_read",
                f"Mark {label} messages read, or unread with read=false.",
                self._tool_mark_read,
                {
                    "uids": uids,
                    "mailbox": mailbox,
                    "read": {"type": "boolean", "description": "Default true."},
                    "uidvalidity": uidvalidity,
                },
                ("uids",),
                writes=True,
            ),
            tool(
                "flag",
                f"Flag (star) {label} messages, or remove the flag with flagged=false.",
                self._tool_flag,
                {
                    "uids": uids,
                    "mailbox": mailbox,
                    "flagged": {"type": "boolean", "description": "Default true."},
                    "uidvalidity": uidvalidity,
                },
                ("uids",),
                writes=True,
            ),
            tool(
                "move",
                f"Move {label} messages to another mailbox, for example the "
                f"one {prefix}_list_mailboxes marks \\Trash or \\Junk.",
                self._tool_move,
                {
                    "uids": uids,
                    "mailbox": mailbox,
                    "destination": {
                        "type": "string",
                        "description": "Target mailbox name.",
                    },
                    "uidvalidity": uidvalidity,
                },
                ("uids", "destination"),
                writes=True,
            ),
            tool(
                "archive",
                f"Archive {label} messages: move them out of the mailbox "
                "(default INBOX) into the archive mailbox.",
                self._tool_archive,
                {"uids": uids, "mailbox": mailbox, "uidvalidity": uidvalidity},
                ("uids",),
                writes=True,
            ),
        ]

    def _open_tool_imap(self) -> imaplib.IMAP4:
        """Open a signed-in connection for one tool call; nothing selected."""
        em, pw, host, port, security, _ = self._resolve_connection()
        if not em or not pw or not host:
            raise ConnectorToolError(f"{self.display_name} is not connected.")
        try:
            imap = self._make_imap_client(host, port, security)
        except ValueError as exc:  # The endpoint policy refused the host.
            raise ConnectorToolError(str(exc)) from None
        try:
            status, _ = imap.login(em, pw)
            if status != "OK":
                raise IMAP4.error("IMAP login rejected")
        except IMAP4.abort:
            self._close_imap(imap)
            raise
        except IMAP4.error as exc:
            self._close_imap(imap)
            raise self._sign_in_refused() from exc
        except BaseException:
            self._close_imap(imap)
            raise
        return imap

    def _select_for_tool(
        self, imap: imaplib.IMAP4, mailbox: str, *, readonly: bool
    ) -> str:
        """Select *mailbox* and return its UIDVALIDITY."""
        status, data = imap.select(_mailbox_arg(mailbox), readonly=readonly)
        if status != "OK":
            raise ConnectorToolError(
                f"Mailbox {mailbox!r} could not be opened: {_server_text(data)}. "
                f"{self.connector_id}_list_mailboxes lists the mailboxes."
            )
        return _read_uidvalidity(imap)

    @contextmanager
    def _tool_mailbox(
        self, mailbox: str, *, readonly: bool
    ) -> Iterator[tuple[imaplib.IMAP4, str]]:
        imap = self._open_tool_imap()
        try:
            yield imap, self._select_for_tool(imap, mailbox, readonly=readonly)
        finally:
            self._close_imap(imap)

    @staticmethod
    def _check_uidvalidity(expected: str | None, actual: str, mailbox: str) -> None:
        if expected is not None and expected != actual:
            raise ConnectorToolError(
                f"Mailbox {mailbox!r} was replaced since the search (uidvalidity "
                f"{expected} is now {actual}), so its UIDs name other messages. "
                "Search again."
            )

    def _tool_list_mailboxes(self, **_params: Any) -> dict[str, Any]:
        imap = self._open_tool_imap()
        try:
            status, data = imap.list()
            _require_ok(status, data, "The server did not list its mailboxes")
            return {"mailboxes": _parse_mailbox_list(data)}
        finally:
            self._close_imap(imap)

    def _tool_search(self, **params: Any) -> dict[str, Any]:
        mailbox = _mailbox_param(params)
        criteria: list[str] = []
        non_ascii: list[tuple[str, str]] = []
        for key, keyword in (
            ("query", "TEXT"),
            ("from", "FROM"),
            ("to", "TO"),
            ("subject", "SUBJECT"),
        ):
            value = _search_param(params, key)
            if value is None:
                continue
            if value.isascii():
                criteria += [keyword, _quote(value)]
            else:
                non_ascii.append((keyword, value))
        since = _date_param(params, "since")
        before = _date_param(params, "before")
        if since is not None:
            criteria += ["SINCE", _imap_date(since)]
        if before is not None:
            criteria += ["BEFORE", _imap_date(before)]
        if optional_bool(params, "unread_only", default=False):
            criteria.append("UNSEEN")
        if optional_bool(params, "flagged_only", default=False):
            criteria.append("FLAGGED")
        limit = bounded_int(params, "limit", default=10, low=1, high=50)

        with self._tool_mailbox(mailbox, readonly=True) as (imap, uidvalidity):
            matches = self._search_uids(imap, criteria, non_ascii)
            newest = sorted(matches)[-limit:][::-1]
            messages = self._fetch_summaries(imap, newest) if newest else []
        return {
            "mailbox": mailbox,
            "uidvalidity": uidvalidity,
            "total_matches": len(matches),
            "messages": messages,
        }

    @staticmethod
    def _search_uids(
        imap: imaplib.IMAP4, criteria: list[str], non_ascii: list[tuple[str, str]]
    ) -> list[int]:
        """Run UID SEARCH; each non-ASCII term goes in a UTF-8 literal.

        imaplib sends one literal per command, at its end, so each non-ASCII
        term is its own search and the results are intersected.
        """

        def run(*args: str) -> set[int]:
            status, data = imap.uid("SEARCH", *args)
            _require_ok(status, data, "The server refused the search")
            first = data[0] if data else b""
            return {int(uid) for uid in (first or b"").split() if uid.isdigit()}

        if not non_ascii:
            return sorted(run(*(criteria or ["ALL"])))
        found: set[int] | None = None
        for keyword, value in non_ascii:
            imap.literal = value.encode("utf-8")
            result = run("CHARSET", "UTF-8", *criteria, keyword)
            found = result if found is None else found & result
        return sorted(found or ())

    @staticmethod
    def _fetch_summaries(imap: imaplib.IMAP4, uids: list[int]) -> list[dict[str, Any]]:
        status, data = imap.uid(
            "FETCH",
            _uid_set(uids),
            f"(UID FLAGS BODY.PEEK[HEADER.FIELDS ({_SUMMARY_HEADERS})])",
        )
        _require_ok(status, data, "The server did not return the messages")
        summaries: dict[int, dict[str, Any]] = {}
        for meta, literal in _fetch_records(data):
            uid = _record_uid(meta)
            if uid is None:
                continue
            headers = email_lib.message_from_bytes(literal or b"")
            summaries[uid] = _message_summary(uid, _record_flags(meta), headers)
        return [summaries[uid] for uid in uids if uid in summaries]

    def _tool_read_message(self, **params: Any) -> dict[str, Any]:
        uid = _uid_value(params.get("uid"), "uid")
        mailbox = _mailbox_param(params)
        max_chars = bounded_int(params, "max_chars", default=8000, low=200, high=18000)
        with self._tool_mailbox(mailbox, readonly=True) as (imap, uidvalidity):
            # BODY.PEEK leaves the \Seen flag alone.
            status, data = imap.uid("FETCH", str(uid), "(UID FLAGS BODY.PEEK[])")
            _require_ok(status, data, "The server did not return the message")
        record = next(
            ((meta, raw) for meta, raw in _fetch_records(data) if raw is not None),
            None,
        )
        if record is None:
            raise ConnectorToolError(f"No message with UID {uid} in {mailbox!r}.")
        meta, raw = record
        msg = email_lib.message_from_bytes(raw)
        summary = _message_summary(uid, _record_flags(meta), msg)
        attachments = [
            {
                "filename": _decode_header(part.get_filename() or ""),
                "content_type": part.get_content_type(),
            }
            for part in msg.walk()
            if part.get_filename() or part.get_content_disposition() == "attachment"
        ]
        body = extract_text_body(msg)
        truncated = len(body) > max_chars
        return {
            "mailbox": mailbox,
            "uidvalidity": uidvalidity,
            **summary,
            "cc": _decode_header(msg.get("Cc", "")),
            "attachments": attachments,
            "body": body[:max_chars] + ("…" if truncated else ""),
            "truncated": truncated,
        }

    def _store_flag(self, params: Mapping[str, Any], *, flag: str, option: str) -> Any:
        uids = _uids_param(params)
        mailbox = _mailbox_param(params)
        expected = _uidvalidity_param(params)
        enabled = optional_bool(params, option, default=True)
        with self._tool_mailbox(mailbox, readonly=False) as (imap, uidvalidity):
            self._check_uidvalidity(expected, uidvalidity, mailbox)
            for chunk in _chunks(uids):
                status, data = imap.uid(
                    "STORE",
                    _uid_set(chunk),
                    "+FLAGS.SILENT" if enabled else "-FLAGS.SILENT",
                    f"({flag})",
                )
                _require_ok(status, data, "The server refused to change the flags")
        return {"mailbox": mailbox, "uids": uids, option: enabled}

    def _tool_mark_read(self, **params: Any) -> Any:
        return self._store_flag(params, flag="\\Seen", option="read")

    def _tool_flag(self, **params: Any) -> Any:
        return self._store_flag(params, flag="\\Flagged", option="flagged")

    @staticmethod
    def _move_messages(imap: imaplib.IMAP4, uids: list[int], destination: str) -> None:
        """Move *uids* of the selected mailbox to *destination*.

        Uses MOVE (RFC 6851). Without it, COPY, then \\Deleted and a UID
        EXPUNGE (UIDPLUS, RFC 4315) limited to these UIDs. A plain EXPUNGE
        would also remove other messages someone marked deleted, so a
        server with neither extension is refused.
        """
        target = _mailbox_arg(destination)
        capabilities = _capabilities(imap)
        if "MOVE" in capabilities:
            for chunk in _chunks(uids):
                status, data = imap.uid("MOVE", _uid_set(chunk), target)
                _require_ok(
                    status,
                    data,
                    f"The server refused to move the messages to {destination!r}",
                )
            return
        if "UIDPLUS" not in capabilities:
            raise ConnectorToolError(
                "This mail server supports neither MOVE nor UIDPLUS, so messages "
                "cannot be moved without touching others in the mailbox."
            )
        for chunk in _chunks(uids):
            uid_set = _uid_set(chunk)
            status, data = imap.uid("COPY", uid_set, target)
            _require_ok(
                status,
                data,
                f"The server refused to copy the messages to {destination!r}",
            )
            status, data = imap.uid("STORE", uid_set, "+FLAGS.SILENT", "(\\Deleted)")
            _require_ok(status, data, "The server refused to remove the originals")
            status, data = imap.uid("EXPUNGE", uid_set)
            _require_ok(status, data, "The server refused to remove the originals")

    def _tool_move(self, **params: Any) -> dict[str, Any]:
        uids = _uids_param(params)
        mailbox = _mailbox_param(params)
        destination = _no_control_characters(
            optional_str(params, "destination", max_len=500) or "", "destination"
        )
        if not destination:
            raise ConnectorToolError("'destination' must be a non-empty string.")
        if destination.casefold() == mailbox.casefold():
            raise ConnectorToolError("'destination' is the mailbox they are in.")
        expected = _uidvalidity_param(params)
        with self._tool_mailbox(mailbox, readonly=False) as (imap, uidvalidity):
            self._check_uidvalidity(expected, uidvalidity, mailbox)
            self._move_messages(imap, uids, destination)
        return {"moved": uids, "from": mailbox, "to": destination}

    def _tool_archive(self, **params: Any) -> dict[str, Any]:
        uids = _uids_param(params)
        mailbox = _mailbox_param(params)
        expected = _uidvalidity_param(params)
        imap = self._open_tool_imap()
        try:
            status, data = imap.list()
            _require_ok(status, data, "The server did not list its mailboxes")
            mailboxes = _parse_mailbox_list(data)
            archive = next(
                (
                    box["name"]
                    for wanted in self._archive_attributes
                    for box in mailboxes
                    if wanted.lower() in {a.lower() for a in box["attributes"]}
                ),
                None,
            )
            if archive is None:
                wanted = " or ".join(self._archive_attributes)
                raise ConnectorToolError(
                    f"No mailbox is marked {wanted}. Use {self.connector_id}_move "
                    "with a mailbox from "
                    f"{self.connector_id}_list_mailboxes instead."
                )
            if archive.casefold() == mailbox.casefold():
                raise ConnectorToolError(f"{mailbox!r} is the archive mailbox.")
            uidvalidity = self._select_for_tool(imap, mailbox, readonly=False)
            self._check_uidvalidity(expected, uidvalidity, mailbox)
            self._move_messages(imap, uids, archive)
        finally:
            self._close_imap(imap)
        return {"archived": uids, "from": mailbox, "to": archive}

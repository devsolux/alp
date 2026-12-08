"""Apple Contacts connector — reads directly from the macOS Contacts SQLite database.

No API calls, no OAuth.  The connector opens
``~/Library/Application Support/AddressBook/AddressBook-v22.abcddb``
in read-only mode and yields one :class:`Document` per contact.

Requires **Full Disk Access** granted to the terminal / app in
System Settings → Privacy & Security → Full Disk Access.

Timestamp notes
---------------
The Contacts database stores timestamps as seconds since the Apple epoch
of 2001-01-01 00:00:00 UTC.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from alp.connectors import _apple, _local_access
from alp.connectors._stubs import BaseConnector, Document, SyncStatus, to_utc
from alp.core.registry import ConnectorRegistry

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_ADDRESSBOOK_DIR = Path.home() / "Library" / "Application Support" / "AddressBook"

_DEFAULT_DB_PATH = _ADDRESSBOOK_DIR / "AddressBook-v22.abcddb"

_DB_FILENAME = "AddressBook-v22.abcddb"

# Apple epoch: 2001-01-01 00:00:00 UTC
_APPLE_EPOCH = datetime(2001, 1, 1, tzinfo=UTC)

# Apple Contacts stores labels in the format _$!<Label>!$_
_LABEL_PREFIX = "_$!<"
_LABEL_SUFFIX = ">!$_"

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _apple_ts_to_datetime(apple_seconds: float) -> datetime:
    """Convert an Apple seconds timestamp to a UTC datetime."""
    return _APPLE_EPOCH + timedelta(seconds=apple_seconds)


def _clean_label(raw: str | None) -> str:
    """Strip Apple's internal label markup (``_$!<Work>!$_`` → ``Work``)."""
    if not raw:
        return ""
    if raw.startswith(_LABEL_PREFIX) and raw.endswith(_LABEL_SUFFIX):
        return raw[len(_LABEL_PREFIX) : -len(_LABEL_SUFFIX)]
    return raw


def _build_name(first: str, middle: str, last: str, org: str) -> str:
    """Build a display name from name components."""
    parts = [p for p in (first, middle, last) if p]
    name = " ".join(parts)
    if not name and org:
        return org
    return name


def _format_address(
    street: str, city: str, state: str, zipcode: str, country: str
) -> str:
    """Format a postal address into a single string."""
    line1 = street or ""
    parts2 = [p for p in (city, state) if p]
    line2 = ", ".join(parts2)
    if zipcode:
        line2 = f"{line2} {zipcode}".strip()
    if country:
        line2 = f"{line2}, {country}".strip(", ")
    lines = [part for part in (line1, line2) if part]
    return "\n".join(lines)


def _contact_meta(
    first: str | None,
    middle: str | None,
    last: str | None,
    org: str | None,
    job_title: str | None,
    department: str | None,
    nickname: str | None,
    birthday_ts: float | None,
) -> dict[str, Any]:
    """Return the metadata of one ZABCDRECORD row (names may be NULL)."""
    first, middle, last, org = first or "", middle or "", last or "", org or ""
    birthday = ""
    if birthday_ts:
        try:
            birthday = _apple_ts_to_datetime(birthday_ts).strftime("%Y-%m-%d")
        except (ValueError, OverflowError):
            pass
    return {
        "name": _build_name(first, middle, last, org),
        "first_name": first,
        "last_name": last,
        "organization": org,
        "job_title": job_title or "",
        "department": department or "",
        "nickname": nickname or "",
        "birthday": birthday,
    }


# ---------------------------------------------------------------------------
# SQL queries
# ---------------------------------------------------------------------------

_CONTACTS_QUERY = """\
SELECT r.Z_PK,
       r.ZFIRSTNAME,
       r.ZMIDDLENAME,
       r.ZLASTNAME,
       r.ZORGANIZATION,
       r.ZJOBTITLE,
       r.ZDEPARTMENT,
       r.ZNICKNAME,
       r.ZBIRTHDAY,
       r.ZCREATIONDATE,
       r.ZMODIFICATIONDATE,
       r.ZUNIQUEID
FROM   ZABCDRECORD r
WHERE  r.ZFIRSTNAME IS NOT NULL
   OR  r.ZLASTNAME IS NOT NULL
   OR  r.ZORGANIZATION IS NOT NULL
ORDER BY r.ZMODIFICATIONDATE ASC
"""

_PHONES_QUERY = """\
SELECT ZFULLNUMBER, ZLABEL FROM ZABCDPHONENUMBER WHERE ZOWNER = ?
ORDER BY ZORDERINGINDEX
"""

_EMAILS_QUERY = """\
SELECT ZADDRESS, ZLABEL FROM ZABCDEMAILADDRESS WHERE ZOWNER = ?
ORDER BY ZORDERINGINDEX
"""

_ADDRESSES_QUERY = """\
SELECT ZSTREET, ZCITY, ZSTATE, ZZIPCODE, ZCOUNTRYNAME, ZLABEL
FROM ZABCDPOSTALADDRESS WHERE ZOWNER = ?
ORDER BY ZORDERINGINDEX
"""

_URLS_QUERY = """\
SELECT ZURL, ZLABEL FROM ZABCDURLADDRESS WHERE ZOWNER = ?
ORDER BY ZORDERINGINDEX
"""

_SOCIAL_QUERY = """\
SELECT ZUSERNAME, ZSERVICENAME, ZLABEL FROM ZABCDSOCIALPROFILE WHERE ZOWNER = ?
ORDER BY ZORDERINGINDEX
"""

_NOTES_QUERY = """\
SELECT ZTEXT FROM ZABCDNOTE WHERE ZCONTACT = ?
"""

_SEARCH_QUERY = """\
SELECT r.Z_PK,
       r.ZFIRSTNAME,
       r.ZMIDDLENAME,
       r.ZLASTNAME,
       r.ZORGANIZATION,
       r.ZJOBTITLE,
       r.ZUNIQUEID
FROM   ZABCDRECORD r
WHERE  r.ZFIRSTNAME LIKE :q ESCAPE '\\' OR r.ZLASTNAME LIKE :q ESCAPE '\\'
   OR  r.ZORGANIZATION LIKE :q ESCAPE '\\' OR r.ZNICKNAME LIKE :q ESCAPE '\\'
   OR  r.ZJOBTITLE LIKE :q ESCAPE '\\'
   OR  (COALESCE(r.ZFIRSTNAME, '') || ' ' || COALESCE(r.ZLASTNAME, ''))
           LIKE :q ESCAPE '\\'
   OR  r.Z_PK IN (SELECT ZOWNER FROM ZABCDEMAILADDRESS
                  WHERE ZADDRESS LIKE :q ESCAPE '\\')
   OR  r.Z_PK IN (SELECT ZOWNER FROM ZABCDPHONENUMBER
                  WHERE ZFULLNUMBER LIKE :q ESCAPE '\\')
LIMIT  :limit
"""

_BY_ID_QUERY = """\
SELECT r.Z_PK,
       r.ZFIRSTNAME,
       r.ZMIDDLENAME,
       r.ZLASTNAME,
       r.ZORGANIZATION,
       r.ZJOBTITLE,
       r.ZDEPARTMENT,
       r.ZNICKNAME,
       r.ZBIRTHDAY,
       r.ZMODIFICATIONDATE
FROM   ZABCDRECORD r
WHERE  r.ZUNIQUEID = ?
"""


def _like_pattern(text: str) -> str:
    escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


# ---------------------------------------------------------------------------
# AppleContactsConnector
# ---------------------------------------------------------------------------


@ConnectorRegistry.register("apple_contacts")
class AppleContactsConnector(BaseConnector):
    """Connector that reads contacts from the macOS Contacts SQLite database.

    Parameters
    ----------
    db_path:
        Path to ``AddressBook-v22.abcddb``.  Defaults to
        ``~/Library/Application Support/AddressBook/AddressBook-v22.abcddb``.
    """

    connector_id = "apple_contacts"
    display_name = "Apple Contacts"
    auth_type = "local"

    def __init__(self, db_path: str = "") -> None:
        self._db_path: Path = Path(db_path) if db_path else _DEFAULT_DB_PATH
        self._items_synced: int = 0
        self._items_total: int = 0
        self._last_sync: datetime | None = None

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _all_db_paths(self) -> list[Path]:
        """Return paths to all AddressBook databases (main + iCloud sources).

        macOS stores the local address book at the top level and synced
        accounts (iCloud, Exchange, etc.) under ``Sources/<UUID>/``. Listing
        ``Sources`` needs Full Disk Access: a refusal raises AppleError.
        """
        paths: list[Path] = []
        # Main database
        if _apple.present(self._db_path):
            paths.append(self._db_path)
        # Source databases (iCloud, Exchange, etc.)
        sources_dir = self._db_path.parent / "Sources"
        try:
            children = sorted(sources_dir.iterdir())
        except (FileNotFoundError, NotADirectoryError):
            children = []
        except OSError:
            raise _apple.AppleError(
                _apple.full_disk_access_message("Contacts")
            ) from None
        for child in children:
            candidate = child / _DB_FILENAME
            if _apple.present(candidate):
                paths.append(candidate)
        return paths

    @staticmethod
    def _open_db(path: Path) -> sqlite3.Connection:
        """Open a Contacts database read-only, or raise AppleError."""
        return _apple.open_readonly(path, app="Contacts")

    def _open_all(self) -> list[sqlite3.Connection]:
        """Open every AddressBook database; raise when none can be read."""
        connections: list[sqlite3.Connection] = []
        first_error: _apple.AppleError | None = None
        paths = self._all_db_paths()
        if not paths:
            raise _apple.AppleError(
                "The Contacts data was not found. Open Contacts on this Mac once, "
                "then try again."
            )
        for path in paths:
            try:
                connections.append(self._open_db(path))
            except _apple.AppleError as exc:
                first_error = first_error or exc
        if not connections and first_error is not None:
            raise first_error
        return connections

    def _build_content(
        self, conn: sqlite3.Connection, pk: int, meta: dict[str, Any]
    ) -> str:
        """Build a human-readable text block for one contact."""
        lines: list[str] = []

        name = meta.get("name", "")
        if name:
            lines.append(name)

        org = meta.get("organization", "")
        title = meta.get("job_title", "")
        dept = meta.get("department", "")
        if org or title:
            org_parts = [p for p in (title, dept, org) if p]
            lines.append(" — ".join(org_parts))

        nickname = meta.get("nickname", "")
        if nickname:
            lines.append(f"Nickname: {nickname}")

        birthday = meta.get("birthday", "")
        if birthday:
            lines.append(f"Birthday: {birthday}")

        # Phone numbers
        phones = conn.execute(_PHONES_QUERY, (pk,)).fetchall()
        for number, label in phones:
            if number:
                lbl = _clean_label(label)
                prefix = f"{lbl}: " if lbl else ""
                lines.append(f"Phone {prefix}{number}")

        # Email addresses
        emails = conn.execute(_EMAILS_QUERY, (pk,)).fetchall()
        for addr, label in emails:
            if addr:
                lbl = _clean_label(label)
                prefix = f"{lbl}: " if lbl else ""
                lines.append(f"Email {prefix}{addr}")

        # Postal addresses
        addresses = conn.execute(_ADDRESSES_QUERY, (pk,)).fetchall()
        for street, city, state, zipcode, country, label in addresses:
            formatted = _format_address(
                street or "",
                city or "",
                state or "",
                zipcode or "",
                country or "",
            )
            if formatted:
                lbl = _clean_label(label)
                prefix = f"{lbl}: " if lbl else ""
                lines.append(f"Address {prefix}{formatted}")

        # URLs
        urls = conn.execute(_URLS_QUERY, (pk,)).fetchall()
        for url, label in urls:
            if url:
                lbl = _clean_label(label)
                prefix = f"{lbl}: " if lbl else ""
                lines.append(f"URL {prefix}{url}")

        # Social profiles
        socials = conn.execute(_SOCIAL_QUERY, (pk,)).fetchall()
        for username, service, label in socials:
            if username:
                svc = service or _clean_label(label) or ""
                lines.append(f"Social {svc}: {username}")

        # Notes
        notes = conn.execute(_NOTES_QUERY, (pk,)).fetchall()
        for (text,) in notes:
            if text:
                lines.append(f"Notes: {text}")

        return "\n".join(lines)

    # ------------------------------------------------------------------
    # BaseConnector interface
    # ------------------------------------------------------------------

    def is_connected(self) -> bool:
        """True once the user connected Contacts and a database exists."""
        if not _local_access.granted(self.connector_id):
            return False
        if _apple.present(self._db_path):
            return True
        try:
            return bool(self._all_db_paths())
        except _apple.AppleError:
            return False

    def disconnect(self) -> None:
        """Forget the opt-in; macOS keeps Full Disk Access."""
        _local_access.revoke(self.connector_id)

    def local_setup_problem(self) -> str | None:
        if not _apple.is_macos():
            return _apple.macos_only(self.display_name)
        try:
            for conn in self._open_all():
                conn.close()
        except _apple.AppleError as exc:
            return str(exc)
        return None

    def sync(
        self,
        *,
        since: datetime | None = None,
        cursor: str | None = None,  # noqa: ARG002
    ) -> Iterator[Document]:
        """Read contacts from AddressBook and yield one :class:`Document` each.

        Parameters
        ----------
        since:
            If provided, skip contacts whose modification time is before
            this datetime.
        cursor:
            Not used for this local connector (included for API
            compatibility).

        Yields
        ------
        Document
            One document per contact with all fields as structured text.
        """
        connections = self._open_all()
        since_utc = to_utc(since) if since is not None else None

        seen_ids: set[str] = set()
        synced = 0
        total = 0

        try:
            for conn in connections:
                rows = conn.execute(_CONTACTS_QUERY).fetchall()
                total += len(rows)
                self._items_total = total

                for row in rows:
                    pk: int = row[0]
                    creation_ts: float = row[9] or 0.0
                    mod_ts: float = row[10] or 0.0
                    unique_id: str = row[11] or str(pk)

                    # Deduplicate across sources
                    if unique_id in seen_ids:
                        continue
                    seen_ids.add(unique_id)

                    timestamp = (
                        _apple_ts_to_datetime(mod_ts)
                        if mod_ts
                        else _apple_ts_to_datetime(creation_ts)
                    )

                    if since_utc is not None and timestamp < since_utc:
                        continue

                    meta = _contact_meta(*row[1:9])
                    name = meta["name"]
                    content = self._build_content(conn, pk, meta)

                    doc = Document(
                        doc_id=f"apple_contacts:{unique_id}",
                        source="apple_contacts",
                        doc_type="contact",
                        content=content,
                        title=name,
                        author=name,
                        timestamp=timestamp,
                        metadata=meta,
                    )
                    synced += 1
                    yield doc
        finally:
            for conn in connections:
                conn.close()

        self._items_synced = synced
        self._last_sync = datetime.now(tz=UTC)

    def sync_status(self) -> SyncStatus:
        """Return sync progress from the most recent :meth:`sync` call."""
        return SyncStatus(
            state="idle",
            items_synced=self._items_synced,
            items_total=self._items_total,
            last_sync=self._last_sync,
        )

    # ------------------------------------------------------------------
    # Agent tools
    # ------------------------------------------------------------------

    def agent_tools(self) -> list[Any]:
        tool = _apple.connector_tool
        schema = _apple.schema
        return [
            tool(
                self,
                "apple_contacts_search",
                "Search Apple Contacts by name, organization, job title, email "
                "address or phone number.",
                self._tool_search,
                schema(
                    {
                        "query": {"type": "string", "description": "What to look for."},
                        "max_results": {
                            "type": "integer",
                            "description": "Maximum results (default 20, at most 100).",
                        },
                    },
                    ("query",),
                ),
            ),
            tool(
                self,
                "apple_contacts_get",
                "Get every detail of one contact (phones, emails, addresses, "
                "notes) by the id apple_contacts_search returned.",
                self._tool_get,
                schema(
                    {"contact_id": {"type": "string", "description": "Contact id."}},
                    ("contact_id",),
                ),
            ),
        ]

    @staticmethod
    def _values(conn: sqlite3.Connection, query: str, pk: int) -> list[str]:
        return [row[0] for row in conn.execute(query, (pk,)).fetchall() if row[0]]

    def _tool_search(self, **params: Any) -> Any:
        at = _apple.agent_tools_module()
        query = at.require_str(params, "query", max_len=200)
        limit = at.bounded_int(params, "max_results", default=20, low=1, high=100)
        results: list[dict[str, Any]] = []
        seen: set[str] = set()
        connections = self._open_all()
        try:
            for conn in connections:
                rows = conn.execute(
                    _SEARCH_QUERY, {"q": _like_pattern(query), "limit": limit}
                ).fetchall()
                for pk, first, middle, last, org, job_title, unique_id in rows:
                    contact_id = unique_id or str(pk)
                    if contact_id in seen:
                        continue
                    seen.add(contact_id)
                    results.append(
                        {
                            "contact_id": contact_id,
                            "name": _build_name(
                                first or "", middle or "", last or "", org or ""
                            ),
                            "organization": org or "",
                            "job_title": job_title or "",
                            "emails": self._values(conn, _EMAILS_QUERY, pk),
                            "phones": self._values(conn, _PHONES_QUERY, pk),
                        }
                    )
                    if len(results) >= limit:
                        return {"contacts": results}
        finally:
            for conn in connections:
                conn.close()
        return {"contacts": results}

    def _tool_get(self, **params: Any) -> Any:
        at = _apple.agent_tools_module()
        contact_id = at.require_str(params, "contact_id", max_len=200)
        connections = self._open_all()
        try:
            for conn in connections:
                row = conn.execute(_BY_ID_QUERY, (contact_id,)).fetchone()
                if row is None:
                    continue
                meta = _contact_meta(*row[1:9])
                modified = _apple_ts_to_datetime(row[9]) if row[9] else None
                return {
                    "contact_id": contact_id,
                    "name": meta["name"],
                    "modified": _apple.local_iso(modified),
                    "details": self._build_content(conn, row[0], meta),
                }
        finally:
            for conn in connections:
                conn.close()
        raise _apple.tool_error("No contact has that id. Use apple_contacts_search.")

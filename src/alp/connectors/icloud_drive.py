"""iCloud Drive connector: text-bearing files in the local iCloud Drive folder.

iCloud Drive lives at ``~/Library/Mobile Documents/com~apple~CloudDocs``.
With "Optimize Mac Storage", files that are not downloaded stay in the folder
as APFS *dataless* files (``st_flags & SF_DATALESS``); opening one makes macOS
download it. Older systems left ``.<name>.icloud`` stubs instead. The sync and
the tools skip both, so ALP never triggers a download.

The sync indexes ``.txt``, ``.md``, ``.markdown``, ``.csv``, ``.pdf`` (needs
the ``memory-pdf`` extra) and ``.docx`` files with the readers ``alp memory
index`` and the upload page use (:func:`alp.tools.storage.ingest.read_document`).
It skips hidden entries, package folders (``.pages``, ``.epub``, ``.app`` and
the like), symbolic links and files over 20 MB.

Agent tools list a folder, find files by name, read a file and write a text
file. Every path is relative to the iCloud Drive folder and must stay inside
it after symbolic links are resolved.
"""

from __future__ import annotations

import logging
import os
import stat
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any

from alp.connectors import _apple, _local_access
from alp.connectors._read_items import file_version, items_cursor, read_items
from alp.connectors._stubs import BaseConnector, Document, SyncStatus, to_utc
from alp.core.registry import ConnectorRegistry

logger = logging.getLogger(__name__)

_DEFAULT_ROOT = Path.home() / "Library" / "Mobile Documents" / "com~apple~CloudDocs"

_INDEX_EXTENSIONS = frozenset({".txt", ".md", ".markdown", ".csv", ".pdf", ".docx"})
_READ_EXTENSIONS = _INDEX_EXTENSIONS | {".tsv", ".json", ".log", ".yaml", ".yml"}
_WRITE_EXTENSIONS = frozenset({".txt", ".md", ".markdown", ".csv"})
# Folders macOS shows as one file. Their insides are app data, not documents.
_PACKAGE_SUFFIXES = frozenset(
    {
        ".app",
        ".band",
        ".bundle",
        ".epub",
        ".fcpbundle",
        ".framework",
        ".imovielibrary",
        ".key",
        ".logicx",
        ".musiclibrary",
        ".numbers",
        ".pages",
        ".photoslibrary",
        ".playground",
        ".plugin",
        ".rtfd",
        ".scptd",
        ".sparsebundle",
        ".textbundle",
        ".xcodeproj",
        ".xcworkspace",
    }
)
_SF_DATALESS = getattr(stat, "SF_DATALESS", 0x40000000)

_MAX_FILE_BYTES = 20 * 1024 * 1024
_MAX_WRITE_CHARS = 1_000_000
_READ_PAGE_CHARS = 15_000
_LIST_LIMIT = 500
_SEARCH_SCAN_LIMIT = 50_000


def _is_dataless(info: os.stat_result) -> bool:
    """True for a file iCloud has not downloaded (reading it would)."""
    return bool(getattr(info, "st_flags", 0) & _SF_DATALESS)


def _is_package(name: str) -> bool:
    return PurePosixPath(name).suffix.lower() in _PACKAGE_SUFFIXES


def _hidden(name: str) -> bool:
    # Covers ``.<name>.icloud`` stubs, .DS_Store and other hidden entries.
    return name.startswith(".") or name.endswith(".icloud")


@ConnectorRegistry.register("icloud_drive")
class ICloudDriveConnector(BaseConnector):
    """Index and work with files in iCloud Drive (macOS)."""

    connector_id = "icloud_drive"
    display_name = "iCloud Drive"
    auth_type = "local"
    cursor_expires = False

    def __init__(self, root: str = "") -> None:
        self._root = Path(root) if root else _DEFAULT_ROOT
        self._status = SyncStatus()

    # ------------------------------------------------------------------
    # BaseConnector interface
    # ------------------------------------------------------------------

    def is_connected(self) -> bool:
        """True once the user connected iCloud Drive and its folder exists."""
        if not _local_access.granted(self.connector_id):
            return False
        try:
            return self._root.is_dir()
        except OSError:
            return False

    def disconnect(self) -> None:
        """Forget the opt-in; ALP stores no credential for iCloud Drive."""
        _local_access.revoke(self.connector_id)

    def local_setup_problem(self) -> str | None:
        if not _apple.is_macos():
            return _apple.macos_only(self.display_name)
        try:
            self._real_root()
        except _apple.AppleError as exc:
            return str(exc)
        return None

    def _real_root(self) -> Path:
        try:
            root = self._root.resolve(strict=True)
            os.scandir(root).close()
        except FileNotFoundError:
            raise _apple.AppleError(
                "iCloud Drive was not found on this Mac. Turn on iCloud Drive in "
                "System Settings > Apple Account > iCloud."
            ) from None
        except OSError:
            raise _apple.AppleError(
                "ALP cannot read iCloud Drive. Allow the app that runs ALP to "
                "access iCloud Drive (System Settings > Privacy & Security > "
                "Files and Folders, or Full Disk Access), then try again."
            ) from None
        return root

    def _walk(self, start: Path) -> Iterator[tuple[Path, os.stat_result]]:
        """Yield ``(path, lstat)`` for every visible regular file under *start*."""

        def skip_unreadable(error: OSError) -> None:
            logger.debug("iCloud Drive: skipped an unreadable folder: %s", error)

        for folder, dirs, files in os.walk(start, onerror=skip_unreadable):
            kept: list[str] = []
            for name in dirs:
                if _hidden(name) or _is_package(name):
                    continue
                try:
                    info = os.lstat(os.path.join(folder, name))
                except OSError:
                    continue
                if stat.S_ISDIR(info.st_mode) and not _is_dataless(info):
                    kept.append(name)
            dirs[:] = sorted(kept)
            for name in sorted(files):
                if _hidden(name):
                    continue
                path = Path(folder) / name
                try:
                    info = os.lstat(path)
                except OSError:
                    continue
                if stat.S_ISREG(info.st_mode):
                    yield path, info

    def sync(
        self,
        *,
        since: datetime | None = None,
        cursor: str | None = None,
    ) -> Iterator[Document]:
        """Yield one ``document`` per downloaded text-bearing file.

        *cursor* lists the files earlier syncs read: every file that is new,
        changed or only now downloaded is read, however old its modification
        time is. Without one, *since* skips files modified before it. Raises
        :class:`~alp.connectors._apple.AppleError` when the iCloud Drive
        folder is missing or unreadable.
        """
        from alp.tools.storage.ingest import read_document

        self._status = SyncStatus(state="syncing")
        try:
            root = self._real_root()
        except Exception as exc:
            self._status.state = "error"
            self._status.error = str(exc)
            raise
        read = read_items(cursor)
        since_utc = to_utc(since) if since is not None else None
        synced = total = not_downloaded = 0
        pdf_reader_missing = False
        for path, info in self._walk(root):
            suffix = path.suffix.lower()
            if suffix not in _INDEX_EXTENSIONS:
                continue
            total += 1
            if _is_dataless(info):
                not_downloaded += 1
                continue
            if info.st_size > _MAX_FILE_BYTES:
                continue
            modified = datetime.fromtimestamp(info.st_mtime, tz=UTC)
            relative = path.relative_to(root).as_posix()
            version = file_version(info)
            if cursor is not None:
                if read.get(relative) == version:
                    continue
            elif since_utc is not None and modified < since_utc:
                continue
            try:
                text, _meta = read_document(path)
            except ImportError:
                pdf_reader_missing = True
                continue
            except Exception:
                logger.warning(
                    "iCloud Drive: could not read a %s file; skipped", suffix
                )
                continue
            if not text.strip():
                read[relative] = version
                continue
            folder = path.parent.relative_to(root).as_posix()
            synced += 1
            self._status.items_synced = synced
            yield Document(
                doc_id=f"icloud_drive:{relative}",
                source="icloud_drive",
                doc_type="document",
                content=text,
                title=path.stem,
                timestamp=modified,
                url=path.as_uri(),
                metadata={
                    "path": relative,
                    "folder": "" if folder == "." else folder,
                    "extension": suffix,
                    "size_bytes": info.st_size,
                },
                source_id=relative,
            )
            read[relative] = version
        self._last_cursor = items_cursor(read)
        if pdf_reader_missing:
            logger.info(
                "iCloud Drive: PDFs were skipped; install the memory-pdf extra to "
                "index them"
            )
        if not_downloaded:
            logger.info(
                "iCloud Drive: %d file(s) are not downloaded on this Mac; skipped",
                not_downloaded,
            )
        self._status.items_total = total
        self._status.state = "idle"
        self._status.error = None
        self._status.last_sync = datetime.now(UTC)

    def sync_status(self) -> SyncStatus:
        return replace(self._status, cursor=self._last_cursor)

    # ------------------------------------------------------------------
    # Paths for the tools
    # ------------------------------------------------------------------

    def _resolve(self, raw: str | None) -> tuple[Path, Path]:
        """Return ``(root, target)`` for the tool path *raw*.

        *raw* is relative to iCloud Drive (a leading ``/`` is ignored). The
        target, with symbolic links resolved, must be the root or inside it.
        """
        text = (raw or "").strip()
        if "\x00" in text:
            raise _apple.tool_error("The path contains an invalid character.")
        relative = PurePosixPath(text.lstrip("/"))
        if ".." in relative.parts:
            raise _apple.tool_error("The path must not contain '..'.")
        root = self._real_root()
        target = (root / relative).resolve(strict=False)
        if target != root and root not in target.parents:
            raise _apple.tool_error("The path leads outside iCloud Drive.")
        return root, target

    @staticmethod
    def _entry(path: Path, root: Path, info: os.stat_result) -> dict[str, Any]:
        is_dir = stat.S_ISDIR(info.st_mode)
        entry: dict[str, Any] = {
            "name": path.name,
            "path": path.relative_to(root).as_posix(),
            "type": (
                ("package" if _is_package(path.name) else "folder")
                if is_dir
                else "file"
            ),
            "modified": _apple.local_iso(datetime.fromtimestamp(info.st_mtime, tz=UTC)),
        }
        if not is_dir:
            entry["size_bytes"] = info.st_size
            entry["downloaded"] = not _is_dataless(info)
        return entry

    # ------------------------------------------------------------------
    # Agent tools
    # ------------------------------------------------------------------

    def agent_tools(self) -> list[Any]:
        tool = _apple.connector_tool
        schema = _apple.schema
        path_doc = "Path relative to iCloud Drive, e.g. 'Documents/plan.md'."
        return [
            tool(
                self,
                "icloud_drive_list_folder",
                "List the files and folders in an iCloud Drive folder.",
                self._tool_list,
                schema(
                    {
                        "path": {
                            "type": "string",
                            "description": "Folder relative to iCloud Drive "
                            "(default: the top level).",
                        }
                    }
                ),
            ),
            tool(
                self,
                "icloud_drive_search",
                "Find files and folders in iCloud Drive whose name contains a "
                "text. Use connectors_search to search inside files.",
                self._tool_search,
                schema(
                    {
                        "query": {"type": "string", "description": "Part of a name."},
                        "path": {
                            "type": "string",
                            "description": "Only below this folder.",
                        },
                        "limit": {
                            "type": "integer",
                            "description": "Maximum results (default 50, at most 200).",
                        },
                    },
                    ("query",),
                ),
            ),
            tool(
                self,
                "icloud_drive_read_file",
                "Read the text of a downloaded file in iCloud Drive (.txt, .md, "
                ".csv, .pdf, .docx, .json and similar), in pages.",
                self._tool_read,
                schema(
                    {
                        "path": {"type": "string", "description": path_doc},
                        "offset": {
                            "type": "integer",
                            "description": "Character offset to read from "
                            "(the next_offset of the previous page).",
                        },
                    },
                    ("path",),
                ),
            ),
            tool(
                self,
                "icloud_drive_write_file",
                "Write a text file (.txt, .md, .markdown, .csv) in iCloud Drive. "
                "Missing folders are created. An existing file is replaced only "
                "with overwrite=true.",
                self._tool_write,
                schema(
                    {
                        "path": {"type": "string", "description": path_doc},
                        "content": {"type": "string", "description": "UTF-8 text."},
                        "overwrite": {
                            "type": "boolean",
                            "description": "Replace an existing file (default false).",
                        },
                    },
                    ("path", "content"),
                ),
                writes=True,
            ),
        ]

    def _tool_list(self, **params: Any) -> Any:
        at = _apple.agent_tools_module()
        root, folder = self._resolve(at.optional_str(params, "path", max_len=4096))
        if not folder.is_dir() or _is_package(folder.name):
            raise _apple.tool_error("That path is not a folder in iCloud Drive.")
        entries: list[dict[str, Any]] = []
        with os.scandir(folder) as scan:
            items = sorted(
                (item for item in scan if not _hidden(item.name)),
                key=lambda item: item.name.casefold(),
            )
        for item in items[:_LIST_LIMIT]:
            try:
                info = item.stat(follow_symlinks=False)
            except OSError:
                continue
            if stat.S_ISLNK(info.st_mode):
                continue
            entries.append(self._entry(Path(item.path), root, info))
        relative = folder.relative_to(root).as_posix()
        return {
            "folder": "" if relative == "." else relative,
            "entries": entries,
            "truncated": len(items) > _LIST_LIMIT,
        }

    def _tool_search(self, **params: Any) -> Any:
        at = _apple.agent_tools_module()
        needle = at.require_str(params, "query", max_len=500).casefold()
        limit = at.bounded_int(params, "limit", default=50, low=1, high=200)
        root, start = self._resolve(at.optional_str(params, "path", max_len=4096))
        if not start.is_dir():
            raise _apple.tool_error("'path' is not a folder in iCloud Drive.")
        matches: list[dict[str, Any]] = []
        scanned = 0
        for folder, dirs, files in os.walk(start):
            descend: list[str] = []
            for name in [*sorted(dirs), *sorted(files)]:
                if _hidden(name):
                    continue
                scanned += 1
                path = Path(folder) / name
                try:
                    info = os.lstat(path)
                except OSError:
                    continue
                if stat.S_ISLNK(info.st_mode):
                    continue
                is_dir = stat.S_ISDIR(info.st_mode)
                # A package's insides are app data, and listing a folder that
                # is not downloaded would download it: list both, enter neither.
                if is_dir and not _is_package(name) and not _is_dataless(info):
                    descend.append(name)
                if needle in name.casefold():
                    matches.append(self._entry(path, root, info))
                    if len(matches) >= limit:
                        return {"matches": matches, "complete": False}
            dirs[:] = descend
            if scanned >= _SEARCH_SCAN_LIMIT:
                return {"matches": matches, "complete": False}
        return {"matches": matches, "complete": True}

    def _tool_read(self, **params: Any) -> Any:
        from alp.tools.storage.ingest import read_document

        at = _apple.agent_tools_module()
        root, path = self._resolve(at.require_str(params, "path", max_len=4096))
        offset = at.bounded_int(params, "offset", default=0, low=0, high=10**9)
        try:
            info = os.stat(path)
        except OSError:
            raise _apple.tool_error("No file at that path in iCloud Drive.") from None
        if not stat.S_ISREG(info.st_mode):
            raise _apple.tool_error("That path is not a file.")
        if path.suffix.lower() not in _READ_EXTENSIONS:
            raise _apple.tool_error(
                f"ALP reads only {', '.join(sorted(_READ_EXTENSIONS))} files."
            )
        if _is_dataless(info):
            raise _apple.tool_error(
                "The file is in iCloud but not downloaded on this Mac. Download it "
                "in Finder (Download Now), then read it again."
            )
        if info.st_size > _MAX_FILE_BYTES:
            raise _apple.tool_error("The file is larger than 20 MB.")
        try:
            text, _meta = read_document(path)
        except ImportError:
            raise _apple.tool_error(
                "Reading PDFs needs the memory-pdf extra (pdfplumber)."
            ) from None
        except Exception:
            raise _apple.tool_error("The file could not be read as text.") from None
        page = text[offset : offset + _READ_PAGE_CHARS]
        end = offset + len(page)
        return {
            "path": path.relative_to(root).as_posix(),
            "total_chars": len(text),
            "offset": offset,
            "next_offset": end if end < len(text) else None,
            "text": page,
        }

    def _tool_write(self, **params: Any) -> Any:
        at = _apple.agent_tools_module()
        root, target = self._resolve(at.require_str(params, "path", max_len=4096))
        content = params.get("content")
        if not isinstance(content, str) or len(content) > _MAX_WRITE_CHARS:
            raise _apple.tool_error(
                f"'content' must be text of at most {_MAX_WRITE_CHARS} characters."
            )
        overwrite = at.optional_bool(params, "overwrite", default=False)
        if target == root or any(
            _hidden(part) for part in target.relative_to(root).parts
        ):
            raise _apple.tool_error("Name a visible file inside iCloud Drive.")
        if target.suffix.lower() not in _WRITE_EXTENSIONS:
            raise _apple.tool_error(
                f"ALP writes only {', '.join(sorted(_WRITE_EXTENSIONS))} files."
            )
        if any(_is_package(part) for part in target.relative_to(root).parts[:-1]):
            raise _apple.tool_error("ALP does not write inside packages.")
        existed = False
        try:
            info = os.lstat(target)
            existed = True
        except FileNotFoundError:
            info = None
        if info is not None:
            if not stat.S_ISREG(info.st_mode):
                raise _apple.tool_error("Something other than a file is at that path.")
            if not overwrite:
                raise _apple.tool_error(
                    "A file already exists at that path. Pass overwrite=true to "
                    "replace it."
                )
            if _is_dataless(info):
                raise _apple.tool_error(
                    "The existing file is not downloaded on this Mac; ALP does not "
                    "replace it."
                )
        target.parent.mkdir(parents=True, exist_ok=True)
        parent = target.parent.resolve(strict=True)
        if parent != root and root not in parent.parents:
            raise _apple.tool_error("The path leads outside iCloud Drive.")
        flags = os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW
        flags |= os.O_TRUNC if overwrite else os.O_EXCL
        data = content.encode("utf-8")
        try:
            descriptor = os.open(parent / target.name, flags, 0o644)
        except FileExistsError:
            raise _apple.tool_error(
                "A file already exists at that path. Pass overwrite=true to replace it."
            ) from None
        except OSError as exc:
            raise _apple.tool_error(
                f"The file could not be written ({exc.strerror})."
            ) from None
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
        return {
            "path": target.relative_to(root).as_posix(),
            "bytes": len(data),
            "replaced": existed,
        }

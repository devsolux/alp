"""Obsidian / Markdown vault connector.

Reads ``.md``, ``.markdown``, and ``.txt`` files from a local vault directory,
parses optional YAML frontmatter, and yields :class:`Document` objects that
can be ingested by the knowledge pipeline. Its agent tools search, read,
create and append to notes; every path they take must stay inside the vault.
"""

from __future__ import annotations

import os
from collections.abc import Iterator, Mapping
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

from alp.connectors._folder_settings import (
    folder_settings_path,
    forget_folder,
    load_folder,
    save_folder,
    validate_folder,
)
from alp.connectors._read_items import file_version, items_cursor, read_items
from alp.connectors._stubs import BaseConnector, Document, SyncStatus, to_utc
from alp.connectors.agent_tools import (
    ConnectorTool,
    ConnectorToolError,
    bounded_int,
    optional_bool,
    optional_str,
    require_str,
)
from alp.core.registry import ConnectorRegistry

if TYPE_CHECKING:
    from alp.tools._stubs import BaseTool

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_TEXT_EXTENSIONS = {".md", ".markdown", ".txt"}

_SKIP_DIRS = {
    ".obsidian",
    ".git",
    ".trash",
    "__pycache__",
    "node_modules",
    ".venv",
}

# Agent tool limits: files larger than this are matched by name only and are
# not read; a search stops after this many files; a write takes at most this
# many characters.
_MAX_NOTE_BYTES = 2 * 1024 * 1024
_MAX_SCAN_FILES = 20_000
_MAX_WRITE_CHARS = 200_000
# O_NOFOLLOW where the platform has it: a note that became a symlink after
# the path check is not written through.
_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)

# ---------------------------------------------------------------------------
# Frontmatter parser (no PyYAML dependency)
# ---------------------------------------------------------------------------


def _parse_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    """Extract YAML frontmatter and return ``(metadata, body)``.

    Frontmatter is the block between two ``---`` lines at the very start of
    the file.  Only simple ``key: value`` and ``key: [a, b, c]`` syntax is
    handled — no nested YAML.
    """
    if not text.startswith("---"):
        return {}, text

    # Find the closing --- marker
    rest = text[3:]
    # Accept both \n--- and \r\n---
    end_marker = "\n---"
    end_idx = rest.find(end_marker)
    if end_idx == -1:
        return {}, text

    raw_fm = rest[:end_idx]
    # Body starts after the closing ---
    body_start = end_idx + len(end_marker)
    # Consume an optional trailing newline after the closing ---
    if body_start < len(rest) and rest[body_start] == "\n":
        body_start += 1
    body = rest[body_start:]

    metadata: dict[str, Any] = {}
    for line in raw_fm.splitlines():
        line = line.strip()
        if not line or ":" not in line:
            continue
        key, _, raw_value = line.partition(":")
        key = key.strip()
        raw_value = raw_value.strip()
        if not key:
            continue

        # List syntax:  [a, b, c]
        if raw_value.startswith("[") and raw_value.endswith("]"):
            inner = raw_value[1:-1]
            items = [v.strip().strip("'\"") for v in inner.split(",") if v.strip()]
            metadata[key] = items
        else:
            # Strip optional surrounding quotes
            metadata[key] = raw_value.strip("'\"")

    return metadata, body


# ---------------------------------------------------------------------------
# Vault walking and paths
# ---------------------------------------------------------------------------


def _iter_text_files(root: Path) -> Iterator[Path]:
    """The text files below *root*, skipping hidden and known-junk folders."""
    for dirpath, dirs, files in os.walk(root):
        # Prune hidden and known-junk directories in-place so os.walk
        # does not descend into them.
        dirs[:] = sorted(
            d for d in dirs if d not in _SKIP_DIRS and not d.startswith(".")
        )
        for filename in sorted(files):
            fpath = Path(dirpath) / filename
            if fpath.suffix.lower() in _TEXT_EXTENSIONS:
                yield fpath


def _utf8(name: Path | str) -> str:
    """*name* as text UTF-8 can hold.

    A Linux file name is bytes. Python keeps those that aren't UTF-8 as lone
    surrogates; written as ``\\udcfc`` they keep two such names apart.
    """
    return str(name).encode("utf-8", "backslashreplace").decode("utf-8")


def _hidden(parts: tuple[str, ...]) -> bool:
    return any(p.startswith(".") or p in _SKIP_DIRS for p in parts)


def _vault_relative(raw: str, key: str) -> PurePosixPath:
    """A tool's path argument as a clean path relative to the vault."""
    text = raw.strip().replace("\\", "/")
    if any(not ch.isprintable() for ch in text):
        raise ConnectorToolError(f"'{key}' contains an invalid character.")
    if text.startswith(("/", "~")) or (len(text) > 1 and text[1] == ":"):
        raise ConnectorToolError(
            f"'{key}' must be relative to the vault, e.g. 'Projects/Plan.md'."
        )
    parts = tuple(p for p in PurePosixPath(text).parts if p not in ("", "."))
    if ".." in parts:
        raise ConnectorToolError(f"'{key}' must not contain '..'.")
    if _hidden(parts):
        raise ConnectorToolError(
            f"'{key}' must not name hidden folders such as .obsidian or .trash."
        )
    return PurePosixPath(*parts) if parts else PurePosixPath()


def _inside(vault: Path, rel: PurePosixPath, key: str) -> Path:
    """Resolve *rel* below *vault*, refusing a symlink that leads elsewhere."""
    resolved = vault.joinpath(*rel.parts).resolve()
    if not resolved.is_relative_to(vault) or _hidden(resolved.relative_to(vault).parts):
        raise ConnectorToolError(f"'{key}' leads outside the vault.")
    return resolved


def _with_note_suffix(rel: PurePosixPath, *, write: bool, key: str) -> PurePosixPath:
    """*rel* with ``.md`` added when it names no text file.

    Reads take any extension the sync indexes; writes only ``.md``.
    """
    if not rel.parts:
        raise ConnectorToolError(f"'{key}' must name a note.")
    suffix = rel.suffix.lower()
    if suffix == ".md":
        return rel
    if suffix in _TEXT_EXTENSIONS:
        if write:
            raise ConnectorToolError(f"'{key}' must be a .md note to write it.")
        return rel
    return rel.with_name(rel.name + ".md")


def _modified(path: Path) -> str:
    return datetime.fromtimestamp(path.stat().st_mtime, tz=UTC).isoformat()


def _snippet(text: str, term: str, width: int = 120) -> str:
    """Whitespace-collapsed text around the first occurrence of *term*."""
    index = text.lower().find(term)
    start = max(0, index - width // 2) if index >= 0 else 0
    piece = " ".join(text[start : start + width + len(term)].split())
    return ("…" if start else "") + piece


# ---------------------------------------------------------------------------
# ObsidianConnector
# ---------------------------------------------------------------------------


@ConnectorRegistry.register("obsidian")
class ObsidianConnector(BaseConnector):
    """Connector that reads a local Obsidian (or plain Markdown) vault.

    Parameters
    ----------
    vault_path:
        Absolute path to the vault root directory.  An empty string loads the
        folder saved by :meth:`set_path`; with none saved the connector is
        "not yet configured" and :meth:`is_connected` returns ``False``.
    settings_path:
        Where :meth:`set_path` saves the folder.  Defaults to
        ``<config dir>/connectors/obsidian.json``.
    """

    connector_id = "obsidian"
    display_name = "Obsidian / Markdown"
    auth_type = "filesystem"
    cursor_expires = False

    def __init__(self, vault_path: str = "", *, settings_path: str = "") -> None:
        self._settings_path = (
            Path(settings_path)
            if settings_path
            else folder_settings_path(self.connector_id)
        )
        self._vault_path = vault_path or load_folder(self._settings_path)
        self._items_synced: int = 0
        self._items_total: int = 0

    def set_path(self, path: str) -> None:
        """Read the vault at *path* from now on, and save it for later runs.

        Raises :class:`ValueError` when *path* is not an existing absolute
        folder or contains ``..``; nothing is saved then.
        """
        vault = validate_folder(path)
        save_folder(self._settings_path, vault)
        self._vault_path = str(vault)

    # ------------------------------------------------------------------
    # BaseConnector interface
    # ------------------------------------------------------------------

    def is_connected(self) -> bool:
        """Return ``True`` if vault_path is set and the directory exists."""
        return bool(self._vault_path) and Path(self._vault_path).is_dir()

    def disconnect(self) -> None:
        """Forget the vault folder, including the saved one."""
        self._vault_path = ""
        forget_folder(self._settings_path)

    def sync(
        self,
        *,
        since: datetime | None = None,
        cursor: str | None = None,
    ) -> Iterator[Document]:
        """Walk the vault and yield one :class:`Document` per text file.

        Parameters
        ----------
        since:
            If provided without a *cursor*, skip files whose mtime is before
            this datetime.
        cursor:
            The files earlier syncs read. Every file that is new or changed
            since then is read, however old its mtime is: sync tools and
            copies keep the time a note was written.
        """
        read = read_items(cursor)
        self._last_cursor = items_cursor(read)
        if not self._vault_path:
            # ``Path("")`` is the working directory: never walk it by accident.
            return
        vault = Path(self._vault_path)
        vault_name = _utf8(vault.name)

        collected_paths = list(_iter_text_files(vault))
        self._items_total = len(collected_paths)
        synced = 0
        since_utc = to_utc(since) if since is not None else None

        for fpath in collected_paths:
            try:
                # A file removed or made unreadable since the walk is skipped.
                info = fpath.stat()
                mtime = datetime.fromtimestamp(info.st_mtime, tz=UTC)
                version = file_version(info)
                rel_path = _utf8(fpath.relative_to(vault))
                if cursor is not None:
                    if read.get(rel_path) == version:
                        continue
                elif since_utc is not None and mtime < since_utc:
                    continue
                text = fpath.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue

            metadata, _body = _parse_frontmatter(text)

            title = metadata.get("title") or _utf8(fpath.stem)
            url = f"obsidian://open?vault={quote(vault_name)}&file={quote(rel_path)}"

            doc = Document(
                doc_id=f"obsidian:{rel_path}",
                source="obsidian",
                doc_type="note",
                content=text,
                title=str(title),
                timestamp=mtime,
                url=url,
                metadata={k: v for k, v in metadata.items() if k != "title"},
            )
            synced += 1
            yield doc
            read[rel_path] = version

        self._last_cursor = items_cursor(read)
        self._items_synced = synced

    def sync_status(self) -> SyncStatus:
        """Return sync progress from the most recent :meth:`sync` call."""
        return SyncStatus(
            state="idle",
            items_synced=self._items_synced,
            items_total=self._items_total,
            cursor=self._last_cursor,
        )

    # ------------------------------------------------------------------
    # Agent tools
    # ------------------------------------------------------------------

    def _vault(self) -> Path:
        if not self._vault_path:
            raise ConnectorToolError("No Obsidian vault folder is configured.")
        try:
            vault = Path(self._vault_path).resolve(strict=True)
        except OSError:
            raise ConnectorToolError(
                f"The vault folder {self._vault_path} is missing."
            ) from None
        if not vault.is_dir():
            raise ConnectorToolError(f"The vault {self._vault_path} is not a folder.")
        return vault

    def _folder_arg(self, vault: Path, params: Mapping[str, Any]) -> Path:
        raw = optional_str(params, "folder", max_len=1000)
        if not raw:
            return vault
        folder = _inside(vault, _vault_relative(raw, "folder"), "folder")
        if not folder.is_dir():
            raise ConnectorToolError(f"No folder {raw!r} in the vault.")
        return folder

    def _note_arg(
        self, vault: Path, params: Mapping[str, Any], *, write: bool
    ) -> tuple[Path, str]:
        rel = _with_note_suffix(
            _vault_relative(require_str(params, "path", max_len=1000), "path"),
            write=write,
            key="path",
        )
        return _inside(vault, rel, "path"), rel.as_posix()

    def _tool_search(self, **params: Any) -> dict[str, Any]:
        vault = self._vault()
        query = require_str(params, "query", max_len=200)
        terms = [t.lower() for t in query.split()]
        limit = bounded_int(params, "limit", default=10, low=1, high=50)
        root = self._folder_arg(vault, params)

        hits: list[tuple[int, float, dict[str, Any]]] = []
        truncated = False
        for scanned, fpath in enumerate(_iter_text_files(root), start=1):
            if scanned > _MAX_SCAN_FILES:
                truncated = True
                break
            rel = fpath.relative_to(vault).as_posix()
            name_hit = all(t in rel.lower() for t in terms)
            try:
                stat = fpath.stat()
                text = (
                    fpath.read_text(encoding="utf-8", errors="replace")
                    if stat.st_size <= _MAX_NOTE_BYTES
                    else ""
                )
            except OSError:
                continue
            lowered = text.lower()
            content_hit = bool(text) and all(t in lowered for t in terms)
            if not (name_hit or content_hit):
                continue
            score = (100 if name_hit else 0) + sum(lowered.count(t) for t in terms)
            hit: dict[str, Any] = {
                "path": rel,
                "modified": datetime.fromtimestamp(stat.st_mtime, tz=UTC).isoformat(),
            }
            if content_hit:
                hit["snippet"] = _snippet(text, terms[0])
            hits.append((score, stat.st_mtime, hit))

        hits.sort(key=lambda item: (-item[0], -item[1]))
        result: dict[str, Any] = {"results": [hit for _, _, hit in hits[:limit]]}
        if truncated:
            result["note"] = (
                f"Searched the first {_MAX_SCAN_FILES} files only; narrow it "
                "down with 'folder'."
            )
        return result

    def _tool_list_notes(self, **params: Any) -> dict[str, Any]:
        vault = self._vault()
        root = self._folder_arg(vault, params)
        limit = bounded_int(params, "limit", default=50, low=1, high=500)
        notes: list[tuple[float, str]] = []
        for scanned, fpath in enumerate(_iter_text_files(root), start=1):
            if scanned > _MAX_SCAN_FILES:
                break
            try:
                notes.append(
                    (fpath.stat().st_mtime, fpath.relative_to(vault).as_posix())
                )
            except OSError:
                continue
        notes.sort(key=lambda item: -item[0])
        return {
            "total": len(notes),
            "notes": [
                {
                    "path": rel,
                    "modified": datetime.fromtimestamp(mtime, tz=UTC).isoformat(),
                }
                for mtime, rel in notes[:limit]
            ],
        }

    def _tool_read_note(self, **params: Any) -> str:
        vault = self._vault()
        path, rel = self._note_arg(vault, params, write=False)
        max_chars = bounded_int(
            params, "max_chars", default=15_000, low=500, high=19_000
        )
        if not path.is_file():
            raise ConnectorToolError(f"No note {rel!r} in the vault.")
        try:
            if path.stat().st_size > _MAX_NOTE_BYTES:
                raise ConnectorToolError(
                    f"{rel} is larger than {_MAX_NOTE_BYTES // (1024 * 1024)} MB."
                )
            text = path.read_text(encoding="utf-8", errors="replace")
            modified = _modified(path)
        except OSError as exc:
            raise ConnectorToolError(
                f"Could not read {rel}: {exc.strerror or type(exc).__name__}."
            ) from None
        if len(text) > max_chars:
            text = text[:max_chars] + "\n\n[Truncated: the note is longer.]"
        return f"Path: {rel}\nModified: {modified}\n\n{text}"

    def _tool_create_note(self, **params: Any) -> dict[str, Any]:
        vault = self._vault()
        path, rel = self._note_arg(vault, params, write=True)
        content = params.get("content", "")
        if not isinstance(content, str):
            raise ConnectorToolError("'content' must be a string.")
        if len(content) > _MAX_WRITE_CHARS:
            raise ConnectorToolError(
                f"'content' is longer than {_MAX_WRITE_CHARS} characters."
            )
        overwrite = optional_bool(params, "overwrite", default=False)
        if path.exists() and not path.is_file():
            raise ConnectorToolError(f"{rel} exists and is not a note.")

        parent = path.parent
        try:
            parent.mkdir(parents=True, exist_ok=True)
            # The folders just made must still be inside the vault.
            _inside(vault, PurePosixPath(*parent.relative_to(vault).parts), "path")
            flags = os.O_WRONLY | os.O_CREAT | _O_NOFOLLOW
            flags |= os.O_TRUNC if overwrite else os.O_EXCL
            fd = os.open(path, flags, 0o644)
        except FileExistsError:
            raise ConnectorToolError(
                f"{rel} already exists. Pass overwrite=true to replace it, or "
                "use obsidian_append_note."
            ) from None
        except OSError as exc:
            raise ConnectorToolError(
                f"Could not write {rel}: {exc.strerror or type(exc).__name__}."
            ) from None
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(content)
        return {"created": True, "path": rel, "overwritten": overwrite}

    def _tool_append_note(self, **params: Any) -> dict[str, Any]:
        vault = self._vault()
        path, rel = self._note_arg(vault, params, write=True)
        text = require_str(params, "text", max_len=_MAX_WRITE_CHARS)
        if not path.is_file():
            raise ConnectorToolError(
                f"No note {rel!r} in the vault. Create it with obsidian_create_note."
            )
        try:
            with path.open("rb") as handle:
                handle.seek(0, os.SEEK_END)
                ends_with_newline = True
                if handle.tell():
                    handle.seek(-1, os.SEEK_END)
                    ends_with_newline = handle.read(1) == b"\n"
            fd = os.open(path, os.O_WRONLY | os.O_APPEND | _O_NOFOLLOW)
        except OSError as exc:
            raise ConnectorToolError(
                f"Could not write {rel}: {exc.strerror or type(exc).__name__}."
            ) from None
        addition = ("" if ends_with_newline else "\n") + text
        if not addition.endswith("\n"):
            addition += "\n"
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(addition)
        return {"appended": True, "path": rel, "characters": len(text)}

    def agent_tools(self) -> list[BaseTool]:
        """Live tools over the vault folder: search, list, read and write notes.

        Paths are relative to the vault. A path that leaves the vault (``..``,
        an absolute path or a symlink to elsewhere) or names a hidden folder
        is refused; writes take ``.md`` notes only and never replace one
        unless ``overwrite`` is true.
        """
        path_param = {
            "type": "string",
            "description": "Note path relative to the vault, e.g. 'Projects/Plan.md'.",
        }
        folder_param = {
            "type": "string",
            "description": "Only this folder of the vault (relative path).",
        }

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
                "obsidian_search_notes",
                "Search the vault's notes for words in their path or text "
                "(every word must match). Returns paths and snippets.",
                self._tool_search,
                {
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "description": "Words to find."},
                        "folder": folder_param,
                        "limit": {
                            "type": "integer",
                            "description": "Maximum results (default 10, max 50).",
                        },
                    },
                    "required": ["query"],
                },
            ),
            tool(
                "obsidian_list_notes",
                "List the vault's notes, most recently modified first.",
                self._tool_list_notes,
                {
                    "type": "object",
                    "properties": {
                        "folder": folder_param,
                        "limit": {
                            "type": "integer",
                            "description": "Maximum notes (default 50, max 500).",
                        },
                    },
                },
            ),
            tool(
                "obsidian_read_note",
                "Read a note from the vault.",
                self._tool_read_note,
                {
                    "type": "object",
                    "properties": {
                        "path": path_param,
                        "max_chars": {
                            "type": "integer",
                            "description": "Maximum characters (default 15000).",
                        },
                    },
                    "required": ["path"],
                },
            ),
            tool(
                "obsidian_create_note",
                "Create a .md note in the vault (folders are created as "
                "needed). Refuses an existing note unless overwrite is true.",
                self._tool_create_note,
                {
                    "type": "object",
                    "properties": {
                        "path": path_param,
                        "content": {"type": "string", "description": "Markdown text."},
                        "overwrite": {
                            "type": "boolean",
                            "description": "Replace an existing note (default false).",
                        },
                    },
                    "required": ["path", "content"],
                },
                writes=True,
            ),
            tool(
                "obsidian_append_note",
                "Add text to the end of an existing .md note in the vault.",
                self._tool_append_note,
                {
                    "type": "object",
                    "properties": {
                        "path": path_param,
                        "text": {"type": "string", "description": "Markdown to add."},
                    },
                    "required": ["path", "text"],
                },
                writes=True,
            ),
        ]

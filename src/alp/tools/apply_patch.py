"""Apply-patch tool — apply unified diff patches to files."""

from __future__ import annotations

import os
import re
import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from alp.core.registry import ToolRegistry
from alp.core.types import ToolResult
from alp.tools._paths import resolve_allowed_dirs, write_path_error
from alp.tools._stubs import BaseTool, ToolSpec

# ---------------------------------------------------------------------------
# Hunk / patch parsing helpers
# ---------------------------------------------------------------------------

_HUNK_HEADER_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")

# The header path of the missing side when a patch creates or deletes a file.
_DEV_NULL = "/dev/null"


@dataclass
class _HunkLine:
    """A context (" "), removed ("-") or added ("+") line of a hunk."""

    tag: str
    text: str
    # The line ending as the patch has it; "" when the patch marks the line
    # with "\ No newline at end of file".
    ending: str


@dataclass
class _Hunk:
    """A single hunk from a unified diff."""

    old_start: int
    old_count: int
    new_count: int
    lines: list[_HunkLine] = field(default_factory=list)


@dataclass
class _FilePatch:
    """The part of a patch that changes one file."""

    old_path: str | None
    new_path: str | None
    hunks: list[_Hunk] = field(default_factory=list)

    @property
    def is_creation(self) -> bool:
        return self.old_path == _DEV_NULL

    @property
    def is_deletion(self) -> bool:
        return self.new_path == _DEV_NULL

    @property
    def path(self) -> str | None:
        """The file the headers name, or ``None`` when they name none."""
        return self.old_path if self.is_deletion else self.new_path


def _header_path(line: str) -> str:
    """The path in a ``--- a/...`` or ``+++ b/...`` header."""
    path = line[4:].strip().split("\t")[0].strip()
    # Strip the git-style prefix
    if path.startswith(("a/", "b/")):
        path = path[2:]
    return _DEV_NULL if path in (_DEV_NULL, "dev/null") else path


def _continues_hunk(rest: list[str]) -> bool:
    """Whether the text after a complete hunk looks like more of the hunk.

    Skipping it would apply only part of a patch whose ``@@`` counts are wrong.
    """
    text = [line for line in rest if line.strip()][:2]
    if not text or text[0][0] not in " -+":
        return False
    if text[0].startswith("--- "):
        # The header of the next file
        return len(text) < 2 or not text[1].startswith(("+++ ", "@@"))
    # "-- " starts the signature of ``git format-patch``
    return text[0].rstrip() != "--"


def _parse_hunk(lines: list[str], index: int, number: int) -> tuple[_Hunk, int]:
    """Parse the hunk whose ``@@`` header is ``lines[index]``.

    The counts in the header say where the hunk ends, so a removed ``-- note``
    or an added ``++ x`` is not mistaken for a file header. Returns the hunk
    and the index of the first line after it.
    """
    match = _HUNK_HEADER_RE.match(lines[index])
    if match is None:
        raise ValueError(f"Hunk {number}: invalid header {lines[index]!r}")
    old_start, old_count, _, new_count = (
        1 if group is None else int(group) for group in match.groups()
    )
    hunk = _Hunk(old_start, old_count, new_count)
    index += 1
    old_left, new_left = old_count, new_count
    while index < len(lines):
        line = lines[index]
        if line.startswith("\\") and hunk.lines:
            # "\ No newline at end of file" describes the line before it.
            hunk.lines[-1].ending = ""
            index += 1
            continue
        if not old_left and not new_left:
            break
        # Some diffs omit the leading space of an empty context line.
        tag = " " if line in ("", "\r") else line[0]
        old_left -= tag in " -"
        new_left -= tag in " +"
        if tag not in " -+" or old_left < 0 or new_left < 0:
            break
        text = line[1:].removesuffix("\r")
        ending = "\r\n" if line.endswith("\r") else "\n"
        hunk.lines.append(_HunkLine(tag, text, ending))
        index += 1

    if old_left or new_left or _continues_hunk(lines[index:]):
        raise ValueError(
            f"Hunk {number}: the lines do not match the counts in its header"
            f" (-{old_count} +{new_count})"
        )
    return hunk, index


def _parse_patch(patch_text: str) -> list[_FilePatch]:
    """Parse a unified diff into one :class:`_FilePatch` per file.

    Raises
    ------
    ValueError
        If the patch text contains no hunks, is malformed, or changes a file
        in a way that has no hunks (a rename, a mode change, a binary file).
    """
    # Only "\n" ends a line: ``splitlines`` would also split on form feeds,
    # U+2028 and other characters that are part of the text.
    lines = patch_text.removesuffix("\n").split("\n")
    files: list[_FilePatch] = []
    old_path: str | None = None
    # The last file header, until a hunk follows it.
    pending: str | None = None
    hunk_count = 0
    index = 0

    while index < len(lines):
        line = lines[index]
        if line.startswith("@@"):
            if not files or old_path is not None:
                files.append(_FilePatch(old_path, None))
                old_path = None
            hunk_count += 1
            hunk, index = _parse_hunk(lines, index, hunk_count)
            files[-1].hunks.append(hunk)
            pending = None
            continue
        if line.startswith("diff -"):
            if pending:
                break
            pending = line
        elif line.startswith("--- "):
            old_path = _header_path(line)
        elif line.startswith("+++ "):
            if files and not files[-1].hunks:
                break
            files.append(_FilePatch(old_path, _header_path(line)))
            old_path = None
            pending = line
        index += 1

    if pending:
        raise ValueError(
            f"No hunks for {pending.strip()!r}. Renames, mode changes, and empty"
            " or binary files are not supported"
        )
    if not files:
        raise ValueError("No hunks found in patch")
    return files


def _split_lines(text: str) -> list[str]:
    """Split on ``"\\n"`` only and keep it; the last line may lack one."""
    lines = [line + "\n" for line in text.split("\n")]
    lines[-1] = lines[-1].removesuffix("\n")
    return lines if lines[-1] else lines[:-1]


def _apply_hunks(original: str, hunks: list[_Hunk]) -> str:
    """Apply parsed hunks to the original file content.

    Added lines get the line ending the file uses; in a new or empty file
    they keep the one they have in the patch.

    Raises
    ------
    ValueError
        If a context or removal line does not match the original file.
    """
    eol = ("\r\n" if "\r\n" in original else "\n") if original else None
    source = _split_lines(original)
    patched: list[str] = []
    pos = 0  # the next line of *source* to copy, 0-indexed

    for number, hunk in enumerate(hunks, 1):
        # Empty old ranges describe an insertion boundary after old_start
        # lines. Other ranges identify their first line using 1-based numbers.
        start = hunk.old_start if hunk.old_count == 0 else hunk.old_start - 1
        if start < pos:
            raise ValueError(f"Hunk {number}: starts before the end of the last hunk")
        if start > len(source):
            raise ValueError(f"Hunk {number}: starts beyond end of file")
        patched += source[pos:start]
        pos = start

        for line in hunk.lines:
            if line.tag == "+":
                patched.append(line.text + (line.ending and (eol or line.ending)))
                continue
            # Context and removed lines must match the original
            kind = "context" if line.tag == " " else "removal"
            if pos >= len(source):
                raise ValueError(
                    f"Hunk {number}: {kind} line beyond end of file (line {pos + 1})"
                )
            found = source[pos].removesuffix("\n").removesuffix("\r")
            if found != line.text:
                raise ValueError(
                    f"Hunk {number}: {kind} mismatch at line {pos + 1}:"
                    f" expected {line.text!r}, got {found!r}"
                )
            if line.tag == " ":
                patched.append(source[pos])
            pos += 1

    patched += source[pos:]
    # Only the last line of a file can lack its newline.
    for i, text in enumerate(patched[:-1]):
        if not text.endswith("\n"):
            patched[i] = text + (eol or "\n")
    return "".join(patched)


@dataclass
class _Change:
    """One file's checked change, ready to be written."""

    target: str
    path: Path
    original: bytes | None  # None: the file does not exist yet
    patched: bytes | None  # None: the patch deletes the file
    hunks: int
    backup_path: str | None = None

    @property
    def action(self) -> str:
        if self.patched is None:
            return "deleted"
        return "created" if self.original is None else "updated"

    def metadata(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "path": str(self.path),
            "hunks_applied": self.hunks,
        }
        if self.backup_path:
            data["backup_path"] = self.backup_path
        return data


def _write_backup(change: _Change, backup: Path) -> None:
    """Copy the file as it was before the patch to *backup*.

    Renaming a new file into place replaces whatever has that name. Opening
    the name would follow a symlink put there since it was checked.
    """
    fd, name = tempfile.mkstemp(prefix=f".{backup.name}.", dir=backup.parent)
    temporary = Path(name)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(change.original or b"")
        shutil.copystat(change.path, temporary)
        os.replace(temporary, backup)
    except OSError:
        temporary.unlink(missing_ok=True)
        raise
    change.backup_path = str(backup)


def _write_changes(changes: list[_Change]) -> None:
    """Write every change, or put back what was written and raise ``OSError``."""
    touched: list[_Change] = []
    try:
        # Deletions last: a file that has to be put back loses its permissions.
        for change in sorted(changes, key=lambda change: change.patched is None):
            if change.patched is None:
                change.path.unlink()
                touched.append(change)
                continue
            # "x" keeps a file another writer created since the check.
            with open(change.path, "xb" if change.original is None else "wb") as f:
                touched.append(change)
                f.write(change.patched)
    except OSError as exc:
        lost: list[str] = []
        for change in reversed(touched):
            try:
                if change.original is None:
                    change.path.unlink(missing_ok=True)
                else:
                    change.path.write_bytes(change.original)
            except OSError:
                lost.append(str(change.path))
        if lost:
            raise OSError(f"{exc}. Could not restore {', '.join(lost)}") from exc
        raise


# ---------------------------------------------------------------------------
# ApplyPatchTool
# ---------------------------------------------------------------------------


@ToolRegistry.register("apply_patch")
class ApplyPatchTool(BaseTool):
    """Apply a unified diff patch to one or more files."""

    tool_id = "apply_patch"

    def __init__(self, allowed_dirs: list[str] | None = None) -> None:
        self._allowed_dirs = [
            Path(d).expanduser().resolve() for d in resolve_allowed_dirs(allowed_dirs)
        ]

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="apply_patch",
            description=(
                "Apply a unified diff patch to one or more files."
                " Supports standard unified diff format with"
                " context lines, additions, and removals, and /dev/null"
                " headers to create or delete a file. If any hunk does not"
                " match, no file is changed."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "patch": {
                        "type": "string",
                        "description": ("The unified diff patch text to apply."),
                    },
                    "path": {
                        "type": "string",
                        "description": (
                            "Target file path, for a patch that changes one"
                            " file. If omitted, taken from the patch headers."
                        ),
                    },
                    "backup": {
                        "type": "boolean",
                        "description": (
                            "Create a .bak backup of each changed file before"
                            " applying (default: true)."
                        ),
                    },
                },
                "required": ["patch"],
            },
            category="filesystem",
            required_capabilities=["file:write"],
        )

    def _plan(self, file_patch: _FilePatch, target: str) -> _Change:
        """Check one file's change without writing anything.

        Raises
        ------
        ValueError
            If the file may not be written or the patch does not fit it.
        """
        path = Path(target)
        if not path.is_absolute() and self._allowed_dirs:
            path = self._allowed_dirs[0] / path

        # Secrets, anything inside .git, and paths outside the allow-list.
        denied = write_path_error(path, target, self._allowed_dirs)
        if denied:
            raise ValueError(denied)
        path = path.resolve()

        hunks = file_patch.hunks
        original: bytes | None = None
        text = ""
        if path.exists():
            if file_patch.is_creation:
                raise ValueError(f"Cannot create file: {target} already exists.")
            if not path.is_file():
                raise ValueError(f"Not a file: {target}")
            try:
                original = path.read_bytes()
                text = original.decode("utf-8")
            except (OSError, UnicodeDecodeError) as exc:
                raise ValueError(f"Cannot read file: {exc}") from exc
        else:
            empty_source = hunks[0].old_start == 0 and hunks[0].old_count == 0
            if file_patch.is_deletion or not (file_patch.is_creation or empty_source):
                raise ValueError(f"File not found: {target}")

        try:
            patched: bytes | None = _apply_hunks(text, hunks).encode("utf-8")
        except ValueError as exc:
            raise ValueError(f"Patch failed: {target}: {exc}") from exc
        if file_patch.is_deletion:
            if patched:
                raise ValueError(
                    f"Patch failed: {target}: the patch deletes the file but does"
                    " not remove all of its lines"
                )
            patched = None
        return _Change(target, path, original, patched, len(hunks))

    def execute(self, **params: Any) -> ToolResult:
        patch_text = params.get("patch", "")
        if not patch_text:
            return self._error("No patch provided.")

        # Parse the patch
        try:
            files = _parse_patch(patch_text)
        except ValueError as exc:
            return self._error(f"Malformed patch: {exc}")

        explicit_path = params.get("path")
        if explicit_path and len(files) > 1:
            return self._error(
                f"The patch changes {len(files)} files, but 'path' names only one."
                " Omit 'path' to use the paths in the patch headers."
            )

        # Check every file and hunk before anything is written
        changes: list[_Change] = []
        for file_patch in files:
            target = explicit_path or file_patch.path
            if not target or target == _DEV_NULL:
                return self._error(
                    "No target path provided and could not"
                    " auto-detect from patch header."
                )
            try:
                change = self._plan(file_patch, target)
            except ValueError as exc:
                return self._error(str(exc))
            if any(change.path == other.path for other in changes):
                return self._error(
                    f"The patch has more than one section for {target}."
                    " Put all of its hunks under one file header."
                )
            changes.append(change)

        # Backup (only files that existed previously)
        if params.get("backup", True):
            backups = [
                (change, Path(f"{change.path}.bak"))
                for change in changes
                if change.original is not None
            ]
            for change, backup in backups:
                name = f"{change.target}.bak"
                denied = write_path_error(backup, name, self._allowed_dirs)
                if not denied and backup.is_symlink():
                    denied = f"Access denied: {name} is a symbolic link."
                if denied:
                    return self._error(f"Backup failed: {denied}")
            for change, backup in backups:
                try:
                    _write_backup(change, backup)
                except OSError as exc:
                    return self._error(f"Backup failed: {exc}")

        # Ensure parent directories exist for new files
        try:
            for change in changes:
                change.path.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            return self._error(f"Cannot create directories: {exc}")

        try:
            _write_changes(changes)
        except OSError as exc:
            return self._error(f"Write failed: {exc}")

        hunk_count = sum(change.hunks for change in changes)
        if len(changes) == 1:
            summary = f"{hunk_count} hunk(s)"
            metadata = changes[0].metadata()
        else:
            summary = f"{hunk_count} hunk(s) in {len(changes)} files"
            metadata = {
                "hunks_applied": hunk_count,
                "files": [change.metadata() for change in changes],
            }
        done = ", ".join(f"{change.action} {change.target}" for change in changes)
        return ToolResult(
            tool_name="apply_patch",
            content=f"Patch applied successfully ({summary}): {done}.",
            success=True,
            metadata=metadata,
        )

    @staticmethod
    def _error(message: str) -> ToolResult:
        return ToolResult(tool_name="apply_patch", content=message, success=False)


__all__ = ["ApplyPatchTool"]

"""Edit the entries of a Markdown file: the store behind MEMORY.md and USER.md.

An entry is one bullet with the lines that continue it, or a line of plain
text. Headings and blank lines are not entries and stay as they are.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from alp.core.file_lock import cross_process_lock
from alp.security.file_utils import secure_write_text

_BULLETS = ("- ", "* ")

# How many near matches an error lists.
_MAX_LISTED = 10


@dataclass
class _Entry:
    start: int  # first line
    end: int  # line after the last one
    prefix: str  # indentation and bullet
    text: str


def _parse(lines: list[str]) -> list[_Entry]:
    entries: list[_Entry] = []
    in_bullet = False
    for number, line in enumerate(lines):
        text = line.strip()
        if not text or text.startswith("#"):
            in_bullet = False
        elif text.startswith(_BULLETS):
            in_bullet = True
            indent = line[: len(line) - len(line.lstrip())]
            entries.append(_Entry(number, number + 1, indent + text[:2], text[2:]))
        elif in_bullet:
            entries[-1].end = number + 1
            entries[-1].text += "\n" + text
        else:
            entries.append(_Entry(number, number + 1, "", text))
    return entries


def _clean(entry: object) -> str:
    """An entry as the model passed it, without its bullet and blank lines."""
    text = "\n".join(
        line.rstrip() for line in str(entry or "").splitlines() if line.strip()
    ).strip()
    return text[2:].strip() if text.startswith(_BULLETS) else text


def _key(text: str) -> str:
    """What two entries are compared by: their words, not their line breaks."""
    return " ".join(text.split())


class EntryFile:
    """A Markdown file whose entries the agent adds, updates and removes.

    Each change reads and rewrites the file under a lock shared with every
    other process, so that parallel calls do not drop each other's change.
    """

    def __init__(self, path: Path, label: str) -> None:
        self._path = path
        self._label = label

    def run(
        self, action: str, entry: object = "", new_entry: object = ""
    ) -> tuple[bool, str]:
        """Perform *action* and return whether it worked and what to report."""
        if action == "read":
            text = self._path.read_text(encoding="utf-8") if self._path.exists() else ""
            return True, text or "(empty)"
        if action not in ("add", "update", "remove"):
            return False, f"Unknown action: {action}"

        old, new = _clean(entry), _clean(new_entry)
        if not old:
            return False, "Entry cannot be empty."
        if action == "update" and not new:
            return False, "New entry cannot be empty. Use 'remove' to delete an entry."

        # Follow a symlink, so that the rewrite does not replace it.
        path = self._path.resolve()
        with cross_process_lock(path.with_suffix(path.suffix + ".lock")):
            exists = path.exists()
            if not exists and action != "add":
                return False, f"{self._label} file does not exist."
            text = path.read_text(encoding="utf-8") if exists else ""
            if action == "add":
                secure_write_text(path, text.rstrip() + f"\n- {old}\n")
                return True, f"Added: {old}"

            lines = text.split("\n")
            entries = _parse(lines)
            matches = [e for e in entries if _key(e.text) == _key(old)]
            if not matches:
                return False, self._not_found(old, entries)
            for match in reversed(matches):
                lines[match.start : match.end] = (
                    [match.prefix + new] if action == "update" else []
                )
            secure_write_text(path, "\n".join(lines))
        copies = f" ({len(matches)} copies)" if len(matches) > 1 else ""
        if action == "update":
            return True, f"Updated: {old} -> {new}{copies}"
        return True, f"Removed: {old}{copies}"

    @staticmethod
    def _not_found(wanted: str, entries: list[_Entry]) -> str:
        """Say that no entry is *wanted*, and which entries contain it."""
        text = _key(wanted).casefold()
        near = [_key(e.text) for e in entries if text in _key(e.text).casefold()]
        message = f"Entry not found: {wanted}"
        if near:
            which = (
                "1 entry contains" if len(near) == 1 else f"{len(near)} entries contain"
            )
            listed = "\n".join(f"- {entry}" for entry in near[:_MAX_LISTED])
            message += (
                f"\nNothing was changed. {which} this text;"
                f" pass the whole entry:\n{listed}"
            )
        return message


__all__ = ["EntryFile"]

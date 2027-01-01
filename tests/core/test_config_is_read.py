"""Every setting is read by something: one that does nothing misleads people."""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import fields, is_dataclass
from pathlib import Path

from alp.core.config import ALPConfig

_ROOT = Path(__file__).resolve().parents[2]
# They declare or report settings, which gives a setting no effect.
_NO_READERS = {"core/config.py", "security/data_boundary_audit.py"}
# ``.name`` and "name"; the second covers getattr() with a fixed name.
_NAME = re.compile(r"""\.([a-z_]\w*)|["']([a-z_]\w*)["']""")
# Written by the installer, for people who read the file.
_PROVENANCE = {"installed_at", "installer_version"}


def _settings(section: object, prefix: str = "") -> Iterator[tuple[str, str]]:
    for field in fields(section):  # type: ignore[arg-type]
        value = getattr(section, field.name)
        if prefix + field.name == "hardware":  # detected, not a setting
            continue
        if is_dataclass(value):
            yield from _settings(value, f"{prefix}{field.name}.")
        else:
            yield prefix + field.name, field.name


def test_every_setting_has_a_reader() -> None:
    """Compares names only, so it misses a dead setting with a common name."""
    package = _ROOT / "src" / "alp"
    sources = [
        path
        for path in package.rglob("*.py")
        if path.relative_to(package).as_posix() not in _NO_READERS
    ]
    # The spec search loop is a library: the example wires its settings.
    sources.append(_ROOT / "examples" / "alp" / "spec_search_quickstart.py")
    read = {
        name
        for path in sources
        for match in _NAME.findall(path.read_text(encoding="utf-8"))
        for name in match
    }
    unread = [
        dotted
        for dotted, name in _settings(ALPConfig())
        if name not in read and name not in _PROVENANCE
    ]
    assert unread == []

"""Tests for ICloudDriveConnector against a temporary folder.

Files that iCloud has not downloaded are APFS dataless files on macOS 14 and
later; tests can't create those, so ``_is_dataless`` is patched to name them.
"""

from __future__ import annotations

import os
import zipfile
from datetime import UTC, datetime
from pathlib import Path

import pytest

from alp.connectors import _apple, _local_access
from alp.connectors import icloud_drive as module
from alp.connectors.icloud_drive import ICloudDriveConnector
from alp.core.registry import ConnectorRegistry
from tests.connectors.apple_fakes import (
    fresh_opt_in,
    new_york_zone,
    refuse_subprocess,
    run_tool,
    tool_flags,
)


@pytest.fixture
def new_york_time(monkeypatch):
    yield from new_york_zone(monkeypatch)


@pytest.fixture
def no_osascript(monkeypatch):
    refuse_subprocess(monkeypatch)


@pytest.fixture(autouse=True)
def _not_connected():
    yield from fresh_opt_in("icloud_drive")


_T0 = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


def _docx(path: Path, text: str) -> None:
    body = (
        '<w:document xmlns:w="http://schemas.openxmlformats.org/'
        'wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>'
        f"{text}</w:t></w:r></w:p></w:body></w:document>"
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("word/document.xml", body)
    os.utime(path, (_T0.timestamp(), _T0.timestamp()))


def _touch(path: Path, text: str = "", when: datetime = _T0) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    os.utime(path, (when.timestamp(), when.timestamp()))
    return path


@pytest.fixture
def drive(tmp_path, monkeypatch):
    root = tmp_path / "CloudDocs"
    _touch(root / "Plans" / "roadmap.md", "# Roadmap\n\nShip it.")
    _touch(root / "notes.txt", "groceries: milk")
    _touch(root / "Budget.csv", "item,cost\nrent,1000")
    _docx(root / "Letters" / "letter.docx", "Dear Ada")
    _touch(root / "photo.png", "not text")
    _touch(root / ".hidden.md", "secret")
    _touch(root / ".evicted.md.icloud", "stub")
    _touch(root / "Report.pages" / "inside.txt", "package insides")
    _touch(root / "Books" / "novel.epub" / "chapter.txt", "package insides")
    _touch(root / "Offline" / "far.md", "not downloaded")
    outside = _touch(tmp_path / "outside.md", "outside data")
    (root / "link.md").symlink_to(outside)
    (root / "escape").symlink_to(tmp_path)
    evicted = (root / "Offline" / "far.md").stat().st_ino
    monkeypatch.setattr(module, "_is_dataless", lambda info: info.st_ino == evicted)
    return root


@pytest.fixture
def connector(drive):
    return ICloudDriveConnector(root=str(drive))


def test_registered_and_identity():
    ConnectorRegistry.register_value("icloud_drive", ICloudDriveConnector)
    cls = ConnectorRegistry.get("icloud_drive")
    assert (cls.connector_id, cls.display_name, cls.auth_type) == (
        "icloud_drive",
        "iCloud Drive",
        "local",
    )


def test_is_connected_checks_the_opt_in_and_the_folder(
    connector, tmp_path, no_osascript
):
    assert connector.is_connected() is False  # the user never connected it
    _local_access.grant("icloud_drive")
    assert connector.is_connected() is True
    assert ICloudDriveConnector(root=str(tmp_path / "missing")).is_connected() is False


def test_sync_indexes_downloaded_text_files_only(connector, drive):
    docs = {d.doc_id: d for d in connector.sync()}

    assert sorted(docs) == [
        "icloud_drive:Budget.csv",
        "icloud_drive:Letters/letter.docx",
        "icloud_drive:Plans/roadmap.md",
        "icloud_drive:notes.txt",
    ]
    roadmap = docs["icloud_drive:Plans/roadmap.md"]
    assert roadmap.source == "icloud_drive" and roadmap.doc_type == "document"
    assert roadmap.source_id == "Plans/roadmap.md"
    assert roadmap.title == "roadmap"
    assert roadmap.content.startswith("# Roadmap")
    assert roadmap.timestamp == _T0
    assert roadmap.url == (drive / "Plans" / "roadmap.md").resolve().as_uri()
    assert roadmap.metadata == {
        "path": "Plans/roadmap.md",
        "folder": "Plans",
        "extension": ".md",
        "size_bytes": len("# Roadmap\n\nShip it."),
    }
    assert docs["icloud_drive:Letters/letter.docx"].content == "Dear Ada"
    # Candidates include the file that is not downloaded.
    assert connector.sync_status().items_total == 5
    assert connector.sync_status().items_synced == 4


def test_sync_skips_large_files(connector, monkeypatch):
    monkeypatch.setattr(module, "_MAX_FILE_BYTES", 16)
    ids = {d.doc_id for d in connector.sync()}
    assert "icloud_drive:Budget.csv" not in ids
    assert "icloud_drive:notes.txt" in ids


def test_sync_since_aware_and_naive(connector, drive, new_york_time):
    later = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)
    _touch(drive / "notes.txt", "groceries: oat milk", when=later)
    aware = datetime(2026, 12, 3, tzinfo=UTC)
    assert [d.doc_id for d in connector.sync(since=aware)] == ["icloud_drive:notes.txt"]
    # 07:00 New York is 12:00 UTC: 06:59 local still includes the change...
    naive_before = datetime(2026, 12, 5, 6, 59)
    assert [d.doc_id for d in connector.sync(since=naive_before)] == [
        "icloud_drive:notes.txt"
    ]
    # ...and 07:01 local excludes it.
    assert list(connector.sync(since=datetime(2026, 12, 5, 7, 1))) == []


def test_a_file_downloaded_after_the_last_sync_is_indexed(
    connector, drive, index, monkeypatch
):
    """Regression: a file that iCloud had not downloaded at the first sync keeps
    its old modification time, so it was never indexed once it was there."""
    index.sync(connector)
    assert "icloud_drive:Offline/far.md" not in index.doc_ids()

    monkeypatch.setattr(module, "_is_dataless", lambda info: False)
    index.sync(connector)
    assert "icloud_drive:Offline/far.md" in index.doc_ids()
    assert index.sync(connector) == 0


def test_a_pdf_skipped_without_its_reader_is_read_once_there_is_one(
    connector, drive, index, monkeypatch
):
    _touch(drive / "scan.pdf", "%PDF")
    from alp.tools.storage import ingest

    real_read = ingest.read_document

    def read_document(path, *, reader=False):
        if path.suffix != ".pdf":
            return real_read(path)
        if not reader:
            raise ImportError("pdfplumber")
        return "scanned text", {}

    monkeypatch.setattr(ingest, "read_document", read_document)
    index.sync(connector)
    assert "scanned text" not in index.contents()

    monkeypatch.setattr(
        ingest, "read_document", lambda path: read_document(path, reader=True)
    )
    index.sync(connector)
    assert "scanned text" in index.contents()


def test_sync_raises_when_the_folder_is_missing(tmp_path):
    connector = ICloudDriveConnector(root=str(tmp_path / "missing"))
    with pytest.raises(_apple.AppleError, match="iCloud Drive was not found"):
        list(connector.sync())
    assert connector.sync_status().state == "error"


def test_tool_names_and_write_flags(connector):
    assert tool_flags(connector) == {
        "icloud_drive_list_folder": False,
        "icloud_drive_search": False,
        "icloud_drive_read_file": False,
        "icloud_drive_write_file": True,
    }


def test_list_folder(connector):
    ok, content = run_tool(connector, "icloud_drive_list_folder")
    assert ok and content["folder"] == ""
    names = {entry["name"]: entry for entry in content["entries"]}
    assert ".hidden.md" not in names and "link.md" not in names
    assert names["Plans"]["type"] == "folder"
    assert names["Report.pages"]["type"] == "package"
    assert names["notes.txt"]["downloaded"] is True

    ok, content = run_tool(connector, "icloud_drive_list_folder", path="/Offline")
    assert ok and content["entries"][0]["downloaded"] is False

    ok, content = run_tool(connector, "icloud_drive_list_folder", path="escape")
    assert not ok and "outside iCloud Drive" in content


def test_search_by_name(connector):
    ok, content = run_tool(connector, "icloud_drive_search", query="ROAD")
    assert ok and [m["path"] for m in content["matches"]] == ["Plans/roadmap.md"]
    assert content["complete"] is True
    ok, content = run_tool(connector, "icloud_drive_search", query="inside")
    assert content["matches"] == []  # never inside packages
    ok, content = run_tool(connector, "icloud_drive_search", query="report")
    assert [m["type"] for m in content["matches"]] == ["package"]


def test_read_file(connector):
    ok, content = run_tool(connector, "icloud_drive_read_file", path="Plans/roadmap.md")
    assert ok and content["text"].startswith("# Roadmap")
    assert content["next_offset"] is None

    ok, content = run_tool(
        connector, "icloud_drive_read_file", path="Letters/letter.docx", offset=5
    )
    assert content["text"] == "Ada"


def test_read_file_pages_long_text(connector, drive, monkeypatch):
    monkeypatch.setattr(module, "_READ_PAGE_CHARS", 4)
    ok, content = run_tool(connector, "icloud_drive_read_file", path="notes.txt")
    assert content["text"] == "groc" and content["next_offset"] == 4


@pytest.mark.parametrize(
    "path, message",
    [
        ("Offline/far.md", "not downloaded"),
        ("photo.png", "reads only"),
        ("../outside.md", "'..'"),
        ("link.md", "outside iCloud Drive"),
        ("escape/outside.md", "outside iCloud Drive"),
        ("Plans", "not a file"),
        ("nope.md", "No file"),
    ],
)
def test_read_file_refusals(connector, path, message):
    ok, content = run_tool(connector, "icloud_drive_read_file", path=path)
    assert not ok and message in content


def test_write_file_creates_folders(connector, drive):
    ok, content = run_tool(
        connector,
        "icloud_drive_write_file",
        path="/Drafts/2026/summary.md",
        content="# Summary\n",
    )
    assert ok and content == {
        "path": "Drafts/2026/summary.md",
        "bytes": len(b"# Summary\n"),
        "replaced": False,
    }
    assert (drive / "Drafts" / "2026" / "summary.md").read_text() == "# Summary\n"


def test_write_file_overwrite_rules(connector, drive):
    ok, content = run_tool(
        connector, "icloud_drive_write_file", path="notes.txt", content="new"
    )
    assert not ok and "overwrite=true" in content
    assert (drive / "notes.txt").read_text() == "groceries: milk"
    ok, content = run_tool(
        connector,
        "icloud_drive_write_file",
        path="notes.txt",
        content="new",
        overwrite=True,
    )
    assert ok and content["replaced"] is True
    assert (drive / "notes.txt").read_text() == "new"


@pytest.mark.parametrize(
    "path, message",
    [
        ("escape/pwned.md", "outside iCloud Drive"),
        ("link.md", "outside iCloud Drive"),
        ("../pwned.md", "'..'"),
        ("script.sh", "writes only"),
        (".config.md", "visible file"),
        ("Report.pages/x.txt", "inside packages"),
        ("Offline/far.md", "not downloaded"),
        ("", "'path'"),
    ],
)
def test_write_file_refusals(connector, drive, tmp_path, path, message):
    ok, content = run_tool(
        connector,
        "icloud_drive_write_file",
        path=path,
        content="x",
        overwrite=True,
    )
    assert not ok and message in content
    assert not (tmp_path / "pwned.md").exists()
    assert (tmp_path / "outside.md").read_text() == "outside data"


def test_write_file_refuses_a_symlink_swapped_in(
    connector, drive, tmp_path, monkeypatch
):
    """O_NOFOLLOW: a link that appears after the checks is not followed."""
    target = drive / "race.md"
    real_open = os.open

    def swap_then_open(path, flags, mode=0o777):
        if str(path).endswith("race.md") and not target.is_symlink():
            target.symlink_to(tmp_path / "outside.md")
        return real_open(path, flags, mode)

    monkeypatch.setattr(module.os, "open", swap_then_open)
    ok, content = run_tool(
        connector, "icloud_drive_write_file", path="race.md", content="x"
    )
    assert not ok
    assert (tmp_path / "outside.md").read_text() == "outside data"

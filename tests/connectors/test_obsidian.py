"""Tests for ObsidianConnector — filesystem Markdown vault connector."""

from __future__ import annotations

import unicodedata
from pathlib import Path

import pytest

from alp.connectors._stubs import Document
from alp.core.registry import ConnectorRegistry

# ---------------------------------------------------------------------------
# Fixture: small vault on disk
# ---------------------------------------------------------------------------


@pytest.fixture()
def vault(tmp_path: Path) -> Path:
    """Build a minimal Obsidian vault under *tmp_path*."""
    # note1.md — has frontmatter with title and tags
    (tmp_path / "note1.md").write_text(
        "---\n"
        "title: My First Note\n"
        "tags: [research, ai]\n"
        "---\n"
        "# My First Note\n\n"
        "This is the body of the first note.\n",
        encoding="utf-8",
    )

    # note2.md — no frontmatter
    (tmp_path / "note2.md").write_text(
        "# Plain Note\n\nNo frontmatter here.\n",
        encoding="utf-8",
    )

    # subdir/deep.md — nested note
    subdir = tmp_path / "subdir"
    subdir.mkdir()
    (subdir / "deep.md").write_text(
        "# Deep Note\n\nNested file content.\n",
        encoding="utf-8",
    )

    # .obsidian/config.json — should be skipped (hidden dir)
    hidden = tmp_path / ".obsidian"
    hidden.mkdir()
    (hidden / "config.json").write_text('{"theme": "dark"}\n', encoding="utf-8")

    # image.png — should be skipped (binary/non-text extension)
    (tmp_path / "image.png").write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR")

    return tmp_path


# ---------------------------------------------------------------------------
# Helper
# ---------------------------------------------------------------------------


def _sync_all(vault_path: Path) -> list[Document]:
    """Import connector (triggers registry) and collect all docs."""
    from alp.connectors.obsidian import ObsidianConnector  # noqa: PLC0415

    conn = ObsidianConnector(vault_path=str(vault_path))
    return list(conn.sync())


# ---------------------------------------------------------------------------
# Test 1: is_connected — True for a valid directory
# ---------------------------------------------------------------------------


def test_is_connected(vault: Path) -> None:
    from alp.connectors.obsidian import ObsidianConnector

    conn = ObsidianConnector(vault_path=str(vault))
    assert conn.is_connected() is True


# ---------------------------------------------------------------------------
# Test 2: not_connected_bad_path — False for a nonexistent path
# ---------------------------------------------------------------------------


def test_not_connected_bad_path() -> None:
    from alp.connectors.obsidian import ObsidianConnector

    conn = ObsidianConnector(vault_path="/nonexistent/path/that/does/not/exist")
    assert conn.is_connected() is False


# ---------------------------------------------------------------------------
# Test 3: sync_yields_markdown_files — correct count including subdirs
# ---------------------------------------------------------------------------


def test_sync_yields_markdown_files(vault: Path) -> None:
    """sync() yields all .md files including those in subdirectories."""
    docs = _sync_all(vault)
    # note1.md, note2.md, subdir/deep.md  →  3 documents
    # .obsidian/config.json and image.png must NOT appear
    assert len(docs) == 3


# ---------------------------------------------------------------------------
# Test 4: sync_skips_hidden_dirs — .obsidian dir content not included
# ---------------------------------------------------------------------------


def test_sync_skips_hidden_dirs(vault: Path) -> None:
    """Files inside .obsidian (and other hidden dirs) are not yielded."""
    docs = _sync_all(vault)
    rel_paths = [d.url or "" for d in docs]
    assert not any(".obsidian" in p for p in rel_paths)
    # config.json should never appear in doc titles either
    assert not any(d.title == "config" for d in docs)


# ---------------------------------------------------------------------------
# Test 5: sync_skips_binary_files — .png files not included
# ---------------------------------------------------------------------------


def test_sync_skips_binary_files(vault: Path) -> None:
    """Non-text files (.png, .jpg, etc.) are skipped entirely."""
    docs = _sync_all(vault)
    assert not any(d.doc_id.endswith(".png") for d in docs)
    assert not any("image" in d.doc_id for d in docs)


# ---------------------------------------------------------------------------
# Test 6: sync_parses_frontmatter — title and tags extracted
# ---------------------------------------------------------------------------


def test_sync_parses_frontmatter(vault: Path) -> None:
    """note1.md frontmatter title is used; tags land in metadata."""
    docs = _sync_all(vault)
    note1 = next(d for d in docs if "note1" in d.doc_id)
    assert note1.title == "My First Note"
    assert note1.metadata.get("tags") == ["research", "ai"]


# ---------------------------------------------------------------------------
# Test 7: sync_sets_doc_type_note — all docs have doc_type="note", source="obsidian"
# ---------------------------------------------------------------------------


def test_sync_sets_doc_type_note(vault: Path) -> None:
    """Every yielded document has doc_type='note' and source='obsidian'."""
    docs = _sync_all(vault)
    assert len(docs) > 0
    for doc in docs:
        assert doc.doc_type == "note"
        assert doc.source == "obsidian"


# ---------------------------------------------------------------------------
# Test 8: disconnect — sets is_connected to False
# ---------------------------------------------------------------------------


def test_disconnect(vault: Path) -> None:
    from alp.connectors.obsidian import ObsidianConnector

    conn = ObsidianConnector(vault_path=str(vault))
    assert conn.is_connected() is True
    conn.disconnect()
    assert conn.is_connected() is False


# ---------------------------------------------------------------------------
# Test 9: registry — ConnectorRegistry.contains("obsidian") after import
# ---------------------------------------------------------------------------


def test_registry() -> None:
    """ObsidianConnector can be registered and retrieved via ConnectorRegistry."""
    from alp.connectors.obsidian import ObsidianConnector  # noqa: PLC0415

    ConnectorRegistry.register_value("obsidian", ObsidianConnector)
    assert ConnectorRegistry.contains("obsidian")
    cls = ConnectorRegistry.get("obsidian")
    assert cls.connector_id == "obsidian"


@pytest.mark.parametrize("aware", [True, False])
def test_sync_since_accepts_aware_and_naive_values(vault: Path, aware: bool) -> None:
    """A naive ``since`` (digest collector) used to raise TypeError."""
    import os
    from datetime import UTC, datetime

    from alp.connectors.obsidian import ObsidianConnector  # noqa: PLC0415

    old = datetime(2020, 1, 1, tzinfo=UTC).timestamp()
    os.utime(vault / "note2.md", (old, old))
    cutoff = datetime(2024, 1, 1, tzinfo=UTC)
    since = cutoff if aware else cutoff.astimezone().replace(tzinfo=None)

    docs = list(ObsidianConnector(vault_path=str(vault)).sync(since=since))

    assert len(docs) == 2
    assert all("Plain Note" not in d.content for d in docs)


def test_a_note_that_arrives_with_an_old_date_is_indexed(vault: Path, index) -> None:
    """Regression: Syncthing, rsync and iCloud keep a file's modification time,
    so a note written on the phone before the last sync and copied here after
    it was never indexed."""
    import os

    from alp.connectors.obsidian import ObsidianConnector  # noqa: PLC0415

    connector = ObsidianConnector(vault_path=str(vault))
    index.sync(connector)
    assert index.sync(connector) == 0

    arrived = vault / "From phone.md"
    arrived.write_text("written on the train")
    os.utime(arrived, (1_686_400_000, 1_686_400_000))  # June 2023
    index.sync(connector)

    assert "obsidian:From phone.md" in index.doc_ids()
    assert "written on the train" in index.contents()


def test_only_new_and_changed_notes_are_opened(vault: Path, index, monkeypatch) -> None:
    from alp.connectors.obsidian import ObsidianConnector  # noqa: PLC0415

    connector = ObsidianConnector(vault_path=str(vault))
    index.sync(connector)
    (vault / "note2.md").write_text("a longer text than before, edited")
    opened: list[str] = []
    real_read_text = Path.read_text

    def read_text(self: Path, *args, **kwargs) -> str:
        opened.append(self.name)
        return real_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read_text)
    index.sync(connector)
    index.sync(connector)

    assert opened == ["note2.md"]
    assert "a longer text than before, edited" in index.contents()


class _LinuxPath(type(Path())):
    """A file whose name isn't UTF-8 on disk, which macOS can't create."""

    def _real(self) -> Path:
        name = str(self).encode("utf-8", "surrogateescape").decode("latin-1")
        return Path(name)

    def stat(self, **kwargs):
        return self._real().stat(**kwargs)

    def read_text(self, *args, **kwargs) -> str:
        return self._real().read_text(*args, **kwargs)


def test_a_file_name_that_is_not_utf8_does_not_stop_the_vault(
    vault: Path, index, monkeypatch
) -> None:
    """Regression: a name from an old Latin-1 disk raised UnicodeEncodeError in
    the note's link, and every sync of the vault failed there."""
    from alp.connectors import obsidian  # noqa: PLC0415

    (vault / "für.md").write_text("for")
    (vault / "fär.md").write_text("dyed")
    (vault / "zoë.md").write_text("valid UTF-8")
    names = {"für.md": "f\udcfcr.md", "fär.md": "f\udce4r.md"}
    real_files = obsidian._iter_text_files

    def text_files(root: Path):
        for path in real_files(root):
            name = unicodedata.normalize("NFC", path.name)
            yield _LinuxPath(path.parent, names[name]) if name in names else path

    monkeypatch.setattr(obsidian, "_iter_text_files", text_files)
    connector = obsidian.ObsidianConnector(vault_path=str(vault))
    index.sync(connector)

    assert {"for", "dyed", "valid UTF-8"} <= set(index.contents())
    # Two such names stay two notes.
    assert {"obsidian:f\\udcfcr.md", "obsidian:f\\udce4r.md"} <= set(index.doc_ids())
    assert index.sync(connector) == 0


# ---------------------------------------------------------------------------
# Saved vault folder (set_path)
# ---------------------------------------------------------------------------


def test_set_path_saves_the_vault_owner_only_and_reloads_it(
    vault: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    """Regression: the vault path lived only in the router's memory."""
    import json
    import os
    import stat

    from alp.connectors.obsidian import ObsidianConnector  # noqa: PLC0415

    settings = tmp_path_factory.mktemp("settings") / "connectors" / "obsidian.json"
    ObsidianConnector(settings_path=str(settings)).set_path(str(vault))

    assert json.loads(settings.read_text()) == {"path": str(vault.resolve())}
    if os.name != "nt":
        assert stat.S_IMODE(settings.stat().st_mode) == 0o600

    # A new instance, as after a server restart, reads the saved vault.
    restarted = ObsidianConnector(settings_path=str(settings))
    assert restarted.is_connected() is True
    assert len(list(restarted.sync())) == 3


def test_default_settings_live_in_the_config_dir(
    vault: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch
) -> None:
    from alp.connectors.obsidian import ObsidianConnector  # noqa: PLC0415

    home = tmp_path_factory.mktemp("alp-home")
    monkeypatch.setenv("ALP_HOME", str(home))

    ObsidianConnector().set_path(str(vault))

    assert (home / "connectors" / "obsidian.json").is_file()
    assert ObsidianConnector().is_connected() is True


def test_set_path_expands_home(tmp_path: Path, monkeypatch) -> None:
    from alp.connectors.obsidian import ObsidianConnector  # noqa: PLC0415

    (tmp_path / "Vault").mkdir()
    monkeypatch.setenv("HOME", str(tmp_path))
    conn = ObsidianConnector(settings_path=str(tmp_path / "obsidian.json"))

    conn.set_path("~/Vault")

    assert conn.is_connected() is True
    assert conn._vault_path == str((tmp_path / "Vault").resolve())


@pytest.mark.parametrize(
    ("make_path", "message"),
    [
        (lambda vault: "", "required"),
        (lambda vault: "   ", "required"),
        (lambda vault: "relative/vault", "relative"),
        (lambda vault: f"{vault}/subdir/..", "'..'"),
        (lambda vault: f"{vault}/missing", "not found"),
        (lambda vault: f"{vault}/note1.md", "Not a folder"),
        (lambda vault: f"{vault}/bad\x00name", "invalid character"),
    ],
)
def test_set_path_rejects_unusable_paths_and_saves_nothing(
    vault: Path, tmp_path_factory: pytest.TempPathFactory, make_path, message: str
) -> None:
    from alp.connectors.obsidian import ObsidianConnector  # noqa: PLC0415

    settings = tmp_path_factory.mktemp("settings") / "obsidian.json"
    conn = ObsidianConnector(settings_path=str(settings))

    with pytest.raises(ValueError, match=message):
        conn.set_path(make_path(vault))

    assert not settings.exists()
    assert conn.is_connected() is False


def test_disconnect_forgets_the_saved_vault(
    vault: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    from alp.connectors.obsidian import ObsidianConnector  # noqa: PLC0415

    settings = tmp_path_factory.mktemp("settings") / "obsidian.json"
    conn = ObsidianConnector(settings_path=str(settings))
    conn.set_path(str(vault))

    conn.disconnect()
    conn.disconnect()  # idempotent

    assert not settings.exists()
    assert ObsidianConnector(settings_path=str(settings)).is_connected() is False


@pytest.mark.parametrize(
    "content",
    ['{"path": "relative/vault"}', '{"path": "/a/../b"}', "not json", '["/x"]'],
)
def test_unusable_saved_settings_are_ignored(tmp_path: Path, content: str) -> None:
    from alp.connectors.obsidian import ObsidianConnector  # noqa: PLC0415

    settings = tmp_path / "obsidian.json"
    settings.write_text(content, encoding="utf-8")

    conn = ObsidianConnector(settings_path=str(settings))

    assert conn.is_connected() is False
    assert list(conn.sync()) == []


def test_unconfigured_sync_does_not_walk_the_working_directory(
    tmp_path: Path, monkeypatch
) -> None:
    """``Path("")`` is the working directory; an unset vault must read nothing."""
    from alp.connectors.obsidian import ObsidianConnector  # noqa: PLC0415

    (tmp_path / "stray.md").write_text("# Not a vault note\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    conn = ObsidianConnector(settings_path=str(tmp_path / "unset.json"))

    assert conn.is_connected() is False
    assert list(conn.sync()) == []


def test_file_removed_during_sync_is_skipped(vault: Path, monkeypatch) -> None:
    """Regression: a note deleted between the walk and its stat() failed the
    whole sync with FileNotFoundError."""
    from alp.connectors import obsidian
    from alp.connectors.obsidian import ObsidianConnector  # noqa: PLC0415

    real = obsidian._iter_text_files

    def with_a_vanished_file(root: Path):
        yield root / "gone.md"
        yield from real(root)

    monkeypatch.setattr(obsidian, "_iter_text_files", with_a_vanished_file)

    docs = list(ObsidianConnector(vault_path=str(vault)).sync())

    assert len(docs) == 3


# ---------------------------------------------------------------------------
# Agent tools
# ---------------------------------------------------------------------------


def _connector(vault: Path, tmp_path_factory: pytest.TempPathFactory):
    from alp.connectors.obsidian import ObsidianConnector  # noqa: PLC0415

    settings = tmp_path_factory.mktemp("settings") / "obsidian.json"
    return ObsidianConnector(vault_path=str(vault), settings_path=str(settings))


@pytest.fixture()
def tools(vault: Path, tmp_path_factory: pytest.TempPathFactory):
    conn = _connector(vault, tmp_path_factory)
    return {t.spec.name: t for t in conn.agent_tools()}


def test_agent_tools_names_and_writes(tools) -> None:
    assert [(name, tool.writes) for name, tool in tools.items()] == [
        ("obsidian_search_notes", False),
        ("obsidian_list_notes", False),
        ("obsidian_read_note", False),
        ("obsidian_create_note", True),
        ("obsidian_append_note", True),
    ]


def test_search_matches_names_and_text(tools) -> None:
    import json

    result = tools["obsidian_search_notes"].execute(query="nested")
    assert result.success, result.content
    hits = json.loads(result.content)["results"]
    assert [h["path"] for h in hits] == ["subdir/deep.md"]
    assert "Nested file content" in hits[0]["snippet"]

    by_name = json.loads(tools["obsidian_search_notes"].execute(query="note2").content)
    assert [h["path"] for h in by_name["results"]] == ["note2.md"]


def test_search_every_word_must_match_and_skips_hidden(tools, vault: Path) -> None:
    import json

    (vault / ".obsidian" / "secret.md").write_text("theme body", encoding="utf-8")
    result = tools["obsidian_search_notes"].execute(query="body first")
    hits = json.loads(result.content)["results"]
    assert [h["path"] for h in hits] == ["note1.md"]
    nothing = tools["obsidian_search_notes"].execute(query="theme")
    assert json.loads(nothing.content)["results"] == []


def test_search_in_a_folder(tools) -> None:
    import json

    result = tools["obsidian_search_notes"].execute(query="note", folder="subdir")
    assert [h["path"] for h in json.loads(result.content)["results"]] == [
        "subdir/deep.md"
    ]


def test_list_notes_newest_first(tools, vault: Path) -> None:
    import json
    import os

    os.utime(vault / "note2.md", (4_000_000_000, 4_000_000_000))
    data = json.loads(tools["obsidian_list_notes"].execute(limit=2).content)
    assert data["total"] == 3
    assert [n["path"] for n in data["notes"]][0] == "note2.md"
    assert len(data["notes"]) == 2


def test_read_note(tools) -> None:
    result = tools["obsidian_read_note"].execute(path="subdir/deep")
    assert result.success, result.content
    assert result.content.startswith("Path: subdir/deep.md\n")
    assert result.content.endswith("Nested file content.\n")


@pytest.mark.parametrize(
    ("path", "message"),
    [
        ("../outside.md", "'..'"),
        ("subdir/../../outside.md", "'..'"),
        ("/etc/passwd", "relative to the vault"),
        ("~/notes.md", "relative to the vault"),
        (".obsidian/config.json", "hidden"),
        ("missing.md", "No note"),
        ("image.png", "No note"),
        ("bad\x00name.md", "invalid character"),
    ],
)
def test_read_note_refuses_paths_outside_the_vault(tools, path, message) -> None:
    result = tools["obsidian_read_note"].execute(path=path)
    assert not result.success
    assert message in result.content


def test_read_note_refuses_a_symlink_out_of_the_vault(
    tools, vault: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    outside = tmp_path_factory.mktemp("outside")
    (outside / "secret.md").write_text("private", encoding="utf-8")
    (vault / "link.md").symlink_to(outside / "secret.md")
    (vault / "linkdir").symlink_to(outside, target_is_directory=True)

    for path in ("link.md", "linkdir/secret.md"):
        result = tools["obsidian_read_note"].execute(path=path)
        assert not result.success
        assert "outside the vault" in result.content
        assert "private" not in result.content


def test_create_note(tools, vault: Path) -> None:
    result = tools["obsidian_create_note"].execute(
        path="Projects/2026.12.08 Plan", content="# Plan\n"
    )

    assert result.success, result.content
    created = vault / "Projects" / "2026.12.08 Plan.md"
    assert created.read_text(encoding="utf-8") == "# Plan\n"


def test_create_note_never_overwrites_unless_asked(tools, vault: Path) -> None:
    result = tools["obsidian_create_note"].execute(path="note2.md", content="new")
    assert not result.success
    assert "already exists" in result.content
    assert "Plain Note" in (vault / "note2.md").read_text(encoding="utf-8")

    replaced = tools["obsidian_create_note"].execute(
        path="note2.md", content="new", overwrite=True
    )
    assert replaced.success, replaced.content
    assert (vault / "note2.md").read_text(encoding="utf-8") == "new"


@pytest.mark.parametrize(
    ("path", "message"),
    [
        ("notes.txt", ".md"),
        ("../escape.md", "'..'"),
        (".trash/x.md", "hidden"),
    ],
)
def test_create_note_refuses(tools, vault: Path, path, message) -> None:
    result = tools["obsidian_create_note"].execute(path=path, content="x")
    assert not result.success
    assert message in result.content
    assert not (vault.parent / "escape.md").exists()


def test_create_note_refuses_a_symlinked_folder_out_of_the_vault(
    tools, vault: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    outside = tmp_path_factory.mktemp("outside")
    (vault / "linkdir").symlink_to(outside, target_is_directory=True)

    result = tools["obsidian_create_note"].execute(path="linkdir/new.md", content="x")

    assert not result.success
    assert "outside the vault" in result.content
    assert list(outside.iterdir()) == []


def test_create_note_bad_arguments(tools) -> None:
    result = tools["obsidian_create_note"].execute(path="a.md", content=5)
    assert not result.success
    assert "'content'" in result.content
    flag = tools["obsidian_create_note"].execute(
        path="a.md", content="x", overwrite="yes"
    )
    assert not flag.success
    assert "true or false" in flag.content


def test_append_note(tools, vault: Path) -> None:
    (vault / "log.md").write_text("first", encoding="utf-8")

    result = tools["obsidian_append_note"].execute(path="log", text="- second")

    assert result.success, result.content
    assert (vault / "log.md").read_text(encoding="utf-8") == "first\n- second\n"


def test_append_note_needs_an_existing_md_note(tools) -> None:
    missing = tools["obsidian_append_note"].execute(path="new.md", text="x")
    assert not missing.success
    assert "obsidian_create_note" in missing.content

    txt = tools["obsidian_append_note"].execute(path="notes.txt", text="x")
    assert not txt.success
    assert ".md" in txt.content


def test_tools_without_a_vault(tmp_path: Path) -> None:
    from alp.connectors.obsidian import ObsidianConnector  # noqa: PLC0415

    conn = ObsidianConnector(settings_path=str(tmp_path / "unset.json"))
    tool = next(t for t in conn.agent_tools() if t.spec.name == "obsidian_list_notes")

    result = tool.execute()

    assert not result.success
    assert "No Obsidian vault" in result.content

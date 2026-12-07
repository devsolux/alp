"""Tests for ObsidianConnector — filesystem Markdown vault connector."""

from __future__ import annotations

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

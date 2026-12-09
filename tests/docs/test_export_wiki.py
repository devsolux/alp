from pathlib import Path
from zipfile import ZipFile

import pytest
from scripts.export_wiki import DOCS_SITE, ROOT, WIKI, WIKI_ASSETS, export_wiki


def test_repository_docs_export(tmp_path):
    archive_path = tmp_path / "alp-wiki.zip"
    page_count = export_wiki(ROOT, archive_path)

    with ZipFile(archive_path) as archive:
        pages = [name for name in archive.namelist() if name.endswith(".md")]
        assert len(pages) == page_count + 1
        assert {"Home.md", "_Sidebar.md", "Getting-Started-Installation.md"} <= set(
            pages
        )


def test_exports_wiki_navigation_and_portable_markdown(tmp_path):
    docs = tmp_path / "docs"
    guide = docs / "user-guide"
    guide.mkdir(parents=True)
    assets = docs / "assets"
    assets.mkdir()
    (assets / "app-light.png").write_bytes(b"light image")
    (assets / "app-dark.png").write_bytes(b"dark image")
    (guide / "app.md").write_text(
        "# Using the app\n\n## Start — Local\n\n## Start — Local\n",
        encoding="utf-8",
    )
    module = tmp_path / "src/alp/__init__.py"
    module.parent.mkdir(parents=True)
    module.touch()
    (docs / "index.md").write_text(
        """\
---
title: ALP
---

# ALP

![App](assets/app-light.png#only-light)
![App](assets/app-dark.png#only-dark)

=== "Setup"

    [Open the app](user-guide/app.md#start-local_1){ .md-button }

    !!! note "Example"

        See [API Reference](api-reference/alp/index.md).

        ```markdown title="Example file"
        [Placeholder](missing.md)
        ```

See `[Placeholder](missing.md)` for the link syntax.
""",
        encoding="utf-8",
    )

    destination = tmp_path / "dist" / "wiki.zip"
    assert export_wiki(tmp_path, destination) == 2
    with ZipFile(destination) as archive:
        assert archive.testzip() is None
        assert sorted(archive.namelist()) == [
            "Home.md",
            "User-Guide-App.md",
            "_Sidebar.md",
            "assets/app-dark.png",
            "assets/app-light.png",
        ]
        home = archive.read("Home.md").decode()
        assert home.startswith("# ALP\n")
        assert f"![App]({WIKI_ASSETS}/assets/app-light.png)" in home
        assert f"[Dark theme screenshot]({WIKI_ASSETS}/assets/app-dark.png)" in home
        assert f"[Open the app]({WIKI}/User-Guide-App#start--local-1)" in home
        assert "**Setup**\n\n[Open the app]" in home
        assert f"> See [API Reference]({DOCS_SITE}/api-reference/alp/)." in home
        assert "> ```markdown\n> [Placeholder](missing.md)\n> ```" in home
        assert "`[Placeholder](missing.md)`" in home
        sidebar = archive.read("_Sidebar.md").decode()
        assert f"[Using the app]({WIKI}/User-Guide-App)" in sidebar


@pytest.mark.parametrize(
    ("target", "error"),
    [("missing.md", "missing target"), ("#missing-section", "unknown heading")],
)
def test_rejects_broken_wiki_links(tmp_path: Path, target: str, error: str):
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "index.md").write_text(f"# ALP\n\n[Broken]({target})\n", encoding="utf-8")
    archive = tmp_path / "wiki.zip"
    archive.write_bytes(b"previous export")

    with pytest.raises(ValueError, match=error):
        export_wiki(tmp_path, archive)

    assert archive.read_bytes() == b"previous export"

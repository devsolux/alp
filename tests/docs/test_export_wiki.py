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
        assert {
            "Home.md",
            "Overview.md",
            "Changelog.md",
            "_Sidebar.md",
            "Getting-Started-Installation.md",
        } <= set(pages)
        readme_title = (ROOT / "README.md").read_text().splitlines()[0]
        assert archive.read("Home.md").decode().startswith(readme_title + "\n")
        assert archive.read("Changelog.md").decode().startswith("# Changelog\n")


def _repository_pages(
    root: Path, readme: str = "# ALP\n", changelog: str = "# Changelog\n"
):
    (root / "README.md").write_text(readme, encoding="utf-8")
    (root / "CHANGELOG.md").write_text(changelog, encoding="utf-8")


def test_exports_wiki_navigation_and_portable_markdown(tmp_path):
    docs = tmp_path / "docs"
    guide = docs / "user-guide"
    guide.mkdir(parents=True)
    assets = docs / "assets"
    assets.mkdir()
    (assets / "app-light.png").write_bytes(b"light image")
    (assets / "app-dark.png").write_bytes(b"dark image")
    (assets / "chat-light.png").write_bytes(b"chat light image")
    (assets / "chat-dark.png").write_bytes(b"chat dark image")
    (tmp_path / "LICENSE").write_text("MIT License\n", encoding="utf-8")
    _repository_pages(
        tmp_path,
        readme="""\
# ALP

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/chat-dark.png">
  <img src="docs/assets/chat-light.png" alt="The app">
</picture>

[Changelog](CHANGELOG.md) · [License](LICENSE)
[The app](docs/user-guide/app.md#start-local)
""",
        changelog="# Changelog\n\n## [1.0.0]\n\n- [The app](docs/user-guide/app.md)\n",
    )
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
    assert export_wiki(tmp_path, destination) == 4
    with ZipFile(destination) as archive:
        assert archive.testzip() is None
        assert sorted(archive.namelist()) == [
            "Changelog.md",
            "Home.md",
            "Overview.md",
            "User-Guide-App.md",
            "_Sidebar.md",
            "assets/app-dark.png",
            "assets/app-light.png",
            "assets/chat-dark.png",
            "assets/chat-light.png",
        ]
        overview = archive.read("Overview.md").decode()
        assert overview.startswith("# ALP\n")
        assert f"![App]({WIKI_ASSETS}/assets/app-light.png)" in overview
        assert f"[Dark theme screenshot]({WIKI_ASSETS}/assets/app-dark.png)" in overview
        assert f"[Open the app]({WIKI}/User-Guide-App#start--local-1)" in overview
        assert "**Setup**\n\n[Open the app]" in overview
        assert f"> See [API Reference]({DOCS_SITE}/api-reference/alp/)." in overview
        assert "> ```markdown\n> [Placeholder](missing.md)\n> ```" in overview
        assert "`[Placeholder](missing.md)`" in overview

        # The README is the wiki's Home: its links and HTML images move to the wiki.
        home = archive.read("Home.md").decode()
        assert f'srcset="{WIKI_ASSETS}/assets/chat-dark.png"' in home
        assert f'<img src="{WIKI_ASSETS}/assets/chat-light.png" alt="The app">' in home
        assert f"[Changelog]({WIKI}/Changelog)" in home
        assert "[License](https://github.com/devsolux/alp/blob/main/LICENSE)" in home
        assert f"[The app]({WIKI}/User-Guide-App#start--local)" in home
        changelog = archive.read("Changelog.md").decode()
        assert f"- [The app]({WIKI}/User-Guide-App)" in changelog

        sidebar = archive.read("_Sidebar.md").decode()
        assert sidebar.startswith(
            f"**[Home]({WIKI}/Home)**\n\n"
            f"- [Overview]({WIKI}/Overview)\n"
            f"- [Changelog]({WIKI}/Changelog)\n"
        )
        assert f"[Using the app]({WIKI}/User-Guide-App)" in sidebar
        assert sidebar.count(f"({WIKI}/Overview)") == 1


@pytest.mark.parametrize(
    ("target", "error"),
    [
        ("missing.md", "missing target"),
        ("#missing-section", "unknown heading"),
        # The site publishes no API page for a private module or package.
        ("api-reference/alp/_runners/index.md", "unknown API reference"),
        ("api-reference/alp/_runners/hermes_runner.md", "unknown API reference"),
    ],
)
def test_rejects_broken_wiki_links(tmp_path: Path, target: str, error: str):
    runners = tmp_path / "src" / "alp" / "_runners"
    runners.mkdir(parents=True)
    (runners / "__init__.py").touch()
    (runners / "hermes_runner.py").touch()
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "index.md").write_text(f"# ALP\n\n[Broken]({target})\n", encoding="utf-8")
    _repository_pages(tmp_path)
    archive = tmp_path / "wiki.zip"
    archive.write_bytes(b"previous export")

    with pytest.raises(ValueError, match=error):
        export_wiki(tmp_path, archive)

    assert archive.read_bytes() == b"previous export"


@pytest.mark.parametrize("source", ["README.md", "CHANGELOG.md"])
def test_readme_and_changelog_links_are_checked(tmp_path: Path, source: str):
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "index.md").write_text("# ALP\n", encoding="utf-8")
    _repository_pages(tmp_path)
    (tmp_path / source).write_text(
        "# Page\n\n[Broken](docs/missing.md)\n", encoding="utf-8"
    )

    with pytest.raises(ValueError, match=r"README.md|CHANGELOG.md: missing target"):
        export_wiki(tmp_path, tmp_path / "wiki.zip")


@pytest.mark.parametrize("missing", ["README.md", "CHANGELOG.md"])
def test_requires_the_readme_and_changelog(tmp_path: Path, missing: str):
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "index.md").write_text("# ALP\n", encoding="utf-8")
    _repository_pages(tmp_path)
    (tmp_path / missing).unlink()

    with pytest.raises(ValueError, match=f"{missing} is required"):
        export_wiki(tmp_path, tmp_path / "wiki.zip")

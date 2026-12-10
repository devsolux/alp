"""docs/gen_ref_pages.py: an API reference page for public modules only."""

import io
import runpy
import sys
import types
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "docs" / "gen_ref_pages.py"


class _Nav(dict):
    def build_literate_nav(self):
        return [f"{'.'.join(parts)}: {page}\n" for parts, page in self.items()]


def _generate(root: Path, monkeypatch) -> dict[str, str]:
    """Run the script from ``root`` with mkdocs-gen-files stubbed; return its pages."""
    pages: dict[str, str] = {}

    @contextmanager
    def open_page(name, mode="r"):
        buffer = io.StringIO()
        yield buffer
        pages[Path(name).as_posix()] = buffer.getvalue()

    stub = types.ModuleType("mkdocs_gen_files")
    stub.Nav = _Nav
    stub.open = open_page
    stub.set_edit_path = lambda *args: None
    monkeypatch.setitem(sys.modules, "mkdocs_gen_files", stub)
    monkeypatch.chdir(root)
    runpy.run_path(str(SCRIPT))
    return pages


def test_private_modules_and_packages_get_no_page(tmp_path: Path, monkeypatch):
    for module in (
        "alp/__init__.py",
        "alp/__main__.py",
        "alp/sdk.py",
        "alp/_internal.py",
        "alp/evals/__init__.py",
        "alp/evals/_runners/__init__.py",
        "alp/evals/_runners/hermes_runner.py",
    ):
        path = tmp_path / "src" / module
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()

    pages = _generate(tmp_path, monkeypatch)

    assert sorted(pages) == [
        "api-reference/SUMMARY.md",
        "api-reference/alp/evals/index.md",
        "api-reference/alp/index.md",
        "api-reference/alp/sdk.md",
    ]
    assert pages["api-reference/alp/sdk.md"] == "::: alp.sdk"
    assert pages["api-reference/alp/evals/index.md"] == "::: alp.evals"
    assert "_runners" not in pages["api-reference/SUMMARY.md"]


def test_repository_reference_has_no_private_pages(monkeypatch):
    pages = _generate(ROOT, monkeypatch)

    assert "api-reference/alp/index.md" in pages
    assert [page for page in pages if "/_" in page] == []

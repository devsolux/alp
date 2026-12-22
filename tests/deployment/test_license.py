"""Guards for the MIT license and the per-ecosystem package metadata."""

from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
NOTICE = "Copyright (c) DevSolux (www.devsolux.com)"


def _toml(path: Path) -> dict:
    with path.open("rb") as handle:
        return tomllib.load(handle)


def _json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def test_root_license_is_mit_with_the_yearless_devsolux_notice() -> None:
    text = (ROOT / "LICENSE").read_text(encoding="utf-8")
    assert text.startswith(f"MIT License\n\n{NOTICE}\n\n")
    normalized = " ".join(text.split())
    assert 'THE SOFTWARE IS PROVIDED "AS IS"' in normalized
    assert "THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE" in normalized
    assert not re.search(r"\b(?:19|20)\d\d\b", text)


def test_python_package_declares_mit_and_its_license_file() -> None:
    project = _toml(ROOT / "pyproject.toml")["project"]
    assert project["license"] == "MIT"
    assert project["license-files"] == ["LICENSE"]
    assert not any("License ::" in item for item in project["classifiers"])


def test_cargo_packages_declare_mit() -> None:
    workspace = _toml(ROOT / "rust" / "Cargo.toml")["workspace"]
    metadata = workspace["package"]
    assert metadata["license"] == "MIT"

    for member in workspace["members"]:
        package = _toml(ROOT / "rust" / member / "Cargo.toml")["package"]
        assert package["license"] == {"workspace": True}, member

    for relative in (
        "frontend/src-tauri/Cargo.toml",
        "examples/cross_device_travel/Cargo.toml",
    ):
        manifest = ROOT / relative
        package = _toml(manifest)["package"]
        assert package["license"] == "MIT", relative


def test_npm_packages_and_their_lock_declare_mit() -> None:
    for relative in (
        "frontend/package.json",
        "src/alp/agents/claude_code_runner/package.json",
        "src/alp/channels/whatsapp_baileys_bridge/package.json",
    ):
        assert _json(ROOT / relative)["license"] == "MIT", relative

    lock = _json(ROOT / "frontend" / "package-lock.json")
    assert lock["packages"][""]["license"] == "MIT"


def test_desktop_bundle_ships_the_root_license_file() -> None:
    config = _json(ROOT / "frontend" / "src-tauri" / "tauri.conf.json")
    bundle = config["bundle"]
    assert bundle["license"] == "MIT"
    assert (ROOT / "frontend" / "src-tauri" / bundle["licenseFile"]).resolve() == (
        ROOT / "LICENSE"
    )


def test_readme_and_docs_name_the_mit_license() -> None:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "![License MIT]" in readme
    assert "[MIT License](LICENSE)" in readme
    index = (ROOT / "docs" / "index.md").read_text(encoding="utf-8")
    assert (
        "under the [MIT License](https://github.com/devsolux/alp/blob/main/LICENSE)"
        in index
    )

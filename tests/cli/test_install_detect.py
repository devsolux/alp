"""Tests for install-method detection."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from alp.cli._install_detect import REINSTALL_COMMAND, InstallInfo, detect_install


def _patch_pkg_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point ``alp.__file__`` at ``tmp_path / alp / __init__.py``."""
    pkg_dir = tmp_path / "alp"
    pkg_dir.mkdir(parents=True, exist_ok=True)
    init = pkg_dir / "__init__.py"
    init.write_text("__version__ = '0.0.0+test'\n")

    import alp

    monkeypatch.setattr(alp, "__file__", str(init))
    return init


def test_editable_git_install_detected(tmp_path, monkeypatch):
    # Layout: <tmp>/repo/.git, <tmp>/repo/pyproject.toml,
    #         <tmp>/repo/src/alp/__init__.py
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / "pyproject.toml").write_text("[project]\nname='alp'\n")
    src = repo / "src"
    _patch_pkg_file(src, monkeypatch)

    info = detect_install()
    assert info.kind == "editable-git"
    assert info.upgrade_command == "alp self-update"
    assert info.repo_root == repo
    assert info.self_updates


def test_uv_tool_install_detected(tmp_path, monkeypatch):
    fake = tmp_path / "share" / "uv" / "tools" / "alp" / "lib" / "python3.12"
    fake.mkdir(parents=True)
    _patch_pkg_file(fake, monkeypatch)

    info = detect_install()
    assert info.kind == "uv-tool"
    assert info.upgrade_command == "uv tool upgrade alp"
    assert info.self_updates


def test_site_packages_install_points_to_the_installer(tmp_path, monkeypatch):
    """ALP is not on PyPI: the ``alp`` package there is another project."""
    fake = tmp_path / "venv" / "lib" / "python3.12" / "site-packages"
    fake.mkdir(parents=True)
    _patch_pkg_file(fake, monkeypatch)

    info = detect_install()
    assert info.kind == "package"
    assert info.upgrade_command == REINSTALL_COMMAND
    assert not info.self_updates


def test_unknown_install_points_to_the_installer(tmp_path, monkeypatch):
    fake = tmp_path / "somewhere" / "weird"
    fake.mkdir(parents=True)
    _patch_pkg_file(fake, monkeypatch)

    info = detect_install()
    assert info.kind == "unknown"
    assert info.upgrade_command == REINSTALL_COMMAND
    assert not info.self_updates


def test_missing_alp_file_points_to_the_installer(monkeypatch):
    """alp unimportable / no __file__ — still get a sane default."""
    with patch("alp.cli._install_detect.Path") as mock_path:
        mock_path.side_effect = Exception("boom")
        info = detect_install()
    assert info.kind == "unknown"
    assert info.upgrade_command == REINSTALL_COMMAND


def test_no_install_kind_upgrades_through_pip(tmp_path, monkeypatch):
    for layout in (
        tmp_path / "venv" / "lib" / "python3.13" / "site-packages",
        tmp_path / "share" / "uv" / "tools" / "alp",
        tmp_path / "elsewhere",
    ):
        layout.mkdir(parents=True)
        _patch_pkg_file(layout, monkeypatch)
        assert "pip" not in detect_install().upgrade_command


def test_returns_install_info_dataclass():
    info = detect_install()
    assert isinstance(info, InstallInfo)
    assert info.kind in {"package", "uv-tool", "editable-git", "unknown"}
    assert info.upgrade_command

"""What a release build changes in the configuration of the desktop app."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import tauri_config

TAURI = Path(__file__).resolve().parents[2] / "frontend/src-tauri"
CONFIG = json.loads((TAURI / "tauri.conf.json").read_text(encoding="utf-8"))
APP_ID = "com.devsolux.alp"


@pytest.mark.parametrize("windows", ["azure", "none"])
def test_only_the_azure_plan_signs_the_windows_files(windows: str):
    for triple in ("x86_64-pc-windows-msvc", "aarch64-pc-windows-msvc"):
        bundle = tauri_config.config(triple, windows)["bundle"]
        assert ("windows" in bundle) is (windows == "azure")
    if windows == "azure":
        command = bundle["windows"]["signCommand"]
        assert command["cmd"] == "pwsh"
        assert command["args"][-1] == "%1"
        assert Path(command["args"][-2]).is_file()
    for triple in ("aarch64-apple-darwin", "x86_64-unknown-linux-gnu"):
        assert "windows" not in tauri_config.config(triple, windows)["bundle"]


def test_tauri_signs_no_mac_app_in_a_release():
    bundle = tauri_config.config("aarch64-apple-darwin", "none")["bundle"]
    assert bundle["macOS"] == {"signingIdentity": None}
    assert CONFIG["bundle"]["macOS"]["signingIdentity"] == "-"


def test_the_app_is_built_for_soluxhub():
    assert CONFIG["identifier"] == APP_ID
    assert CONFIG["productName"] == "ALP"
    # No .deb, .rpm, .msi or .dmg: macos.sh makes the disk image.
    assert CONFIG["bundle"]["targets"] == ["app", "appimage", "nsis"]
    # The window belongs to the menu entry that SoluxHub creates. GTK 3 reports the name
    # of the program as app_id on Wayland and as WM_CLASS on X11.
    assert CONFIG["app"]["enableGTKAppId"] is True
    linux = tauri_config.config("aarch64-unknown-linux-gnu", "none")
    assert linux["mainBinaryName"] == APP_ID
    for triple in ("aarch64-apple-darwin", "x86_64-pc-windows-msvc"):
        assert "mainBinaryName" not in tauri_config.config(triple, "none")


def test_the_windows_installer_tells_soluxhub_where_the_app_is():
    nsis = CONFIG["bundle"]["windows"]["nsis"]
    assert nsis["installMode"] == "currentUser"
    hooks = (TAURI / nsis["installerHooks"]).read_text(encoding="utf-8")
    installed, removed = hooks.split("!macro NSIS_HOOK_POSTUNINSTALL")
    key = rf"Software\SoluxHub\Apps\{APP_ID}"
    assert "!macro NSIS_HOOK_POSTINSTALL" in installed
    assert installed.count("WriteRegStr HKCU") == 2
    assert '"Version"' in installed and '"Program"' in installed
    assert "DeleteRegKey HKCU" in removed
    assert key in hooks or r"Software\SoluxHub\Apps\${BUNDLEID}" in hooks

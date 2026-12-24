"""Regression guards for the desktop app's outbound network policy."""

from __future__ import annotations

import json
import plistlib
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
TAURI_CONFIG = ROOT / "frontend" / "src-tauri" / "tauri.conf.json"
CAPABILITIES = ROOT / "frontend" / "src-tauri" / "capabilities"
MACOS_INFO_PLIST = ROOT / "frontend" / "src-tauri" / "Info.plist"
WORKFLOWS = ROOT / ".github" / "workflows"
FRONTEND_PACKAGE = ROOT / "frontend" / "package.json"


def _csp_sources(directive: str) -> set[str]:
    config = json.loads(TAURI_CONFIG.read_text(encoding="utf-8"))
    csp = config["app"]["security"]["csp"]
    directives = {
        parts[0]: set(parts[1:]) for item in csp.split(";") if (parts := item.split())
    }
    return directives[directive]


def test_desktop_csp_reaches_only_local_servers() -> None:
    """The webview is untrusted: it reaches the ALP server and Ollama on this
    machine, and no remote host at all."""
    connect_sources = _csp_sources("connect-src")

    assert connect_sources == {
        "'self'",
        "ipc:",
        "http://ipc.localhost",
        "http://localhost:*",
        "http://127.0.0.1:*",
        "ws://localhost:*",
        "ws://127.0.0.1:*",
    }


def test_desktop_csp_allows_local_synthesized_audio() -> None:
    """Read-aloud plays a blob URL inside the Tauri webview (#1038)."""
    media_sources = _csp_sources("media-src")

    assert {"'self'", "blob:"} <= media_sources
    assert media_sources.isdisjoint({"http:", "https:", "*"})


def test_macos_webview_allows_user_configured_http_servers() -> None:
    """CSP alone cannot override App Transport Security for public hosts."""
    info = plistlib.loads(MACOS_INFO_PLIST.read_bytes())

    assert info["NSAppTransportSecurity"]["NSAllowsArbitraryLoadsInWebContent"] is True


def test_the_mac_app_may_ask_for_the_microphone() -> None:
    """Dictation records in the webview. Without the text WebKit hides the microphone,
    and without the entitlement a hardened app is refused before macOS asks the user."""
    assert plistlib.loads(MACOS_INFO_PLIST.read_bytes())["NSMicrophoneUsageDescription"]
    # Tauri signs a local build with this file, scripts/release/macos.sh a release.
    macos = json.loads(TAURI_CONFIG.read_text(encoding="utf-8"))["bundle"]["macOS"]
    entitlements = MACOS_INFO_PLIST.with_name(macos["entitlements"])
    assert plistlib.loads(entitlements.read_bytes()) == {
        "com.apple.security.device.audio-input": True
    }


def test_the_desktop_app_has_no_updater() -> None:
    """SoluxHub installs and updates the app on every system. The app itself looks for
    no update and ships no key or address."""
    config = json.loads(TAURI_CONFIG.read_text(encoding="utf-8"))
    assert "updater" not in config["plugins"]
    assert "createUpdaterArtifacts" not in config["bundle"]

    manifest = tomllib.loads((TAURI_CONFIG.parent / "Cargo.toml").read_text("utf-8"))
    assert "tauri-plugin-updater" not in manifest["dependencies"]
    package = json.loads(FRONTEND_PACKAGE.read_text(encoding="utf-8"))
    assert "@tauri-apps/plugin-updater" not in package["dependencies"]

    for capability in CAPABILITIES.glob("*.json"):
        permissions = json.loads(capability.read_text(encoding="utf-8"))["permissions"]
        names = [p if isinstance(p, str) else p["identifier"] for p in permissions]
        assert not [name for name in names if "update" in name], capability.name

    for workflow in WORKFLOWS.glob("*.yml"):
        text = workflow.read_text(encoding="utf-8")
        for remnant in ("TAURI_SIGNING", "latest.json", "createUpdaterArtifacts"):
            assert remnant not in text, f"{workflow.name}: {remnant}"


def test_the_desktop_server_looks_for_no_update() -> None:
    """`alp serve` prints an update notice for a person at a terminal. The one the app
    starts has none, so it must not ask GitHub either."""
    shell = (TAURI_CONFIG.parent / "src" / "lib.rs").read_text(encoding="utf-8")
    assert 'cmd.env("ALP_NO_UPDATE_CHECK", "1");' in shell

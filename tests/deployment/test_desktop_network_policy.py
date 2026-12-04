"""Regression guards for the desktop app's outbound network policy."""

from __future__ import annotations

import json
import plistlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
TAURI_CONFIG = ROOT / "frontend" / "src-tauri" / "tauri.conf.json"
CAPABILITIES = ROOT / "frontend" / "src-tauri" / "capabilities"
MACOS_INFO_PLIST = ROOT / "frontend" / "src-tauri" / "Info.plist"
DESKTOP_WORKFLOW = ROOT / ".github" / "workflows" / "desktop.yml"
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


def test_local_build_does_not_require_updater_signing_key() -> None:
    """Updater artifacts are a release concern, not a local-build default."""
    config = json.loads(TAURI_CONFIG.read_text(encoding="utf-8"))

    assert config["bundle"]["createUpdaterArtifacts"] is False


def test_release_workflow_passes_updater_config_to_tauri() -> None:
    """The CLI and action must read the release override to sign updater artifacts.

    Only stable builds create them (tests/deployment/test_desktop_release_publish.py).
    """
    workflow = DESKTOP_WORKFLOW.read_text(encoding="utf-8")

    assert "createUpdaterArtifacts: process.env.STABLE === 'true'" in workflow
    assert "externalBin: ['binaries/ollama']" in workflow
    assert (
        "args: ${{ matrix.args }} --config src-tauri/tauri.release.conf.json"
        in workflow
    )
    assert "TAURI_CONFIG:" not in workflow


def test_updater_polls_only_the_stable_channel() -> None:
    """Installed apps read one manifest, which only stable releases ever reach."""
    updater = json.loads(TAURI_CONFIG.read_text(encoding="utf-8"))["plugins"]["updater"]

    assert updater["endpoints"] == [
        "https://github.com/devsolux/alp/releases/download/desktop-latest/latest.json"
    ]
    assert updater["pubkey"].strip()
    assert not updater.get("allowDowngrades", False)
    assert "dangerousInsecureTransportProtocol" not in updater


def test_webview_cannot_drive_the_updater() -> None:
    """The webview checks and installs through narrow commands, never the plugin API.

    With the plugin's permissions, a script in the webview could pass a proxy, a target
    or headers, and steer the app to a manifest of its choosing.
    """
    for capability in CAPABILITIES.glob("*.json"):
        permissions = json.loads(capability.read_text(encoding="utf-8"))["permissions"]
        identifiers = [
            p if isinstance(p, str) else p["identifier"] for p in permissions
        ]
        assert not [p for p in identifiers if p.startswith("updater:")], capability.name


def test_web_ui_has_no_updater_bindings() -> None:
    """The web UI reaches the updater only through the check_for_update and
    install_update commands, so it does not ship the plugin's JavaScript bindings."""
    package = json.loads(FRONTEND_PACKAGE.read_text(encoding="utf-8"))
    for section in ("dependencies", "devDependencies", "optionalDependencies"):
        assert "@tauri-apps/plugin-updater" not in package.get(section, {}), section

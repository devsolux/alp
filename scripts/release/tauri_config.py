"""What a release build changes in tauri.conf.json, for `tauri --config`.

    tauri_config.py TRIPLE WINDOWS > tauri.release.conf.json

TRIPLE is the Rust target. WINDOWS is ``azure`` or ``none``, the signing plan of
``prepare.py``. A developer's build has no Ollama inside, so only a release names it.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from files import APP_ID

SIGN = Path(__file__).resolve().with_name("sign-windows.ps1")


def config(triple: str, windows: str) -> dict:
    bundle: dict = {"externalBin": ["binaries/ollama"]}
    if triple.endswith("-apple-darwin"):
        # macos.sh signs, because Tauri gives every program the same treatment. null
        # removes the "-" of tauri.conf.json.
        bundle["macOS"] = {"signingIdentity": None}
    if triple == "aarch64-pc-windows-msvc":
        # Ollama for this target also needs the libraries of its archive.
        bundle["resources"] = {f"binaries/ollama-runtime-{triple}/": "./"}
    if triple.endswith("-windows-msvc") and windows == "azure":
        # Tauri runs it for the programs, the uninstaller and the installer.
        command = ["-NoProfile", "-NonInteractive", "-File", str(SIGN), "%1"]
        bundle["windows"] = {"signCommand": {"cmd": "pwsh", "args": command}}
    changes: dict = {"bundle": bundle}
    if triple.endswith("-linux-gnu"):
        # GTK 3 takes app_id on Wayland and WM_CLASS on X11 from the name of the
        # program, and the desktop finds the menu entry <app ID>.desktop through them.
        # enableGTKAppId alone sets only a property that GNOME and KDE read.
        changes["mainBinaryName"] = APP_ID
    return changes


def main(argv: list[str]) -> int:
    if len(argv) != 2 or argv[1] not in ("azure", "none"):
        print(__doc__, file=sys.stderr)
        return 2
    json.dump(config(*argv), sys.stdout, indent=2)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

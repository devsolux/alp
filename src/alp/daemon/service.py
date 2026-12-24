from __future__ import annotations

import sys
from pathlib import Path

# nosemgrep: use-defused-xml -- escapes text, parses no XML
from xml.sax.saxutils import escape

LAUNCHD_LABEL = "com.devsolux.alp.gateway"


def launchd_log_path() -> Path:
    """The file the launchd job writes the gateway's output to.

    launchd does not expand ``~``, so the plist gets this absolute path.
    """
    return Path.home() / "Library" / "Logs" / f"{LAUNCHD_LABEL}.log"


SYSTEMD_TEMPLATE = """\
[Unit]
Description=ALP Gateway Daemon
After=network.target

[Service]
Type=simple
ExecStart={python} -m alp.daemon.gateway
Restart=on-failure
RestartSec=5

[Install]
WantedBy=default.target
"""

LAUNCHD_TEMPLATE = """\
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" \
"http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>{label}</string>
    <key>ProgramArguments</key>
    <array>
        <string>{python}</string>
        <string>-m</string>
        <string>alp.daemon.gateway</string>
    </array>
    <key>RunAtLoad</key>
    <true/>
    <key>KeepAlive</key>
    <true/>
    <key>StandardOutPath</key>
    <string>{log}</string>
    <key>StandardErrorPath</key>
    <string>{log}</string>
</dict>
</plist>
"""


def generate_systemd_service(output: Path | None = None) -> str:
    content = SYSTEMD_TEMPLATE.format(python=sys.executable)
    if output:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(content)
    return content


def generate_launchd_plist(output: Path | None = None) -> str:
    log = launchd_log_path()
    content = LAUNCHD_TEMPLATE.format(
        label=LAUNCHD_LABEL,
        python=escape(sys.executable),
        log=escape(str(log)),
    )
    if output:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(content)
        # launchd creates the log file but not its folder.
        log.parent.mkdir(parents=True, exist_ok=True)
    return content

from __future__ import annotations

import plistlib
import sys

from alp.daemon.service import LAUNCHD_LABEL, generate_launchd_plist


def test_launchd_label_uses_project_identifier():
    assert LAUNCHD_LABEL == "com.devsolux.alp.gateway"


def test_launchd_plist_is_valid_and_labelled(tmp_path):
    out = tmp_path / "LaunchAgents" / f"{LAUNCHD_LABEL}.plist"
    content = generate_launchd_plist(out)

    plist = plistlib.loads(content.encode())
    assert plist["Label"] == LAUNCHD_LABEL
    assert plist["ProgramArguments"] == [sys.executable, "-m", "alp.daemon.gateway"]
    assert out.read_text() == content

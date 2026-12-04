from __future__ import annotations

import plistlib
import sys

from click.testing import CliRunner

from alp.cli.gateway_cmd import gateway
from alp.daemon.service import LAUNCHD_LABEL, generate_launchd_plist, launchd_log_path


def test_launchd_label_uses_project_identifier():
    assert LAUNCHD_LABEL == "com.devsolux.alp.gateway"


def test_launchd_log_path_is_absolute_under_user_logs(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))

    assert launchd_log_path() == tmp_path / "Library" / "Logs" / f"{LAUNCHD_LABEL}.log"
    assert launchd_log_path().is_absolute()


def test_launchd_plist_is_valid_and_labelled(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    out = tmp_path / "Library" / "LaunchAgents" / f"{LAUNCHD_LABEL}.plist"

    content = generate_launchd_plist(out)

    plist = plistlib.loads(content.encode())
    assert plist["Label"] == LAUNCHD_LABEL
    assert plist["ProgramArguments"] == [sys.executable, "-m", "alp.daemon.gateway"]
    assert out.read_text() == content


def test_launchd_plist_writes_output_to_the_log(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    out = tmp_path / "Library" / "LaunchAgents" / f"{LAUNCHD_LABEL}.plist"

    plist = plistlib.loads(generate_launchd_plist(out).encode())

    log = str(launchd_log_path())
    assert plist["StandardOutPath"] == log
    assert plist["StandardErrorPath"] == log
    # launchd creates the file but not its folder.
    assert launchd_log_path().parent.is_dir()


def test_launchd_plist_without_output_writes_nothing(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))

    generate_launchd_plist()

    assert not (tmp_path / "Library").exists()


def test_launchd_plist_escapes_paths(tmp_path, monkeypatch):
    home = tmp_path / "R&D <team>"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(sys, "executable", str(home / "py&<3>"))

    plist = plistlib.loads(generate_launchd_plist().encode())

    assert plist["ProgramArguments"][0] == str(home / "py&<3>")
    assert plist["StandardOutPath"] == str(launchd_log_path())


def test_gateway_logs_names_the_launchd_log(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr("platform.system", lambda: "Darwin")

    result = CliRunner().invoke(gateway, ["logs"])

    assert result.exit_code == 0
    assert result.output.strip() == f"Check {launchd_log_path()}"

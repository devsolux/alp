"""The text of a release: every fact in it follows from the signing plan."""

from __future__ import annotations

import itertools
from pathlib import Path

import files
import notes
import prepare
import pytest

CHANGELOG = "## [Unreleased]\n\n- Later\n\n## [1.2.3] - 2026-12-24\n\n- A feature\n"


@pytest.fixture(autouse=True)
def changelog(tmp_path: Path, monkeypatch):
    file = tmp_path / "CHANGELOG.md"
    file.write_text(CHANGELOG)
    monkeypatch.setattr(prepare, "CHANGELOG", file)


@pytest.mark.parametrize(
    ("macos", "windows"), list(itertools.product(notes.MACOS, notes.WINDOWS))
)
def test_the_notes_say_what_is_true_for_the_plan(macos: str, windows: str):
    text = notes.notes("1.2.3", macos, windows, "devsolux/alp")
    assert "- A feature" in text and "- Later" not in text
    assert notes.MACOS[macos] in text
    assert notes.WINDOWS[windows] in text
    # A person who gets no warning needs no advice about one.
    assert ("Open Anyway" in text) is (macos != "notarized")
    assert ("Run anyway" in text) is (windows != "azure")
    assert ("## Open a downloaded copy" in text) is (
        (macos, windows) != ("notarized", "azure")
    )


def test_the_notes_explain_the_files_the_update_and_the_check():
    text = notes.notes("1.2.3", "ad-hoc", "none", "devsolux/alp")
    for name in files.names("1.2.3"):
        assert name in text or name.endswith(".app.tar.gz")
    assert "uninstall ALP first" in text
    assert "glibc 2.39" in text
    assert (
        "--certificate-identity https://github.com/devsolux/alp/.github/workflows/"
        "release.yml@refs/tags/v1.2.3" in text
    )
    assert (
        "--certificate-oidc-issuer https://token.actions.githubusercontent.com" in text
    )


def test_the_download_comes_before_soluxhub_which_people_cannot_get_yet():
    text = notes.notes("1.2.3", "notarized", "azure", "devsolux/alp")
    update = text.split("## Install and update")[1].split("\n## ")[0]
    update = " ".join(update.split())
    assert update.index("Download the file") < update.index("SoluxHub")
    assert "SoluxHub also installs and updates ALP" in update
    assert "not available to everyone yet" in update
    # Its repository is private, so a link would lead nowhere.
    assert "devsolux/soluxhub" not in text.lower()


def test_a_dry_run_shows_the_unreleased_changes():
    assert "- Later" in notes.notes("1.2.4", "ad-hoc", "none", "devsolux/alp")


def test_an_unknown_plan_is_refused(capsys):
    assert notes.main(["1.2.3", "signed", "none"]) == 2

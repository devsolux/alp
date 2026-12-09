"""Tests for the post-command "new version available" hint."""

from __future__ import annotations

import json
import sys
import time
from unittest.mock import patch

import pytest

from alp.cli import _version_check
from alp.cli._install_detect import REINSTALL_COMMAND, InstallInfo
from alp.cli._version_check import (
    _check_disabled,
    _config_disabled,
    _fetch_latest_stable,
    _get_latest_version,
    check_for_updates,
)


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch, tmp_path):
    for v in ("ALP_NO_UPDATE_CHECK", "CI", "ALP_CONFIG"):
        monkeypatch.delenv(v, raising=False)
    # Point config + cache at empty tmp paths so tests don't see the
    # developer's real ~/.alp state.
    monkeypatch.setenv("ALP_CONFIG", str(tmp_path / "no-config.toml"))
    monkeypatch.setattr(_version_check, "_CACHE_PATH", tmp_path / "version-check.json")


def _tags_response(*versions: str) -> bytes:
    """GitHub's answer for refs/tags/v: one ``ref`` per ``v<version>`` tag."""
    return json.dumps(
        [{"ref": f"refs/tags/v{v}", "object": {"type": "commit"}} for v in versions]
    ).encode()


class _FakeResponse:
    """Context-manager-able stand-in for urllib's response."""

    def __init__(self, body: bytes) -> None:
        self._body = body

    def __enter__(self) -> _FakeResponse:
        return self

    def __exit__(self, *exc) -> None:
        pass

    def read(self) -> bytes:
        return self._body


class TestCheckDisabled:
    def test_default_not_disabled(self):
        assert _check_disabled() is False

    @pytest.mark.parametrize("value", ["1", "true", "yes", "on", "anything"])
    def test_alp_no_update_check_disables(self, monkeypatch, value):
        monkeypatch.setenv("ALP_NO_UPDATE_CHECK", value)
        assert _check_disabled() is True

    @pytest.mark.parametrize("value", ["", "0", "false", "no", "off"])
    def test_falsy_does_not_disable(self, monkeypatch, value):
        monkeypatch.setenv("ALP_NO_UPDATE_CHECK", value)
        assert _check_disabled() is False

    def test_ci_env_disables_by_default(self, monkeypatch):
        monkeypatch.setenv("CI", "true")
        assert _check_disabled() is True

    def test_ci_false_does_not_disable(self, monkeypatch):
        monkeypatch.setenv("CI", "false")
        assert _check_disabled() is False


class TestConfigDisabled:
    def test_missing_file_not_disabled(self):
        assert _config_disabled() is False

    def test_auto_update_false_disables(self, monkeypatch, tmp_path):
        cfg = tmp_path / "config.toml"
        cfg.write_text("[updates]\nauto_update = false\n")
        monkeypatch.setenv("ALP_CONFIG", str(cfg))
        assert _config_disabled() is True

    def test_auto_update_true_does_not_disable(self, monkeypatch, tmp_path):
        cfg = tmp_path / "config.toml"
        cfg.write_text("[updates]\nauto_update = true\n")
        monkeypatch.setenv("ALP_CONFIG", str(cfg))
        assert _config_disabled() is False

    def test_updates_section_absent_does_not_disable(self, monkeypatch, tmp_path):
        cfg = tmp_path / "config.toml"
        cfg.write_text("[other]\nkey = 1\n")
        monkeypatch.setenv("ALP_CONFIG", str(cfg))
        assert _config_disabled() is False

    def test_malformed_toml_treated_as_optout(self, monkeypatch, tmp_path):
        """A typo in the user's config must not silently re-enable updates.

        Conservative: if the user touched the file at all, assume they meant
        to opt out and would rather see no nudge than the wrong behavior.
        """
        cfg = tmp_path / "config.toml"
        cfg.write_text("[updates\nauto_update = false\n")  # missing ]
        monkeypatch.setenv("ALP_CONFIG", str(cfg))
        assert _config_disabled() is True

    def test_alp_config_env_override(self, monkeypatch, tmp_path):
        """ALP_CONFIG should redirect the lookup, matching core.config."""
        cfg = tmp_path / "alt.toml"
        cfg.write_text("[updates]\nauto_update = false\n")
        monkeypatch.setenv("ALP_CONFIG", str(cfg))
        assert _check_disabled() is True


class TestFetchLatestStable:
    def test_picks_highest_non_dev_release(self):
        body = _tags_response("1.0.0", "1.0.1", "1.0.2.dev500", "1.0.2.dev499")
        with patch("urllib.request.urlopen", return_value=_FakeResponse(body)):
            assert _fetch_latest_stable() == "1.0.1"

    def test_no_stable_release_means_no_update(self):
        """Only stable releases are offered, even when nothing else is tagged."""
        body = _tags_response("1.0.0.dev1", "1.0.0rc1")
        with patch("urllib.request.urlopen", return_value=_FakeResponse(body)):
            assert _fetch_latest_stable() is None

    def test_post_release_is_stable(self):
        body = _tags_response("1.0.0", "1.0.0.post1")
        with patch("urllib.request.urlopen", return_value=_FakeResponse(body)):
            assert _fetch_latest_stable() == "1.0.0.post1"

    def test_only_v_tags_count(self):
        """Desktop tags, branches and malformed entries are never releases."""
        body = json.dumps(
            [
                {"ref": "refs/tags/v1.0.0"},
                {"ref": "refs/tags/desktop-v9.0.0"},
                {"ref": "refs/heads/v5.0.0"},
                {"ref": 7},
                "refs/tags/v8.0.0",
            ]
        ).encode()
        with patch("urllib.request.urlopen", return_value=_FakeResponse(body)):
            assert _fetch_latest_stable() == "1.0.0"

    def test_unexpected_answer_returns_none(self):
        body = json.dumps({"message": "Not Found"}).encode()
        with patch("urllib.request.urlopen", return_value=_FakeResponse(body)):
            assert _fetch_latest_stable() is None

    def test_asks_github_for_the_release_tags_without_credentials(self):
        body = _tags_response("1.0.0")
        with patch(
            "urllib.request.urlopen", return_value=_FakeResponse(body)
        ) as mock_open:
            _fetch_latest_stable()
        request = mock_open.call_args.args[0]
        assert request.full_url == (
            "https://api.github.com/repos/devsolux/alp/git/matching-refs/tags/v"
        )
        assert "pypi" not in request.full_url
        assert request.get_header("Authorization") is None
        assert request.get_header("Cookie") is None

    def test_without_packaging_nothing_is_fetched(self):
        with (
            patch.dict(sys.modules, {"packaging.version": None}),
            patch("urllib.request.urlopen") as mock_open,
        ):
            assert _fetch_latest_stable() is None
        mock_open.assert_not_called()

    def test_skips_invalid_version_strings(self):
        body = _tags_response("1.0.0", "garbage-version", "1.1.0")
        with patch("urllib.request.urlopen", return_value=_FakeResponse(body)):
            assert _fetch_latest_stable() == "1.1.0"

    def test_network_error_returns_none(self):
        with patch("urllib.request.urlopen", side_effect=OSError("offline")):
            assert _fetch_latest_stable() is None

    def test_filters_prereleases(self):
        body = _tags_response("1.0.0", "1.1.0rc1", "1.1.0b2")
        with patch("urllib.request.urlopen", return_value=_FakeResponse(body)):
            assert _fetch_latest_stable() == "1.0.0"


class TestGetLatestVersion:
    def test_fresh_cache_short_circuits_network(self, tmp_path):
        cache = _version_check._CACHE_PATH
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(
            json.dumps({"last_check": time.time(), "latest_version": "9.9.9"})
        )
        with patch("urllib.request.urlopen") as mock_open:
            assert _get_latest_version("1.0.0") == "9.9.9"
            mock_open.assert_not_called()

    def test_stale_cache_refetches(self, tmp_path):
        cache = _version_check._CACHE_PATH
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(
            json.dumps({"last_check": time.time() - 999_999, "latest_version": "0.0.1"})
        )
        body = _tags_response("1.2.3")
        with patch("urllib.request.urlopen", return_value=_FakeResponse(body)):
            assert _get_latest_version("1.0.0") == "1.2.3"

    def test_empty_version_is_not_cached(self, tmp_path):
        """An answer without a release tag must not poison the cache for 24h."""
        cache = _version_check._CACHE_PATH
        body = _tags_response()
        with patch("urllib.request.urlopen", return_value=_FakeResponse(body)):
            assert _get_latest_version("1.0.0") is None
        assert not cache.exists(), "empty version must not be written to cache"

    @pytest.mark.parametrize("cached", ["9.9.9rc1", "9.9.9.dev3", "not-a-version"])
    def test_cached_non_stable_version_is_ignored(self, cached):
        cache = _version_check._CACHE_PATH
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(
            json.dumps({"last_check": time.time(), "latest_version": cached})
        )
        body = _tags_response("1.2.3", "9.9.9rc1")
        with patch("urllib.request.urlopen", return_value=_FakeResponse(body)):
            assert _get_latest_version("1.0.0") == "1.2.3"

    def test_cached_empty_string_returns_none(self, tmp_path):
        """A cached empty string (no stable release) returns None without a fetch."""
        cache = _version_check._CACHE_PATH
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps({"last_check": time.time(), "latest_version": ""}))
        with patch("urllib.request.urlopen") as mock_open:
            assert _get_latest_version("1.0.0") is None
            mock_open.assert_not_called()


class TestCheckForUpdates:
    @pytest.mark.parametrize(
        "version", ["0.0.0+unknown", "0.0.1.dev1+unknown.gc1af3c94"]
    )
    def test_unknown_source_version_never_prompts_or_fetches(
        self, monkeypatch, version
    ):
        monkeypatch.setattr("alp.__version__", version)
        with patch("alp.cli._version_check._get_latest_version") as latest:
            _version_check._do_check()
        latest.assert_not_called()

    @pytest.mark.parametrize(
        ("current", "releases", "offered"),
        [
            ("1.0.0", ["1.0.0", "1.0.1"], "1.0.1"),
            # A pre-release or dev build is never offered, however new.
            ("1.0.0", ["1.0.0", "1.1.0rc1", "1.1.0.dev9"], None),
            # A dev build of the next release is offered that release once it ships.
            ("1.0.1.dev4", ["1.0.0", "1.0.1"], "1.0.1"),
            ("1.0.1.dev4", ["1.0.0"], None),
        ],
    )
    def test_only_a_newer_stable_release_is_offered(
        self, monkeypatch, capsys, current, releases, offered
    ):
        monkeypatch.setattr("alp.__version__", current)
        body = _tags_response(*releases)
        with patch("urllib.request.urlopen", return_value=_FakeResponse(body)):
            _version_check._do_check()
        err = capsys.readouterr().err
        if offered:
            assert f"v{current} → v{offered}" in err
        else:
            assert err == ""

    @pytest.mark.parametrize(
        ("kind", "command", "alternative"),
        [
            ("editable-git", "alp self-update", False),
            ("uv-tool", "uv tool upgrade alp", True),
            ("package", REINSTALL_COMMAND, False),
            ("unknown", REINSTALL_COMMAND, False),
        ],
    )
    def test_notice_names_the_update_for_the_install(
        self, monkeypatch, capsys, kind, command, alternative
    ):
        monkeypatch.setattr("alp.__version__", "1.0.0")
        info = InstallInfo(kind=kind, upgrade_command=command)
        body = _tags_response("1.0.1")
        with (
            patch("urllib.request.urlopen", return_value=_FakeResponse(body)),
            patch("alp.cli._install_detect.detect_install", return_value=info),
        ):
            _version_check._do_check()
        err = capsys.readouterr().err
        assert f"Update: {command}" in err
        assert ("Or run: alp self-update" in err) is alternative
        assert "pip install" not in err

    @patch("alp.cli._version_check._do_check")
    def test_runs_for_ask_command(self, mock_do):
        check_for_updates("ask")
        mock_do.assert_called_once()

    @patch("alp.cli._version_check._do_check")
    def test_runs_for_doctor_command(self, mock_do):
        """Widened list: doctor wasn't checked before."""
        check_for_updates("doctor")
        mock_do.assert_called_once()

    @patch("alp.cli._version_check._do_check")
    def test_skips_unknown_command(self, mock_do):
        check_for_updates("_bootstrap")
        mock_do.assert_not_called()

    @patch("alp.cli._version_check._do_check")
    def test_ci_env_short_circuits_widely(self, mock_do, monkeypatch):
        monkeypatch.setenv("CI", "1")
        check_for_updates("ask")
        mock_do.assert_not_called()

    @patch(
        "alp.cli._version_check._do_check",
        side_effect=Exception("boom"),
    )
    def test_exception_in_do_check_never_propagates(self, mock_do):
        # Best-effort: a broken check must not break the user's command.
        check_for_updates("ask")
        mock_do.assert_called_once()

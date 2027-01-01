"""Tests for the env-aware ALP home-directory resolver (issue #462).

Covers the single-root consolidation: ``$ALP_HOME`` >
``$XDG_DATA_HOME/alp`` > ``~/.alp``, the default (no env => exactly
``~/.alp``), and the source-tree rejection guard.
"""

from __future__ import annotations

import functools
import os
from dataclasses import fields, is_dataclass
from pathlib import Path
from types import SimpleNamespace

import pytest

from alp.core import paths


def _clear_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Remove every env var that influences home resolution."""
    for var in (
        "ALP_HOME",
        "XDG_DATA_HOME",
        "XDG_CONFIG_HOME",
        "XDG_CACHE_HOME",
    ):
        monkeypatch.delenv(var, raising=False)


class TestGetConfigDir:
    """Precedence and default of get_config_dir()."""

    def test_default_when_unset_is_home_dot_alp(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # With nothing set, the resolved dir is exactly ~/.alp.
        _clear_env(monkeypatch)
        assert paths.get_config_dir() == (Path.home() / ".alp").resolve()

    def test_respects_alp_home(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _clear_env(monkeypatch)
        custom = tmp_path / "alp-home"
        monkeypatch.setenv("ALP_HOME", str(custom))
        assert paths.get_config_dir() == custom.resolve()

    def test_respects_xdg_data_home(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _clear_env(monkeypatch)
        monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
        # Single nested 'alp' dir under XDG_DATA_HOME.
        assert paths.get_config_dir() == (tmp_path / "alp").resolve()

    def test_alp_home_wins_over_xdg(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _clear_env(monkeypatch)
        home = tmp_path / "home_wins"
        monkeypatch.setenv("ALP_HOME", str(home))
        monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg_loses"))
        assert paths.get_config_dir() == home.resolve()

    def test_expands_user_in_alp_home(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _clear_env(monkeypatch)
        monkeypatch.setenv("ALP_HOME", "~/relocated-alp")
        assert paths.get_config_dir() == (Path.home() / "relocated-alp").resolve()

    def test_returns_absolute_path(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _clear_env(monkeypatch)
        monkeypatch.setenv("ALP_HOME", str(tmp_path / "rel"))
        assert paths.get_config_dir().is_absolute()


class TestDerivedDirs:
    """config_path / data_dir / cache_dir all hang off the single root."""

    def test_config_path(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        _clear_env(monkeypatch)
        monkeypatch.setenv("ALP_HOME", str(tmp_path / "alp-home"))
        assert (
            paths.get_config_path() == (tmp_path / "alp-home" / "config.toml").resolve()
        )

    def test_data_dir_equals_config_dir(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _clear_env(monkeypatch)
        monkeypatch.setenv("ALP_HOME", str(tmp_path / "alp-home"))
        assert paths.get_data_dir() == paths.get_config_dir()

    def test_cache_dir_is_nested_cache(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _clear_env(monkeypatch)
        monkeypatch.setenv("ALP_HOME", str(tmp_path / "alp-home"))
        assert paths.get_cache_dir() == (tmp_path / "alp-home" / "cache").resolve()

    def test_cache_dir_under_xdg(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _clear_env(monkeypatch)
        monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
        assert paths.get_cache_dir() == (tmp_path / "alp" / "cache").resolve()


class TestSourceTreeRejection:
    """A home pointing inside the repo must fail loudly (REVIEW.md)."""

    def test_rejects_path_inside_source_tree(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _clear_env(monkeypatch)
        source_root = paths._find_source_root()
        assert source_root is not None  # We must be running inside the repo.
        monkeypatch.setenv("ALP_HOME", str(source_root / "junk_dir"))
        with pytest.raises(paths.ConfigurationError, match="inside the source tree"):
            paths.get_config_dir()


class TestDefaultConstantsHonorEnv:
    """The DEFAULT_CONFIG_* constants route through the env-aware resolver.

    Guards the split-brain bug from #462, where the constant ignored
    ALP_HOME. The constant is resolved once at import (the
    install-script model, where the env is set before the process starts), and
    every instance-level default goes through ``get_config_dir()`` so it honors
    the override. ``DEFAULT_CONFIG_DIR`` is a real attribute so tests can
    ``monkeypatch.setattr`` it.
    """

    def test_constant_matches_resolver_at_import(self) -> None:
        from alp.core import config

        # The constant is the import-time resolution of the same function.
        assert config.DEFAULT_CONFIG_DIR == paths.get_config_dir()
        assert config.DEFAULT_CONFIG_PATH == paths.get_config_path()

    def test_constant_is_a_real_settable_attribute(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Install/CLI tests monkeypatch this attribute directly; it must be a
        # real module attribute (not __getattr__-only) for setattr/undo to work.
        from alp.core import config

        monkeypatch.setattr(config, "DEFAULT_CONFIG_DIR", tmp_path / "patched")
        assert config.DEFAULT_CONFIG_DIR == tmp_path / "patched"

    def test_dataclass_defaults_reflect_env(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Config dataclass field defaults must resolve under the override at
        # instantiation time, not freeze ~/.alp at import.
        _clear_env(monkeypatch)
        from alp.core.config import SessionConfig, StorageConfig

        monkeypatch.setenv("ALP_HOME", str(tmp_path / "alp-home"))
        root = (tmp_path / "alp-home").resolve()
        assert StorageConfig().db_path == str(root / "memory.db")
        assert SessionConfig().db_path == str(root / "sessions.db")

    def test_downstream_consumer_honors_env(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # End-to-end: a non-config subsystem (credentials) resolves under the
        # custom root, proving the override is not split-brain.
        _clear_env(monkeypatch)
        from alp.core import credentials

        monkeypatch.setenv("ALP_HOME", str(tmp_path / "alp-home"))
        assert (
            credentials._default_path()
            == (tmp_path / "alp-home" / "credentials.toml").resolve()
        )

    def test_constant_never_resolves_to_the_real_developer_home(self) -> None:
        """Regression for #787: DEFAULT_CONFIG_DIR is resolved once, at the
        first import of alp.core.config anywhere in the test
        session -- which happens via tests/conftest.py, before any test
        body runs. If conftest.py doesn't set ALP_HOME before that
        import, this constant (and the ~45 modules that reference it)
        permanently binds to the developer's real ~/.alp for the
        rest of the run, so tests touching e.g. AgentConfigEvolver or
        LearningOrchestrator read/write real files there.

        No monkeypatching here on purpose: this checks the *actual*
        session-wide value tests/conftest.py's import-time setup already
        produced, not a value manufactured by this test.
        """
        from alp.core.config import DEFAULT_CONFIG_DIR

        real_home = (Path.home() / ".alp").resolve()
        assert DEFAULT_CONFIG_DIR != real_home
        assert "ALP_CONFIG" not in os.environ


def _path_settings(target, prefix: str = "") -> list[tuple[str, type]]:
    """Every ``*_path``, ``*_dir`` and ``*_dirs`` key of the config tree."""
    found = []
    for item in fields(target):
        value = getattr(target, item.name)
        if is_dataclass(value):
            found += _path_settings(value, f"{prefix}{item.name}.")
        elif item.name.endswith(("_path", "_dir", "_dirs")):
            found.append((prefix + item.name, type(value)))
    return found


class TestHomeInPathSettings:
    """``~`` works in every path setting, and the file keeps it."""

    def test_every_path_setting_expands(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from alp.core.config import ALPConfig, load_config

        settings = _path_settings(ALPConfig())
        keys = [key for key, _ in settings]
        for expected in (
            "telemetry.db_path",
            "agent_manager.db_path",
            "sessions.db_path",
            "scheduler.db_path",
            "security.audit_log_path",
            "security.capabilities.policy_path",
            "security.allowed_dirs",
        ):
            assert expected in keys

        home = tmp_path / "home"
        monkeypatch.setenv("HOME", str(home))
        monkeypatch.setenv("USERPROFILE", str(home))
        config_path = tmp_path / "config.toml"
        config_path.write_text(
            "\n".join(
                f'{key} = ["~/mine"]' if kind is list else f'{key} = "~/mine"'
                for key, kind in settings
            )
        )

        config = load_config(config_path)
        for key, kind in settings:
            value = functools.reduce(getattr, key.split("."), config)
            expected = str(home / "mine")
            assert value == ([expected] if kind is list else expected), key

    def test_saving_a_setting_keeps_the_tilde(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """ALP_CONFIG itself may also start with ``~``, for reads and writes."""
        from click.testing import CliRunner

        from alp.cli import cli
        from alp.core.config import load_config
        from alp.mcp.servers_file import locate_servers_file

        home = tmp_path / "home"
        home.mkdir()
        monkeypatch.setenv("HOME", str(home))
        monkeypatch.setenv("USERPROFILE", str(home))
        monkeypatch.setenv("ALP_CONFIG", "~/mine.toml")
        monkeypatch.chdir(tmp_path)
        (home / "mine.toml").write_text('[telemetry]\ndb_path = "~/t.db"\n')

        load_config.cache_clear()
        assert load_config().telemetry.db_path == str(home / "t.db")
        result = CliRunner().invoke(cli, ["config", "set", "traces.enabled", "true"])
        assert result.exit_code == 0, result.output

        saved = (home / "mine.toml").read_text()
        assert 'db_path = "~/t.db"' in saved
        assert "enabled = true" in saved
        assert not (tmp_path / "~").exists()
        # Settings that name no file of their own belong to the active one.
        mcp = SimpleNamespace(servers="")
        servers = locate_servers_file(SimpleNamespace(tools=SimpleNamespace(mcp=mcp)))
        assert servers.config_path == home / "mine.toml"
        load_config.cache_clear()

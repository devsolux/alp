"""Tests for ``alp init --config`` option (regression for #768).

The ``--config`` option is declared with ``click.Path`` and the command body
uses the value as a :class:`pathlib.Path` (``config.read_text()`` /
``config.write_text()``). Without ``path_type=Path`` Click hands the callback a
plain ``str``, so every invocation of ``--config`` crashed with
``AttributeError: 'str' object has no attribute 'read_text'``.
"""

from __future__ import annotations

from pathlib import Path
from unittest import mock

import pytest
from click.testing import CliRunner

from alp.cli import cli

_NO_DL = "--no-download"


class TestInitConfig:
    def test_init_config_installs_provided_file(self, tmp_path: Path) -> None:
        """alp init --config <file> activates it at the canonical path.

        Regression for #768: the callback receives a Path and can call
        ``read_text()`` / ``write_text()`` on it.
        """
        provided = tmp_path / "some-config.toml"
        supplied_content = '[engine]\nname = "ollama"\n'
        provided.write_text(supplied_content, encoding="utf-8")

        config_dir = tmp_path / ".alp"
        config_path = config_dir / "config.toml"  # absent -> passes the exists() guard
        with (
            mock.patch("alp.cli.init_cmd.DEFAULT_CONFIG_DIR", config_dir),
            mock.patch("alp.cli.init_cmd.get_active_config_path", lambda: config_path),
            mock.patch("alp.cli.init_cmd.PrivacyScanner"),
        ):
            result = CliRunner().invoke(
                cli, ["init", "--config", str(provided), _NO_DL]
            )

        assert result.exception is None, result.output
        assert result.exit_code == 0
        assert config_path.read_text(encoding="utf-8") == supplied_content
        # Treat the supplied file as input: init must not rewrite it.
        assert provided.read_text(encoding="utf-8") == supplied_content

    def test_init_config_digest_updates_installed_copy(self, tmp_path: Path) -> None:
        """Post-processing applies to the active copy, not the input file."""
        provided = tmp_path / "some-config.toml"
        supplied_content = '[engine]\nname = "ollama"\n'
        provided.write_text(supplied_content, encoding="utf-8")
        config_dir = tmp_path / ".alp"
        config_path = config_dir / "config.toml"

        with (
            mock.patch("alp.cli.init_cmd.DEFAULT_CONFIG_DIR", config_dir),
            mock.patch("alp.cli.init_cmd.get_active_config_path", lambda: config_path),
            mock.patch("alp.cli.init_cmd.PrivacyScanner"),
        ):
            result = CliRunner().invoke(
                cli,
                [
                    "init",
                    "--config",
                    str(provided),
                    "--digest",
                    _NO_DL,
                ],
            )

        assert result.exception is None, result.output
        assert result.exit_code == 0
        assert "[digest]" in config_path.read_text(encoding="utf-8")
        assert provided.read_text(encoding="utf-8") == supplied_content

    def test_init_config_rejects_directory(self, tmp_path: Path) -> None:
        """A directory is rejected by Click (dir_okay=False), not by a later crash."""
        a_dir = tmp_path / "not-a-file"
        a_dir.mkdir()

        result = CliRunner().invoke(cli, ["init", "--config", str(a_dir), _NO_DL])

        # Click usage error (exit 2), and specifically NOT the AttributeError crash.
        assert result.exit_code == 2
        assert not isinstance(result.exception, AttributeError)


@pytest.mark.parametrize("command", ["init", "quickstart", "_bootstrap"])
def test_setup_writes_the_config_that_alp_loads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    """Regression: with ALP_CONFIG set, the setup wrote a file nothing read."""
    from alp.core import config as config_module

    default = tmp_path / "home" / "config.toml"
    monkeypatch.setattr(config_module, "DEFAULT_CONFIG_DIR", default.parent)
    monkeypatch.setattr(config_module, "DEFAULT_CONFIG_PATH", default)
    monkeypatch.setattr("alp.cli.init_cmd.DEFAULT_CONFIG_DIR", default.parent)
    monkeypatch.setattr("alp.cli.init_cmd.PrivacyScanner", mock.MagicMock())
    monkeypatch.setattr(
        "alp.cli.quickstart_cmd._check_engine_health", lambda _engine: False
    )
    monkeypatch.setattr("alp.cli.quickstart_cmd._discover_healthy_engines", list)
    active = tmp_path / "other" / "alp.toml"
    monkeypatch.setenv("ALP_CONFIG", str(active))
    options = {
        "init": ["--engine", "llamacpp", "--no-download"],
        "quickstart": [],
        "_bootstrap": ["--write-config"],
    }

    CliRunner().invoke(cli, [command, *options[command]])

    assert "[engine]" in active.read_text(encoding="utf-8")
    assert not default.exists()

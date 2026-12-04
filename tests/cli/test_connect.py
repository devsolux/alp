"""Tests for ``alp connect`` CLI command."""

from __future__ import annotations

from unittest import mock

from click.testing import CliRunner

from alp.cli import cli


def test_connect_list_no_connectors() -> None:
    """--list with an empty registry shows a 'no connectors' message."""
    runner = CliRunner()
    with mock.patch(
        "alp.cli.connect_cmd.connect.__wrapped__"
        if hasattr(cli, "__wrapped__")
        else "alp.core.registry.ConnectorRegistry.items",
        return_value=(),
    ):
        with mock.patch(
            "alp.core.registry.ConnectorRegistry.items",
            return_value=(),
        ):
            result = runner.invoke(cli, ["connect", "--list"])

    assert result.exit_code == 0
    assert "No connectors registered" in result.output


def test_connect_list_with_connector(tmp_path: object) -> None:
    """--list with a connector registered shows it in the table."""
    runner = CliRunner()

    # Build a minimal mock connector class
    mock_cls = mock.MagicMock()
    mock_cls.auth_type = "filesystem"
    mock_instance = mock.MagicMock()
    mock_instance.is_connected.return_value = True
    mock_cls.return_value = mock_instance

    with mock.patch(
        "alp.core.registry.ConnectorRegistry.items",
        return_value=(("obsidian", mock_cls),),
    ):
        result = runner.invoke(cli, ["connect", "--list"])

    assert result.exit_code == 0
    assert "obsidian" in result.output


def test_connect_help() -> None:
    """--help exits 0 and mentions the word 'connect'."""
    runner = CliRunner()
    result = runner.invoke(cli, ["connect", "--help"])
    assert result.exit_code == 0
    assert "connect" in result.output.lower()


def test_connect_specific_source(tmp_path: object) -> None:
    """connect --path /nonexistent obsidian shows an error gracefully."""
    runner = CliRunner()

    mock_cls = mock.MagicMock()
    mock_cls.auth_type = "filesystem"
    mock_instance = mock.MagicMock()
    # Path does not exist -> is_connected returns False
    mock_instance.is_connected.return_value = False
    mock_cls.return_value = mock_instance

    with (
        mock.patch(
            "alp.core.registry.ConnectorRegistry.contains",
            return_value=True,
        ),
        mock.patch(
            "alp.core.registry.ConnectorRegistry.get",
            return_value=mock_cls,
        ),
    ):
        # --path before the positional source arg (standard Click group behaviour)
        result = runner.invoke(cli, ["connect", "--path", "/nonexistent", "obsidian"])

    assert result.exit_code == 0
    # Should mention the source and give an indication something went wrong
    assert "obsidian" in result.output or "nonexistent" in result.output


def test_connect_disconnect() -> None:
    """--disconnect gmail exits 0."""
    runner = CliRunner()

    mock_cls = mock.MagicMock()
    mock_instance = mock.MagicMock()
    mock_cls.return_value = mock_instance

    with (
        mock.patch(
            "alp.core.registry.ConnectorRegistry.contains",
            return_value=True,
        ),
        mock.patch(
            "alp.core.registry.ConnectorRegistry.get",
            return_value=mock_cls,
        ),
    ):
        result = runner.invoke(cli, ["connect", "--disconnect", "gmail"])

    assert result.exit_code == 0
    mock_instance.disconnect.assert_called_once()


def test_connect_token_is_owner_only_and_not_copied_to_cwd(tmp_path) -> None:
    """A personal access token is written 0600 under the config dir only.

    The token branch used to write ``connectors/<source>.json`` with the
    process umask (usually world-readable) and pass the bare source name to
    ``save_tokens()``, which wrote a second copy into the working directory.
    """
    import os
    import stat

    config_dir = tmp_path / "home"
    work_dir = tmp_path / "work"
    work_dir.mkdir()

    mock_cls = mock.MagicMock()
    mock_cls.auth_type = "token"
    mock_cls.return_value.is_connected.return_value = False

    runner = CliRunner()
    old_cwd = os.getcwd()
    os.chdir(work_dir)
    try:
        with (
            mock.patch("alp.core.config.DEFAULT_CONFIG_DIR", config_dir),
            mock.patch(
                "alp.core.registry.ConnectorRegistry.contains", return_value=True
            ),
            mock.patch(
                "alp.core.registry.ConnectorRegistry.get", return_value=mock_cls
            ),
        ):
            result = runner.invoke(cli, ["connect", "oura"], input="pat-secret\n")
    finally:
        os.chdir(old_cwd)

    assert result.exit_code == 0, result.output
    assert "connected successfully" in result.output
    token_file = config_dir / "connectors" / "oura.json"
    assert token_file.read_text(encoding="utf-8").count("pat-secret") == 1
    assert stat.S_IMODE(token_file.stat().st_mode) == 0o600
    assert list(work_dir.iterdir()) == []

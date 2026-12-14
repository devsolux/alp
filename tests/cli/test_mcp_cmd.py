"""``alp mcp serve`` option handling (the wire behaviour is in tests/mcp)."""

from __future__ import annotations

import click
import pytest
from click.testing import CliRunner

from alp.cli import cli, mcp_cmd
from alp.core.config import load_config


@pytest.fixture
def home(tmp_path, monkeypatch):
    config_path = tmp_path / "config.toml"
    config_path.write_text("", encoding="utf-8")
    monkeypatch.setenv("ALP_CONFIG", str(config_path))
    monkeypatch.setenv("ALP_HOME", str(tmp_path / "home"))
    load_config.cache_clear()
    yield tmp_path
    load_config.cache_clear()


def test_cli_defaults_match_the_server_modules():
    from alp.mcp import http_server, server

    assert mcp_cmd.DEFAULT_HOST == http_server.DEFAULT_HOST
    assert mcp_cmd.DEFAULT_PORT == http_server.DEFAULT_PORT
    assert mcp_cmd.DEFAULT_PATH == http_server.DEFAULT_PATH
    assert mcp_cmd.DEFAULT_EXPOSED_TOOLS == server.DEFAULT_EXPOSED_TOOLS


def test_help_names_the_revision_and_transports():
    result = CliRunner().invoke(cli, ["mcp", "--help"])
    assert result.exit_code == 0
    assert "2026-07-28" in result.output
    result = CliRunner().invoke(cli, ["mcp", "serve", "--help"])
    assert result.exit_code == 0
    assert "stdio" in result.output and "streamable-http" in result.output
    assert "sse" not in result.output.lower()


@pytest.mark.parametrize("transport", ["sse", "http+sse", "websocket"])
def test_legacy_transports_do_not_exist(transport):
    result = CliRunner().invoke(cli, ["mcp", "serve", "--transport", transport])
    assert result.exit_code == 2


@pytest.mark.parametrize("host", ["0.0.0.0", "::", "192.168.1.5", "example.com"])
def test_non_loopback_host_is_refused_before_loading_anything(monkeypatch, host):
    monkeypatch.setattr(
        mcp_cmd, "_build_server", lambda *a: pytest.fail("built a server")
    )
    result = CliRunner().invoke(
        cli, ["mcp", "serve", "--transport", "streamable-http", "--host", host]
    )
    assert result.exit_code == 2
    assert "--host" in result.output


def test_relative_path_is_refused(monkeypatch):
    monkeypatch.setattr(
        mcp_cmd, "_build_server", lambda *a: pytest.fail("built a server")
    )
    result = CliRunner().invoke(
        cli, ["mcp", "serve", "--transport", "streamable-http", "--path", "mcp"]
    )
    assert result.exit_code == 2


def test_port_range(monkeypatch):
    result = CliRunner().invoke(
        cli, ["mcp", "serve", "--transport", "streamable-http", "--port", "70000"]
    )
    assert result.exit_code == 2


def test_build_server_serves_the_defaults(home):
    server = mcp_cmd._build_server("stdio", ())
    assert server.tool_names == ["calculator", "think"]


def test_build_server_refuses_effectful_tools(home, capsys):
    with pytest.raises(click.ClickException, match="No requested tool"):
        mcp_cmd._build_server("stdio", ("shell_exec", "file_write"))
    err = capsys.readouterr().err
    assert "Not serving shell_exec" in err
    assert "Not serving file_write" in err


def test_build_server_http_refuses_capability_tools(home, capsys):
    server = mcp_cmd._build_server("streamable-http", ("calculator", "file_read"))
    assert server.tool_names == ["calculator"]
    assert "Not serving file_read" in capsys.readouterr().err
    server = mcp_cmd._build_server("stdio", ("calculator", "file_read"))
    assert server.tool_names == ["calculator", "file_read"]


def test_mcp_skips_the_update_check():
    from alp.cli import _should_skip_update_check

    ctx = click.Context(cli)
    ctx.invoked_subcommand = "mcp"
    assert _should_skip_update_check(ctx, ["mcp", "serve"])

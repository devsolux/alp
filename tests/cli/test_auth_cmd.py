"""``alp auth create-key`` / ``revoke-key`` edit only ``[server.auth]``."""

from __future__ import annotations

import re
import stat
import tomllib
from pathlib import Path

import pytest
from click.testing import CliRunner

from alp.cli import cli

_OTHER_TABLES = """\
[engine.litellm]
api_key = "sk-provider-secret"

[server.auth]
api_key = "alp_sk_old"

[channel.sendblue]
api_key = "sb-secret"
"""


def _run(config_path: Path, *args: str):
    env = {"ALP_CONFIG": str(config_path)}
    return CliRunner().invoke(cli, ["auth", *args], env=env)


def _load(path: Path) -> dict:
    return tomllib.loads(path.read_text(encoding="utf-8"))


def test_create_key_replaces_only_the_server_auth_key(tmp_path: Path) -> None:
    config = tmp_path / "config.toml"
    config.write_text(_OTHER_TABLES, encoding="utf-8")

    result = _run(config, "create-key")

    assert result.exit_code == 0, result.output
    data = _load(config)
    assert data["engine"]["litellm"]["api_key"] == "sk-provider-secret"
    assert data["channel"]["sendblue"]["api_key"] == "sb-secret"
    new_key = data["server"]["auth"]["api_key"]
    assert new_key.startswith("alp_sk_") and new_key in result.output


def test_print_only_prints_just_the_key_and_stores_nothing(tmp_path: Path) -> None:
    """``ALP_API_KEY=$(alp auth create-key --print-only)`` needs exactly this."""
    config = tmp_path / "config.toml"
    config.write_text(_OTHER_TABLES, encoding="utf-8")

    result = _run(config, "create-key", "--print-only")

    assert result.exit_code == 0, result.output
    assert re.fullmatch(r"alp_sk_\S+\n", result.output)
    assert config.read_text(encoding="utf-8") == _OTHER_TABLES


def test_create_key_adds_missing_line_to_existing_table(tmp_path: Path) -> None:
    # [server.auth] without an api_key line must get one, not a false "stored".
    config = tmp_path / "config.toml"
    config.write_text("[server.auth]\n# no key yet\n\n[server]\nport = 9000\n")

    result = _run(config, "create-key")

    assert result.exit_code == 0, result.output
    data = _load(config)
    assert data["server"]["auth"]["api_key"].startswith("alp_sk_")
    assert data["server"]["port"] == 9000


def test_create_key_appends_table_to_file_without_trailing_newline(
    tmp_path: Path,
) -> None:
    config = tmp_path / "config.toml"
    config.write_text("[server]\nport = 9000", encoding="utf-8")

    result = _run(config, "create-key")

    assert result.exit_code == 0, result.output
    data = _load(config)
    assert data["server"]["port"] == 9000
    assert data["server"]["auth"]["api_key"].startswith("alp_sk_")


def test_create_key_writes_owner_only_file(tmp_path: Path) -> None:
    config = tmp_path / "config.toml"

    result = _run(config, "create-key")

    assert result.exit_code == 0, result.output
    assert stat.S_IMODE(config.stat().st_mode) == 0o600
    assert _load(config)["server"]["auth"]["api_key"].startswith("alp_sk_")


def test_create_key_refuses_a_config_it_cannot_edit(tmp_path: Path) -> None:
    # An inline auth table cannot take a second [server.auth] header; the file
    # must stay as it was and the command must fail instead of claiming success.
    original = '[server]\nauth = { api_key = "alp_sk_old" }\n'
    config = tmp_path / "config.toml"
    config.write_text(original, encoding="utf-8")

    result = _run(config, "create-key")

    assert result.exit_code != 0
    assert "by hand" in result.output
    assert config.read_text(encoding="utf-8") == original


def test_revoke_key_clears_only_the_server_auth_key(tmp_path: Path) -> None:
    config = tmp_path / "config.toml"
    config.write_text(_OTHER_TABLES, encoding="utf-8")

    result = _run(config, "revoke-key")

    assert result.exit_code == 0, result.output
    data = _load(config)
    assert data["server"]["auth"]["api_key"] == ""
    assert data["engine"]["litellm"]["api_key"] == "sk-provider-secret"
    assert data["channel"]["sendblue"]["api_key"] == "sb-secret"


@pytest.mark.parametrize(
    "content", ["", '[engine.litellm]\napi_key = "sk-provider-secret"\n']
)
def test_revoke_key_without_server_key_changes_nothing(
    tmp_path: Path, content: str
) -> None:
    config = tmp_path / "config.toml"
    config.write_text(content, encoding="utf-8")

    result = _run(config, "revoke-key")

    assert result.exit_code == 0, result.output
    assert "No API key found" in result.output
    assert config.read_text(encoding="utf-8") == content


def test_show_json_hides_the_server_key(tmp_path: Path) -> None:
    config = tmp_path / "config.toml"
    config.write_text(_OTHER_TABLES, encoding="utf-8")

    result = CliRunner().invoke(
        cli, ["config", "show", "--json"], env={"ALP_CONFIG": str(config)}
    )

    assert result.exit_code == 0, result.output
    assert "alp_sk_old" not in result.output
    assert '"api_key": "***"' in result.output

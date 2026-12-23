"""Tests for ``alp config set`` command."""

from __future__ import annotations

import os
import tomllib
from pathlib import Path
from unittest import mock

import pytest
from click.testing import CliRunner

from alp.cli import cli


class TestConfigSet:
    def test_set_creates_config_file(self, tmp_path: Path) -> None:
        """config set creates config.toml if it doesn't exist."""
        config_file = tmp_path / "config.toml"
        env = {"ALP_CONFIG": str(config_file)}
        with mock.patch.dict(os.environ, env):
            result = CliRunner().invoke(
                cli, ["config", "set", "engine.default", "vllm"]
            )
        assert result.exit_code == 0
        assert config_file.exists()
        content = config_file.read_text()
        assert "vllm" in content

    def test_set_engine_ollama_host(self, tmp_path: Path) -> None:
        """config set writes engine.ollama.host correctly."""
        config_file = tmp_path / "config.toml"
        config_file.write_text('[engine]\ndefault = "ollama"\n')
        env = {"ALP_CONFIG": str(config_file)}
        with (
            mock.patch.dict(os.environ, env),
            mock.patch("alp.cli.config_cmd.httpx"),
        ):
            result = CliRunner().invoke(
                cli,
                ["config", "set", "engine.ollama.host", "http://192.168.1.50:11434"],
            )
        assert result.exit_code == 0
        content = config_file.read_text()
        assert "http://192.168.1.50:11434" in content

    def test_set_stores_a_setting_that_is_unset_by_default(
        self, tmp_path: Path
    ) -> None:
        config_file = tmp_path / "config.toml"
        with mock.patch.dict(os.environ, {"ALP_CONFIG": str(config_file)}):
            for key, value in (("top_p", "0.9"), ("top_k", "40")):
                result = CliRunner().invoke(
                    cli, ["config", "set", f"intelligence.{key}", value]
                )
                assert result.exit_code == 0, result.output
            refused = CliRunner().invoke(
                cli, ["config", "set", "intelligence.top_p", "high"]
            )
        assert refused.exit_code == 1
        assert tomllib.loads(config_file.read_text())["intelligence"] == {
            "top_p": 0.9,
            "top_k": 40,
        }

    def test_set_preserves_existing_keys(self, tmp_path: Path) -> None:
        """config set preserves other keys in the file."""
        config_file = tmp_path / "config.toml"
        config_file.write_text(
            '[engine]\ndefault = "ollama"\n\n'
            "[intelligence]\n"
            'default_model = "qwen3.5:2b"\n'
        )
        env = {"ALP_CONFIG": str(config_file)}
        with mock.patch.dict(os.environ, env):
            result = CliRunner().invoke(
                cli, ["config", "set", "engine.default", "vllm"]
            )
        assert result.exit_code == 0
        content = config_file.read_text()
        assert "vllm" in content
        assert "qwen3.5:2b" in content

    def test_set_uses_utf8_for_existing_config(self, tmp_path: Path) -> None:
        """config set preserves a UTF-8 config regardless of the system locale."""
        config_file = tmp_path / "config.toml"
        config_file.write_text(
            '# Preset comment — stored as UTF-8\n[engine]\ndefault = "ollama"\n',
            encoding="utf-8",
        )
        original_read_text = Path.read_text
        original_write_text = Path.write_text

        def read_text(path: Path, *args: object, **kwargs: object) -> str:
            if path == config_file:
                assert kwargs.get("encoding") == "utf-8"
            return original_read_text(path, *args, **kwargs)

        def write_text(path: Path, data: str, *args: object, **kwargs: object) -> int:
            if path == config_file:
                assert kwargs.get("encoding") == "utf-8"
            return original_write_text(path, data, *args, **kwargs)

        with (
            mock.patch.dict(os.environ, {"ALP_CONFIG": str(config_file)}),
            mock.patch.object(Path, "read_text", autospec=True, side_effect=read_text),
            mock.patch.object(
                Path, "write_text", autospec=True, side_effect=write_text
            ),
        ):
            result = CliRunner().invoke(
                cli, ["config", "set", "engine.default", "vllm"]
            )

        assert result.exit_code == 0
        content = config_file.read_text(encoding="utf-8")
        assert "Preset comment — stored as UTF-8" in content
        assert "vllm" in content

    def test_set_invalid_key_rejected(self, tmp_path: Path) -> None:
        """config set rejects unknown keys."""
        config_file = tmp_path / "config.toml"
        config_file.write_text("")
        env = {"ALP_CONFIG": str(config_file)}
        with mock.patch.dict(os.environ, env):
            result = CliRunner().invoke(
                cli, ["config", "set", "engine.olllama.host", "http://x:1234"]
            )
        assert result.exit_code != 0
        assert "Unknown config key" in result.output

    def test_set_section_rejected_without_changing_config(self, tmp_path: Path) -> None:
        config_file = tmp_path / "config.toml"
        original = '[engine]\ndefault = "ollama"\n'
        config_file.write_text(original, encoding="utf-8")

        with mock.patch.dict(
            os.environ,
            {"ALP_CONFIG": str(config_file)},
        ):
            result = CliRunner().invoke(
                cli,
                ["config", "set", "engine.ollama", "http://box:11434"],
            )

        assert result.exit_code != 0
        assert "names a section" in result.output
        assert config_file.read_text(encoding="utf-8") == original

    def test_set_engine_host_probes_reachable(self, tmp_path: Path) -> None:
        """config set probes engine host and reports reachability."""
        config_file = tmp_path / "config.toml"
        config_file.write_text("")
        env = {"ALP_CONFIG": str(config_file)}
        with (
            mock.patch.dict(os.environ, env),
            mock.patch("alp.cli.config_cmd.httpx") as mock_httpx,
        ):
            mock_httpx.get.return_value = mock.Mock(status_code=200)
            result = CliRunner().invoke(
                cli,
                ["config", "set", "engine.ollama.host", "http://myserver:11434"],
            )
        assert result.exit_code == 0
        assert "Reachable" in result.output

    def test_set_engine_host_probes_unreachable(self, tmp_path: Path) -> None:
        """config set warns when engine host is unreachable, but still writes."""
        config_file = tmp_path / "config.toml"
        config_file.write_text("")
        env = {"ALP_CONFIG": str(config_file)}
        with (
            mock.patch.dict(os.environ, env),
            mock.patch("alp.cli.config_cmd.httpx") as mock_httpx,
        ):
            mock_httpx.get.side_effect = Exception("Connection refused")
            result = CliRunner().invoke(
                cli,
                ["config", "set", "engine.ollama.host", "http://myserver:11434"],
            )
        assert result.exit_code == 0
        output_lower = result.output.lower()
        assert "unreachable" in output_lower or "warning" in output_lower
        content = config_file.read_text()
        assert "http://myserver:11434" in content

    def test_set_integer_value(self, tmp_path: Path) -> None:
        """config set coerces integer values."""
        config_file = tmp_path / "config.toml"
        config_file.write_text("")
        env = {"ALP_CONFIG": str(config_file)}
        with mock.patch.dict(os.environ, env):
            result = CliRunner().invoke(
                cli, ["config", "set", "intelligence.max_tokens", "2048"]
            )
        assert result.exit_code == 0
        content = config_file.read_text()
        assert "2048" in content

    def test_set_float_value(self, tmp_path: Path) -> None:
        """config set coerces float values."""
        config_file = tmp_path / "config.toml"
        config_file.write_text("")
        env = {"ALP_CONFIG": str(config_file)}
        with mock.patch.dict(os.environ, env):
            result = CliRunner().invoke(
                cli, ["config", "set", "intelligence.temperature", "0.9"]
            )
        assert result.exit_code == 0
        content = config_file.read_text()
        assert "0.9" in content

    @pytest.mark.parametrize(
        ("key", "value", "expected"),
        [
            ("security.allowed_dirs", "/srv/a, /srv/b", ["/srv/a", "/srv/b"]),
            ("security.allowed_dirs", '["/srv/a,b"]', ["/srv/a,b"]),
            ("digest.sections", "messages", ["messages"]),
            ("tools.mcp.allowed_hosts", "", []),
            ("server.cors_origins", "http://a.test", ["http://a.test"]),
        ],
    )
    def test_set_list_value(
        self, tmp_path: Path, key: str, value: str, expected: list[str]
    ) -> None:
        """A list setting is stored as a TOML array, not as one string."""
        config_file = tmp_path / "config.toml"
        with mock.patch.dict(os.environ, {"ALP_CONFIG": str(config_file)}):
            result = CliRunner().invoke(cli, ["config", "set", key, value])
        assert result.exit_code == 0, result.output
        saved = tomllib.loads(config_file.read_text(encoding="utf-8"))
        for part in key.split("."):
            saved = saved[part]
        assert saved == expected

    @pytest.mark.parametrize("value", ["[1, 2]", '["a"', '["a"] b', '[["a"]]'])
    def test_set_list_rejects_what_does_not_fit(
        self, tmp_path: Path, value: str
    ) -> None:
        config_file = tmp_path / "config.toml"
        with mock.patch.dict(os.environ, {"ALP_CONFIG": str(config_file)}):
            result = CliRunner().invoke(
                cli, ["config", "set", "security.trusted_read_tools", value]
            )
        assert result.exit_code == 1
        assert "Cannot convert" in result.output
        assert not config_file.exists()

    def test_set_missing_args(self) -> None:
        """config set with missing args shows usage error."""
        result = CliRunner().invoke(cli, ["config", "set"])
        assert result.exit_code != 0

    def test_set_shows_confirmation(self, tmp_path: Path) -> None:
        """config set prints a confirmation message."""
        config_file = tmp_path / "config.toml"
        config_file.write_text("")
        env = {"ALP_CONFIG": str(config_file)}
        with mock.patch.dict(os.environ, env):
            result = CliRunner().invoke(
                cli, ["config", "set", "engine.default", "vllm"]
            )
        assert result.exit_code == 0
        assert "Set" in result.output
        assert "engine.default" in result.output

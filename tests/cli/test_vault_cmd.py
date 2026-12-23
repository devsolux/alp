"""Tests for the ``alp vault`` CLI commands."""

from __future__ import annotations

from pathlib import Path
from unittest import mock

import pytest
from click.testing import CliRunner

from alp.cli.vault_cmd import vault


class TestVaultCmd:
    def test_vault_group_help(self) -> None:
        result = CliRunner().invoke(vault, ["--help"])
        assert result.exit_code == 0
        assert "set" in result.output
        assert "get" in result.output
        assert "list" in result.output
        assert "remove" in result.output

    def test_vault_set_help(self) -> None:
        result = CliRunner().invoke(vault, ["set", "--help"])
        assert result.exit_code == 0

    def test_vault_get_help(self) -> None:
        result = CliRunner().invoke(vault, ["get", "--help"])
        assert result.exit_code == 0

    def test_vault_list_empty(self) -> None:
        with mock.patch(
            "alp.cli.vault_cmd._VAULT_FILE",
            Path("/nonexistent/vault.enc"),
        ):
            result = CliRunner().invoke(vault, ["list"])
            assert result.exit_code == 0
            assert "empty" in result.output.lower()

    def test_vault_roundtrip(self, tmp_path: Path) -> None:
        pytest.importorskip("cryptography")

        vault_file = tmp_path / "vault.enc"
        key_file = tmp_path / ".vault_key"

        with (
            mock.patch("alp.cli.vault_cmd._VAULT_FILE", vault_file),
            mock.patch("alp.cli.vault_cmd._VAULT_KEY_FILE", key_file),
            mock.patch(
                "alp.cli.vault_cmd.DEFAULT_CONFIG_DIR",
                tmp_path,
            ),
        ):
            runner = CliRunner()

            # Set a credential
            result = runner.invoke(vault, ["set", "MY_API_KEY", "secret123"])
            assert result.exit_code == 0

            # Get it back
            result = runner.invoke(vault, ["get", "MY_API_KEY"])
            assert result.exit_code == 0
            assert "secret123" in result.output

    def test_vault_get_not_found(self) -> None:
        with mock.patch(
            "alp.cli.vault_cmd._VAULT_FILE",
            Path("/nonexistent/vault.enc"),
        ):
            result = CliRunner().invoke(vault, ["get", "nonexistent"])
            assert result.exit_code == 1
            assert "not found" in result.output.lower()

    def test_vault_remove_not_found(self) -> None:
        with mock.patch(
            "alp.cli.vault_cmd._VAULT_FILE",
            Path("/nonexistent/vault.enc"),
        ):
            result = CliRunner().invoke(vault, ["remove", "nonexistent"])
            assert result.exit_code == 0
            assert "not found" in result.output.lower()


class TestVaultIntegrity:
    """A vault that cannot be decrypted must never be overwritten."""

    @staticmethod
    def _patched(tmp_path: Path):
        return (
            mock.patch("alp.cli.vault_cmd._VAULT_FILE", tmp_path / "vault.enc"),
            mock.patch("alp.cli.vault_cmd._VAULT_KEY_FILE", tmp_path / ".vault_key"),
            mock.patch("alp.cli.vault_cmd.DEFAULT_CONFIG_DIR", tmp_path),
        )

    def test_set_with_missing_key_keeps_existing_vault(self, tmp_path: Path) -> None:
        # A swallowed decryption failure plus a freshly minted key would let
        # the next ``set`` replace every stored secret with the single new
        # entry.
        pytest.importorskip("cryptography")
        vault_patch, key_patch, dir_patch = self._patched(tmp_path)
        runner = CliRunner()
        with vault_patch, key_patch, dir_patch:
            assert runner.invoke(vault, ["set", "FIRST", "one"]).exit_code == 0
            before = (tmp_path / "vault.enc").read_bytes()
            (tmp_path / ".vault_key").unlink()

            result = runner.invoke(vault, ["set", "SECOND", "two"])

        assert result.exit_code != 0
        assert "vault" in result.output.lower()
        assert (tmp_path / "vault.enc").read_bytes() == before
        assert not (tmp_path / ".vault_key").exists()

    def test_set_with_wrong_key_keeps_existing_vault(self, tmp_path: Path) -> None:
        fernet = pytest.importorskip("cryptography.fernet")
        vault_patch, key_patch, dir_patch = self._patched(tmp_path)
        runner = CliRunner()
        with vault_patch, key_patch, dir_patch:
            assert runner.invoke(vault, ["set", "FIRST", "one"]).exit_code == 0
            before = (tmp_path / "vault.enc").read_bytes()
            (tmp_path / ".vault_key").write_bytes(fernet.Fernet.generate_key())

            set_result = runner.invoke(vault, ["set", "SECOND", "two"])
            remove_result = runner.invoke(vault, ["remove", "FIRST"])

        assert set_result.exit_code != 0
        assert remove_result.exit_code != 0
        assert (tmp_path / "vault.enc").read_bytes() == before

    def test_key_and_vault_are_owner_only(self, tmp_path: Path) -> None:
        import stat

        pytest.importorskip("cryptography")
        vault_patch, key_patch, dir_patch = self._patched(tmp_path)
        with vault_patch, key_patch, dir_patch:
            assert CliRunner().invoke(vault, ["set", "K", "v"]).exit_code == 0
        for name in (".vault_key", "vault.enc"):
            mode = stat.S_IMODE((tmp_path / name).stat().st_mode)
            assert mode == 0o600, name

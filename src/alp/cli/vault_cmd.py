"""``alp vault`` — encrypted credential store."""

from __future__ import annotations

import json
import sys

import click
from rich.console import Console
from rich.table import Table

from alp.core.config import DEFAULT_CONFIG_DIR
from alp.security.file_utils import secure_write_text

_VAULT_FILE = DEFAULT_CONFIG_DIR / "vault.enc"
_VAULT_KEY_FILE = DEFAULT_CONFIG_DIR / ".vault_key"


def _get_or_create_key() -> bytes:
    """Get or create a Fernet encryption key."""
    try:
        from cryptography.fernet import Fernet
    except ImportError:
        raise ImportError(
            "cryptography not installed. Install with: uv sync --extra security-signing"
        )

    if _VAULT_KEY_FILE.exists():
        return _VAULT_KEY_FILE.read_bytes().strip()
    if _VAULT_FILE.exists():
        # A new key cannot decrypt the existing vault; minting one here would
        # let the next write replace every stored secret.
        raise click.ClickException(
            f"The vault key {_VAULT_KEY_FILE} is missing, so {_VAULT_FILE} "
            "cannot be decrypted. Restore the key file; the vault was not changed."
        )

    key = Fernet.generate_key()
    secure_write_text(_VAULT_KEY_FILE, key.decode("ascii"))
    return key


def _load_vault() -> dict:
    """Load and decrypt vault contents.

    Raises :class:`click.ClickException` when the vault exists but cannot be
    decrypted, so no command writes over secrets it could not read.
    """
    if not _VAULT_FILE.exists():
        return {}
    key = _get_or_create_key()

    from cryptography.fernet import Fernet, InvalidToken

    try:
        decrypted = Fernet(key).decrypt(_VAULT_FILE.read_bytes())
        data = json.loads(decrypted.decode())
    except (InvalidToken, ValueError) as exc:
        raise click.ClickException(
            f"Cannot decrypt {_VAULT_FILE} with the key in {_VAULT_KEY_FILE}; "
            "the vault was not changed."
        ) from exc
    if not isinstance(data, dict):
        raise click.ClickException(
            f"{_VAULT_FILE} does not hold a credential mapping; "
            "the vault was not changed."
        )
    return data


def _save_vault(data: dict) -> None:
    """Encrypt and save vault contents."""
    from cryptography.fernet import Fernet

    key = _get_or_create_key()
    encrypted = Fernet(key).encrypt(json.dumps(data).encode())
    secure_write_text(_VAULT_FILE, encrypted.decode("ascii"))


@click.group()
def vault() -> None:
    """Manage encrypted credentials."""


@vault.command("set")
@click.argument("key")
@click.argument("value")
def vault_set(key: str, value: str) -> None:
    """Store a credential in the vault."""
    console = Console(stderr=True)
    try:
        data = _load_vault()
        data[key] = value
        _save_vault(data)
        console.print(f"[green]Stored credential: {key}[/green]")
    except ImportError as exc:
        console.print(f"[red]{exc}[/red]")
        sys.exit(1)


@vault.command("get")
@click.argument("key")
def vault_get(key: str) -> None:
    """Retrieve a credential from the vault."""
    console = Console(stderr=True)
    try:
        data = _load_vault()
        if key in data:
            console.print(data[key])
        else:
            console.print(f"[yellow]Key not found: {key}[/yellow]")
            sys.exit(1)
    except ImportError as exc:
        console.print(f"[red]{exc}[/red]")
        sys.exit(1)


@vault.command("list")
def vault_list() -> None:
    """List all stored credential keys."""
    console = Console(stderr=True)
    try:
        data = _load_vault()
        if not data:
            console.print("[dim]Vault is empty.[/dim]")
            return
        table = Table(title="Vault Keys")
        table.add_column("Key", style="cyan")
        table.add_column("Value Preview", style="dim")
        for k, v in sorted(data.items()):
            preview = v[:4] + "****" if len(v) > 4 else "****"
            table.add_row(k, preview)
        console.print(table)
    except ImportError as exc:
        console.print(f"[red]{exc}[/red]")


@vault.command("remove")
@click.argument("key")
def vault_remove(key: str) -> None:
    """Remove a credential from the vault."""
    console = Console(stderr=True)
    try:
        data = _load_vault()
        if key in data:
            del data[key]
            _save_vault(data)
            console.print(f"[green]Removed: {key}[/green]")
        else:
            console.print(f"[yellow]Key not found: {key}[/yellow]")
    except ImportError as exc:
        console.print(f"[red]{exc}[/red]")


__all__ = ["vault"]

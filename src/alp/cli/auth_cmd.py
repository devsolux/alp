"""CLI commands for API key management."""

from __future__ import annotations

import re
import tomllib

import click

from alp.core.paths import get_active_config_path
from alp.security.file_utils import secure_write_text
from alp.server.auth_middleware import generate_api_key

_SECTION_HEADER = re.compile(r"^\s*\[server\.auth\]\s*(?:#.*)?$")
_ANY_TABLE_HEADER = re.compile(r"^\s*\[")
_API_KEY_LINE = re.compile(r"^\s*api_key\s*=")


def _with_server_auth_key(content: str, key: str) -> str:
    """Return *content* with ``[server.auth] api_key`` set to *key*.

    Only the ``api_key`` line inside the ``[server.auth]`` table changes;
    ``api_key`` entries in other tables are left alone. The table is
    appended when the file has none.
    """
    lines = content.splitlines(keepends=True)
    new_line = f'api_key = "{key}"\n'
    start = next(
        (i for i, line in enumerate(lines) if _SECTION_HEADER.match(line)), None
    )
    if start is None:
        separator = "" if not content or content.endswith("\n") else "\n"
        return f"{content}{separator}\n[server.auth]\n{new_line}"
    end = next(
        (i for i in range(start + 1, len(lines)) if _ANY_TABLE_HEADER.match(lines[i])),
        len(lines),
    )
    for i in range(start + 1, end):
        if _API_KEY_LINE.match(lines[i]):
            lines[i] = new_line
            break
    else:
        lines.insert(start + 1, new_line)
    return "".join(lines)


def _write_server_auth_key(key: str) -> None:
    """Store *key* as ``[server.auth] api_key`` in the config, owner-only.

    The edited file is parsed before it is written, so a config the edit
    cannot handle (for example one that sets ``server.auth`` inline) is left
    untouched and reported instead of being saved without the key.
    """
    config_path = get_active_config_path()
    content = config_path.read_text(encoding="utf-8") if config_path.exists() else ""
    updated = _with_server_auth_key(content, key)
    try:
        stored = tomllib.loads(updated).get("server", {}).get("auth", {})
    except tomllib.TOMLDecodeError as exc:
        raise click.ClickException(
            f"Could not update {config_path}: {exc}. "
            "Set [server.auth] api_key there by hand."
        ) from exc
    if not isinstance(stored, dict) or stored.get("api_key") != key:
        raise click.ClickException(
            f"Could not update {config_path}. Set [server.auth] api_key there by hand."
        )
    secure_write_text(config_path, updated)


@click.group("auth")
def auth() -> None:
    """Manage API authentication keys."""


@auth.command("create-key")
@click.option(
    "--print-only",
    is_flag=True,
    help="Print only the key and store nothing, for a service's environment file.",
)
def create_key(print_only: bool) -> None:
    """Generate a new API key and store it in config."""
    key = generate_api_key()
    if print_only:
        click.echo(key)
        return
    _write_server_auth_key(key)
    click.echo(f"API key generated: {key}")
    click.echo(f"Stored in: {get_active_config_path()}")
    click.echo("File permissions set to 0600 (user-only read/write).")


@auth.command("revoke-key")
def revoke_key() -> None:
    """Revoke the current API key."""
    config_path = get_active_config_path()
    if not config_path.exists():
        click.echo("No config file found.")
        return
    try:
        data = tomllib.loads(config_path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise click.ClickException(f"Could not read {config_path}: {exc}") from exc
    auth_table = data.get("server", {}).get("auth", {})
    if not isinstance(auth_table, dict) or not auth_table.get("api_key"):
        click.echo("No API key found in config.")
        return
    _write_server_auth_key("")
    click.echo("API key revoked.")

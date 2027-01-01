"""File sensitivity policy — block access to secrets, credentials, and keys."""

from __future__ import annotations

import os
import unicodedata
from collections.abc import Iterable, Iterator
from pathlib import Path

DEFAULT_SENSITIVE_PATTERNS: frozenset[str] = frozenset(
    {
        ".env",
        ".env.*",
        "*.env",
        ".secret",
        "*.secrets",
        "credentials.*",
        "*.pem",
        "*.key",
        "*.p12",
        "*.pfx",
        "*.jks",
        "id_rsa",
        "id_ed25519",
        "id_ecdsa",
        "id_dsa",
        "id_ecdsa_sk",
        "id_ed25519_sk",
        "*.kdbx",
        ".npmrc",
        ".pypirc",
        ".htpasswd",
        ".pgpass",
        ".netrc",
        ".git-credentials",
        "credentials",
        "shadow",
        "gshadow",
        "pass.txt",
        "password.txt",
        "passwords.txt",
        # ALP's own secrets, wherever its home directory is.
        "operator-token",
        ".vault_key",
        "mcp-secrets.json",
    }
)

# Credential files known by where they live rather than by their name. Each
# rule is a path suffix compared per component, case-insensitively: ``*``
# stands for any one component and ``*.ext`` for any name ending in ``.ext``.
# Keep equal to ``SENSITIVE_PATH_SUFFIXES`` in
# rust/crates/alp-security/src/file_policy.rs.
SENSITIVE_PATH_SUFFIXES: tuple[tuple[str, ...], ...] = (
    # Another process's environment holds its API keys.
    ("proc", "*", "environ"),
    ("proc", "*", "task", "*", "environ"),
    ("gh", "hosts.yml"),
    (".docker", "config.json"),
    (".kube", "config"),
    ("gcloud", "application_default_credentials.json"),
    ("gcloud", "credentials.db"),
    ("gcloud", "access_tokens.db"),
    (".azure", "msal_token_cache.json"),
    (".azure", "accesstokens.json"),
)

# Files in ALP's home directory (``alp.core.paths.get_config_dir``) that hold
# credentials: provider keys in config.toml and credentials.toml, the vault
# key, the operator bootstrap token, MCP server secrets and connector OAuth
# tokens. Relative to the home directory, same pattern syntax as above. Keep
# equal to ``ALP_HOME_SECRETS`` in rust/crates/alp-security/src/file_policy.rs.
ALP_HOME_SECRETS: tuple[tuple[str, ...], ...] = (
    ("config.toml",),
    ("credentials.toml",),
    (".vault_key",),
    ("operator-token",),
    ("mcp-secrets.json",),
    ("connectors", "*.json"),
)


def is_sensitive_file(path: str | Path) -> bool:
    """Return ``True`` if *path* matches a sensitive file pattern.

    Checks the original path, symlink targets, and resolved path against
    ``DEFAULT_SENSITIVE_PATTERNS``. A symlink must not bypass the policy by
    hiding a sensitive name anywhere in its chain.
    Uses the Rust implementation when available, falls back to Python.
    """
    try:
        from alp._rust_bridge import get_rust_module

        _rust = get_rust_module()
        check = _rust.is_sensitive_file
    except ImportError:
        check = _is_sensitive_file_py

    return any(check(str(candidate)) for candidate in _paths_for_policy(Path(path)))


def _paths_for_policy(path: Path) -> Iterator[Path]:
    """Keep sensitive names that full resolution would discard."""
    yield path
    candidate = path
    for _ in range(40):
        try:
            target = candidate.readlink()
        except OSError:
            break
        candidate = target if target.is_absolute() else candidate.parent / target
        yield candidate

    try:
        # Also resolve symlinks in parent directories and normalize the target.
        yield path.resolve(strict=False)
    except (OSError, RuntimeError):
        # Missing files and loops retain the checks above. The filesystem
        # operation will report its own error when a path is not usable.
        return


def fold_case(text: str) -> str:
    """*text* as a case-insensitive APFS volume compares names.

    Full case folding, so the ligature in ``con\ufb01g.toml`` counts as "fi"
    and the long s in ``id_r\u017fa`` as "s", with accents decomposed. APFS
    keeps other lookalikes, such as full-width letters, apart.
    """
    folded = unicodedata.normalize("NFD", text).casefold()
    return unicodedata.normalize("NFD", folded)


def comparable_name(name: str) -> str:
    """A file name as macOS and Windows compare it: case-folded, without an
    NTFS stream suffix (``name:stream``) or trailing dots and spaces."""
    return fold_case(name).partition(":")[0].rstrip(" .")


def _comparable_parts(path: Path) -> list[str]:
    return [comparable_name(part) for part in path.parts]


def _part_matches(pattern: str, name: str) -> bool:
    if pattern == "*":
        return bool(name)
    if pattern.startswith("*"):
        suffix = pattern[1:]
        return len(name) > len(suffix) and name.endswith(suffix)
    return pattern == name


def _parts_match(patterns: tuple[str, ...], names: list[str]) -> bool:
    return len(patterns) == len(names) and all(
        _part_matches(pattern, name) for pattern, name in zip(patterns, names)
    )


def _alp_homes() -> list[Path]:
    """ALP's home as ``get_config_dir`` resolves it (``$ALP_HOME``, else
    ``$XDG_DATA_HOME/alp``, else ``~/.alp``) plus ``~/.alp`` itself, as given
    and resolved. Mirrors ``alp_homes`` in the Rust policy."""
    try:
        user_home: Path | None = Path.home()
    except RuntimeError:
        user_home = None
    configured: Path | None = None
    if os.environ.get("ALP_HOME"):
        configured = Path(os.environ["ALP_HOME"]).expanduser()
    elif os.environ.get("XDG_DATA_HOME"):
        configured = Path(os.environ["XDG_DATA_HOME"]).expanduser() / "alp"
    candidates = [configured, user_home / ".alp" if user_home else None]
    homes: list[Path] = []
    for home in candidates:
        if home is None:
            continue
        home = Path(os.path.abspath(home))
        try:
            homes.append(home.resolve(strict=True))
        except (OSError, RuntimeError):
            pass
        homes.append(home)
    return homes


def _matches_sensitive_location(path: Path, homes: list[Path]) -> bool:
    names = _comparable_parts(path)
    for rule in SENSITIVE_PATH_SUFFIXES:
        if len(names) >= len(rule) and _parts_match(rule, names[-len(rule) :]):
            return True
    for home in homes:
        prefix = _comparable_parts(home)
        if len(names) > len(prefix) and names[: len(prefix)] == prefix:
            rest = names[len(prefix) :]
            if any(_parts_match(rule, rest) for rule in ALP_HOME_SECRETS):
                return True
    return False


def _is_sensitive_file_py(path_str: str) -> bool:
    """Pure-Python fallback for sensitive file detection."""
    import fnmatch

    # Compare case-insensitively: on macOS and Windows ".ENV" or "Id_Rsa" name
    # the same file as ".env" / "id_rsa". The patterns are all lowercase.
    p = Path(path_str)
    name = fold_case(p.name)
    # Match both the literal name and its Win32-compatible basename. NTFS
    # streams and trailing dots/spaces must not hide a credential filename.
    alias = comparable_name(p.name)
    full = fold_case(str(p))
    for pattern in DEFAULT_SENSITIVE_PATTERNS:
        if any(fnmatch.fnmatchcase(value, pattern) for value in (name, alias, full)):
            return True
    homes = _alp_homes()
    return _matches_sensitive_location(p, homes) or _matches_sensitive_location(
        Path(os.path.abspath(p)), homes
    )


def filter_sensitive_paths(paths: Iterable[str | Path]) -> list[Path]:
    """Return only non-sensitive paths from *paths*."""
    return [Path(p) for p in paths if not is_sensitive_file(p)]


__all__ = [
    "ALP_HOME_SECRETS",
    "DEFAULT_SENSITIVE_PATTERNS",
    "SENSITIVE_PATH_SUFFIXES",
    "filter_sensitive_paths",
    "is_sensitive_file",
]

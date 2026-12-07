"""Validated MCP server definitions shared by config files, the CLI and the API.

A :class:`ServerSpec` holds everything about a server except secrets. Bearer
tokens, environment variable values and URL query strings (which often carry
API keys) live in :class:`ServerSecrets` so the catalog, list responses and
logs never carry them.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit, urlunsplit

Transport = Literal["stdio", "streamable_http"]
TRANSPORTS: tuple[Transport, ...] = ("stdio", "streamable_http")

MAX_NAME_LENGTH = 64
MAX_COMMAND_LENGTH = 1024
MAX_ARGS = 64
MAX_ARG_LENGTH = 4096
MAX_URL_LENGTH = 2048
MAX_TOKEN_LENGTH = 8192
MAX_ENV_VARS = 64
MAX_ENV_VALUE_LENGTH = 32 * 1024
MAX_FILTER_NAMES = 1000
MAX_TOOL_NAME_LENGTH = 128

# Shown in place of URL query values; sent back, it keeps the saved value.
MASKED_VALUE = "***"

_ENV_KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,127}")
# RFC 6750 token68 characters, which is what bearer tokens use in practice.
_TOKEN = re.compile(r"[A-Za-z0-9\-._~+/=:!#$%&'*^`|]+")


class ServerSpecError(ValueError):
    """A server definition is invalid. *field* names the offending input."""

    def __init__(self, field: str, message: str) -> None:
        super().__init__(f"{field}: {message}")
        self.field = field
        self.message = message


@dataclass(frozen=True, slots=True)
class ServerSpec:
    """A validated, secret-free MCP server definition."""

    name: str
    transport: Transport
    command: str = ""
    args: tuple[str, ...] = ()
    cwd: str | None = None
    env_keys: tuple[str, ...] = ()
    url: str = ""
    auth: Literal["none", "bearer"] = "none"
    include_tools: tuple[str, ...] = ()
    exclude_tools: tuple[str, ...] = ()

    def permits(self, tool_name: str) -> bool:
        """Apply the server's include/exclude filters (exclusion wins)."""
        if tool_name in self.exclude_tools:
            return False
        return not self.include_tools or tool_name in self.include_tools

    def to_config(self) -> dict[str, Any]:
        """Secret-free JSON form stored in the catalog."""
        data: dict[str, Any] = {}
        if self.transport == "stdio":
            data["command"] = self.command
            data["args"] = list(self.args)
            if self.cwd:
                data["cwd"] = self.cwd
            if self.env_keys:
                data["env_keys"] = list(self.env_keys)
        else:
            data["url"] = self.url
            data["auth"] = self.auth
        if self.include_tools:
            data["include_tools"] = list(self.include_tools)
        if self.exclude_tools:
            data["exclude_tools"] = list(self.exclude_tools)
        return data

    @classmethod
    def from_catalog(
        cls, name: str, transport: str, config: Mapping[str, Any]
    ) -> ServerSpec:
        """Rebuild a spec from a catalog row (already validated when saved)."""
        if transport not in TRANSPORTS:
            raise ServerSpecError("transport", f"unknown transport {transport!r}")
        return cls(
            name=name,
            transport=transport,  # type: ignore[arg-type]
            command=str(config.get("command", "")),
            args=tuple(str(a) for a in config.get("args", ())),
            cwd=config.get("cwd") or None,
            env_keys=tuple(str(k) for k in config.get("env_keys", ())),
            url=str(config.get("url", "")),
            auth="bearer" if config.get("auth") == "bearer" else "none",
            include_tools=tuple(config.get("include_tools", ())),
            exclude_tools=tuple(config.get("exclude_tools", ())),
        )


@dataclass(slots=True)
class ServerSecrets:
    """Secret values for one server.

    ``token`` is the bearer token, ``env`` the environment variable values of
    a stdio server and ``query`` the raw query string of an HTTP server's URL.
    """

    token: str | None = None
    env: dict[str, str] = field(default_factory=dict)
    query: str | None = None

    def is_empty(self) -> bool:
        return not self.token and not self.env and not self.query

    def to_json(self) -> dict[str, Any]:
        data: dict[str, Any] = {}
        if self.token:
            data["token"] = self.token
        if self.env:
            data["env"] = dict(self.env)
        if self.query:
            data["query"] = self.query
        return data

    @classmethod
    def from_json(cls, data: Any) -> ServerSecrets:
        if not isinstance(data, Mapping):
            return cls()
        token = data.get("token")
        env = data.get("env")
        query = data.get("query")
        return cls(
            token=token if isinstance(token, str) and token else None,
            query=query if isinstance(query, str) and query else None,
            env=(
                {str(k): str(v) for k, v in env.items()}
                if isinstance(env, Mapping)
                else {}
            ),
        )


def _text(field_name: str, value: Any, *, limit: int, allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        raise ServerSpecError(field_name, "must be a string")
    if "\x00" in value:
        raise ServerSpecError(field_name, "must not contain NUL characters")
    if not allow_empty and not value.strip():
        raise ServerSpecError(field_name, "must not be empty")
    if len(value) > limit:
        raise ServerSpecError(field_name, f"must be at most {limit} characters")
    return value


def validate_name(value: Any) -> str:
    name = _text("name", value, limit=MAX_NAME_LENGTH).strip()
    if not name.isprintable():
        raise ServerSpecError("name", "must not contain control characters")
    return name


def validate_command(value: Any) -> str:
    command = _text("command", value, limit=MAX_COMMAND_LENGTH).strip()
    if any(ch in command for ch in "\r\n"):
        raise ServerSpecError("command", "must be a single line")
    return command


def validate_args(values: Any) -> tuple[str, ...]:
    if values is None:
        return ()
    if isinstance(values, str) or not isinstance(values, Iterable):
        raise ServerSpecError("args", "must be a list of strings")
    args = tuple(values)
    if len(args) > MAX_ARGS:
        raise ServerSpecError("args", f"must have at most {MAX_ARGS} items")
    for index, arg in enumerate(args):
        _text(f"args[{index}]", arg, limit=MAX_ARG_LENGTH, allow_empty=True)
    return args


def validate_cwd(value: Any, *, base_dir: Path | None = None) -> str | None:
    """Return an absolute, existing directory, or ``None`` when unset.

    A relative path is resolved against *base_dir* (the config directory for
    config files); without one it is refused.
    """
    if value in (None, ""):
        return None
    raw = _text("cwd", value, limit=MAX_ARG_LENGTH)
    path = Path(raw).expanduser()
    if not path.is_absolute():
        if base_dir is None:
            raise ServerSpecError("cwd", "must be an absolute path")
        path = base_dir / path
    path = path.resolve()
    if not path.is_dir():
        raise ServerSpecError("cwd", "must be an existing directory")
    return str(path)


def validate_env_key(key: Any) -> str:
    if not isinstance(key, str) or not _ENV_KEY.fullmatch(key):
        raise ServerSpecError(
            "env",
            f"variable name {str(key)[:40]!r} must start with a letter or "
            "underscore and contain only letters, digits and underscores",
        )
    return key


def validate_env(values: Any) -> dict[str, str]:
    """Validate an environment mapping (names and secret values)."""
    if values is None:
        return {}
    if not isinstance(values, Mapping):
        raise ServerSpecError("env", "must be a mapping of names to values")
    if len(values) > MAX_ENV_VARS:
        raise ServerSpecError("env", f"must have at most {MAX_ENV_VARS} variables")
    env: dict[str, str] = {}
    for key, value in values.items():
        validate_env_key(key)
        env[key] = _text(
            f"env.{key}", value, limit=MAX_ENV_VALUE_LENGTH, allow_empty=True
        )
    return env


def validate_url(value: Any) -> str:
    url = _text("url", value, limit=MAX_URL_LENGTH).strip()
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError as exc:
        raise ServerSpecError("url", "is not a valid URL") from exc
    del port
    if parts.scheme.lower() not in {"http", "https"}:
        raise ServerSpecError("url", "must start with http:// or https://")
    if not parts.hostname:
        raise ServerSpecError("url", "must include a host")
    if parts.username is not None or parts.password is not None:
        raise ServerSpecError(
            "url", "must not contain a user name or password; use a bearer token"
        )
    if parts.fragment:
        raise ServerSpecError("url", "must not contain a #fragment")
    if any(ch.isspace() for ch in url):
        raise ServerSpecError("url", "must not contain spaces")
    return url


def validate_token(value: Any) -> str:
    token = _text("token", value, limit=MAX_TOKEN_LENGTH).strip()
    if not _TOKEN.fullmatch(token):
        raise ServerSpecError(
            "token", "contains characters that are not allowed in a bearer token"
        )
    return token


def validate_tool_names(field_name: str, values: Any) -> tuple[str, ...]:
    if values is None:
        return ()
    if isinstance(values, str) or not isinstance(values, Iterable):
        raise ServerSpecError(field_name, "must be a list of tool names")
    names: list[str] = []
    for index, value in enumerate(values):
        name = _text(f"{field_name}[{index}]", value, limit=MAX_TOOL_NAME_LENGTH)
        if name not in names:
            names.append(name)
    if len(names) > MAX_FILTER_NAMES:
        raise ServerSpecError(field_name, f"must have at most {MAX_FILTER_NAMES} names")
    return tuple(names)


def build_spec(
    *,
    name: Any,
    transport: Any,
    command: Any = None,
    args: Any = None,
    cwd: Any = None,
    env_keys: Iterable[str] = (),
    url: Any = None,
    auth: Any = "none",
    include_tools: Any = None,
    exclude_tools: Any = None,
    base_dir: Path | None = None,
) -> ServerSpec:
    """Validate the fields of one transport and return a :class:`ServerSpec`."""
    if transport not in TRANSPORTS:
        raise ServerSpecError("transport", "must be 'stdio' or 'streamable_http'")
    common = {
        "name": validate_name(name),
        "include_tools": validate_tool_names("include_tools", include_tools),
        "exclude_tools": validate_tool_names("exclude_tools", exclude_tools),
    }
    if transport == "stdio":
        keys = tuple(validate_env_key(key) for key in env_keys)
        if len(keys) > MAX_ENV_VARS:
            raise ServerSpecError("env", f"must have at most {MAX_ENV_VARS} variables")
        return ServerSpec(
            transport="stdio",
            command=validate_command(command),
            args=validate_args(args),
            cwd=validate_cwd(cwd, base_dir=base_dir),
            env_keys=tuple(sorted(set(keys))),
            **common,
        )
    if auth not in {"none", "bearer"}:
        raise ServerSpecError("auth", "must be 'none' or 'bearer'")
    return ServerSpec(
        transport="streamable_http",
        url=validate_url(url),
        auth=auth,
        **common,
    )


def spec_from_config_entry(
    entry: Mapping[str, Any], *, index: int, base_dir: Path | None
) -> tuple[ServerSpec, ServerSecrets]:
    """Validate one ``[tools.mcp] servers`` entry from a config file.

    ``url`` selects Streamable HTTP and ``command`` selects stdio. ``token``
    and ``env`` values are secrets and are returned separately.
    """
    if not isinstance(entry, Mapping):
        raise ServerSpecError("server", "must be a JSON object")
    raw_name = entry.get("name") or f"server-{index + 1}"
    url = entry.get("url")
    command = entry.get("command")
    if url and command:
        raise ServerSpecError("server", "set either 'url' or 'command', not both")
    if url:
        token = entry.get("token")
        spec = build_spec(
            name=raw_name,
            transport="streamable_http",
            url=url,
            auth="bearer" if token else "none",
            include_tools=entry.get("include_tools"),
            exclude_tools=entry.get("exclude_tools"),
        )
        base, query = split_url_query(spec.url)
        secrets = ServerSecrets(
            token=validate_token(token) if token else None, query=query or None
        )
        return replace(spec, url=base), secrets
    if command:
        env = validate_env(entry.get("env"))
        spec = build_spec(
            name=raw_name,
            transport="stdio",
            command=command,
            args=entry.get("args"),
            cwd=entry.get("cwd"),
            env_keys=env.keys(),
            include_tools=entry.get("include_tools"),
            exclude_tools=entry.get("exclude_tools"),
            base_dir=base_dir,
        )
        return spec, ServerSecrets(env=env)
    raise ServerSpecError("server", "needs either 'url' or 'command'")


def split_url_query(url: str) -> tuple[str, str]:
    """Split a validated *url* into the URL without its query, and the query."""
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc, parts.path, "", "")), parts.query


def join_url_query(url: str, query: str | None) -> str:
    """Rebuild the URL a client connects to from its stored parts."""
    return f"{url}?{query}" if query else url


def merge_url_query(query: str, saved: str | None) -> str:
    """Replace masked query values in *query* with the saved ones.

    The API shows every query value as ``***``. A form that sends a value back
    unchanged keeps the saved value for that parameter, so a user can edit the
    rest of a URL without re-entering an API key it carries.
    """
    saved_values: dict[str, list[str]] = {}
    for pair in (saved or "").split("&"):
        if pair:
            key, _, value = pair.partition("=")
            saved_values.setdefault(key, []).append(value)
    merged: list[str] = []
    for pair in query.split("&"):
        if not pair:
            continue
        key, sep, value = pair.partition("=")
        if sep and value == MASKED_VALUE:
            values = saved_values.get(key)
            if not values:
                raise ServerSpecError(
                    "url", f"query parameter '{key[:64]}' has no saved value; enter it"
                )
            pair = f"{key}={values.pop(0)}"
        merged.append(pair)
    return "&".join(merged)


def display_url(url: str, *, origin_only: bool = False) -> str:
    """Return *url* safe for lists and logs.

    Query values are masked (they often carry API keys). ``origin_only``
    also drops the path, for config-file servers whose paths may be secret.
    """
    try:
        parts = urlsplit(url)
    except ValueError:
        return ""
    host = parts.hostname or ""
    if ":" in host:
        host = f"[{host}]"
    try:
        port = parts.port
    except ValueError:
        port = None
    netloc = f"{host}:{port}" if port else host
    if origin_only:
        return urlunsplit((parts.scheme, netloc, "", "", ""))
    query = "&".join(
        f"{pair.partition('=')[0]}={MASKED_VALUE}" if "=" in pair else pair
        for pair in parts.query.split("&")
        if pair
    )
    return urlunsplit((parts.scheme, netloc, parts.path, query, ""))


__all__ = [
    "MASKED_VALUE",
    "MAX_NAME_LENGTH",
    "ServerSecrets",
    "ServerSpec",
    "ServerSpecError",
    "TRANSPORTS",
    "Transport",
    "build_spec",
    "display_url",
    "join_url_query",
    "merge_url_query",
    "spec_from_config_entry",
    "split_url_query",
    "validate_env",
    "validate_env_key",
    "validate_name",
    "validate_token",
    "validate_url",
]

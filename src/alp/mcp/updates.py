"""Check and update the pinned packages of stdio MCP servers.

Two kinds of servers carry a package pin (see :mod:`alp.mcp.packages`):

* **managed** servers in the catalog (the MCP Servers page). An update is a
  catalog edit: it bumps the server's ``revision``, so the runtime reconnects
  on next use and a concurrent edit fails with a conflict instead of being
  overwritten.
* **config** servers in the servers file ``[tools.mcp] servers`` names
  (``alp add``). An update rewrites the file under its cross-process lock
  and, inside the API server, swaps the server's definition in the runtime.

Either way the running server process is replaced: a tool call it is
running at that moment fails and can be retried.

:class:`McpAutoUpdater` runs the check once a day inside ``alp serve`` when
``[tools.mcp] auto_update`` is on. It only moves a pinned package to the
newest eligible release in the same major line; major updates, unpinned
servers and pre-release pins are left for the operator.
"""

from __future__ import annotations

import dataclasses
import logging
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from alp.mcp.packages import (
    DEFAULT_MIN_AGE_DAYS,
    Ecosystem,
    PackageCheck,
    PackageRef,
    RegistryError,
    Release,
    check_package,
    fetch_releases,
    find_package,
    now_utc,
    registry_client,
    with_version,
)
from alp.mcp.specs import ServerSpec, ServerSpecError, validate_args

logger = logging.getLogger(__name__)

AUTO_UPDATE_INTERVAL_SECONDS = 24 * 3600.0
# Let the server finish starting before the first check.
AUTO_UPDATE_FIRST_DELAY_SECONDS = 120.0

Source = Literal["managed", "config"]
MAX_MIN_AGE_DAYS = 365


def min_age_days(mcp_cfg: Any) -> int:
    """``[tools.mcp] update_min_age_days``, validated (0 to 365, default 3)."""
    value = getattr(mcp_cfg, "update_min_age_days", DEFAULT_MIN_AGE_DAYS)
    if isinstance(value, int) and not isinstance(value, bool):
        if 0 <= value <= MAX_MIN_AGE_DAYS:
            return value
    logger.warning(
        "[tools.mcp] update_min_age_days must be a whole number from 0 to %d; using %d",
        MAX_MIN_AGE_DAYS,
        DEFAULT_MIN_AGE_DAYS,
    )
    return DEFAULT_MIN_AGE_DAYS


class UpdateError(Exception):
    """An update cannot be applied. *code* is stable for API responses."""

    def __init__(self, code: str, message: str, field: str | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.field = field


@dataclass(frozen=True, slots=True)
class ServerPackage:
    """A server whose launcher installs a registry package."""

    source: Source
    # Catalog id (managed) or runtime key / entry name (config).
    id: str
    name: str
    ref: PackageRef
    revision: int | None = None
    # The launcher arguments the check saw; an update applies only while
    # the server still has them.
    args: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class PackageStatus:
    server: ServerPackage
    check: PackageCheck

    def to_json(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "source": self.server.source,
            "id": self.server.id,
            "name": self.server.name,
            "ecosystem": self.server.ref.ecosystem,
            "package": self.server.ref.name,
            "current": self.check.current,
            "latest": self.check.latest,
            "status": self.check.status,
        }
        if self.check.error is not None:
            data["error"] = self.check.error
        if self.server.revision is not None:
            data["revision"] = self.server.revision
        return data


# ── Collecting servers ────────────────────────────────────────────


def managed_packages(manager: Any) -> list[ServerPackage]:
    """Catalog servers that run an npm or PyPI package."""
    servers: list[ServerPackage] = []
    for row in manager.list_mcp_servers():
        if row.get("transport") != "stdio":
            continue
        try:
            spec = ServerSpec.from_catalog(row["name"], row["transport"], row["config"])
        except ServerSpecError:
            continue
        ref = find_package(spec.command, spec.args, env_keys=spec.env_keys)
        if ref is not None:
            servers.append(
                ServerPackage(
                    "managed",
                    row["id"],
                    row["name"],
                    ref,
                    int(row["revision"]),
                    tuple(spec.args),
                )
            )
    return servers


def runtime_config_packages(runtime: Any) -> list[ServerPackage]:
    """Config servers the runtime runs, keyed like the server list."""
    servers: list[ServerPackage] = []
    for server in runtime.config_servers():
        spec = server.spec
        if spec.transport != "stdio":
            continue
        ref = find_package(spec.command, spec.args, env_keys=spec.env_keys)
        if ref is not None:
            servers.append(
                ServerPackage(
                    "config", server.key, spec.name, ref, args=tuple(spec.args)
                )
            )
    return servers


def _entry_env_keys(entry: Mapping[str, Any]) -> list[str]:
    env = entry.get("env")
    return [str(key) for key in env] if isinstance(env, Mapping) else []


def _entry_package(entry: Mapping[str, Any]) -> PackageRef | None:
    command, args = entry.get("command"), entry.get("args") or []
    if entry.get("url") or not isinstance(command, str) or not isinstance(args, list):
        return None
    if not all(isinstance(arg, str) for arg in args):
        return None
    return find_package(command, args, env_keys=_entry_env_keys(entry))


def config_packages(
    entries: Sequence[Mapping[str, Any]],
    *,
    key_for: Callable[[str], str | None] = lambda name: name,
) -> list[ServerPackage]:
    """Servers-file entries that run an npm or PyPI package.

    *key_for* maps an entry name to the id to report; entries it maps to
    ``None`` are left out.
    """
    from alp.mcp.servers_file import entry_name

    servers: list[ServerPackage] = []
    for index, entry in enumerate(entries):
        ref = _entry_package(entry)
        if ref is None:
            continue
        name = entry_name(entry, index)
        key = key_for(name)
        if key is not None:
            servers.append(
                ServerPackage("config", key, name, ref, args=tuple(entry["args"]))
            )
    return servers


# ── Checking ──────────────────────────────────────────────────────

Fetch = Callable[[Ecosystem, str], list[Release]]


def check_servers(
    servers: Sequence[ServerPackage],
    *,
    min_age_days: int,
    now: datetime | None = None,
    fetch: Fetch | None = None,
) -> list[PackageStatus]:
    """Look each package up once and compare it with every server's pin."""
    now = now or now_utc()
    min_age = timedelta(days=max(0, min_age_days))
    client = registry_client() if fetch is None and servers else None

    def lookup(ecosystem: Ecosystem, name: str) -> list[Release]:
        if fetch is not None:
            return fetch(ecosystem, name)
        return fetch_releases(ecosystem, name, client=client)

    found: dict[tuple[str, str], list[Release] | RegistryError] = {}
    results: list[PackageStatus] = []
    try:
        for server in servers:
            key = (server.ref.ecosystem, server.ref.registry_name)
            if key not in found:
                try:
                    found[key] = lookup(server.ref.ecosystem, server.ref.registry_name)
                except RegistryError as exc:
                    found[key] = exc
            releases = found[key]
            if isinstance(releases, RegistryError):
                check = PackageCheck(
                    "error", server.ref.version, None, error=str(releases)
                )
            else:
                check = check_package(server.ref, releases, min_age=min_age, now=now)
            results.append(PackageStatus(server, check))
    finally:
        if client is not None:
            client.close()
    return results


# ── Applying ──────────────────────────────────────────────────────


def _pinned_args(
    command: str, args: Sequence[str], version: str, *, env_keys: Sequence[str] = ()
) -> list[str]:
    ref = find_package(command, args, env_keys=env_keys)
    if ref is None:
        raise UpdateError(
            "not_a_package",
            "This server does not run an npm or PyPI package ALP can update.",
        )
    try:
        return list(validate_args(with_version(args, ref, version)))
    except ValueError as exc:
        raise UpdateError("invalid_version", str(exc), field="version") from None


def update_managed_server(
    runtime: Any, server_id: str, version: str, *, expected_revision: int | None
) -> dict[str, Any]:
    """Pin a catalog server's package to *version*; return the updated row.

    Raises :class:`~alp.agents.grants.StoreNotFound`,
    :class:`~alp.agents.grants.StoreConflict` (the server changed since
    *expected_revision*; ``None`` skips that check, as ``PUT`` does),
    :class:`~alp.mcp.policy.PolicyError` or :class:`UpdateError`.
    """
    from alp.agents.grants import StoreConflict, StoreNotFound

    runtime.policy.require_management()
    manager = runtime.manager
    row = manager.get_mcp_server(server_id) if manager is not None else None
    if row is None:
        raise StoreNotFound("server_not_found", "MCP server not found")
    if expected_revision is not None and int(row["revision"]) != expected_revision:
        raise StoreConflict(
            "revision_conflict",
            "The MCP server was changed elsewhere; reload and try again",
        )
    if row["transport"] != "stdio":
        raise UpdateError(
            "not_a_package", "Only command (stdio) servers run a package."
        )
    spec = runtime.spec_for_row(row)
    args = _pinned_args(spec.command, spec.args, version, env_keys=spec.env_keys)
    updated_spec = dataclasses.replace(spec, args=tuple(args))
    runtime.policy.check_spec(updated_spec)
    # The new config is built from this row, so the write must land on this
    # revision even when the caller did not ask for the check.
    updated, _ = manager.update_mcp_server(
        server_id,
        expected_revision=int(row["revision"]),
        config=updated_spec.to_config(),
    )
    if int(updated["revision"]) != int(row["revision"]):
        runtime.invalidate(
            server_id, state="unchecked" if updated["active"] else "inactive"
        )
    return updated


def update_config_entry(
    path: Path,
    name: str,
    version: str,
    *,
    expected_args: Sequence[str] | None = None,
) -> tuple[int, dict[str, Any]]:
    """Pin a servers-file entry's package to *version*.

    With *expected_args*, the entry must still have exactly those launcher
    arguments (the ones the update check saw). Returns ``(index, entry)``.
    """
    from alp.mcp.servers_file import find_entry, locked, read_entries, write_entries

    with locked(path):
        entries = read_entries(path)
        index = find_entry(entries, name)
        if index is None:
            raise UpdateError(
                "server_not_found", f"No MCP server named {name!r} in {path}."
            )
        entry = entries[index]
        ref = _entry_package(entry)
        if ref is None:
            raise UpdateError(
                "not_a_package",
                f"{name} does not run an npm or PyPI package ALP can update.",
            )
        if expected_args is not None and list(entry["args"]) != list(expected_args):
            raise UpdateError(
                "changed", f"{name} changed since the check; check again."
            )
        updated = {
            **entry,
            "args": _pinned_args(
                entry["command"],
                entry["args"],
                version,
                env_keys=_entry_env_keys(entry),
            ),
        }
        entries[index] = updated
        write_entries(path, entries)
    return index, updated


def update_config_server(
    runtime: Any,
    servers_path: Path,
    config_dir: Path,
    name: str,
    version: str,
    *,
    expected_args: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Re-pin a config server in its file and in the running *runtime*."""
    from alp.mcp.specs import spec_from_config_entry

    index, entry = update_config_entry(
        servers_path, name, version, expected_args=expected_args
    )
    key = runtime.config_server_key(name) if runtime is not None else None
    if key is not None:
        try:
            spec, secrets = spec_from_config_entry(
                entry, index=index, base_dir=config_dir
            )
        except ServerSpecError as exc:
            logger.warning("MCP server %r: updated entry is invalid: %s", name, exc)
        else:
            runtime.replace_config_server(key, spec, secrets)
    return entry


# ── Automatic updates ─────────────────────────────────────────────


class McpAutoUpdater:
    """Once a day, move pinned packages to the newest release in their line."""

    def __init__(
        self,
        runtime: Any,
        config: Any,
        *,
        interval: float = AUTO_UPDATE_INTERVAL_SECONDS,
        first_delay: float = AUTO_UPDATE_FIRST_DELAY_SECONDS,
        fetch: Fetch | None = None,
    ) -> None:
        self._runtime = runtime
        self._config = config
        self._interval = interval
        self._first_delay = first_delay
        self._fetch = fetch
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(
            target=self._loop, name="alp-mcp-auto-update", daemon=True
        )
        self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=timeout)
            self._thread = None

    def _loop(self) -> None:
        delay = self._first_delay
        while not self._stop.wait(delay):
            try:
                self.run_once()
            except Exception:
                logger.warning("MCP package auto-update failed", exc_info=True)
            delay = self._interval

    def _servers_file(self) -> Any:
        from alp.mcp.servers_file import ServersFileError, locate_servers_file

        try:
            located = locate_servers_file(self._config)
        except ServersFileError:
            return None  # Inline JSON in config.toml: nothing to rewrite.
        if located.needs_config_entry:
            return None  # config.toml names no servers file: ALP does not run it.
        return located if located.path.is_file() else None

    def run_once(self) -> list[dict[str, Any]]:
        """Check every server and apply same-line updates; return what changed."""
        from alp.mcp.servers_file import ServersFileError, read_entries

        runtime = self._runtime
        mcp_cfg = self._config.tools.mcp
        servers: list[ServerPackage] = []
        manager = getattr(runtime, "manager", None)
        policy = runtime.policy
        if manager is not None and policy.management_enabled and policy.allows_stdio:
            servers.extend(managed_packages(manager))
        located = self._servers_file()
        if located is not None:
            try:
                servers.extend(config_packages(read_entries(located.path)))
            except ServersFileError as exc:
                logger.warning("MCP auto-update skipped the servers file: %s", exc)
        statuses = check_servers(
            servers, min_age_days=min_age_days(mcp_cfg), fetch=self._fetch
        )
        applied: list[dict[str, Any]] = []
        for status in statuses:
            server, check = status.server, status.check
            if check.status == "major_update":
                logger.info(
                    "MCP server %r: major update %s -> %s available; "
                    "apply it by hand after reading the release notes",
                    server.name,
                    check.current,
                    check.latest,
                )
            if check.status != "update_available" or not check.latest:
                continue
            try:
                if server.source == "managed":
                    update_managed_server(
                        runtime,
                        server.id,
                        check.latest,
                        expected_revision=server.revision,
                    )
                elif located is not None:
                    update_config_server(
                        runtime,
                        located.path,
                        located.config_dir,
                        server.name,
                        check.latest,
                        expected_args=server.args,
                    )
            except Exception as exc:
                logger.warning(
                    "MCP server %r: update to %s failed: %s",
                    server.name,
                    check.latest,
                    getattr(exc, "message", None) or exc,
                )
                continue
            logger.info(
                "MCP server %r: updated %s %s -> %s",
                server.name,
                server.ref.name,
                check.current,
                check.latest,
            )
            applied.append(status.to_json())
        return applied


__all__ = [
    "McpAutoUpdater",
    "PackageStatus",
    "ServerPackage",
    "UpdateError",
    "check_servers",
    "config_packages",
    "managed_packages",
    "min_age_days",
    "runtime_config_packages",
    "update_config_entry",
    "update_config_server",
    "update_managed_server",
]

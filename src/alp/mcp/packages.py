"""Find, check and re-pin the package an MCP server's launcher installs.

``npx`` and ``uvx`` download a server package when it starts, without a
lockfile, so ALP pins an exact version in the server's arguments
(``@scope/server@1.2.3``, ``mcp-server-fetch@2026.12.5``). This module reads
that pin out of a command line, asks the npm or PyPI registry which release
the pin may move to, and writes a new pin.

A release is eligible when it is

* a final release (no pre-release, development or local version),
* not deprecated (npm) or yanked (PyPI),
* published at least *min_age* ago, so a broken or compromised release has
  time to be noticed and pulled before ALP installs it,
* and, unless the caller allows it, not a major update (see
  :func:`is_major_update`).

Registry responses are untrusted: only versions that match a strict ASCII
pattern are used, and a response is capped in size. Lookups go only to the
public npm and PyPI registries. A server installed from a git URL, a tarball
or wheel URL, a local path or archive, an npm alias or another index (a
launcher option or a registry variable in the server's environment) is not
recognized as a package: the public registry's releases say nothing about
it, and pinning one of them could fetch a different package of the same name.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import PurePosixPath
from typing import Any, Literal
from urllib.parse import quote

Ecosystem = Literal["npm", "pypi"]
CheckStatus = Literal[
    "update_available", "major_update", "up_to_date", "unpinned", "error"
]

NPM_REGISTRY = "https://registry.npmjs.org"
PYPI_REGISTRY = "https://pypi.org/pypi"
REGISTRY_TIMEOUT_SECONDS = 15.0
# npm documents for packages with thousands of releases run to a few MB.
MAX_REGISTRY_RESPONSE_BYTES = 32 * 1024 * 1024
DEFAULT_MIN_AGE_DAYS = 3

# Every pattern is ASCII-only: ``\d`` would also match other scripts' digits.
_NPM_NAME = re.compile(r"(?:@[a-z0-9][a-z0-9._~-]*/)?[a-z0-9][a-z0-9._~-]*", re.ASCII)
_NPM_NAME_MAX = 214
_NPM_EXACT = re.compile(
    r"[0-9]{1,9}\.[0-9]{1,9}\.[0-9]{1,9}"
    r"(?:-[0-9A-Za-z.-]{1,64})?(?:\+[0-9A-Za-z.-]{1,64})?",
    re.ASCII,
)
# What may follow ``name@`` and still name a registry release: a version, a
# range or a dist-tag. Anything with ``:``, ``/`` or ``#`` is a URL, a git or
# file source, or an alias, and is not a registry package.
_NPM_DECLARED = re.compile(r"[A-Za-z0-9.*+^~<>=| _-]{1,64}", re.ASCII)
_PYPI_SPEC = re.compile(
    r"(?P<name>[A-Za-z0-9](?:[A-Za-z0-9._-]{0,98}[A-Za-z0-9])?)"
    r"(?P<extras>\[[A-Za-z0-9._, -]{0,200}\])?"
    r"(?:(?P<op>==|@|~=|!=|>=|<=|>|<)(?P<version>[A-Za-z0-9.*+!~,<>=-]{1,64}))?",
    re.ASCII,
)
_PEP440_EXACT = re.compile(
    r"[0-9]{1,9}(?:\.[0-9]{1,9}){0,5}(?:(?:a|b|rc)[0-9]{1,9})?(?:\.post[0-9]{1,9})?"
    r"(?:\.dev[0-9]{1,9})?(?:\+[a-z0-9.]{1,64})?",
    re.IGNORECASE | re.ASCII,
)
# A final release; PyPI post-releases (1.2.post1) count, they fix packaging.
_FINAL = re.compile(
    r"(?P<release>[0-9]{1,9}(?:\.[0-9]{1,9}){0,5})(?:\.post(?P<post>[0-9]{1,9}))?",
    re.ASCII,
)
# A local archive (``pkg.tgz``, ``pkg-1.0-py3-none-any.whl``) looks like a
# package name to the patterns above.
_ARCHIVE_SUFFIXES = (".tgz", ".tar", ".tar.gz", ".tar.bz2", ".zip", ".whl")
# Environment variables that point npx or uvx at another registry or index.
_INDEX_ENV = frozenset(
    {
        "npm_config_registry",
        "uv_index",
        "uv_index_url",
        "uv_default_index",
        "uv_extra_index_url",
        "uv_find_links",
        "pip_index_url",
        "pip_extra_index_url",
        "pip_find_links",
    }
)
# Version schemes whose first number is a year are date-based (CalVer).
_CALVER_FIRST = 1000

# npx options that take no value. Any other option makes the command line
# ambiguous, and the server is then not treated as a package.
_NPX_FLAGS = frozenset(
    {"-y", "--yes", "-q", "--quiet", "--silent", "--prefer-offline", "--prefer-online"}
)
_UVX_FLAGS = frozenset(
    {
        "-q",
        "--quiet",
        "-v",
        "--verbose",
        "--isolated",
        "--no-cache",
        "-n",
        "--refresh",
        "--offline",
        "--no-progress",
        "--no-config",
        "--native-tls",
        "--no-python-downloads",
        "--managed-python",
        "--no-managed-python",
    }
)
_UVX_VALUE_OPTIONS = frozenset(
    {
        "--with",
        "-w",
        "--with-editable",
        "--with-requirements",
        "--python",
        "-p",
        "--constraints",
        "-c",
        "--overrides",
        "--cache-dir",
        "--directory",
        "--project",
        "--config-file",
        "--python-preference",
        "--color",
        "--env-file",
    }
)
# A package from another index is not the PyPI package of the same name.
_UVX_INDEX_OPTIONS = frozenset(
    {
        "--index",
        "--default-index",
        "--index-url",
        "-i",
        "--extra-index-url",
        "--find-links",
        "-f",
    }
)


class RegistryError(RuntimeError):
    """A registry lookup failed. The message is safe to show."""


@dataclass(frozen=True, slots=True)
class PackageRef:
    """The package a server's launcher installs, as written in its arguments."""

    ecosystem: Ecosystem
    name: str
    # The exact version the arguments pin; ``None`` when they do not pin one
    # (no version, a range or a tag such as ``latest``).
    version: str | None
    # Position of the argument that names the package.
    index: int
    # Text before the package in that argument (``--from=``, ``--package=``).
    prefix: str = ""
    # PyPI extras, e.g. ``[cli]``.
    extras: str = ""

    @property
    def registry_name(self) -> str:
        """The name the registry knows (PyPI names are normalized)."""
        if self.ecosystem == "pypi":
            return re.sub(r"[-_.]+", "-", self.name).lower()
        return self.name

    @property
    def launcher(self) -> str:
        return "npx" if self.ecosystem == "npm" else "uvx"

    def pinned(self, version: str) -> str:
        """The argument that pins this package to *version*."""
        return f"{self.prefix}{self.name}{self.extras}@{version}"


@dataclass(frozen=True, slots=True)
class Release:
    version: str
    published_at: datetime


@dataclass(frozen=True, slots=True)
class PackageCheck:
    """What a registry lookup found for one pinned package."""

    status: CheckStatus
    current: str | None
    # The version an update moves to: the newest eligible release in the
    # current major line, else (status ``major_update``) the newest overall.
    latest: str | None
    # The newest eligible release regardless of major line.
    newest: str | None = None
    error: str | None = None


# ── Finding the package ───────────────────────────────────────────


def _program(command: str) -> str:
    name = PurePosixPath(command.replace("\\", "/")).name.lower()
    for suffix in (".cmd", ".exe", ".bat"):
        name = name.removesuffix(suffix)
    return name


def uses_other_index(env_keys: Iterable[str]) -> bool:
    """Whether these environment variables point the launcher elsewhere."""
    return any(key.lower() in _INDEX_ENV for key in env_keys)


def find_package(
    command: str, args: Sequence[str], *, env_keys: Iterable[str] = ()
) -> PackageRef | None:
    """Return the npm or PyPI package *command* installs, or ``None``.

    Recognizes ``npx [-y] PKG``, ``npx -p PKG CMD``, ``uvx PKG``,
    ``uvx --from PKG CMD`` and ``uv tool run PKG``, also behind
    ``cmd /c`` on Windows. Unknown launcher options, local paths, URLs, git
    sources and other indexes (options, or *env_keys* such as
    ``NPM_CONFIG_REGISTRY``) return ``None``.
    """
    if uses_other_index(env_keys):
        return None
    args = list(args)
    program = _program(command)
    offset = 0
    if program == "cmd" and len(args) >= 2 and args[0].lower() == "/c":
        program = _program(args[1])
        offset = 2
    if program == "npx":
        return _find_npx(args, offset)
    if program == "uvx":
        return _find_uvx(args, offset)
    if program == "uv" and args[offset : offset + 2] == ["tool", "run"]:
        return _find_uvx(args, offset + 2)
    return None


def _find_npx(args: list[str], start: int) -> PackageRef | None:
    package_at: int | None = None
    prefix = ""
    i = start
    while i < len(args):
        arg = args[i]
        if arg in ("-p", "--package"):
            if package_at is not None or i + 1 >= len(args):
                return None
            package_at = i + 1
            i += 2
            continue
        if arg.startswith("--package="):
            if package_at is not None:
                return None
            package_at, prefix = i, "--package="
            i += 1
            continue
        if arg == "--":
            i += 1
            break
        if arg.startswith("-"):
            if arg in _NPX_FLAGS:
                i += 1
                continue
            return None
        break
    if package_at is None:
        if i >= len(args):
            return None
        package_at = i
    return _npm_ref(args[package_at], package_at, prefix)


def _npm_ref(token: str, index: int, prefix: str) -> PackageRef | None:
    spec = token[len(prefix) :]
    at = spec.rfind("@")
    name, declared = (spec[:at], spec[at + 1 :]) if at > 0 else (spec, "")
    if len(name) > _NPM_NAME_MAX or not _NPM_NAME.fullmatch(name):
        return None
    if name.lower().endswith(_ARCHIVE_SUFFIXES):
        return None
    if declared and not _NPM_DECLARED.fullmatch(declared):
        return None  # github:, file:, https://, git+…, npm: aliases
    version = declared if _NPM_EXACT.fullmatch(declared) else None
    return PackageRef("npm", name, version, index, prefix=prefix)


def _find_uvx(args: list[str], start: int) -> PackageRef | None:
    package_at: int | None = None
    prefix = ""
    i = start
    while i < len(args):
        arg = args[i]
        option, has_value, _ = arg.partition("=")
        if option == "--from":
            if package_at is not None:
                return None
            if has_value:
                package_at, prefix = i, "--from="
                i += 1
            elif i + 1 < len(args):
                package_at = i + 1
                i += 2
            else:
                return None
            continue
        if option in _UVX_INDEX_OPTIONS:
            return None
        if option in _UVX_VALUE_OPTIONS:
            i += 1 if has_value else 2
            continue
        if arg == "--":
            i += 1
            break
        if arg.startswith("-"):
            if arg in _UVX_FLAGS:
                i += 1
                continue
            return None
        break
    if package_at is None:
        if i >= len(args):
            return None
        package_at = i
    return _pypi_ref(args[package_at], package_at, prefix)


def _pypi_ref(token: str, index: int, prefix: str) -> PackageRef | None:
    match = _PYPI_SPEC.fullmatch(token[len(prefix) :])
    if match is None or match["name"].lower().endswith(_ARCHIVE_SUFFIXES):
        return None
    declared = match["version"] or ""
    exact = match["op"] in ("==", "@") and _PEP440_EXACT.fullmatch(declared)
    return PackageRef(
        "pypi",
        match["name"],
        declared if exact else None,
        index,
        prefix=prefix,
        extras=match["extras"] or "",
    )


def is_exact_version(ecosystem: Ecosystem, version: str) -> bool:
    pattern = _NPM_EXACT if ecosystem == "npm" else _PEP440_EXACT
    return bool(pattern.fullmatch(version))


def with_version(args: Sequence[str], ref: PackageRef, version: str) -> list[str]:
    """Return *args* with *ref*'s argument pinned to the final *version*."""
    if parse_final(version) is None or not is_exact_version(ref.ecosystem, version):
        raise ValueError(f"{version!r} is not a final release version")
    updated = list(args)
    if not 0 <= ref.index < len(updated):
        raise ValueError("the package argument is out of range")
    updated[ref.index] = ref.pinned(version)
    return updated


# ── Versions ──────────────────────────────────────────────────────


def parse_final(version: str) -> tuple[int, ...] | None:
    """Release numbers of a final release (``1.2.3``, also ``1.2.3.post1``).

    ``None`` for anything else (pre-release, development or local version).
    """
    key = version_key(version)
    return key[0] if key is not None else None


def version_key(version: str) -> tuple[tuple[int, ...], int] | None:
    """Sort key of a final release: ``1.2 < 1.2.post1 < 1.2.1``."""
    match = _FINAL.fullmatch(version) if isinstance(version, str) else None
    if match is None:
        return None
    parts = [int(part) for part in match["release"].split(".")]
    while len(parts) > 1 and parts[-1] == 0:
        parts.pop()  # 1.2 and 1.2.0 are the same release
    post = int(match["post"]) + 1 if match["post"] is not None else 0
    return tuple(parts), post


def is_major_update(current: str, target: str) -> bool:
    """Whether moving from *current* to *target* crosses a major line.

    The first number changing is a major update; below 1.0 the second one
    changing is too (0.3 -> 0.4). Releases within 0.0 (0.0.86 -> 0.0.90) are
    not: projects that stay on 0.0 count releases in the last number.
    Date-based versions (``2026.12.5``) never are: their first number is a
    year. A version ALP cannot parse counts as major.
    """
    a, b = parse_final(current), parse_final(target)
    if a is None or b is None:
        return True
    if a[0] >= _CALVER_FIRST and b[0] >= _CALVER_FIRST:
        return False
    if a[0] != b[0]:
        return True
    if a[0] == 0:
        return (a[1:2] or (0,)) != (b[1:2] or (0,))
    return False


def pick_release(
    releases: Iterable[Release],
    *,
    min_age: timedelta,
    now: datetime,
    same_line_as: str | None = None,
    at_least: str | None = None,
) -> Release | None:
    """Newest release published before ``now - min_age``.

    *same_line_as* excludes major updates from that version; *at_least*
    excludes releases older than that version.
    """
    cutoff = now - min_age
    floor = version_key(at_least) if at_least else None
    best: Release | None = None
    best_key: tuple[tuple[int, ...], int] = ((), 0)
    for release in releases:
        key = version_key(release.version)
        if key is None or release.published_at > cutoff:
            continue
        if same_line_as is not None and is_major_update(same_line_as, release.version):
            continue
        if floor is not None and key < floor:
            continue
        if best is None or key > best_key:
            best, best_key = release, key
    return best


def check_package(
    ref: PackageRef,
    releases: Sequence[Release],
    *,
    min_age: timedelta,
    now: datetime,
) -> PackageCheck:
    """Compare *ref*'s pin with the eligible *releases*."""
    newest = pick_release(releases, min_age=min_age, now=now)
    newest_version = newest.version if newest else None
    if ref.version is None:
        return PackageCheck("unpinned", None, newest_version, newest_version)
    current = version_key(ref.version)
    if current is None:
        return PackageCheck(
            "error",
            ref.version,
            None,
            newest_version,
            error=f"pinned to the pre-release {ref.version}; change it by hand",
        )
    same_line = pick_release(
        releases, min_age=min_age, now=now, same_line_as=ref.version
    )
    if same_line is not None and (version_key(same_line.version) or ((), 0)) > current:
        return PackageCheck(
            "update_available", ref.version, same_line.version, newest_version
        )
    if newest is not None and (version_key(newest.version) or ((), 0)) > current:
        return PackageCheck("major_update", ref.version, newest.version, newest_version)
    return PackageCheck("up_to_date", ref.version, ref.version, newest_version)


# ── Registry lookups ──────────────────────────────────────────────


def registry_client() -> Any:
    """An HTTP client for registry lookups (verified TLS, no redirects)."""
    import httpx

    from alp import __version__

    return httpx.Client(
        timeout=httpx.Timeout(REGISTRY_TIMEOUT_SECONDS),
        follow_redirects=False,
        headers={"User-Agent": f"alp/{__version__}", "Accept": "application/json"},
    )


def registry_url(ecosystem: Ecosystem, registry_name: str) -> str:
    if ecosystem == "npm":
        return f"{NPM_REGISTRY}/{quote(registry_name, safe='@')}"
    return f"{PYPI_REGISTRY}/{quote(registry_name, safe='')}/json"


def fetch_releases(
    ecosystem: Ecosystem, registry_name: str, *, client: Any
) -> list[Release]:
    """Every release the registry lists for a package (final or not)."""
    import httpx

    label = "npm" if ecosystem == "npm" else "PyPI"
    url = registry_url(ecosystem, registry_name)
    try:
        with client.stream("GET", url) as response:
            if response.status_code == 404:
                raise RegistryError(f"{registry_name} is not in the {label} registry")
            if response.status_code != 200:
                raise RegistryError(
                    f"the {label} registry answered HTTP {response.status_code}"
                )
            chunks: list[bytes] = []
            size = 0
            for chunk in response.iter_bytes():
                size += len(chunk)
                if size > MAX_REGISTRY_RESPONSE_BYTES:
                    raise RegistryError(f"the {label} registry response is too large")
                chunks.append(chunk)
    except httpx.TimeoutException:
        raise RegistryError(f"the {label} registry did not answer in time") from None
    except httpx.HTTPError as exc:
        raise RegistryError(
            f"could not reach the {label} registry ({type(exc).__name__})"
        ) from None
    try:
        data = json.loads(b"".join(chunks))
    except (ValueError, UnicodeDecodeError, RecursionError):
        raise RegistryError(f"the {label} registry sent invalid JSON") from None
    if not isinstance(data, dict):
        raise RegistryError(f"the {label} registry sent an unexpected answer")
    parse = _npm_releases if ecosystem == "npm" else _pypi_releases
    return parse(data)


def _timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.astimezone(UTC) if parsed.tzinfo else None


def _npm_releases(data: Mapping[str, Any]) -> list[Release]:
    versions, times = data.get("versions"), data.get("time")
    if not isinstance(versions, dict) or not isinstance(times, dict):
        raise RegistryError("the npm registry sent an unexpected answer")
    releases: list[Release] = []
    for version, manifest in versions.items():
        if not isinstance(version, str) or not _NPM_EXACT.fullmatch(version):
            continue
        if not isinstance(manifest, dict) or manifest.get("deprecated"):
            continue
        published = _timestamp(times.get(version))
        if published is not None and isinstance(version, str):
            releases.append(Release(version, published))
    return releases


def _pypi_releases(data: Mapping[str, Any]) -> list[Release]:
    files_by_version = data.get("releases")
    if not isinstance(files_by_version, dict):
        raise RegistryError("the PyPI registry sent an unexpected answer")
    releases: list[Release] = []
    for version, files in files_by_version.items():
        if not isinstance(files, list):
            continue
        uploaded = [
            stamp
            for item in files
            if isinstance(item, dict) and not item.get("yanked")
            for stamp in [_timestamp(item.get("upload_time_iso_8601"))]
            if stamp is not None
        ]
        if uploaded and isinstance(version, str):
            # Age from the newest file: one added later has not aged yet.
            releases.append(Release(version, max(uploaded)))
    return releases


Fetcher = Callable[[Ecosystem, str], list[Release]]


def now_utc() -> datetime:
    return datetime.now(UTC)


__all__ = [
    "DEFAULT_MIN_AGE_DAYS",
    "Ecosystem",
    "Fetcher",
    "PackageCheck",
    "PackageRef",
    "RegistryError",
    "Release",
    "check_package",
    "fetch_releases",
    "find_package",
    "is_exact_version",
    "is_major_update",
    "now_utc",
    "parse_final",
    "uses_other_index",
    "version_key",
    "pick_release",
    "registry_client",
    "registry_url",
    "with_version",
]

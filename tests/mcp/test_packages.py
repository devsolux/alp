"""Package detection, version rules and registry parsing for MCP servers."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from alp.mcp import packages
from alp.mcp.packages import (
    PackageRef,
    RegistryError,
    Release,
    check_package,
    fetch_releases,
    find_package,
    is_major_update,
    parse_final,
    pick_release,
    registry_url,
    version_key,
    with_version,
)

NOW = datetime(2026, 12, 7, 12, tzinfo=UTC)
THREE_DAYS = timedelta(days=3)


def _rel(version: str, days_old: float) -> Release:
    return Release(version, NOW - timedelta(days=days_old))


# ── Finding the package ───────────────────────────────────────────


@pytest.mark.parametrize(
    ("command", "args", "expected"),
    [
        (
            "npx",
            ["-y", "@scope/pkg@1.2.3", "--flag"],
            ("npm", "@scope/pkg", "1.2.3", 1),
        ),
        ("npx", ["--yes", "pkg@1.2.3"], ("npm", "pkg", "1.2.3", 1)),
        ("npx", ["pkg"], ("npm", "pkg", None, 0)),
        ("npx", ["-y", "pkg@latest"], ("npm", "pkg", None, 1)),
        ("npx", ["-y", "pkg@^1.2.0"], ("npm", "pkg", None, 1)),
        ("npx", ["-y", "pkg@1.2.3-beta.1"], ("npm", "pkg", "1.2.3-beta.1", 1)),
        ("npx", ["-p", "pkg@2.0.0", "pkg-cli", "x"], ("npm", "pkg", "2.0.0", 1)),
        ("npx", ["--package=pkg@2.0.0", "run"], ("npm", "pkg", "2.0.0", 0)),
        ("npx", ["--", "pkg@1.0.0"], ("npm", "pkg", "1.0.0", 1)),
        ("/usr/local/bin/npx", ["-y", "pkg@1.0.0"], ("npm", "pkg", "1.0.0", 1)),
        ("npx.cmd", ["-y", "pkg@1.0.0"], ("npm", "pkg", "1.0.0", 1)),
        ("cmd", ["/c", "npx", "-y", "pkg@1.0.0"], ("npm", "pkg", "1.0.0", 3)),
        (
            "uvx",
            ["mcp-server-time@2026.12.5"],
            ("pypi", "mcp-server-time", "2026.12.5", 0),
        ),
        ("uvx", ["mcp_server==1.0"], ("pypi", "mcp_server", "1.0", 0)),
        ("uvx", ["pkg[cli]==1.0.0", "--x"], ("pypi", "pkg", "1.0.0", 0)),
        ("uvx", ["pkg>=1.0"], ("pypi", "pkg", None, 0)),
        ("uvx", ["pkg@latest"], ("pypi", "pkg", None, 0)),
        ("uvx", ["--from", "pkg==1.0.0", "pkg-cmd"], ("pypi", "pkg", "1.0.0", 1)),
        ("uvx", ["--from=pkg==1.0.0", "pkg-cmd"], ("pypi", "pkg", "1.0.0", 0)),
        ("uvx", ["--python", "3.13", "pkg@1.0.0"], ("pypi", "pkg", "1.0.0", 2)),
        ("uvx", ["--with=extra", "-q", "pkg@1.0.0"], ("pypi", "pkg", "1.0.0", 2)),
        ("uv", ["tool", "run", "pkg@1.0.0"], ("pypi", "pkg", "1.0.0", 2)),
    ],
)
def test_finds_the_package(command, args, expected):
    ref = find_package(command, args)
    assert ref is not None
    assert (ref.ecosystem, ref.name, ref.version, ref.index) == expected


@pytest.mark.parametrize(
    ("command", "args"),
    [
        ("node", ["server.js"]),
        ("python", ["-m", "server"]),
        ("npx", []),
        ("npx", ["-y"]),
        ("npx", ["--call", "echo hi"]),  # unknown option: ambiguous
        ("npx", ["-y", "./local-dir"]),
        ("npx", ["-y", "github:owner/repo"]),
        ("npx", ["-y", "https://example.com/pkg.tgz"]),
        ("npx", ["-y", "Pkg@1.0.0"]),  # npm names are lowercase
        ("npx", ["-p", "a@1.0.0", "-p", "b@1.0.0", "cmd"]),
        ("uvx", ["--index-url", "https://private.example/simple", "pkg@1.0.0"]),
        ("uvx", ["--index=https://private.example/simple", "pkg@1.0.0"]),
        ("uvx", ["git+https://github.com/o/r"]),
        ("uvx", ["./path/to/project"]),
        ("uvx", ["--from"]),
        # A declared part with a URL, a path or an alias is not a release.
        ("npx", ["-y", "pkg@npm:other@1.0.0"]),
        ("npx", ["-y", "pkg@file:../local"]),
        ("npx", ["-y", "pkg@github:owner/repo#v1"]),
        ("npx", ["-y", "pkg@https://example.com/pkg.tgz"]),
        ("npx", ["-y", "pkg@git+ssh://git@example.com/r.git"]),
        ("npx", ["-y", "pkg.tgz"]),
        ("uvx", ["pkg@https://example.com/pkg.whl"]),
        ("uvx", ["pkg @ file:///tmp/pkg"]),
        ("uvx", ["pkg-1.0-py3-none-any.whl"]),
        ("uvx", ["--from", "pkg-1.0.tar.gz", "cmd"]),
        ("uvx", ["pkg==\uff11.0"]),  # full-width digit: ASCII only
        ("uv", ["run", "pkg"]),
        ("cmd", ["/c", "node", "x.js"]),
    ],
)
def test_ignores_what_is_not_a_registry_package(command, args):
    assert find_package(command, args) is None


@pytest.mark.parametrize(
    ("command", "args", "env_keys"),
    [
        ("npx", ["-y", "p@1.0.0"], ["NPM_CONFIG_REGISTRY"]),
        ("npx", ["-y", "p@1.0.0"], ["npm_config_registry"]),
        ("uvx", ["p==1.0"], ["UV_INDEX_URL"]),
        ("uvx", ["p==1.0"], ["UV_DEFAULT_INDEX"]),
        ("uvx", ["p==1.0"], ["PIP_EXTRA_INDEX_URL"]),
    ],
)
def test_another_registry_in_the_environment_is_not_the_public_one(
    command, args, env_keys
):
    assert find_package(command, args) is not None
    assert find_package(command, args, env_keys=env_keys) is None
    assert find_package(command, args, env_keys=["API_KEY"]) is not None


def test_registry_names():
    assert (
        find_package("uvx", ["MCP_Server.Time@1.0"]).registry_name == "mcp-server-time"
    )
    assert find_package("npx", ["@a/b@1.0.0"]).registry_name == "@a/b"
    assert registry_url("npm", "@a/b") == "https://registry.npmjs.org/@a%2Fb"
    assert registry_url("pypi", "mcp-server-time") == (
        "https://pypi.org/pypi/mcp-server-time/json"
    )


@pytest.mark.parametrize(
    ("command", "args", "expected"),
    [
        ("npx", ["-y", "@s/p@1.0.0", "--x"], ["-y", "@s/p@1.1.0", "--x"]),
        ("npx", ["-y", "p"], ["-y", "p@1.1.0"]),
        ("npx", ["--package=p@1.0.0", "run"], ["--package=p@1.1.0", "run"]),
        ("uvx", ["p[cli]==1.0.0"], ["p[cli]@1.1.0"]),
        ("uvx", ["--from=p==1.0.0", "cmd"], ["--from=p@1.1.0", "cmd"]),
        ("cmd", ["/c", "npx", "-y", "p@1.0.0"], ["/c", "npx", "-y", "p@1.1.0"]),
    ],
)
def test_with_version_rewrites_only_the_package(command, args, expected):
    ref = find_package(command, args)
    updated = with_version(args, ref, "1.1.0")
    assert updated == expected
    assert find_package(command, updated).version == "1.1.0"


@pytest.mark.parametrize(
    "version", ["latest", "1.0.0-rc.1", "1.0 ; rm -rf /", "", "^1"]
)
def test_with_version_refuses_anything_but_a_final_version(version):
    ref = find_package("npx", ["-y", "p@1.0.0"])
    with pytest.raises(ValueError):
        with_version(["-y", "p@1.0.0"], ref, version)


# ── Version rules ─────────────────────────────────────────────────


def test_parse_final():
    assert parse_final("1.2.0") == parse_final("1.2") == (1, 2)
    assert parse_final("2026.12.5") == (2026, 12, 5)
    assert parse_final("1.0.post1") == (1,)  # a post-release is final
    for version in ("1.0.0-beta", "1.0rc1", "1.0.dev1", "v1.0", "", "1..2", "１.0"):
        assert parse_final(version) is None


def test_version_key_orders_post_releases():
    ordered = ["1.2", "1.2.0.post1", "1.2.post2", "1.2.1", "2.0"]
    keys = [version_key(v) for v in ordered]
    assert keys == sorted(keys)
    assert len(set(keys)) == len(keys)
    assert version_key("1.2.0") == version_key("1.2")


def test_a_post_release_is_an_update():
    releases = [_rel("1.2.0", 50), _rel("1.2.0.post1", 10)]
    ref = PackageRef("pypi", "p", "1.2.0", 0)
    check = check_package(ref, releases, min_age=THREE_DAYS, now=NOW)
    assert (check.status, check.latest) == ("update_available", "1.2.0.post1")
    assert with_version(["p==1.2.0"], ref, "1.2.0.post1") == ["p@1.2.0.post1"]
    pinned = PackageRef("pypi", "p", "1.2.0.post1", 0)
    check = check_package(pinned, releases, min_age=THREE_DAYS, now=NOW)
    assert (check.status, check.latest) == ("up_to_date", "1.2.0.post1")


@pytest.mark.parametrize(
    ("current", "target", "major"),
    [
        ("1.2.0", "1.9.9", False),
        ("1.2.0", "2.0.0", True),
        ("0.3.1", "0.3.9", False),
        ("0.3.1", "0.4.0", True),
        ("0.0.86", "0.0.90", False),
        ("2025.1.0", "2026.12.5", False),  # date-based
        ("1.0.0", "2026.1.1", True),  # scheme change
        ("1.0.0", "nope", True),
    ],
)
def test_is_major_update(current, target, major):
    assert is_major_update(current, target) is major


def test_pick_release_applies_age_line_and_floor():
    releases = [
        _rel("1.0.0", 100),
        _rel("1.5.0", 10),
        _rel("1.6.0", 1),  # too new
        _rel("2.0.0", 10),
        _rel("1.7.0-rc.1", 10),  # not final
    ]
    pick = lambda **kw: pick_release(releases, min_age=THREE_DAYS, now=NOW, **kw)  # noqa: E731
    assert pick().version == "2.0.0"
    assert pick(same_line_as="1.0.0").version == "1.5.0"
    assert pick(same_line_as="1.0.0", at_least="1.6.0") is None
    assert pick_release(releases, min_age=timedelta(0), now=NOW).version == "2.0.0"
    assert pick_release([], min_age=THREE_DAYS, now=NOW) is None


@pytest.mark.parametrize(
    ("pinned", "releases", "status", "latest"),
    [
        ("1.0.0", [("1.0.0", 50), ("1.2.0", 10)], "update_available", "1.2.0"),
        ("1.0.0", [("1.0.0", 50), ("2.0.0", 10)], "major_update", "2.0.0"),
        ("1.0.0", [("1.0.0", 50), ("1.2.0", 1)], "up_to_date", "1.0.0"),
        ("1.3.0", [("1.2.0", 50)], "up_to_date", "1.3.0"),  # ahead of the registry
        (None, [("0.3.0", 10), ("0.4.0", 1)], "unpinned", "0.3.0"),
        ("1.0.0-beta.1", [("1.0.0", 10)], "error", None),
    ],
)
def test_check_package(pinned, releases, status, latest):
    ref = PackageRef("npm", "p", pinned, 1)
    check = check_package(
        ref, [_rel(v, d) for v, d in releases], min_age=THREE_DAYS, now=NOW
    )
    assert (check.status, check.latest) == (status, latest)


def test_check_package_reports_the_newest_release_too():
    ref = PackageRef("npm", "p", "1.0.0", 1)
    releases = [_rel("1.1.0", 10), _rel("2.1.0", 10)]
    check = check_package(ref, releases, min_age=THREE_DAYS, now=NOW)
    assert (check.status, check.latest, check.newest) == (
        "update_available",
        "1.1.0",
        "2.1.0",
    )


# ── Registry responses ────────────────────────────────────────────


def _client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False)


def test_npm_releases_skip_deprecated_versions():
    document = {
        "versions": {
            "1.0.0": {},
            "1.1.0": {"deprecated": "broken, use 1.1.1"},
            "1.1.1": {},
        },
        "time": {
            "created": "2026-01-01T00:00:00.000Z",
            "1.0.0": "2026-01-01T00:00:00.000Z",
            "1.1.0": "2026-02-01T00:00:00.000Z",
            "1.1.1": "2026-02-02T00:00:00.000Z",
        },
    }
    seen: list[str] = []

    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(200, json=document)

    releases = fetch_releases("npm", "@s/p", client=_client(handler))
    assert [r.version for r in releases] == ["1.0.0", "1.1.1"]
    document["versions"]["v2.0.0"] = {}
    document["time"]["v2.0.0"] = "2026-03-01T00:00:00.000Z"
    releases = fetch_releases("npm", "@s/p", client=_client(handler))
    assert [r.version for r in releases] == ["1.0.0", "1.1.1"]  # not a version
    assert releases[1].published_at == datetime(2026, 2, 2, tzinfo=UTC)
    assert set(seen) == {"https://registry.npmjs.org/@s%2Fp"}


def test_pypi_releases_skip_yanked_and_empty_versions():
    document = {
        "releases": {
            "1.0": [{"upload_time_iso_8601": "2026-01-02T00:00:00Z", "yanked": False}],
            "1.1": [{"upload_time_iso_8601": "2026-02-01T00:00:00Z", "yanked": True}],
            "1.2": [],
            "1.3": [
                {"upload_time_iso_8601": "2026-03-05T00:00:00Z", "yanked": False},
                {"upload_time_iso_8601": "2026-03-01T00:00:00Z", "yanked": False},
            ],
        }
    }
    releases = fetch_releases(
        "pypi",
        "p",
        client=_client(lambda request: httpx.Response(200, json=document)),
    )
    # Age counts from the newest file: one uploaded later has not aged yet.
    assert {r.version: r.published_at.day for r in releases} == {"1.0": 2, "1.3": 5}


@pytest.mark.parametrize(
    ("response", "message"),
    [
        (httpx.Response(404), "is not in the npm registry"),
        (httpx.Response(503), "HTTP 503"),
        (httpx.Response(301, headers={"location": "https://evil.example"}), "HTTP 301"),
        (httpx.Response(200, content=b"not json"), "invalid JSON"),
        (httpx.Response(200, json=["x"]), "unexpected answer"),
        (httpx.Response(200, json={"versions": []}), "unexpected answer"),
    ],
)
def test_registry_failures_raise_registry_error(response, message):
    with pytest.raises(RegistryError, match=message):
        fetch_releases("npm", "p", client=_client(lambda request: response))


def test_deeply_nested_json_raises_registry_error():
    body = b"[" * 200_000 + b"]" * 200_000
    # Python 3.14 can read it when the stack has enough room left.
    with pytest.raises(RegistryError, match="invalid JSON|unexpected answer"):
        fetch_releases(
            "npm",
            "p",
            client=_client(lambda request: httpx.Response(200, content=body)),
        )


def test_network_errors_raise_registry_error():
    def refuse(request):
        raise httpx.ConnectError("refused", request=request)

    def slow(request):
        raise httpx.ReadTimeout("slow", request=request)

    with pytest.raises(RegistryError, match="could not reach the PyPI registry"):
        fetch_releases("pypi", "p", client=_client(refuse))
    with pytest.raises(RegistryError, match="did not answer in time"):
        fetch_releases("pypi", "p", client=_client(slow))


def test_oversized_registry_response_is_refused(monkeypatch):
    monkeypatch.setattr(packages, "MAX_REGISTRY_RESPONSE_BYTES", 100)
    body = json.dumps({"versions": {}, "time": {}, "pad": "x" * 200}).encode()
    with pytest.raises(RegistryError, match="too large"):
        fetch_releases(
            "npm",
            "p",
            client=_client(lambda request: httpx.Response(200, content=body)),
        )


def test_registry_client_never_follows_redirects():
    client = packages.registry_client()
    try:
        assert client.follow_redirects is False
        assert client.headers["user-agent"].startswith("alp/")
    finally:
        client.close()

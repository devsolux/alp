"""Checking and applying package updates of managed and config MCP servers."""

from __future__ import annotations

import json
import logging
import stat
import sys
from datetime import timedelta
from types import SimpleNamespace

import pytest

from alp.agents.grants import StoreConflict, StoreNotFound
from alp.agents.manager import AgentManager
from alp.mcp.packages import RegistryError, Release, now_utc
from alp.mcp.policy import McpPolicy, PolicyError
from alp.mcp.runtime import ConfigServer, McpRuntime, ServerStatus
from alp.mcp.secrets import McpSecretStore
from alp.mcp.specs import ServerSecrets, build_spec
from alp.mcp.updates import (
    McpAutoUpdater,
    UpdateError,
    check_servers,
    config_packages,
    managed_packages,
    min_age_days,
    runtime_config_packages,
    update_config_entry,
    update_config_server,
    update_managed_server,
)


def _rel(version: str, days_old: float) -> Release:
    return Release(version, now_utc() - timedelta(days=days_old))


REGISTRY = {
    "@s/mem": [_rel("1.0.0", 90), _rel("1.2.0", 20), _rel("2.0.0", 20)],
    "clock-mcp": [_rel("2025.1.0", 90), _rel("2026.3.1", 20)],
    "fresh": [_rel("1.0.0", 90), _rel("1.0.1", 0.5)],
}


def _fetch(calls: list | None = None):
    def fetch(ecosystem, name):
        if calls is not None:
            calls.append(name)
        found = REGISTRY.get(name)
        if found is None:
            raise RegistryError(f"{name} is not in the registry")
        return found

    return fetch


@pytest.fixture
def manager(tmp_path):
    store = AgentManager(str(tmp_path / "agents.db"))
    yield store
    store.close()


def _add(manager, server_id, args, *, command="npx", active=True):
    return manager.create_mcp_server(
        server_id=server_id,
        name=server_id.title(),
        transport="stdio",
        config={"command": command, "args": args},
        active=active,
    )


@pytest.fixture
def runtime(manager, tmp_path):
    rt = McpRuntime(
        manager=manager,
        policy=McpPolicy("local"),
        secret_store=McpSecretStore(tmp_path / "secrets.json"),
    )
    yield rt
    rt.close()


# ── Collecting and checking ───────────────────────────────────────


def test_managed_packages_lists_only_package_servers(manager):
    _add(manager, "mem", ["-y", "@s/mem@1.0.0"])
    _add(manager, "local", ["server.js"], command="node")
    manager.create_mcp_server(
        server_id="web",
        name="Web",
        transport="streamable_http",
        config={"url": "https://mcp.example.com/mcp", "auth": "none"},
    )
    servers = managed_packages(manager)
    assert [(s.id, s.ref.name, s.revision) for s in servers] == [("mem", "@s/mem", 1)]


def test_check_servers_looks_each_package_up_once():
    entries = [
        {"name": "a", "command": "npx", "args": ["-y", "@s/mem@1.0.0"]},
        {"name": "b", "command": "npx", "args": ["@s/mem@1.2.0"]},
        {"name": "c", "command": "uvx", "args": ["missing==1.0"]},
        {"name": "d", "url": "https://x.example/mcp"},
    ]
    calls: list[str] = []
    statuses = check_servers(
        config_packages(entries), min_age_days=3, fetch=_fetch(calls)
    )
    assert calls == ["@s/mem", "missing"]
    assert [s.to_json() for s in statuses] == [
        {
            "source": "config",
            "id": "a",
            "name": "a",
            "ecosystem": "npm",
            "package": "@s/mem",
            "current": "1.0.0",
            "latest": "1.2.0",
            "status": "update_available",
        },
        {
            "source": "config",
            "id": "b",
            "name": "b",
            "ecosystem": "npm",
            "package": "@s/mem",
            "current": "1.2.0",
            "latest": "2.0.0",
            "status": "major_update",
        },
        {
            "source": "config",
            "id": "c",
            "name": "c",
            "ecosystem": "pypi",
            "package": "missing",
            "current": "1.0",
            "latest": None,
            "status": "error",
            "error": "missing is not in the registry",
        },
    ]


def test_check_servers_without_servers_makes_no_request(monkeypatch):
    monkeypatch.setattr(
        "alp.mcp.updates.registry_client",
        lambda: pytest.fail("no client is needed"),
    )
    assert check_servers([], min_age_days=3) == []


@pytest.mark.parametrize(
    ("value", "expected"), [(0, 0), (7, 7), (365, 365), (-1, 3), (400, 3), ("5", 3)]
)
def test_min_age_days_is_validated(value, expected):
    assert min_age_days(SimpleNamespace(update_min_age_days=value)) == expected


# ── Managed servers ───────────────────────────────────────────────


def test_update_managed_server_bumps_the_revision_and_reconnects(manager, runtime):
    _add(manager, "mem", ["-y", "@s/mem@1.0.0", "--flag"])
    runtime._set_status("mem", ServerStatus(state="connected", revision=1))

    updated = update_managed_server(runtime, "mem", "1.2.0", expected_revision=1)

    assert updated["revision"] == 2
    assert updated["config"]["args"] == ["-y", "@s/mem@1.2.0", "--flag"]
    assert runtime.status("mem").state == "unchecked"


def test_update_managed_server_detects_a_concurrent_edit(manager, runtime):
    _add(manager, "mem", ["-y", "@s/mem@1.0.0"])
    manager.update_mcp_server(
        "mem", config={"command": "npx", "args": ["-y", "@s/mem@1.1.0"]}
    )
    with pytest.raises(StoreConflict):
        update_managed_server(runtime, "mem", "1.2.0", expected_revision=1)
    assert manager.get_mcp_server("mem")["config"]["args"] == ["-y", "@s/mem@1.1.0"]


def test_update_managed_server_without_a_revision_still_writes_atomically(
    manager, runtime, monkeypatch
):
    """The write is pinned to the revision the new config was built from."""
    _add(manager, "mem", ["-y", "@s/mem@1.0.0"])
    seen: list[int | None] = []
    original = manager.update_mcp_server

    def update(server_id, **kwargs):
        seen.append(kwargs.get("expected_revision"))
        return original(server_id, **kwargs)

    monkeypatch.setattr(manager, "update_mcp_server", update)
    update_managed_server(runtime, "mem", "1.2.0", expected_revision=None)
    assert seen == [1]


def test_update_managed_server_keeps_an_inactive_server_inactive(manager, runtime):
    _add(manager, "mem", ["-y", "@s/mem@1.0.0"], active=False)
    update_managed_server(runtime, "mem", "1.2.0", expected_revision=None)
    assert runtime.status("mem").state == "inactive"


def test_update_managed_server_errors(manager, runtime):
    _add(manager, "local", ["server.js"], command="node")
    _add(manager, "mem", ["-y", "@s/mem@1.0.0"])
    with pytest.raises(StoreNotFound):
        update_managed_server(runtime, "nope", "1.0.0", expected_revision=None)
    with pytest.raises(UpdateError) as not_package:
        update_managed_server(runtime, "local", "1.0.0", expected_revision=1)
    assert not_package.value.code == "not_a_package"
    with pytest.raises(UpdateError) as bad_version:
        update_managed_server(runtime, "mem", "1.0.0 --evil", expected_revision=1)
    assert (bad_version.value.code, bad_version.value.field) == (
        "invalid_version",
        "version",
    )
    assert manager.get_mcp_server("mem")["revision"] == 1


def test_update_managed_server_obeys_the_policy(manager, tmp_path):
    _add(manager, "mem", ["-y", "@s/mem@1.0.0"])
    for policy in (McpPolicy("off"), McpPolicy("restricted")):
        rt = McpRuntime(manager=manager, policy=policy)
        try:
            with pytest.raises(PolicyError):
                update_managed_server(rt, "mem", "1.2.0", expected_revision=1)
        finally:
            rt.close()
    assert manager.get_mcp_server("mem")["revision"] == 1


# ── Config servers ────────────────────────────────────────────────


def _servers_file(tmp_path, entries):
    path = tmp_path / "mcp-servers.json"
    path.write_text(json.dumps(entries), encoding="utf-8")
    return path


def test_update_config_entry_rewrites_only_that_entry(tmp_path):
    path = _servers_file(
        tmp_path,
        [
            {"name": "mem", "command": "npx", "args": ["-y", "@s/mem@1.0.0"]},
            {"name": "other", "command": "node", "args": ["x.js"], "env": {"K": "v"}},
        ],
    )
    index, entry = update_config_entry(
        path, "MEM", "1.2.0", expected_args=["-y", "@s/mem@1.0.0"]
    )
    assert index == 0
    saved = json.loads(path.read_text())
    assert saved[0]["args"] == ["-y", "@s/mem@1.2.0"]
    assert saved[1] == {
        "name": "other",
        "command": "node",
        "args": ["x.js"],
        "env": {"K": "v"},
    }
    if sys.platform != "win32":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_update_config_entry_refuses_a_changed_entry(tmp_path):
    path = _servers_file(
        tmp_path, [{"name": "mem", "command": "npx", "args": ["-y", "@s/mem@1.1.0"]}]
    )
    before = path.read_text()
    with pytest.raises(UpdateError) as changed:
        update_config_entry(path, "mem", "1.2.0", expected_args=["-y", "@s/mem@1.0.0"])
    assert changed.value.code == "changed"
    with pytest.raises(UpdateError) as missing:
        update_config_entry(path, "nope", "1.2.0")
    assert missing.value.code == "server_not_found"
    assert path.read_text() == before


def test_update_config_entry_refuses_an_entry_that_became_unpinned(tmp_path):
    """Comparing arguments, not versions, also catches a removed pin."""
    path = _servers_file(
        tmp_path, [{"name": "mem", "command": "npx", "args": ["-y", "@s/mem"]}]
    )
    with pytest.raises(UpdateError) as changed:
        update_config_entry(path, "mem", "1.2.0", expected_args=["-y", "@s/mem@1.0.0"])
    assert changed.value.code == "changed"
    assert json.loads(path.read_text())[0]["args"] == ["-y", "@s/mem"]


def test_servers_with_another_registry_are_not_packages(tmp_path, manager):
    """A private registry's package must not move to the public release."""
    entries = [
        {
            "name": "private",
            "command": "npx",
            "args": ["-y", "@s/mem@1.0.0"],
            "env": {"NPM_CONFIG_REGISTRY": "https://npm.corp.example"},
        },
        {
            "name": "index",
            "command": "uvx",
            "args": ["clock-mcp==2025.1.0"],
            "env": {"UV_INDEX_URL": "https://pypi.corp.example/simple"},
        },
    ]
    assert config_packages(entries) == []
    path = _servers_file(tmp_path, entries)
    with pytest.raises(UpdateError) as not_package:
        update_config_entry(path, "private", "1.2.0")
    assert not_package.value.code == "not_a_package"
    manager.create_mcp_server(
        server_id="corp",
        name="Corp",
        transport="stdio",
        config={
            "command": "npx",
            "args": ["-y", "@s/mem@1.0.0"],
            "env_keys": ["npm_config_registry"],
        },
    )
    assert managed_packages(manager) == []


def _fake_server_spec(name: str, args: list[str]):
    return build_spec(name=name, transport="stdio", command="npx", args=args)


def test_update_config_server_swaps_the_running_definition(tmp_path):
    path = _servers_file(
        tmp_path, [{"name": "mem", "command": "npx", "args": ["-y", "@s/mem@1.0.0"]}]
    )
    spec = _fake_server_spec("mem", ["-y", "@s/mem@1.0.0"])
    rt = McpRuntime(config_servers=[ConfigServer("config-1", spec, ServerSecrets())])
    try:
        assert [s.ref.version for s in runtime_config_packages(rt)] == ["1.0.0"]
        update_config_server(
            rt, path, tmp_path, "mem", "1.2.0", expected_args=spec.args
        )
        assert rt.config_server("config-1").spec.args == ("-y", "@s/mem@1.2.0")
        assert [s.id for s in runtime_config_packages(rt)] == ["config-1"]
    finally:
        rt.close()


# ── Automatic updates ─────────────────────────────────────────────


def _config(path, *, servers: str | None = None):
    return SimpleNamespace(
        _config_path=path.parent / "config.toml",
        _config_dir=path.parent,
        tools=SimpleNamespace(
            mcp=SimpleNamespace(
                enabled=True,
                servers=servers if servers is not None else path.name,
                auto_update=True,
                update_min_age_days=3,
            )
        ),
    )


def test_auto_update_applies_only_same_line_updates_of_pinned_packages(
    manager, runtime, tmp_path, caplog
):
    _add(manager, "mem", ["-y", "@s/mem@1.2.0"])  # only a major update
    _add(manager, "fresh", ["-y", "fresh@1.0.0"])  # newest is too new
    path = _servers_file(
        tmp_path,
        [
            {"name": "clock", "command": "uvx", "args": ["clock-mcp==2025.1.0"]},
            {"name": "loose", "command": "npx", "args": ["-y", "@s/mem"]},
        ],
    )
    spec = _fake_server_spec("clock", ["clock-mcp==2025.1.0"])
    runtime._config = {"config-1": ConfigServer("config-1", spec, ServerSecrets())}
    updater = McpAutoUpdater(runtime, _config(path), fetch=_fetch())

    with caplog.at_level(logging.INFO, logger="alp.mcp.updates"):
        applied = updater.run_once()

    assert [(a["name"], a["latest"]) for a in applied] == [("clock", "2026.3.1")]
    saved = {e["name"]: e for e in json.loads(path.read_text())}
    assert saved["clock"]["args"] == ["clock-mcp@2026.3.1"]
    assert saved["loose"]["args"] == ["-y", "@s/mem"]  # unpinned: left alone
    assert runtime.config_server("config-1").spec.args == ("clock-mcp@2026.3.1",)
    assert manager.get_mcp_server("mem")["config"]["args"] == ["-y", "@s/mem@1.2.0"]
    assert manager.get_mcp_server("fresh")["revision"] == 1
    assert "major update 1.2.0 -> 2.0.0" in caplog.text


def test_auto_update_updates_managed_servers(manager, runtime, tmp_path):
    _add(manager, "mem", ["-y", "@s/mem@1.0.0"])
    updater = McpAutoUpdater(runtime, _config(tmp_path / "none.json"), fetch=_fetch())
    applied = updater.run_once()
    assert [a["id"] for a in applied] == ["mem"]
    assert manager.get_mcp_server("mem")["config"]["args"] == ["-y", "@s/mem@1.2.0"]


def test_auto_update_skips_inline_servers_and_management_off(manager, tmp_path):
    _add(manager, "mem", ["-y", "@s/mem@1.0.0"])
    rt = McpRuntime(manager=manager, policy=McpPolicy("off"))
    try:
        config = _config(tmp_path / "x.json", servers='[{"name": "a"}]')
        assert McpAutoUpdater(rt, config, fetch=_fetch()).run_once() == []
    finally:
        rt.close()
    assert manager.get_mcp_server("mem")["revision"] == 1


def test_auto_update_leaves_managed_command_servers_alone_without_stdio(
    manager, tmp_path
):
    _add(manager, "mem", ["-y", "@s/mem@1.0.0"])
    calls: list[str] = []
    rt = McpRuntime(manager=manager, policy=McpPolicy("restricted"))
    try:
        config = _config(tmp_path / "none.json")
        assert McpAutoUpdater(rt, config, fetch=_fetch(calls)).run_once() == []
    finally:
        rt.close()
    assert calls == []
    assert manager.get_mcp_server("mem")["revision"] == 1


def test_auto_update_ignores_a_servers_file_config_does_not_name(
    manager, runtime, tmp_path
):
    """Without [tools.mcp] servers, ALP does not run the default file."""
    path = _servers_file(
        tmp_path, [{"name": "clock", "command": "uvx", "args": ["clock-mcp==2025.1.0"]}]
    )
    before = path.read_text()
    config = _config(path, servers="")
    assert McpAutoUpdater(runtime, config, fetch=_fetch()).run_once() == []
    assert path.read_text() == before


def test_auto_update_thread_starts_and_stops(manager, runtime, tmp_path):
    calls: list[str] = []
    _add(manager, "mem", ["-y", "@s/mem@1.0.0"])
    updater = McpAutoUpdater(
        runtime,
        _config(tmp_path / "none.json"),
        first_delay=0.0,
        interval=3600,
        fetch=_fetch(calls),
    )
    updater.start()
    try:
        import time

        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not calls:
            time.sleep(0.02)
        assert calls == ["@s/mem"]
    finally:
        updater.stop(timeout=5)
    assert updater._thread is None

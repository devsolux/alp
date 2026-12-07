"""Tests for ``alp add``: templates, custom servers, secrets and the servers file."""

from __future__ import annotations

import json
import stat
import sys
from datetime import timedelta
from pathlib import Path

import pytest
from click.testing import CliRunner

from alp.cli.add_cmd import TEMPLATES, add
from alp.core.config import ALPConfig, load_config
from alp.mcp.loader import config_servers_from_config
from alp.mcp.packages import RegistryError, Release, now_utc

FAKE_SERVER = str(Path(__file__).resolve().parents[1] / "mcp" / "fake_mcp_server.py")


@pytest.fixture
def home(tmp_path, monkeypatch):
    """An isolated ALP home with an empty config.toml."""
    config_path = tmp_path / "config.toml"
    config_path.write_text("[tools.mcp]\nenabled = true\n", encoding="utf-8")
    monkeypatch.setenv("ALP_CONFIG", str(config_path))
    load_config.cache_clear()
    yield tmp_path
    load_config.cache_clear()


@pytest.fixture(autouse=True)
def registry(monkeypatch):
    """No test reaches npm or PyPI: lookups return what a test puts here."""
    releases: dict[str, list[Release] | Exception] = {}
    calls: list[str] = []

    def lookup(ecosystem, name):
        calls.append(name)
        found = releases.get(name, [])
        if isinstance(found, Exception):
            raise found
        return found

    monkeypatch.setattr("alp.cli.add_cmd._lookup", lookup)
    lookup.releases = releases
    lookup.calls = calls
    return lookup


def _release(version: str, days_old: float) -> Release:
    return Release(version, now_utc() - timedelta(days=days_old))


def _run(*args: str, input: str | None = None, env: dict | None = None):
    load_config.cache_clear()
    return CliRunner().invoke(add, list(args), input=input, env=env)


def _servers(home: Path) -> list[dict]:
    return json.loads((home / "mcp-servers.json").read_text(encoding="utf-8"))


def test_list_without_arguments_shows_templates_and_servers(home):
    result = _run()
    assert result.exit_code == 0, result.output
    for name in TEMPLATES:
        assert name in result.output
    assert "none yet" in result.output


def test_template_is_saved_where_alp_reads_it(home, tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()

    result = _run("filesystem", str(docs))

    assert result.exit_code == 0, result.output
    entry = _servers(home)[0]
    assert entry["name"] == "filesystem"
    assert entry["args"][-1] == str(docs.resolve())
    assert "@modelcontextprotocol/server-filesystem@" in " ".join(entry["args"])
    # config.toml now names the file, and the loader picks the server up.
    load_config.cache_clear()
    config = load_config()
    assert config.tools.mcp.servers == "mcp-servers.json"
    servers = config_servers_from_config(config.tools.mcp, config_dir=home)
    assert [s.spec.name for s in servers] == ["filesystem"]


def test_servers_file_is_owner_only(home):
    _run("time")
    mode = stat.S_IMODE((home / "mcp-servers.json").stat().st_mode)
    if sys.platform != "win32":
        assert mode == 0o600


def test_filesystem_template_requires_a_folder(home):
    result = _run("filesystem")
    assert result.exit_code != 0
    assert "folders" in result.output
    assert not (home / "mcp-servers.json").exists()


def test_filesystem_rejects_missing_folder(home, tmp_path):
    result = _run("filesystem", str(tmp_path / "missing"))
    assert result.exit_code != 0
    assert "not an existing folder" in result.output


def test_unknown_template_lists_templates(home):
    result = _run("nope")
    assert result.exit_code == 1
    assert "Unknown template" in result.output
    assert "filesystem" in result.output


def test_templates_name_a_package_and_its_tested_release():
    """npx/uvx run without a lockfile: every package must be pinned."""
    from alp.mcp.packages import find_package, parse_final

    for name, template in TEMPLATES.items():
        if template.url:
            assert template.url.startswith("https://"), name
            assert template.package is None, name
            continue
        package = template.package
        assert package is not None, name
        assert parse_final(package.tested), f"{name}: {package.tested} is not final"
        command, args = package.launch(package.tested)
        ref = find_package(command, args)
        assert ref is not None, name
        assert (ref.ecosystem, ref.name, ref.version) == (
            package.ecosystem,
            package.name,
            package.tested,
        )


def test_template_pins_the_newest_eligible_release(home, registry):
    registry.releases["mcp-server-time"] = [
        _release("2026.12.5", 30),
        _release("2026.12.20", 10),
        _release("2026.12.28", 1),  # younger than update_min_age_days
        _release("2027.1.0rc1", 20),  # pre-release
    ]
    result = _run("time")
    assert result.exit_code == 0, result.output
    assert _servers(home)[0]["args"] == ["mcp-server-time@2026.12.20"]
    assert "2026.12.20" in result.output
    assert registry.calls == ["mcp-server-time"]


def test_template_stays_in_the_tested_major_line(home, registry):
    registry.releases["@modelcontextprotocol/server-memory"] = [
        _release("2.2.3", 40),
        _release("2.3.0", 20),
        _release("3.0.0", 20),
        _release("2.1.9", 5),  # older than the tested release
    ]
    result = _run("memory")
    assert result.exit_code == 0, result.output
    assert _servers(home)[0]["args"] == [
        "-y",
        "@modelcontextprotocol/server-memory@2.3.0",
    ]


def test_template_keeps_the_tested_release_when_the_registry_fails(home, registry):
    registry.releases["mcp-server-fetch"] = RegistryError(
        "could not reach the PyPI registry (ConnectError)"
    )
    result = _run("fetch")
    assert result.exit_code == 0, result.output
    assert _servers(home)[0]["args"] == ["mcp-server-fetch@2026.12.5"]
    assert "Could not check the PyPI registry" in result.output


def test_offline_skips_the_registry(home, registry):
    registry.releases["mcp-server-git"] = [_release("2026.12.30", 30)]
    result = _run("git", "--offline")
    assert result.exit_code == 0, result.output
    assert registry.calls == []
    assert _servers(home)[0]["args"] == ["mcp-server-git@2026.12.5"]


def test_min_age_comes_from_config(home, registry):
    (home / "config.toml").write_text(
        "[tools.mcp]\nenabled = true\nupdate_min_age_days = 0\n", encoding="utf-8"
    )
    registry.releases["mcp-server-time"] = [_release("2026.12.28", 0.01)]
    result = _run("time")
    assert result.exit_code == 0, result.output
    assert _servers(home)[0]["args"] == ["mcp-server-time@2026.12.28"]


def test_template_errors_come_before_the_registry_lookup(home, registry):
    assert _run("filesystem").exit_code != 0
    assert registry.calls == []


# ── alp add --update ──────────────────────────────────────────────


def _save(home: Path, entries: list[dict]) -> None:
    (home / "mcp-servers.json").write_text(json.dumps(entries), encoding="utf-8")
    (home / "config.toml").write_text(
        '[tools.mcp]\nenabled = true\nservers = "mcp-servers.json"\n',
        encoding="utf-8",
    )


@pytest.fixture
def saved(home, registry):
    _save(
        home,
        [
            {"name": "mem", "command": "npx", "args": ["-y", "@scope/mem@1.2.0"]},
            {"name": "clock", "command": "uvx", "args": ["clock-mcp==2025.1.0"]},
            {"name": "loose", "command": "npx", "args": ["-y", "loose-mcp", "--x"]},
            {"name": "local", "command": "node", "args": ["server.js"]},
            {"name": "web", "url": "https://mcp.example.com/mcp"},
        ],
    )
    registry.releases.update(
        {
            "@scope/mem": [
                _release("1.2.0", 60),
                _release("1.4.1", 20),
                _release("2.0.0", 20),
            ],
            "clock-mcp": [_release("2025.1.0", 60), _release("2026.3.1", 30)],
            "loose-mcp": [_release("0.3.0", 30), _release("0.4.0", 1)],
        }
    )
    return home


def test_update_check_lists_and_changes_nothing(saved):
    before = (saved / "mcp-servers.json").read_text()
    result = _run("--update", "--check")
    assert result.exit_code == 0, result.output
    out = " ".join(result.output.split())
    assert "1.2.0 → 1.4.1" in out
    assert "2025.1.0 → 2026.3.1" in out  # date-based versions are never "major"
    assert "not pinned → pin 0.3.0" in out
    assert "local" not in out and "web" not in out
    assert (saved / "mcp-servers.json").read_text() == before


def test_update_yes_applies_same_line_updates_and_pins(saved):
    result = _run("--update", "--yes")
    assert result.exit_code == 0, result.output
    entries = {e["name"]: e for e in _servers(saved)}
    assert entries["mem"]["args"] == ["-y", "@scope/mem@1.4.1"]
    assert entries["clock"]["args"] == ["clock-mcp@2026.3.1"]
    assert entries["loose"]["args"] == ["-y", "loose-mcp@0.3.0", "--x"]
    assert entries["local"]["args"] == ["server.js"]
    assert entries["web"] == {"name": "web", "url": "https://mcp.example.com/mcp"}
    if sys.platform != "win32":
        assert stat.S_IMODE((saved / "mcp-servers.json").stat().st_mode) == 0o600


def test_update_major_crosses_major_versions(saved):
    result = _run("mem", "--update", "--major", "--yes")
    assert result.exit_code == 0, result.output
    entries = {e["name"]: e for e in _servers(saved)}
    assert entries["mem"]["args"] == ["-y", "@scope/mem@2.0.0"]
    assert entries["clock"]["args"] == ["clock-mcp==2025.1.0"]  # not named


def test_update_without_a_terminal_needs_yes(saved):
    before = (saved / "mcp-servers.json").read_text()
    result = _run("--update")
    assert result.exit_code != 0
    assert "--yes" in result.output
    assert (saved / "mcp-servers.json").read_text() == before


def test_update_asks_in_a_terminal(saved, monkeypatch):
    monkeypatch.setattr("alp.cli.add_cmd._interactive", lambda: True)
    before = (saved / "mcp-servers.json").read_text()
    result = _run("mem", "--update", input="n\n")
    assert result.exit_code == 0, result.output
    assert (saved / "mcp-servers.json").read_text() == before
    result = _run("mem", "--update", input="y\n")
    assert result.exit_code == 0, result.output
    assert _servers(saved)[0]["args"] == ["-y", "@scope/mem@1.4.1"]


def test_update_reports_registry_errors(saved, registry):
    registry.releases["@scope/mem"] = RegistryError(
        "the npm registry answered HTTP 503"
    )
    result = _run("mem", "--update", "--check")
    assert result.exit_code == 0, result.output
    assert "HTTP 503" in result.output


def test_update_of_unknown_server_fails(saved):
    result = _run("nope", "--update")
    assert result.exit_code != 0
    assert "No MCP server named" in result.output


@pytest.mark.parametrize("flag", ["--check", "--major", "--yes"])
def test_update_flags_need_update(home, flag):
    result = _run(flag)
    assert result.exit_code != 0
    assert "only apply with --update" in result.output


def test_list_shows_pinned_packages_without_other_arguments(saved):
    result = _run("--list")
    assert result.exit_code == 0, result.output
    assert "npx @scope/mem@1.2.0" in result.output
    assert "npx loose-mcp" in result.output
    assert "server.js" not in result.output


def test_required_secret_from_environment(home):
    result = _run("brave-search", env={"BRAVE_API_KEY": "brave-secret"})
    assert result.exit_code == 0, result.output
    assert _servers(home)[0]["env"] == {"BRAVE_API_KEY": "brave-secret"}
    assert "brave-secret" not in result.output


def test_required_secret_prompt_is_hidden(home, monkeypatch):
    monkeypatch.delenv("BRAVE_API_KEY", raising=False)
    monkeypatch.setattr("alp.cli.add_cmd._interactive", lambda: True)
    result = CliRunner().invoke(add, ["brave-search"], input="typed-secret\n")
    assert result.exit_code == 0, result.output
    assert "typed-secret" not in result.output
    assert _servers(home)[0]["env"]["BRAVE_API_KEY"] == "typed-secret"


def test_missing_secret_without_terminal_fails_with_instructions(home, monkeypatch):
    monkeypatch.delenv("BRAVE_API_KEY", raising=False)
    result = _run("brave-search")
    assert result.exit_code != 0
    assert "BRAVE_API_KEY" in result.output
    assert not (home / "mcp-servers.json").exists()


def test_github_template_is_http_with_bearer_token(home):
    result = _run("github", env={"GITHUB_PERSONAL_ACCESS_TOKEN": "ghp_x"})
    assert result.exit_code == 0, result.output
    entry = _servers(home)[0]
    assert entry["url"] == "https://api.githubcopilot.com/mcp/"
    assert entry["token"] == "ghp_x"
    assert "command" not in entry


def test_custom_stdio_server_keeps_argument_vector(home):
    result = _run(
        "tickets",
        "--command",
        "uvx",
        "--env",
        "MODE=readonly",
        "--",
        "tickets-mcp",
        "--flag",
        "a,b",
    )
    assert result.exit_code == 0, result.output
    entry = _servers(home)[0]
    assert entry["command"] == "uvx"
    assert entry["args"] == ["tickets-mcp", "--flag", "a,b"]
    assert entry["env"] == {"MODE": "readonly"}


def test_env_name_alone_copies_from_environment(home):
    result = _run(
        "tickets",
        "--command",
        "tickets-mcp",
        "--env",
        "TICKETS_TOKEN",
        env={"TICKETS_TOKEN": "t0ken"},
    )
    assert result.exit_code == 0, result.output
    assert _servers(home)[0]["env"] == {"TICKETS_TOKEN": "t0ken"}


def test_env_name_alone_must_exist(home, monkeypatch):
    monkeypatch.delenv("NOT_SET_ANYWHERE", raising=False)
    result = _run("x", "--command", "prog", "--env", "NOT_SET_ANYWHERE")
    assert result.exit_code != 0
    assert "not set" in result.output


def test_invalid_env_name_is_rejected(home):
    result = _run("x", "--command", "prog", "--env", "1BAD=v")
    assert result.exit_code != 0


def test_custom_http_server_with_token_env(home):
    result = _run(
        "docs",
        "--url",
        "https://mcp.example.com/mcp",
        "--token-env",
        "DOCS_TOKEN",
        env={"DOCS_TOKEN": "abc"},
    )
    assert result.exit_code == 0, result.output
    entry = _servers(home)[0]
    assert entry == {
        "name": "docs",
        "url": "https://mcp.example.com/mcp",
        "token": "abc",
    }


def test_invalid_url_is_rejected_before_writing(home):
    result = _run("docs", "--url", "ftp://example.com")
    assert result.exit_code != 0
    assert "url" in result.output
    assert not (home / "mcp-servers.json").exists()


def test_command_and_url_are_exclusive(home):
    result = _run("x", "--command", "a", "--url", "https://a.example")
    assert result.exit_code != 0


def test_duplicate_name_needs_replace(home):
    assert _run("time").exit_code == 0
    duplicate = _run("time")
    assert duplicate.exit_code != 0
    assert "--replace" in duplicate.output
    assert _run("time", "--replace").exit_code == 0
    assert len(_servers(home)) == 1
    assert _run("time", "--as", "time-2").exit_code == 0
    assert [e["name"] for e in _servers(home)] == ["time", "time-2"]


def test_remove(home):
    _run("time")
    _run("fetch")
    result = _run("TIME", "--remove")
    assert result.exit_code == 0, result.output
    assert [e["name"] for e in _servers(home)] == ["fetch"]
    missing = _run("time", "--remove")
    assert missing.exit_code != 0


def test_tool_filters_are_saved(home):
    result = _run("time", "--include-tool", "get_current_time", "--exclude-tool", "x")
    assert result.exit_code == 0, result.output
    entry = _servers(home)[0]
    assert entry["include_tools"] == ["get_current_time"]
    assert entry["exclude_tools"] == ["x"]


def test_inline_servers_in_config_are_not_rewritten(home):
    (home / "config.toml").write_text(
        '[tools.mcp]\nservers = \'[{"name": "a", "command": "x"}]\'\n',
        encoding="utf-8",
    )
    result = _run("time")
    assert result.exit_code != 0
    assert "inline" in result.output


def test_existing_servers_file_from_config_is_used(home):
    (home / "custom.json").write_text(
        json.dumps([{"name": "existing", "command": "prog"}]), encoding="utf-8"
    )
    (home / "config.toml").write_text(
        '[tools.mcp]\nservers = "custom.json"\n', encoding="utf-8"
    )
    result = _run("time")
    assert result.exit_code == 0, result.output
    names = [e["name"] for e in json.loads((home / "custom.json").read_text())]
    assert names == ["existing", "time"]
    assert not (home / "mcp-servers.json").exists()


def test_servers_path_outside_home_is_refused(home):
    (home / "config.toml").write_text(
        '[tools.mcp]\nservers = "../elsewhere.json"\n', encoding="utf-8"
    )
    result = _run("time")
    assert result.exit_code != 0
    assert "outside" in result.output


def test_corrupt_servers_file_is_not_overwritten(home):
    (home / "mcp-servers.json").write_text("{not json", encoding="utf-8")
    (home / "config.toml").write_text(
        '[tools.mcp]\nservers = "mcp-servers.json"\n', encoding="utf-8"
    )
    result = _run("time")
    assert result.exit_code != 0
    assert (home / "mcp-servers.json").read_text() == "{not json"


def test_test_flag_connects_and_lists_tools(home):
    result = _run(
        "fake",
        "--command",
        sys.executable,
        "--env",
        "FAKE_MCP_TOOLS=echo,reverse",
        "--test",
        "--",
        FAKE_SERVER,
    )
    assert result.exit_code == 0, result.output
    assert "Connected" in result.output
    assert "echo" in result.output and "reverse" in result.output


def test_test_flag_reports_failure(home):
    result = _run(
        "broken",
        "--command",
        sys.executable,
        "--env",
        "FAKE_MCP_EXIT=init",
        "--test",
        "--",
        FAKE_SERVER,
    )
    assert result.exit_code == 1
    assert "Connection failed" in result.output
    # The definition is still saved so it can be fixed with --replace.
    assert _servers(home)[0]["name"] == "broken"


def test_default_config_has_no_servers_file():
    assert ALPConfig().tools.mcp.servers == ""

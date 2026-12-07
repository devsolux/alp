"""Where managed MCP servers may run and connect (``alp.mcp.policy``)."""

from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest

from alp.mcp.policy import McpPolicy, PolicyError, resolve_policy
from alp.mcp.specs import ServerSpec


def _cfg(**kwargs) -> SimpleNamespace:
    return SimpleNamespace(
        enabled=kwargs.pop("enabled", True),
        management=kwargs.pop("management", "auto"),
        allowed_hosts=kwargs.pop("allowed_hosts", []),
    )


@pytest.mark.parametrize(
    ("cfg", "bind_host", "mode"),
    [
        (_cfg(), None, "local"),
        (_cfg(), "127.0.0.1", "local"),
        (_cfg(), "localhost", "local"),
        (_cfg(), "::1", "local"),
        (_cfg(), "0.0.0.0", "restricted"),
        (_cfg(), "192.168.1.10", "restricted"),
        (_cfg(management="local"), "0.0.0.0", "local"),
        (_cfg(management="restricted"), "127.0.0.1", "restricted"),
        (_cfg(management="restricted"), None, "restricted"),
        (_cfg(management="off"), None, "off"),
        (_cfg(enabled=False), "127.0.0.1", "off"),
    ],
)
def test_resolve_policy(cfg, bind_host, mode):
    assert resolve_policy(cfg, bind_host=bind_host).mode == mode


def test_unknown_mode_falls_back_to_auto_with_warning(caplog):
    with caplog.at_level(logging.WARNING):
        policy = resolve_policy(_cfg(management="sometimes"), bind_host="0.0.0.0")
    assert policy.mode == "restricted"
    assert "sometimes" in caplog.text


def _stdio() -> ServerSpec:
    return ServerSpec(name="s", transport="stdio", command="prog")


def _http(url: str) -> ServerSpec:
    return ServerSpec(name="h", transport="streamable_http", url=url)


def test_local_allows_everything():
    policy = McpPolicy("local")
    policy.check_spec(_stdio())
    policy.check_spec(_http("http://127.0.0.1:9000/mcp"))
    assert policy.describe()["stdio_allowed"] is True


def _code(policy: McpPolicy, spec: ServerSpec) -> str:
    with pytest.raises(PolicyError) as excinfo:
        policy.check_spec(spec)
    return excinfo.value.code


def test_off_refuses_management():
    assert _code(McpPolicy("off"), _stdio()) == "management_disabled"
    assert _code(McpPolicy("off"), _http("https://a.example")) == "management_disabled"
    assert McpPolicy("off").describe()["management_enabled"] is False


class TestRestricted:
    policy = McpPolicy("restricted")

    def test_no_commands(self):
        assert _code(self.policy, _stdio()) == "stdio_unavailable"

    def test_https_required(self):
        assert _code(self.policy, _http("http://mcp.example.com")) == "https_required"

    @pytest.mark.parametrize(
        "url",
        [
            "https://127.0.0.1/mcp",
            "https://10.0.0.5/mcp",
            "https://169.254.169.254/latest",
            "https://[::1]/mcp",
            "https://localhost/mcp",
        ],
    )
    def test_private_destinations_refused(self, url):
        assert _code(self.policy, _http(url)) == "destination_not_allowed"

    def test_public_https_allowed(self, monkeypatch):
        monkeypatch.setattr("alp.security.ssrf.check_ssrf", lambda url: None)
        self.policy.check_spec(_http("https://mcp.example.com/mcp"))

    def test_allowlist_narrows_and_can_widen(self):
        policy = McpPolicy("restricted", allowed_hosts=("*.corp.example", "exact.io"))
        policy.check_spec(_http("http://mcp.corp.example/mcp"))
        policy.check_spec(_http("https://exact.io/mcp"))
        assert (
            _code(policy, _http("https://corp.example/mcp"))
            == "destination_not_allowed"
        )
        assert (
            _code(policy, _http("https://other.example/mcp"))
            == "destination_not_allowed"
        )

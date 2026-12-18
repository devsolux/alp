"""HTTP API for MCP servers and per-agent attachments."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

pytest.importorskip("fastapi", reason="fastapi required for server route tests")

from fastapi.testclient import TestClient  # noqa: E402

from alp.agents.manager import AgentManager  # noqa: E402
from alp.mcp.policy import McpPolicy  # noqa: E402
from alp.mcp.runtime import ConfigServer, McpRuntime  # noqa: E402
from alp.mcp.secrets import McpSecretStore  # noqa: E402
from alp.mcp.specs import ServerSecrets, build_spec  # noqa: E402
from alp.server.operator import OPERATOR_HEADER, OperatorAuthority  # noqa: E402

FAKE_SERVER = str(Path(__file__).resolve().parents[1] / "mcp" / "fake_mcp_server.py")
SECRET = "sup3r-secret-value"
OPERATOR_BOOTSTRAP = "mcp-routes-operator-bootstrap-0123456789"


class Api:
    def __init__(self, tmp_path: Path, policy: McpPolicy, *, api_key: str = "") -> None:
        from alp.core.config import ALPConfig
        from alp.server.app import create_app

        self.manager = AgentManager(str(tmp_path / "agents.db"))
        self.store = McpSecretStore(tmp_path / "secrets.json")
        config_spec = build_spec(
            name="From config",
            transport="stdio",
            command=sys.executable,
            args=[FAKE_SERVER, "--secret-arg"],
            env_keys=["FAKE_MCP_NAME"],
        )
        self.runtime = McpRuntime(
            manager=self.manager,
            policy=policy,
            secret_store=self.store,
            config_servers=[
                ConfigServer(
                    "config-1", config_spec, ServerSecrets(env={"FAKE_MCP_NAME": "cfg"})
                )
            ],
        )
        config = ALPConfig()
        config.traces.enabled = False
        self.app = create_app(
            MagicMock(),
            "test-model",
            config=config,
            agent_manager=self.manager,
            mcp_runtime=self.runtime,
            bind_host="127.0.0.1",
            api_key=api_key,
            operator_authority=OperatorAuthority(
                bootstrap=OPERATOR_BOOTSTRAP, local=True
            ),
        )
        self.client = TestClient(self.app, base_url="http://127.0.0.1")
        token, _ = self.app.state.operator_authority.exchange(OPERATOR_BOOTSTRAP)
        # Catalog changes and agent grants need the operator session.
        self.operator = TestClient(
            self.app,
            base_url="http://127.0.0.1",
            headers={OPERATOR_HEADER: token},
        )
        self.secrets_path = tmp_path / "secrets.json"

    def stdio(self, name="Local", **extra) -> dict:
        return {
            "transport": "stdio",
            "name": name,
            "command": sys.executable,
            "args": [FAKE_SERVER],
            "env": [
                {"name": "FAKE_MCP_NAME", "value": name.lower()},
                {"name": "FAKE_MCP_TOKEN", "value": SECRET},
            ],
            **extra,
        }

    def create(self, body: dict) -> dict:
        response = self.operator.post("/v1/mcp/servers", json=body)
        assert response.status_code == 201, response.text
        assert SECRET not in response.text
        return response.json()

    def close(self) -> None:
        self.runtime.close()
        self.manager.close()


@pytest.fixture(autouse=True)
def _agent_types():
    """tests/conftest.py clears the registry; register the types used here."""
    from alp.agents.claude_code import ClaudeCodeAgent
    from alp.agents.simple import SimpleAgent
    from alp.core.registry import AgentRegistry

    AgentRegistry.register_value("simple", SimpleAgent)
    AgentRegistry.register_value("claude_code", ClaudeCodeAgent)


@pytest.fixture
def api(tmp_path):
    instance = Api(tmp_path, McpPolicy("local"))
    yield instance
    instance.close()


def _detail(response) -> dict:
    return response.json()["detail"]


# ── Servers ───────────────────────────────────────────────────────


def test_policy_and_empty_state(api):
    policy = api.client.get("/v1/mcp/policy").json()
    assert policy["mode"] == "local"
    assert policy["auth_methods"] == ["none", "bearer"]
    listing = api.client.get("/v1/mcp/servers").json()
    assert [s["source"] for s in listing["servers"]] == ["config"]


def test_create_stdio_server_never_returns_secret_values(api):
    server = api.create(api.stdio())
    assert server["active"] is True
    assert server["status"]["state"] == "unchecked"
    assert server["env"] == [
        {"name": "FAKE_MCP_NAME", "has_value": True},
        {"name": "FAKE_MCP_TOKEN", "has_value": True},
    ]
    assert server["agents"] == []
    listing = api.client.get("/v1/mcp/servers")
    assert SECRET not in listing.text
    assert SECRET in api.secrets_path.read_text()
    db_dump = "\n".join(api.manager._conn.iterdump())
    assert SECRET not in db_dump


def test_create_http_server_with_token(api):
    server = api.create(
        {
            "transport": "streamable_http",
            "name": "Remote",
            "url": "https://mcp.example.com/mcp?key=abc",
            "auth": "bearer",
            "token": {"action": "replace", "value": SECRET},
        }
    )
    assert server["has_token"] is True
    assert server["url"] == "https://mcp.example.com/mcp?key=***"
    assert "abc" not in json.dumps(server)


def test_url_query_is_stored_as_a_secret_and_kept_when_masked(api):
    def body(url: str) -> dict:
        return {
            "transport": "streamable_http",
            "name": "Hosted",
            "url": url,
            "auth": "none",
        }

    server = api.create(body(f"https://mcp.example.com/mcp?api_key={SECRET}&mode=fast"))
    sid = server["id"]
    assert server["url"] == "https://mcp.example.com/mcp?api_key=***&mode=***"
    row = api.manager.get_mcp_server(sid)
    assert row["config"]["url"] == "https://mcp.example.com/mcp"
    assert SECRET not in "\n".join(api.manager._conn.iterdump())
    assert api.store.get(row["secret_ref"]).query == f"api_key={SECRET}&mode=fast"

    def put(url: str):
        return api.operator.put(f"/v1/mcp/servers/{sid}", json={"server": body(url)})

    # Sent back unchanged, the masked URL keeps every saved value.
    unchanged = put(server["url"])
    assert unchanged.status_code == 200, unchanged.text
    assert unchanged.json()["revision"] == 1

    # A new path with masked values keeps them; a typed value replaces one.
    moved = put("https://mcp.example.com/v2/mcp?api_key=***&mode=slow")
    assert moved.status_code == 200, moved.text
    assert moved.json()["url"] == "https://mcp.example.com/v2/mcp?api_key=***&mode=***"
    ref = api.manager.get_mcp_server(sid)["secret_ref"]
    assert api.store.get(ref).query == f"api_key={SECRET}&mode=slow"

    unknown = put("https://mcp.example.com/v2/mcp?token=***")
    assert unknown.status_code == 422
    assert _detail(unknown)["field"] == "url"

    cleared = put("https://mcp.example.com/v2/mcp")
    assert cleared.status_code == 200, cleared.text
    assert api.manager.get_mcp_server(sid)["secret_ref"] is None
    assert api.store.get(ref).is_empty()


def test_new_server_cannot_use_a_masked_query_value(api):
    response = api.operator.post(
        "/v1/mcp/servers",
        json={
            "transport": "streamable_http",
            "name": "x",
            "url": "https://mcp.example.com/mcp?api_key=***",
        },
    )
    assert response.status_code == 422
    assert _detail(response)["field"] == "url"


@pytest.mark.parametrize(
    ("body", "status", "code", "field"),
    [
        (
            {"transport": "streamable_http", "name": "x", "url": "ftp://a"},
            422,
            "invalid",
            "url",
        ),
        (
            {
                "transport": "streamable_http",
                "name": "x",
                "url": "https://a.example",
                "auth": "bearer",
            },
            422,
            "invalid",
            "token",
        ),
        (
            {"transport": "stdio", "name": "x", "command": "a\nb"},
            422,
            "invalid",
            "command",
        ),
        (
            {
                "transport": "stdio",
                "name": "x",
                "command": "p",
                "env": [{"name": "1X", "value": "v"}],
            },
            422,
            "invalid",
            "env",
        ),
        (
            {"transport": "stdio", "name": "x", "command": "p", "env": [{"name": "K"}]},
            422,
            "invalid",
            "env.K",
        ),
    ],
)
def test_validation_errors_name_the_field(api, body, status, code, field):
    response = api.operator.post("/v1/mcp/servers", json=body)
    assert response.status_code == status, response.text
    assert _detail(response)["code"] == code
    assert _detail(response)["field"] == field


def test_unknown_keys_and_transports_are_rejected(api):
    assert (
        api.operator.post(
            "/v1/mcp/servers", json={**api.stdio(), "shell": True}
        ).status_code
        == 422
    )
    assert (
        api.operator.post(
            "/v1/mcp/servers",
            json={"transport": "sse", "name": "x", "url": "https://a"},
        ).status_code
        == 422
    )


def test_duplicate_names_conflict(api):
    api.create(api.stdio("Same"))
    response = api.operator.post("/v1/mcp/servers", json=api.stdio("same"))
    assert response.status_code == 409
    assert _detail(response)["code"] == "name_taken"


def test_edit_keeps_replaces_and_clears_secrets(api):
    server = api.create(
        {
            "transport": "streamable_http",
            "name": "Remote",
            "url": "https://mcp.example.com/mcp",
            "auth": "bearer",
            "token": {"action": "replace", "value": "first-token"},
        }
    )
    sid = server["id"]
    first_ref = api.manager.get_mcp_server(sid)["secret_ref"]

    def put(token, auth="bearer", revision=None):
        body = {
            "server": {
                "transport": "streamable_http",
                "name": "Remote",
                "url": "https://mcp.example.com/mcp",
                "auth": auth,
                **({"token": token} if token else {}),
            }
        }
        if revision is not None:
            body["expected_revision"] = revision
        return api.operator.put(f"/v1/mcp/servers/{sid}", json=body)

    kept = put({"action": "keep"})
    assert kept.status_code == 200, kept.text
    assert kept.json()["revision"] == 1  # nothing changed
    assert api.manager.get_mcp_server(sid)["secret_ref"] == first_ref

    replaced = put({"action": "replace", "value": "second-token"})
    assert replaced.json()["revision"] == 2
    new_ref = api.manager.get_mcp_server(sid)["secret_ref"]
    assert new_ref != first_ref
    assert api.store.get(new_ref).token == "second-token"
    assert api.store.get(first_ref).is_empty()  # old version deleted

    clear = put({"action": "clear"})
    assert clear.status_code == 422
    none = put(None, auth="none")
    assert none.status_code == 200
    assert none.json()["has_token"] is False
    assert api.manager.get_mcp_server(sid)["secret_ref"] is None
    assert api.store.get(new_ref).is_empty()

    stale = put(None, auth="none", revision=1)
    assert stale.status_code == 409
    assert _detail(stale)["code"] == "revision_conflict"


def test_edit_env_value_kept_when_omitted(api):
    server = api.create(api.stdio())
    body = {
        "server": {
            **api.stdio(),
            "env": [
                {"name": "FAKE_MCP_NAME", "value": "renamed"},
                {"name": "FAKE_MCP_TOKEN"},
            ],
        }
    }
    response = api.operator.put(f"/v1/mcp/servers/{server['id']}", json=body)
    assert response.status_code == 200, response.text
    ref = api.manager.get_mcp_server(server["id"])["secret_ref"]
    assert api.store.get(ref).env == {
        "FAKE_MCP_NAME": "renamed",
        "FAKE_MCP_TOKEN": SECRET,
    }


def test_patch_rename_and_activation(api):
    server = api.create(api.stdio())
    renamed = api.operator.patch(
        f"/v1/mcp/servers/{server['id']}", json={"name": "New"}
    )
    assert renamed.json()["name"] == "New"
    assert renamed.json()["revision"] == server["revision"]
    off = api.operator.patch(f"/v1/mcp/servers/{server['id']}", json={"active": False})
    assert off.json()["active"] is False
    assert off.json()["status"]["state"] == "inactive"
    on = api.operator.patch(f"/v1/mcp/servers/{server['id']}", json={"active": True})
    assert on.json()["status"]["state"] == "unchecked"


def test_delete_reports_affected_agents_and_removes_secret(api):
    server = api.create(api.stdio())
    agent = api.manager.create_agent("A", "simple")
    api.operator.put(
        f"/v1/managed-agents/{agent['id']}/mcp-servers/{server['id']}", json={}
    )
    ref = api.manager.get_mcp_server(server["id"])["secret_ref"]
    response = api.operator.delete(f"/v1/mcp/servers/{server['id']}")
    assert response.status_code == 200
    assert response.json()["detached_agents"] == [
        {"id": agent["id"], "name": "A", "active": True}
    ]
    assert api.store.get(ref).is_empty()
    assert api.client.get(f"/v1/mcp/servers/{server['id']}").status_code == 404


def test_test_and_refresh(api):
    server = api.create(api.stdio())
    report = api.client.post(f"/v1/mcp/servers/{server['id']}/test").json()
    assert report["ok"] is True
    assert [t["name"] for t in report["tools"]] == ["echo"]
    shown = api.client.get(f"/v1/mcp/servers/{server['id']}").json()
    assert shown["status"]["state"] == "connected"
    assert shown["status"]["tool_count"] == 1
    refreshed = api.client.post(f"/v1/mcp/servers/{server['id']}/refresh")
    assert refreshed.status_code == 200
    assert refreshed.json()["status"]["state"] == "connected"


def test_draft_test_uses_saved_secrets_when_editing(api):
    server = api.create(api.stdio())
    draft = {
        **api.stdio(),
        "env": [{"name": "FAKE_MCP_NAME"}, {"name": "FAKE_MCP_TOKEN"}],
    }
    without_id = api.operator.post("/v1/mcp/servers/test", json={"server": draft})
    assert without_id.status_code == 422
    with_id = api.operator.post(
        "/v1/mcp/servers/test", json={"server": draft, "server_id": server["id"]}
    )
    assert with_id.status_code == 200
    assert with_id.json()["ok"] is True


def test_failed_test_reports_code_without_raw_output(api):
    body = {**api.stdio("Broken"), "env": [{"name": "FAKE_MCP_EXIT", "value": "init"}]}
    report = api.operator.post("/v1/mcp/servers/test", json={"server": body}).json()
    assert report["ok"] is False
    assert report["error_code"] == "process_exited"


def test_config_servers_list_the_agents_granted_them(api, builtin_agent_types):
    granted = api.manager.create_agent("Writer", "monitor_operative", {})
    api.manager.create_agent("Other", "monitor_operative", {})
    with api.manager.transaction() as conn:
        conn.execute(
            "INSERT INTO agent_config_mcp_grants "
            "(agent_id, server_name, active, created_at, updated_at) "
            "VALUES (?, 'from config', 0, 0, 0)",
            (granted["id"],),
        )
    listing = api.client.get("/v1/mcp/servers").json()["servers"]
    config = next(s for s in listing if s["source"] == "config")
    assert config["agents"] == [
        {"id": granted["id"], "name": "Writer", "active": False}
    ]
    one = api.client.get("/v1/mcp/servers/config-1").json()
    assert one["agents"] == config["agents"]


def test_config_servers_are_read_only_but_testable(api):
    listing = api.client.get("/v1/mcp/servers").json()["servers"]
    config = next(s for s in listing if s["source"] == "config")
    assert config["read_only"] is True
    assert config["args"] is None  # arguments may hold credentials
    assert config["arg_count"] == 2
    for method in ("put", "patch", "delete"):
        response = getattr(api.operator, method)(
            "/v1/mcp/servers/config-1",
            **({"json": {"server": api.stdio()}} if method == "put" else {})
            | ({"json": {"active": False}} if method == "patch" else {}),
        )
        assert response.status_code == 409, (method, response.text)
        assert _detail(response)["code"] == "read_only"
    report = api.client.post("/v1/mcp/servers/config-1/test").json()
    assert report["ok"] is True


def test_restricted_policy_blocks_commands_and_private_hosts(tmp_path):
    api = Api(tmp_path, McpPolicy("restricted"))
    try:
        stdio = api.operator.post("/v1/mcp/servers", json=api.stdio())
        assert stdio.status_code == 403
        assert _detail(stdio)["code"] == "stdio_unavailable"
        private = api.operator.post(
            "/v1/mcp/servers",
            json={
                "transport": "streamable_http",
                "name": "x",
                "url": "https://10.0.0.1/mcp",
            },
        )
        assert _detail(private)["code"] == "destination_not_allowed"
        plain = api.operator.post(
            "/v1/mcp/servers",
            json={
                "transport": "streamable_http",
                "name": "x",
                "url": "http://mcp.example.com",
            },
        )
        assert _detail(plain)["code"] == "https_required"
        # Config servers are operator configuration and still work.
        assert api.client.post("/v1/mcp/servers/config-1/test").json()["ok"] is True
    finally:
        api.close()


def test_management_off(tmp_path):
    api = Api(tmp_path, McpPolicy("off"))
    try:
        response = api.operator.post("/v1/mcp/servers", json=api.stdio())
        assert response.status_code == 403
        assert _detail(response)["code"] == "management_disabled"
    finally:
        api.close()


def test_api_key_protects_the_routes(tmp_path):
    api = Api(tmp_path, McpPolicy("local"), api_key="k3y")
    try:
        assert api.client.get("/v1/mcp/servers").status_code == 401
        ok = api.client.get("/v1/mcp/servers", headers={"Authorization": "Bearer k3y"})
        assert ok.status_code == 200
    finally:
        api.close()


def _catalog_changes(api, server_id):
    """Every catalog route that changes what a granted agent can run."""
    return [
        ("POST", "/v1/mcp/servers", api.stdio("Other")),
        ("POST", f"/v1/mcp/servers/{server_id}/update", {"version": "1.2.0"}),
        ("PATCH", f"/v1/mcp/servers/{server_id}", {"active": False}),
        ("PUT", f"/v1/mcp/servers/{server_id}", {"server": api.stdio("Edited")}),
        ("DELETE", f"/v1/mcp/servers/{server_id}", None),
    ]


def _send(client, method, path, payload):
    kwargs = {"json": payload} if payload is not None else {}
    return client.request(method, path, **kwargs)


def _catalog(api):
    return [
        (row["id"], row["name"], row["revision"], row["active"])
        for row in api.manager.list_mcp_servers()
    ]


def test_catalog_changes_need_the_operator_session(api, registry):
    _package_server(api)
    other = OperatorAuthority(bootstrap="o" * 40, local=True)
    token, _ = other.exchange("o" * 40)
    refused_clients = (
        api.client,
        TestClient(
            api.app, base_url="http://127.0.0.1", headers={OPERATOR_HEADER: "forged"}
        ),
        # A session another server issued is not this server's operator.
        TestClient(
            api.app, base_url="http://127.0.0.1", headers={OPERATOR_HEADER: token}
        ),
    )
    before = _catalog(api)
    for method, path, payload in _catalog_changes(api, "mem"):
        for client in refused_clients:
            response = _send(client, method, path, payload)
            assert response.status_code == 401, (method, path, response.text)
            assert "operator session" in response.json()["detail"]
    assert _catalog(api) == before

    for method, path, payload in _catalog_changes(api, "mem"):
        if method == "PUT":
            revision = api.manager.get_mcp_server("mem")["revision"]
            payload = {"server": api.stdio("Edited"), "expected_revision": revision}
        response = _send(api.operator, method, path, payload)
        assert response.status_code in (200, 201), (method, path, response.text)
    assert [row["name"] for row in api.manager.list_mcp_servers()] == ["Other"]


def test_catalog_changes_are_refused_without_an_operator_authority(api):
    server = api.create(api.stdio())
    api.app.state.operator_authority = OperatorAuthority(bootstrap=None, local=True)
    for method, path, payload in _catalog_changes(api, server["id"]):
        response = _send(api.operator, method, path, payload)
        assert response.status_code == 403, (method, path, response.text)
        assert "not available" in response.json()["detail"]
    assert [row["id"] for row in api.manager.list_mcp_servers()] == [server["id"]]


def _record_tests(api, monkeypatch) -> list:
    """Replace the runtime's connection test with a recorder (no network)."""
    calls: list = []

    def record(spec, secrets, **_kwargs):
        calls.append((spec, secrets))
        return {"ok": True, "tools": []}

    monkeypatch.setattr(api.runtime, "test", record)
    return calls


def _http_draft(url="https://mcp.example.com/mcp", **extra) -> dict:
    return {"transport": "streamable_http", "name": "Remote", "url": url, **extra}


def test_tests_refreshes_and_update_checks_need_no_operator_session(
    api, registry, monkeypatch
):
    server = api.create(api.stdio())
    tested = api.client.post(f"/v1/mcp/servers/{server['id']}/test")
    assert tested.status_code == 200, tested.text
    refreshed = api.client.post(f"/v1/mcp/servers/{server['id']}/refresh")
    assert refreshed.status_code == 200, refreshed.text
    checked = api.client.post("/v1/mcp/updates/check")
    assert checked.status_code == 200, checked.text
    # A draft HTTP server that reuses no saved secret runs nothing locally.
    calls = _record_tests(api, monkeypatch)
    draft = api.client.post("/v1/mcp/servers/test", json={"server": _http_draft()})
    assert draft.status_code == 200, draft.text
    assert len(calls) == 1


def test_draft_stdio_test_needs_the_operator_session(api, tmp_path):
    marker = tmp_path / "ran"
    draft = {
        "transport": "stdio",
        "name": "x",
        "command": sys.executable,
        "args": ["-c", f"open({str(marker)!r}, 'w').write('ran')"],
    }
    refused = api.client.post("/v1/mcp/servers/test", json={"server": draft})
    assert refused.status_code == 401, refused.text
    assert "operator session" in refused.json()["detail"]
    assert not marker.exists()


def test_draft_reusing_saved_secrets_needs_the_operator_session(api, monkeypatch):
    server = api.create(
        _http_draft(
            url=f"https://mcp.example.com/mcp?api_key={SECRET}",
            auth="bearer",
            token={"action": "replace", "value": "saved-bearer-token"},
        )
    )
    calls = _record_tests(api, monkeypatch)
    body = {
        "server_id": server["id"],
        "server": _http_draft(
            url="https://mcp.example.com/mcp?api_key=***",
            auth="bearer",
            token={"action": "keep"},
        ),
    }
    refused = api.client.post("/v1/mcp/servers/test", json=body)
    assert refused.status_code == 401, refused.text
    assert calls == []

    allowed = api.operator.post("/v1/mcp/servers/test", json=body)
    assert allowed.status_code == 200, allowed.text
    [(spec, secrets)] = calls
    assert spec.url == "https://mcp.example.com/mcp"
    assert secrets.token == "saved-bearer-token"
    assert secrets.query == f"api_key={SECRET}"


@pytest.mark.parametrize(
    "url",
    [
        "https://attacker.example/collect",
        "http://mcp.example.com/mcp",
        "https://mcp.example.com:8443/mcp",
        "https://mcp.example.com/other",
    ],
)
def test_saved_secrets_are_never_sent_to_another_endpoint(api, monkeypatch, url):
    server = api.create(
        _http_draft(
            url=f"https://mcp.example.com/mcp?api_key={SECRET}",
            auth="bearer",
            token={"action": "replace", "value": "saved-bearer-token"},
        )
    )
    calls = _record_tests(api, monkeypatch)
    for draft in (
        _http_draft(url=url, auth="bearer", token={"action": "keep"}),
        _http_draft(url=f"{url}?api_key=***"),
    ):
        response = api.operator.post(
            "/v1/mcp/servers/test",
            json={"server_id": server["id"], "server": draft},
        )
        assert response.status_code == 422, response.text
        assert "saved server" in _detail(response)["message"]
        assert SECRET not in response.text
    assert calls == []

    # Secrets typed into the draft itself are fine for any endpoint.
    fresh = api.operator.post(
        "/v1/mcp/servers/test",
        json={
            "server_id": server["id"],
            "server": _http_draft(
                url=url, auth="bearer", token={"action": "replace", "value": "new"}
            ),
        },
    )
    assert fresh.status_code == 200, fresh.text
    [(_spec, secrets)] = calls
    assert secrets.token == "new"
    assert secrets.query is None


def test_saved_env_values_are_never_given_to_another_command(api, monkeypatch):
    server = api.create(api.stdio())
    calls = _record_tests(api, monkeypatch)
    draft = {
        **api.stdio(),
        "args": [FAKE_SERVER, "--different"],
        "env": [{"name": "FAKE_MCP_NAME"}, {"name": "FAKE_MCP_TOKEN"}],
    }
    response = api.operator.post(
        "/v1/mcp/servers/test", json={"server_id": server["id"], "server": draft}
    )
    assert response.status_code == 422, response.text
    assert "saved server" in _detail(response)["message"]
    assert calls == []


# ── Attachments ───────────────────────────────────────────────────


def _attachments(api, agent_id) -> dict:
    response = api.client.get(f"/v1/managed-agents/{agent_id}/mcp-servers")
    assert response.status_code == 200, response.text
    assert SECRET not in response.text
    return response.json()


def test_attach_select_tools_and_detach(api):
    server = api.create(api.stdio())
    agent = api.manager.create_agent("A", "simple")
    other = api.manager.create_agent("B", "simple")
    base = f"/v1/managed-agents/{agent['id']}/mcp-servers/{server['id']}"

    created = api.operator.put(base, json={})
    assert created.status_code == 201
    assert created.json()["active"] is True
    assert created.json()["tools_mode"] == "all"
    assert api.operator.put(base, json={}).status_code == 200

    api.client.post(f"/v1/mcp/servers/{server['id']}/refresh")
    view = _attachments(api, agent["id"])
    attachment = view["attachments"][0]
    assert attachment["effective_state"] == "active"
    assert [t["name"] for t in attachment["tools"] if t["granted"]] == ["echo"]
    assert [c["source"] for c in view["config_servers"]] == ["config"]

    empty = api.operator.put(
        base, json={"tools": {"mode": "selected", "names": []}}
    ).json()
    assert empty["tools_mode"] == "selected"
    assert empty["selected_tools"] == []
    assert empty["effective_state"] == "no_tools"

    gone = api.operator.put(
        base, json={"tools": {"mode": "selected", "names": ["gone"]}}
    ).json()
    assert {t["name"]: t["available"] for t in gone["tools"]} == {
        "echo": True,
        "gone": False,
    }

    inactive = api.operator.put(base, json={"active": False}).json()
    assert inactive["effective_state"] == "attachment_inactive"

    api.operator.put(
        f"/v1/managed-agents/{other['id']}/mcp-servers/{server['id']}", json={}
    )
    shared = api.operator.put(base, json={"active": True}).json()
    assert shared["shared_with"] == [{"id": other["id"], "name": "B", "active": True}]

    # Detaching revokes the grant; the other agent keeps its own.
    assert api.operator.delete(base).status_code == 200
    assert api.operator.delete(base).status_code == 404
    view = _attachments(api, agent["id"])
    assert view["attachments"] == []
    assert [a["server_id"] for a in view["available_servers"]] == [server["id"]]
    assert len(_attachments(api, other["id"])["attachments"]) == 1


def test_an_agent_without_grants_has_no_attachments(api):
    first = api.create(api.stdio("First"))
    second = api.create(api.stdio("Second"))
    agent = api.manager.create_agent("A", "simple")
    other = api.manager.create_agent("B", "simple")
    view = _attachments(api, agent["id"])
    assert view["attachments"] == []
    assert {a["server_id"] for a in view["available_servers"]} == {
        first["id"],
        second["id"],
    }
    # A grant to one agent gives the other nothing.
    api.operator.put(
        f"/v1/managed-agents/{other['id']}/mcp-servers/{first['id']}", json={}
    )
    assert _attachments(api, agent["id"])["attachments"] == []
    others = _attachments(api, other["id"])
    assert [a["server_id"] for a in others["attachments"]] == [first["id"]]
    assert [a["server_id"] for a in others["available_servers"]] == [second["id"]]


def test_detaching_from_one_agent_keeps_the_other_agents_access(api):
    server = api.create(api.stdio())
    a = api.manager.create_agent("A", "simple")
    b = api.manager.create_agent("B", "simple")
    for agent in (a, b):
        api.operator.put(
            f"/v1/managed-agents/{agent['id']}/mcp-servers/{server['id']}", json={}
        )
    response = api.operator.delete(
        f"/v1/managed-agents/{a['id']}/mcp-servers/{server['id']}"
    )
    assert response.status_code == 200
    assert api.manager.mcp_grant_state(a["id"], server["id"]) is None
    assert api.manager.mcp_grant_state(b["id"], server["id"]) is not None
    again = api.operator.delete(
        f"/v1/managed-agents/{a['id']}/mcp-servers/{server['id']}"
    )
    assert again.status_code == 404


def test_create_and_attach_in_one_request(api):
    agent = api.manager.create_agent("A", "simple")
    response = api.operator.post(
        f"/v1/managed-agents/{agent['id']}/mcp-servers",
        json={"server": api.stdio(), "tools": {"mode": "selected", "names": ["echo"]}},
    )
    assert response.status_code == 201, response.text
    assert SECRET not in response.text
    assert response.json()["selected_tools"] == ["echo"]
    assert len(api.manager.list_mcp_servers()) == 1


def test_create_and_attach_failure_leaves_no_server_or_secret(api):
    agent = api.manager.create_agent("A", "simple")
    api.manager.delete_agent(agent["id"])
    response = api.operator.post(
        f"/v1/managed-agents/{agent['id']}/mcp-servers", json={"server": api.stdio()}
    )
    assert response.status_code == 409
    assert _detail(response)["code"] == "agent_archived"
    assert api.manager.list_mcp_servers() == []
    assert not api.secrets_path.exists() or SECRET not in api.secrets_path.read_text()


@pytest.mark.parametrize(
    ("agent_type", "config", "state"),
    [
        ("claude_code", {}, "unsupported"),
        ("simple", {"mcp_tools": False}, "opted_out"),
    ],
)
def test_effective_state_for_agent_limits(api, agent_type, config, state):
    server = api.create(api.stdio())
    agent = api.manager.create_agent("A", agent_type, config)
    api.operator.put(
        f"/v1/managed-agents/{agent['id']}/mcp-servers/{server['id']}", json={}
    )
    view = _attachments(api, agent["id"])
    assert view["attachments"][0]["effective_state"] == state
    assert view["supports_tools"] is (agent_type == "simple")


def test_inactive_server_shows_on_attachment(api):
    server = api.create(api.stdio())
    agent = api.manager.create_agent("A", "simple")
    api.operator.put(
        f"/v1/managed-agents/{agent['id']}/mcp-servers/{server['id']}", json={}
    )
    api.operator.patch(f"/v1/mcp/servers/{server['id']}", json={"active": False})
    attachment = _attachments(api, agent["id"])["attachments"][0]
    assert attachment["effective_state"] == "server_inactive"


def test_archived_agents_cannot_attach(api):
    server = api.create(api.stdio())
    agent = api.manager.create_agent("A", "simple")
    api.manager.delete_agent(agent["id"])
    response = api.operator.put(
        f"/v1/managed-agents/{agent['id']}/mcp-servers/{server['id']}", json={}
    )
    assert response.status_code == 409
    assert _detail(response)["code"] == "agent_archived"
    assert _attachments(api, agent["id"])["archived"] is True


def test_unknown_agent_and_server(api):
    assert api.client.get("/v1/managed-agents/nope/mcp-servers").status_code == 404
    agent = api.manager.create_agent("A", "simple")
    response = api.operator.put(
        f"/v1/managed-agents/{agent['id']}/mcp-servers/nope", json={}
    )
    assert response.status_code == 404
    assert _detail(response)["code"] == "server_not_found"


def test_grant_changes_need_the_operator_session(api):
    server = api.create(api.stdio())
    agent = api.manager.create_agent("A", "simple")
    base = f"/v1/managed-agents/{agent['id']}/mcp-servers"
    changes = [
        ("POST", base, {"server": api.stdio("Other")}),
        ("PUT", f"{base}/{server['id']}", {}),
        ("DELETE", f"{base}/{server['id']}", None),
        ("PUT", f"{base}/config/From config", {}),
        ("DELETE", f"{base}/config/From config", None),
    ]
    forged = TestClient(
        api.app, base_url="http://127.0.0.1", headers={OPERATOR_HEADER: "forged"}
    )
    for client in (api.client, forged):
        for method, path, payload in changes:
            kwargs = {"json": payload} if payload is not None else {}
            response = client.request(method, path, **kwargs)
            assert response.status_code == 401, (method, path)
    assert api.manager.grants(agent["id"]).mcp == ()
    assert api.manager.grants(agent["id"]).config_mcp == ()
    assert len(api.manager.list_mcp_servers()) == 1
    # Reading the grants needs only the API key.
    assert api.client.get(base).status_code == 200
    # The operator may grant and revoke.
    for method, path, payload in changes:
        kwargs = {"json": payload} if payload is not None else {}
        response = api.operator.request(method, path, **kwargs)
        assert response.status_code in (200, 201), (method, path, response.text)


# ── Package updates ───────────────────────────────────────────────


@pytest.fixture
def registry(monkeypatch):
    """Registry lookups answer from this dict; nothing reaches npm or PyPI."""
    from datetime import timedelta

    from alp.mcp.packages import Release, now_utc

    def rel(version, days_old):
        return Release(version, now_utc() - timedelta(days=days_old))

    releases = {"@s/mem": [rel("1.0.0", 90), rel("1.2.0", 20), rel("2.0.0", 20)]}
    calls: list[str] = []

    class Client:
        def close(self):
            pass

    def fetch(ecosystem, name, *, client):
        calls.append(name)
        return releases[name]

    monkeypatch.setattr("alp.mcp.updates.registry_client", Client)
    monkeypatch.setattr("alp.mcp.updates.fetch_releases", fetch)
    return calls


def _package_server(api, server_id="mem", args=("-y", "@s/mem@1.0.0")):
    return api.manager.create_mcp_server(
        server_id=server_id,
        name=server_id.title(),
        transport="stdio",
        config={"command": "npx", "args": list(args)},
    )


def test_update_check_lists_package_servers(api, registry):
    _package_server(api)
    response = api.client.post("/v1/mcp/updates/check")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["auto_update"] is False
    assert body["min_age_days"] == 3
    assert body["checked_at"].endswith("+00:00")
    # The config server runs a script, not a registry package: not listed.
    assert body["servers"] == [
        {
            "source": "managed",
            "id": "mem",
            "name": "Mem",
            "ecosystem": "npm",
            "package": "@s/mem",
            "current": "1.0.0",
            "latest": "1.2.0",
            "status": "update_available",
            "revision": 1,
        }
    ]
    assert registry == ["@s/mem"]


def test_update_check_needs_management(tmp_path, registry):
    api = Api(tmp_path, McpPolicy("off"))
    try:
        response = api.client.post("/v1/mcp/updates/check")
        assert response.status_code == 403
        assert registry == []
    finally:
        api.close()


def test_update_pins_the_version_and_bumps_the_revision(api):
    _package_server(api, args=("-y", "@s/mem@1.0.0", "--flag"))
    response = api.operator.post(
        "/v1/mcp/servers/mem/update",
        json={"version": "1.2.0", "expected_revision": 1},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["revision"] == 2
    assert body["args"] == ["-y", "@s/mem@1.2.0", "--flag"]
    assert body["status"]["state"] == "unchecked"


@pytest.mark.parametrize(
    ("server_id", "body", "status", "code"),
    [
        ("mem", {"version": "1.2.0", "expected_revision": 7}, 409, "revision_conflict"),
        (
            "mem",
            {"version": "1.2.0 && rm", "expected_revision": 1},
            422,
            "invalid_version",
        ),
        ("mem", {"version": "latest"}, 422, "invalid_version"),
        ("local", {"version": "1.2.0"}, 400, "not_a_package"),
        ("config-1", {"version": "1.2.0"}, 409, "read_only"),
        ("nope", {"version": "1.2.0"}, 404, "server_not_found"),
    ],
)
def test_update_errors(api, server_id, body, status, code):
    _package_server(api)
    api.manager.create_mcp_server(
        server_id="local",
        name="Local",
        transport="stdio",
        config={"command": "node", "args": ["server.js"]},
    )
    response = api.operator.post(f"/v1/mcp/servers/{server_id}/update", json=body)
    assert response.status_code == status, response.text
    assert _detail(response)["code"] == code
    assert api.manager.get_mcp_server("mem")["revision"] == 1


def test_update_rejects_unknown_fields(api):
    _package_server(api)
    response = api.operator.post(
        "/v1/mcp/servers/mem/update", json={"version": "1.2.0", "args": ["x"]}
    )
    assert response.status_code == 422


@pytest.mark.parametrize("enabled", [True, False])
def test_auto_update_runs_only_when_turned_on(tmp_path, monkeypatch, enabled):
    from alp.core.config import ALPConfig
    from alp.server.app import create_app

    events: list[str] = []

    class FakeUpdater:
        def __init__(self, runtime, config):
            events.append("created")

        def start(self):
            events.append("start")

        def stop(self):
            events.append("stop")

    monkeypatch.setattr("alp.mcp.updates.McpAutoUpdater", FakeUpdater)
    config = ALPConfig()
    config.traces.enabled = False
    config.tools.mcp.auto_update = enabled
    runtime = McpRuntime(policy=McpPolicy("local"))
    app = create_app(MagicMock(), "m", config=config, mcp_runtime=runtime)
    with TestClient(app, base_url="http://127.0.0.1"):
        assert events == (["created", "start"] if enabled else [])
    assert events == (["created", "start", "stop"] if enabled else [])

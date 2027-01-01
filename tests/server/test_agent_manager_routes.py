"""Tests for Agent Manager API routes."""

from __future__ import annotations

import json
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from alp.agents.manager import AgentManager


@pytest.fixture
def manager():
    with tempfile.TemporaryDirectory() as tmpdir:
        mgr = AgentManager(db_path=str(Path(tmpdir) / "agents.db"))
        yield mgr
        mgr.close()


try:
    from fastapi.testclient import TestClient

    HAS_FASTAPI = True
except ImportError:
    HAS_FASTAPI = False


BOOTSTRAP = "agent-routes-bootstrap-credential-0123"


@pytest.mark.skipif(not HAS_FASTAPI, reason="fastapi not installed")
class TestAgentManagerRoutes:
    @pytest.fixture
    def app(self, manager, builtin_agent_types):  # noqa: ARG002
        from fastapi import FastAPI

        from alp.server.agent_manager_routes import create_agent_manager_router
        from alp.server.operator import OperatorAuthority

        app = FastAPI()
        routers = create_agent_manager_router(manager)
        for r in routers:
            app.include_router(r)
        app.state.operator_authority = OperatorAuthority(
            bootstrap=BOOTSTRAP, local=True
        )
        return app

    @pytest.fixture
    def client(self, app):
        """A client with the API key only: no operator session."""
        return TestClient(app)

    @pytest.fixture
    def operator(self, app):
        """A client signed in as the operator."""
        from alp.server.operator import OPERATOR_HEADER

        token, _ = app.state.operator_authority.exchange(BOOTSTRAP)
        return TestClient(app, headers={OPERATOR_HEADER: token})

    def test_list_agents_empty(self, client):
        resp = client.get("/v1/managed-agents")
        assert resp.status_code == 200
        assert resp.json()["agents"] == []

    @pytest.mark.parametrize("failing", [False, True])
    def test_trace_requests_close_the_trace_store(
        self, manager, client, monkeypatch, failing: bool
    ):
        """Each request opens the database, so each one has to close it."""
        from alp.traces import store as trace_store

        open_stores = []

        class RecordingStore(trace_store.TraceStore):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                open_stores.append(self)

            def close(self):
                super().close()
                open_stores.remove(self)

            def _broken(self, *args, **kwargs):
                raise RuntimeError("broken database")

            if failing:
                get = list_traces = _broken

        monkeypatch.setattr(trace_store, "TraceStore", RecordingStore)
        agent_id = manager.create_agent(name="traced", agent_type="simple")["id"]

        listed = client.get(f"/v1/managed-agents/{agent_id}/traces")
        single = client.get(f"/v1/managed-agents/{agent_id}/traces/missing")

        assert (listed.status_code, single.status_code) == (
            (500, 500) if failing else (200, 404)
        )
        assert open_stores == []

    def test_sendblue_verify_uses_async_http_client(self, client):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = [
            "+15551234567",
            {"phone_number": "+15557654321"},
            None,
        ]

        with patch("httpx.AsyncClient") as mock_client_cls:
            instance = mock_client_cls.return_value.__aenter__.return_value
            instance.get = AsyncMock(return_value=mock_resp)
            resp = client.post(
                "/v1/channels/sendblue/verify",
                json={"api_key_id": "key-id", "api_secret_key": "secret"},
            )

        assert resp.status_code == 200
        assert resp.json()["valid"] is True
        assert resp.json()["numbers"] == ["+15551234567", "+15557654321"]
        instance.get.assert_awaited_once()

    def test_sendblue_register_webhook_uses_async_http_client(
        self, app, operator, monkeypatch
    ):
        from alp.core.config import ALPConfig

        monkeypatch.delenv("SENDBLUE_WEBHOOK_SECRET", raising=False)
        app.state.config = ALPConfig()
        app.state.config.channel.sendblue.webhook_secret = "sb-secret"
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {"ok": True}

        with patch("httpx.AsyncClient") as mock_client_cls:
            instance = mock_client_cls.return_value.__aenter__.return_value
            instance.post = AsyncMock(return_value=mock_resp)
            resp = operator.post(
                "/v1/channels/sendblue/register-webhook",
                json={
                    "api_key_id": "key-id",
                    "api_secret_key": "secret",
                    "webhook_url": "https://example.com/webhooks/sendblue",
                },
            )

        assert resp.status_code == 200
        assert resp.json()["registered"] is True
        instance.post.assert_awaited_once()
        # The webhook carries the secret /webhooks/sendblue checks
        # (https://docs.sendblue.com/getting-started/webhooks).
        assert instance.post.call_args.kwargs["json"] == {
            "webhooks": [
                {
                    "url": "https://example.com/webhooks/sendblue",
                    "secret": "sb-secret",
                }
            ],
            "type": "receive",
        }

    def test_binding_sendblue_wires_the_secret_and_sender_check(
        self, app, operator, monkeypatch
    ):
        from alp.core.config import ALPConfig

        monkeypatch.delenv("SENDBLUE_WEBHOOK_SECRET", raising=False)
        app.state.config = ALPConfig()
        app.state.config.channel.sendblue.webhook_secret = "sb-secret"
        app.state.config.channel.sendblue.allowed_senders = ["+15551234567"]
        agent_id = operator.post("/v1/managed-agents", json={"name": "texter"}).json()[
            "id"
        ]

        resp = operator.post(
            f"/v1/managed-agents/{agent_id}/channels",
            json={
                "channel_type": "sendblue",
                "config": {
                    "api_key_id": "k",
                    "api_secret_key": "s",
                    "from_number": "+15550000000",
                },
            },
        )

        assert resp.status_code == 200
        assert app.state.sendblue_channel.webhook_secret == "sb-secret"
        bridge = app.state.channel_bridge
        assert bridge.adapter("sendblue") is app.state.sendblue_channel
        assert bridge.allows("sendblue", "+15551234567")
        assert not bridge.allows("sendblue", "+15559990000")

    def test_registering_the_webhook_needs_an_operator_session(
        self, app, client, monkeypatch
    ):
        """It sends the server's secret to the account that the caller names."""
        from alp.core.config import ALPConfig

        monkeypatch.delenv("SENDBLUE_WEBHOOK_SECRET", raising=False)
        app.state.config = ALPConfig()
        app.state.config.channel.sendblue.webhook_secret = "sb-secret"

        with patch("httpx.AsyncClient") as mock_client_cls:
            resp = client.post(
                "/v1/channels/sendblue/register-webhook",
                json={
                    "api_key_id": "someone-elses-key",
                    "api_secret_key": "secret",
                    "webhook_url": "https://example.com/webhooks/sendblue",
                },
            )

        assert resp.status_code == 401
        assert "operator session" in resp.json()["detail"]
        mock_client_cls.assert_not_called()

    def test_sendblue_register_webhook_needs_a_secret(self, operator, monkeypatch):
        monkeypatch.delenv("SENDBLUE_WEBHOOK_SECRET", raising=False)
        with patch("httpx.AsyncClient") as mock_client_cls:
            resp = operator.post(
                "/v1/channels/sendblue/register-webhook",
                json={
                    "api_key_id": "key-id",
                    "api_secret_key": "secret",
                    "webhook_url": "https://example.com/webhooks/sendblue",
                },
            )
        assert resp.status_code == 400
        assert "webhook_secret" in resp.json()["detail"]
        mock_client_cls.assert_not_called()

    def test_sendblue_test_message_uses_async_http_client(self, client):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {"ok": True}

        with patch("httpx.AsyncClient") as mock_client_cls:
            instance = mock_client_cls.return_value.__aenter__.return_value
            instance.post = AsyncMock(return_value=mock_resp)
            resp = client.post(
                "/v1/channels/sendblue/test",
                json={
                    "api_key_id": "key-id",
                    "api_secret_key": "secret",
                    "from_number": "+15550000000",
                    "to_number": "+15551234567",
                },
            )

        assert resp.status_code == 200
        assert resp.json()["sent"] is True
        instance.post.assert_awaited_once()

    # ── SendBlue connection ──────────────────────────────────

    SENDBLUE = {"api_key_id": "k", "api_secret_key": "s", "from_number": "+15550000000"}

    def _bind_sendblue(self, operator, name="a", **config):
        """A new agent with a SendBlue binding: (binding URL, response)."""
        agent_id = operator.post("/v1/managed-agents", json={"name": name}).json()["id"]
        url = f"/v1/managed-agents/{agent_id}/channels"
        resp = operator.post(
            url,
            json={"channel_type": "sendblue", "config": {**self.SENDBLUE, **config}},
        )
        assert resp.status_code == 200, resp.text
        return url, resp.json()

    @pytest.fixture
    def sendblue_home(self, app, monkeypatch, tmp_path):
        from alp.core.config import ALPConfig

        monkeypatch.setenv("ALP_HOME", str(tmp_path / "alp-home"))
        app.state.config = ALPConfig()

    @pytest.mark.usefixtures("sendblue_home")
    def test_unbinding_sendblue_stops_the_channel(self, app, operator):
        """Regression: the agent kept answering texts after the unbind."""
        url, binding = self._bind_sendblue(operator)
        channel = app.state.sendblue_channel
        assert channel.status().value == "connected"

        assert operator.delete(f"{url}/{binding['id']}").status_code == 200

        assert app.state.sendblue_channel is None
        assert app.state.channel_bridge.adapter("sendblue") is None
        assert channel.status().value == "disconnected"
        health = operator.get("/v1/channels/sendblue/health").json()
        assert health["ready"] is False

    @pytest.mark.usefixtures("sendblue_home")
    def test_unbinding_keeps_a_sendblue_channel_still_in_use(self, app, operator):
        first_url, first = self._bind_sendblue(operator, "first")
        second_url, second = self._bind_sendblue(operator, "second")
        other_url, other = self._bind_sendblue(operator, "other", api_key_id="k2")
        active = app.state.sendblue_channel

        # The active channel is the "k2" one, then nobody else's.
        operator.delete(f"{first_url}/{first['id']}")
        operator.delete(f"{second_url}/{second['id']}")
        assert app.state.sendblue_channel is active
        operator.delete(f"{other_url}/{other['id']}")
        assert app.state.sendblue_channel is None

        first_url, first = self._bind_sendblue(operator, "first again")
        self._bind_sendblue(operator, "second again")
        operator.delete(f"{first_url}/{first['id']}")
        assert app.state.sendblue_channel is not None

    @pytest.mark.usefixtures("sendblue_home")
    def test_an_error_while_stopping_a_channel_is_logged(
        self, app, manager, operator, caplog
    ):
        url, binding = self._bind_sendblue(operator)
        app.state.sendblue_channel.disconnect = MagicMock(side_effect=OSError("boom"))

        assert operator.delete(f"{url}/{binding['id']}").status_code == 200

        assert "Failed to stop the sendblue channel" in caplog.text
        assert app.state.sendblue_channel is None
        assert manager.list_channel_bindings(url.split("/")[3]) == []

    @pytest.mark.usefixtures("sendblue_home")
    def test_sendblue_reconnects_without_the_secret(self, app, manager, operator):
        """The web UI never sees the saved secret, so it can't send it back."""
        url, binding = self._bind_sendblue(operator)
        app.state.sendblue_channel = None
        public = {"api_key_id": "k", "from_number": "+15550000000"}
        assert binding["config"] == public

        resp = operator.post(url, json={"channel_type": "sendblue", "config": public})

        assert resp.status_code == 200
        assert resp.json() == binding
        assert app.state.sendblue_channel._api_secret_key == "s"
        assert len(manager.list_channel_bindings(url.split("/")[3])) == 1

        unknown = operator.post(
            url,
            json={"channel_type": "sendblue", "config": {**public, "api_key_id": "x"}},
        )
        assert unknown.status_code == 400
        assert len(manager.list_channel_bindings(url.split("/")[3])) == 1

    @pytest.mark.usefixtures("sendblue_home")
    def test_sendblue_test_message_with_the_saved_secret(self, client, operator):
        self._bind_sendblue(operator)
        body = {
            "api_key_id": "k",
            "api_secret_key": "",
            "from_number": "+15550000000",
            "to_number": "+15551234567",
        }
        mock_resp = MagicMock(status_code=200)
        mock_resp.json.return_value = {"ok": True}
        with patch("httpx.AsyncClient") as mock_client_cls:
            instance = mock_client_cls.return_value.__aenter__.return_value
            instance.post = AsyncMock(return_value=mock_resp)

            # The API key alone must not send texts from a connected number.
            refused = client.post("/v1/channels/sendblue/test", json=body)
            assert refused.status_code == 401
            unknown = operator.post(
                "/v1/channels/sendblue/test", json={**body, "api_key_id": "x"}
            )
            assert unknown.status_code == 400
            instance.post.assert_not_awaited()

            sent = operator.post("/v1/channels/sendblue/test", json=body)
        assert sent.json()["sent"] is True
        headers = instance.post.await_args.kwargs["headers"]
        assert headers["sb-api-secret-key"] == "s"

    @pytest.mark.parametrize("route", ["verify", "register-webhook", "test"])
    @pytest.mark.parametrize("body", [b"{not json", b"[]", b'{"api_key_id": 5}'])
    def test_malformed_sendblue_bodies_are_422(self, client, route, body):
        """Regression: they raised, so the client got a 500."""
        resp = client.post(
            f"/v1/channels/sendblue/{route}",
            content=body,
            headers={"Content-Type": "application/json"},
        )
        assert resp.status_code == 422

    def test_create_agent(self, operator):
        resp = operator.post(
            "/v1/managed-agents",
            json={
                "name": "researcher",
                "agent_type": "monitor_operative",
            },
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["name"] == "researcher"
        assert data["status"] == "idle"

    def test_create_agent_with_a_token_budget(self, operator):
        resp = operator.post(
            "/v1/managed-agents",
            json={"name": "bounded", "config": {"max_total_tokens": 50_000}},
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["config"]["max_total_tokens"] == 50_000
        assert data["total_tokens"] == 0
        assert "total_cost" not in data

    @pytest.mark.parametrize("budget", [-1, 2.5, "5000", True])
    def test_create_agent_rejects_a_malformed_token_budget(self, operator, budget):
        resp = operator.post(
            "/v1/managed-agents",
            json={"name": "bad", "config": {"max_total_tokens": budget}},
        )
        assert resp.status_code == 422

    def test_update_agent_rejects_a_malformed_token_budget(self, operator):
        agent_id = operator.post("/v1/managed-agents", json={"name": "a"}).json()["id"]
        resp = operator.patch(
            f"/v1/managed-agents/{agent_id}",
            json={"config": {"max_total_tokens": -5}},
        )
        assert resp.status_code == 422

    def test_get_agent(self, client, operator):
        create_resp = operator.post("/v1/managed-agents", json={"name": "test"})
        agent_id = create_resp.json()["id"]
        resp = client.get(f"/v1/managed-agents/{agent_id}")
        assert resp.status_code == 200
        assert resp.json()["id"] == agent_id

    def test_get_agent_not_found(self, client):
        resp = client.get("/v1/managed-agents/nonexistent")
        assert resp.status_code == 404

    def test_update_agent(self, operator):
        create_resp = operator.post("/v1/managed-agents", json={"name": "old"})
        agent_id = create_resp.json()["id"]
        resp = operator.patch(f"/v1/managed-agents/{agent_id}", json={"name": "new"})
        assert resp.status_code == 200
        assert resp.json()["name"] == "new"

    def test_delete_agent(self, operator):
        create_resp = operator.post("/v1/managed-agents", json={"name": "doomed"})
        agent_id = create_resp.json()["id"]
        resp = operator.delete(f"/v1/managed-agents/{agent_id}")
        assert resp.status_code == 200

    def test_pause_resume(self, client, operator):
        create_resp = operator.post("/v1/managed-agents", json={"name": "pausable"})
        agent_id = create_resp.json()["id"]
        client.post(f"/v1/managed-agents/{agent_id}/pause")
        resp = client.get(f"/v1/managed-agents/{agent_id}")
        assert resp.json()["status"] == "paused"
        client.post(f"/v1/managed-agents/{agent_id}/resume")
        resp = client.get(f"/v1/managed-agents/{agent_id}")
        assert resp.json()["status"] == "idle"

    @pytest.mark.parametrize("action", ["pause", "resume", "recover"])
    def test_an_archived_agent_stays_archived(self, client, operator, action):
        agent_id = operator.post("/v1/managed-agents", json={"name": "gone"}).json()[
            "id"
        ]
        assert operator.delete(f"/v1/managed-agents/{agent_id}").status_code == 200
        resp = client.post(f"/v1/managed-agents/{agent_id}/{action}")
        assert resp.status_code == 409
        assert resp.json()["detail"]["code"] == "agent_archived"
        assert client.get(f"/v1/managed-agents/{agent_id}").json()["status"] == (
            "archived"
        )

    def test_create_task(self, client, operator):
        create_resp = operator.post("/v1/managed-agents", json={"name": "worker"})
        agent_id = create_resp.json()["id"]
        resp = client.post(
            f"/v1/managed-agents/{agent_id}/tasks",
            json={
                "description": "Find papers on reasoning",
            },
        )
        assert resp.status_code == 200
        assert resp.json()["description"] == "Find papers on reasoning"

    def test_list_tasks(self, client, operator):
        create_resp = operator.post("/v1/managed-agents", json={"name": "worker"})
        agent_id = create_resp.json()["id"]
        client.post(f"/v1/managed-agents/{agent_id}/tasks", json={"description": "t1"})
        client.post(f"/v1/managed-agents/{agent_id}/tasks", json={"description": "t2"})
        resp = client.get(f"/v1/managed-agents/{agent_id}/tasks")
        assert len(resp.json()["tasks"]) == 2

    def test_channel_binding_crud(self, client, operator):
        create_resp = operator.post("/v1/managed-agents", json={"name": "slacker"})
        agent_id = create_resp.json()["id"]
        # Bind
        bind_resp = operator.post(
            f"/v1/managed-agents/{agent_id}/channels",
            json={
                "channel_type": "slack",
                "config": {"channel": "#research"},
            },
        )
        assert bind_resp.status_code == 200
        binding_id = bind_resp.json()["id"]
        # List
        list_resp = client.get(f"/v1/managed-agents/{agent_id}/channels")
        assert len(list_resp.json()["bindings"]) == 1
        # Unbind
        url = f"/v1/managed-agents/{agent_id}/channels/{binding_id}"
        unbind_resp = operator.delete(url)
        assert unbind_resp.status_code == 200

    def test_responses_never_carry_channel_secrets(self, manager, client, operator):
        """Regression: the API key alone read the saved tokens."""
        agent_id = operator.post("/v1/managed-agents", json={"name": "a"}).json()["id"]
        saved = {
            "bot_token": "xoxb-secret",
            "app_token": "",
            "api_secret_key": "sb-secret",
            "api_key": "key-secret",
            "app_password": "mail-secret",
            "webhook_url": "https://hooks.test/secret",
            "api_key_id": "public-id",
            "channel": "#research",
        }
        url = f"/v1/managed-agents/{agent_id}"
        bound = operator.post(
            f"{url}/channels", json={"channel_type": "discord", "config": saved}
        )
        listed = client.get(f"{url}/channels")
        state = client.get(f"{url}/state")

        for response, binding in (
            (bound, bound.json()),
            (listed, listed.json()["bindings"][0]),
            (state, state.json()["channels"][0]),
        ):
            assert "secret" not in response.text.replace("api_secret_key", "").replace(
                "secrets_set", ""
            )
            assert binding["config"] == {
                "api_key_id": "public-id",
                "channel": "#research",
            }
            assert binding["secrets_set"] == [
                "api_key",
                "api_secret_key",
                "app_password",
                "bot_token",
                "webhook_url",
            ]
        # The stored binding keeps them.
        assert manager.list_channel_bindings(agent_id)[0]["config"] == saved

    def test_unbinding_checks_the_binding_and_its_agent(self, manager, operator):
        """Regression: both answered 200, and the second removed the binding."""
        ids = [
            operator.post("/v1/managed-agents", json={"name": n}).json()["id"]
            for n in ("a", "b")
        ]
        binding = manager.bind_channel(ids[0], channel_type="telegram")

        for agent_id, binding_id in ((ids[0], "missing"), (ids[1], binding["id"])):
            resp = operator.delete(
                f"/v1/managed-agents/{agent_id}/channels/{binding_id}"
            )
            assert resp.status_code == 404
        assert manager.list_channel_bindings(ids[0]) == [binding]

    def test_task_routes_check_the_task_and_its_agent(self, manager, client, operator):
        """Regression: any agent id read, changed and deleted any task."""
        ids = [
            operator.post("/v1/managed-agents", json={"name": n}).json()["id"]
            for n in ("a", "b")
        ]
        task = manager.create_task(ids[0], description="mine")

        for agent_id, task_id in ((ids[0], "missing"), (ids[1], task["id"])):
            url = f"/v1/managed-agents/{agent_id}/tasks/{task_id}"
            assert client.get(url).status_code == 404
            assert client.patch(url, json={"status": "failed"}).status_code == 404
            assert client.delete(url).status_code == 404
        assert manager.list_tasks(ids[0]) == [task]

        url = f"/v1/managed-agents/{ids[0]}/tasks/{task['id']}"
        assert client.patch(url, json={"description": "new"}).json()["description"] == (
            "new"
        )
        assert client.delete(url).status_code == 200
        assert manager.list_tasks(ids[0]) == []

    @pytest.fixture
    def imessage(self, app, monkeypatch, tmp_path):
        """iMessage with a fake chat.db, no agent and no real signals."""
        import sqlite3

        from alp.channels import imessage_daemon
        from alp.server import agent_manager_routes

        db = tmp_path / "chat.db"
        conn = sqlite3.connect(db)
        conn.executescript(
            "CREATE TABLE message (ROWID INTEGER PRIMARY KEY, text TEXT,"
            " handle_id INTEGER, is_from_me INTEGER, date INTEGER);"
            "CREATE TABLE handle (ROWID INTEGER PRIMARY KEY, id TEXT);"
            "CREATE TABLE chat (ROWID INTEGER PRIMARY KEY, chat_identifier TEXT);"
            "CREATE TABLE chat_message_join (chat_id INTEGER, message_id INTEGER);"
        )
        conn.close()
        signals: list[tuple[int, int]] = []
        monkeypatch.setattr(imessage_daemon, "_DEFAULT_DB_PATH", str(db))
        monkeypatch.setattr(imessage_daemon, "_PID_FILE", str(tmp_path / "im.pid"))
        monkeypatch.setattr(imessage_daemon, "_POLL_INTERVAL", 0.01)
        monkeypatch.setattr(imessage_daemon, "_in_process", None)
        monkeypatch.setattr(
            imessage_daemon.os, "kill", lambda pid, sig: signals.append((pid, sig))
        )
        monkeypatch.setattr(
            agent_manager_routes, "build_deep_research_tools", lambda **_: [object()]
        )
        monkeypatch.setattr("alp.agents.deep_research.DeepResearchAgent", MagicMock())
        app.state.engine = object()
        yield SimpleNamespace(daemon=imessage_daemon, signals=signals)
        if imessage_daemon._in_process is not None:
            imessage_daemon._in_process.stop.set()

    def test_an_imessage_binding_runs_and_stops_in_the_server(self, operator, imessage):
        """Regression: the thread died at once, and unbinding stopped the server."""
        agent_id = operator.post("/v1/managed-agents", json={"name": "a"}).json()["id"]
        url = f"/v1/managed-agents/{agent_id}/channels"
        binding = operator.post(
            url,
            json={
                "channel_type": "imessage",
                "config": {"identifier": "+15551234567"},
            },
        ).json()
        running = imessage.daemon._in_process
        assert running is not None
        running.thread.join(timeout=0.2)
        assert running.thread.is_alive()

        assert operator.delete(f"{url}/{binding['id']}").status_code == 200

        running.thread.join(timeout=5)
        assert not running.thread.is_alive()
        assert imessage.signals == []

    def test_templates(self, client):
        resp = client.get("/v1/templates")
        assert resp.status_code == 200
        templates = resp.json()["templates"]
        assert any(t["id"] == "research_monitor" for t in templates)

    # ── Operator session ─────────────────────────────────────

    CHANGES = [
        ("POST", "/v1/managed-agents", {"name": "new"}),
        ("POST", "/v1/templates/research_monitor/instantiate", {"name": "new"}),
        ("PATCH", "/v1/managed-agents/{id}", {"name": "renamed"}),
        ("POST", "/v1/managed-agents/{id}/grants", {"grants": {}}),
        ("DELETE", "/v1/managed-agents/{id}", None),
    ]

    @staticmethod
    def _send(client, method, path, payload, agent_id, **params):
        kwargs = {"json": payload} if payload is not None else {}
        if params:
            kwargs["params"] = params
        return client.request(method, path.format(id=agent_id), **kwargs)

    @pytest.mark.parametrize("method, path, payload", CHANGES)
    def test_every_change_needs_an_operator_session(
        self, app, manager, client, operator, method, path, payload
    ):
        from alp.server.operator import OPERATOR_HEADER, OperatorAuthority

        agent = operator.post("/v1/managed-agents", json={"name": "kept"}).json()
        before = manager.get_agent(agent["id"])

        refused = self._send(client, method, path, payload, agent["id"])
        assert refused.status_code == 401
        assert "operator session" in refused.json()["detail"]
        forged = TestClient(app, headers={OPERATOR_HEADER: "alp_op_forged"})
        assert self._send(forged, method, path, payload, agent["id"]).status_code == (
            401
        )
        # A session another server issued is not this server's operator.
        other = OperatorAuthority(bootstrap="o" * 40, local=True)
        token, _ = other.exchange("o" * 40)
        stranger = TestClient(app, headers={OPERATOR_HEADER: token})
        assert self._send(stranger, method, path, payload, agent["id"]).status_code == (
            401
        )
        assert [a["id"] for a in manager.list_agents()] == [agent["id"]]
        assert manager.get_agent(agent["id"]) == before

        done = self._send(operator, method, path, payload, agent["id"])
        assert done.status_code == 200, done.text

    def test_the_revision_log_names_the_operator(self, operator):
        agent = operator.post("/v1/managed-agents", json={"name": "a"}).json()
        operator.patch(f"/v1/managed-agents/{agent['id']}", json={"name": "b"})
        access = operator.get(f"/v1/managed-agents/{agent['id']}/access").json()
        actors = {revision["actor"] for revision in access["revisions"]}
        assert actors and all(actor.startswith("operator:op_") for actor in actors)

    @pytest.mark.parametrize("method, path, payload", CHANGES)
    def test_dry_runs_need_no_operator_session(
        self, manager, client, operator, method, path, payload
    ):
        agent = operator.post("/v1/managed-agents", json={"name": "kept"}).json()
        before = manager.get_agent(agent["id"])
        if method == "DELETE":
            resp = self._send(client, method, path, None, agent["id"], dry_run="true")
        else:
            resp = self._send(
                client, method, path, {**payload, "dry_run": True}, agent["id"]
            )
        assert resp.status_code == 200, resp.text
        assert "plan" in resp.json()
        assert [a["id"] for a in manager.list_agents()] == [agent["id"]]
        assert manager.get_agent(agent["id"]) == before

    def test_changes_are_refused_without_an_operator_authority(self, app, operator):
        from alp.server.operator import OperatorAuthority

        app.state.operator_authority = OperatorAuthority(bootstrap=None, local=True)
        resp = operator.post("/v1/managed-agents", json={"name": "x"})
        assert resp.status_code == 403
        assert "not available" in resp.json()["detail"]

    # Channel bindings and tool credentials change what an agent can reach and
    # use, so they need the operator session too.
    SETUP_CHANGES = ["bind", "unbind", "save credential", "delete credential"]

    @pytest.fixture
    def credentials_home(self, tmp_path, monkeypatch):
        monkeypatch.setenv("ALP_HOME", str(tmp_path / "alp-home"))
        # Recorded so the key a save puts in os.environ is removed afterwards.
        monkeypatch.setenv("OPENWEATHERMAP_API_KEY", "")
        monkeypatch.delenv("OPENWEATHERMAP_API_KEY")

    def _setup_change(self, client, change, agent_id, binding_id):
        if change == "bind":
            return client.post(
                f"/v1/managed-agents/{agent_id}/channels",
                json={"channel_type": "slack", "config": {"channel": "#ops"}},
            )
        if change == "unbind":
            return client.delete(f"/v1/managed-agents/{agent_id}/channels/{binding_id}")
        if change == "save credential":
            return client.post(
                "/v1/tools/get_weather/credentials",
                json={"OPENWEATHERMAP_API_KEY": "weather-key"},
            )
        return client.delete("/v1/tools/get_weather/credentials/OPENWEATHERMAP_API_KEY")

    @staticmethod
    def _setup_state(manager, agent_id):
        from alp.core.credentials import load_credentials

        return manager.list_channel_bindings(agent_id), load_credentials()

    @pytest.mark.parametrize("change", SETUP_CHANGES)
    @pytest.mark.usefixtures("credentials_home")
    def test_channel_and_credential_changes_need_an_operator_session(
        self, app, manager, client, operator, change
    ):
        from alp.server.operator import OPERATOR_HEADER, OperatorAuthority

        agent_id = operator.post("/v1/managed-agents", json={"name": "a"}).json()["id"]
        binding_id = operator.post(
            f"/v1/managed-agents/{agent_id}/channels",
            json={"channel_type": "slack", "config": {"channel": "#research"}},
        ).json()["id"]
        saved = operator.post(
            "/v1/tools/get_weather/credentials",
            json={"OPENWEATHERMAP_API_KEY": "kept-key"},
        )
        assert saved.status_code == 200
        before = self._setup_state(manager, agent_id)

        other = OperatorAuthority(bootstrap="o" * 40, local=True)
        token, _ = other.exchange("o" * 40)
        for refused_client in (
            client,
            TestClient(app, headers={OPERATOR_HEADER: "alp_op_forged"}),
            TestClient(app, headers={OPERATOR_HEADER: token}),
        ):
            refused = self._setup_change(refused_client, change, agent_id, binding_id)
            assert refused.status_code == 401
            assert "operator session" in refused.json()["detail"]
        assert self._setup_state(manager, agent_id) == before

        done = self._setup_change(operator, change, agent_id, binding_id)
        assert done.status_code == 200, done.text
        assert self._setup_state(manager, agent_id) != before

    @pytest.mark.parametrize("change", SETUP_CHANGES)
    @pytest.mark.usefixtures("credentials_home")
    def test_channel_and_credential_changes_without_an_operator_authority(
        self, app, operator, change
    ):
        from alp.server.operator import OperatorAuthority

        agent_id = operator.post("/v1/managed-agents", json={"name": "a"}).json()["id"]
        app.state.operator_authority = OperatorAuthority(bootstrap=None, local=True)
        resp = self._setup_change(operator, change, agent_id, "missing")
        assert resp.status_code == 403
        assert "not available" in resp.json()["detail"]

    @pytest.mark.usefixtures("credentials_home")
    def test_channel_and_credential_reads_need_no_operator_session(
        self, client, operator
    ):
        agent_id = operator.post("/v1/managed-agents", json={"name": "a"}).json()["id"]
        assert client.get(f"/v1/managed-agents/{agent_id}/channels").status_code == 200
        status = client.get("/v1/tools/get_weather/credentials/status")
        assert status.status_code == 200
        assert status.json() == {"OPENWEATHERMAP_API_KEY": False}

    def test_reads_and_runs_need_no_operator_session(self, client, operator):
        agent_id = operator.post("/v1/managed-agents", json={"name": "a"}).json()["id"]
        assert client.get("/v1/managed-agents").status_code == 200
        assert client.get(f"/v1/managed-agents/{agent_id}").status_code == 200
        assert client.get(f"/v1/managed-agents/{agent_id}/access").status_code == 200
        assert client.get("/v1/managed-agents/access/ungranted").status_code == 200
        assert client.post(f"/v1/managed-agents/{agent_id}/pause").status_code == 200
        assert client.post(f"/v1/managed-agents/{agent_id}/resume").status_code == 200

    def test_recover_agent(self, manager, client):
        # Create agent, save checkpoint, set error status
        agent = manager.create_agent(name="err", agent_type="simple")
        manager.save_checkpoint(agent["id"], "tick-1", {"msgs": []}, {})
        manager.update_agent(agent["id"], status="error")

        res = client.post(f"/v1/managed-agents/{agent['id']}/recover")
        assert res.status_code == 200
        body = res.json()
        assert body["recovered"] is True
        assert body["checkpoint"]["tick_id"] == "tick-1"

    def test_a_running_agent_is_paused_after_its_run(self, manager, client):
        agent_id = manager.create_agent(name="busy", agent_type="simple")["id"]
        url = f"/v1/managed-agents/{agent_id}"
        token = manager.start_tick(agent_id)

        assert client.post(f"{url}/pause").json() == {
            "status": "running",
            "pause_pending": True,
        }
        assert client.get(url).json()["pause_pending"] is True
        assert client.post(f"{url}/run").status_code == 409
        assert client.post(f"{url}/resume").json() == {
            "status": "running",
            "pause_pending": False,
        }
        client.post(f"{url}/pause")
        manager.end_tick(agent_id, token)

        after = client.get(url).json()
        assert (after["status"], after["pause_pending"]) == ("paused", False)
        assert client.post(f"{url}/resume").json() == {
            "status": "idle",
            "pause_pending": False,
        }

    def test_recovering_a_running_agent_is_a_conflict(self, manager, client):
        agent_id = manager.create_agent(name="busy", agent_type="simple")["id"]
        manager.start_tick(agent_id)

        resp = client.post(f"/v1/managed-agents/{agent_id}/recover")

        assert resp.status_code == 409
        assert resp.json()["detail"]["code"] == "agent_running"
        assert client.post(f"/v1/managed-agents/{agent_id}/run").status_code == 409

    def test_recover_agent_no_checkpoint(self, manager, client):
        agent = manager.create_agent(name="err", agent_type="simple")
        manager.update_agent(agent["id"], status="error")
        res = client.post(f"/v1/managed-agents/{agent['id']}/recover")
        assert res.status_code == 200
        body = res.json()
        assert body["recovered"] is True
        assert body["checkpoint"] is None
        # Status should be reset to idle
        refreshed = manager.get_agent(agent["id"])
        assert refreshed["status"] == "idle"

    def test_list_error_agents(self, manager, client):
        manager.create_agent(name="ok", agent_type="simple")
        err = manager.create_agent(name="broken", agent_type="simple")
        manager.update_agent(err["id"], status="error")

        res = client.get("/v1/agents/errors")
        assert res.status_code == 200
        agents = res.json()["agents"]
        assert len(agents) == 1
        assert agents[0]["name"] == "broken"

    def test_send_and_list_messages(self, manager, client):
        agent = manager.create_agent(name="chat", agent_type="simple")

        res = client.post(
            f"/v1/managed-agents/{agent['id']}/messages",
            json={"content": "hello", "mode": "queued"},
        )
        assert res.status_code == 200

        res = client.get(f"/v1/managed-agents/{agent['id']}/messages")
        assert res.status_code == 200
        assert len(res.json()["messages"]) == 1

    def test_get_agent_state(self, manager, client):
        agent = manager.create_agent(name="stateful", agent_type="simple")
        res = client.get(f"/v1/managed-agents/{agent['id']}/state")
        assert res.status_code == 200
        state = res.json()
        assert "agent" in state
        assert "tasks" in state
        assert "channels" in state
        assert "messages" in state
        assert "checkpoint" in state

    def test_send_message_non_stream_unchanged(self, manager, client):
        """stream=False (default) returns a normal JSON message, not SSE."""
        agent = manager.create_agent(name="basic", agent_type="simple")
        res = client.post(
            f"/v1/managed-agents/{agent['id']}/messages",
            json={"content": "hello", "stream": False},
        )
        assert res.status_code == 200
        data = res.json()
        assert data["content"] == "hello"
        assert data["direction"] == "user_to_agent"

    def test_send_message_stream_not_found(self, manager, client):
        """Streaming to a non-existent agent returns 404."""
        res = client.post(
            "/v1/managed-agents/nonexistent/messages",
            json={"content": "hello", "stream": True},
        )
        assert res.status_code == 404

    @pytest.mark.parametrize("route_kind", ["run", "immediate"])
    def test_remote_tick_facade_carries_policy_and_limiter(
        self, manager, client, monkeypatch, route_kind
    ):
        from alp.agents import executor as executor_module

        captured = []

        class _CapturingExecutor:
            def __init__(self, **kwargs):
                pass

            def set_system(self, system):
                captured.append(system)

            def execute_tick(self, *args, **kwargs):
                pass

        policy = object()
        limiter = object()
        client.app.state.capability_policy = policy
        client.app.state.rate_limiter = limiter
        client.app.state.engine = MagicMock()
        client.app.state.model = "test-model"
        client.app.state.config = None
        monkeypatch.setattr(executor_module, "AgentExecutor", _CapturingExecutor)
        monkeypatch.setattr(
            "alp.server.agent_manager_routes._start_managed_worker",
            lambda state, target, **kwargs: target(),
        )
        agent = manager.create_agent(name=f"remote-{route_kind}", agent_type="simple")

        if route_kind == "run":
            response = client.post(f"/v1/managed-agents/{agent['id']}/run")
        else:
            response = client.post(
                f"/v1/managed-agents/{agent['id']}/messages",
                json={"content": "now", "mode": "immediate", "stream": False},
            )

        assert response.status_code == 200
        assert len(captured) == 1
        assert captured[0].capability_policy is policy
        assert captured[0].rate_limiter is limiter


def test_run_agent_concurrent_returns_409(tmp_path):
    """Rapid Run Now clicks should not spawn multiple ticks."""
    from alp.agents.manager import AgentManager

    mgr = AgentManager(db_path=str(tmp_path / "test.db"))
    agent = mgr.create_agent("Test", config={"schedule_type": "manual"})
    aid = agent["id"]

    # Simulate first click acquiring the tick
    token = mgr.start_tick(aid)

    # Second click should fail
    with pytest.raises(ValueError, match="already executing a tick"):
        mgr.start_tick(aid)

    mgr.end_tick(aid, token)


@pytest.mark.skipif(not HAS_FASTAPI, reason="fastapi not installed")
class TestAgentManagerStreaming:
    """Tests for the SSE streaming mode of the managed-agent messages endpoint.

    The new implementation uses engine.stream_full() for real token streaming
    instead of agent.run() + word-by-word replay.
    """

    @pytest.fixture
    def _mock_engine(self):
        """Create a mock engine with a working stream_full() method."""
        from alp.engine._stubs import StreamChunk

        engine = MagicMock()
        engine.engine_id = "mock"
        engine.health.return_value = True

        # Default stream_full: echo the last user message token-by-token
        async def _stream_full(messages, *, model, **kwargs):
            # Find the last user message content
            last_content = ""
            for m in reversed(messages):
                if hasattr(m, "role") and m.role.value == "user":
                    last_content = m.content
                    break
            response = f"Echo: {last_content}"
            for token in response.split(" "):
                yield StreamChunk(content=token + " ")
            yield StreamChunk(finish_reason="stop")

        engine.stream_full = _stream_full
        return engine

    @pytest.fixture
    def stream_client(self, manager, _mock_engine):
        from fastapi import FastAPI

        from alp.server.agent_manager_routes import create_agent_manager_router

        app = FastAPI()
        app.state.engine = _mock_engine
        app.state.model = "test-model"
        app.state.bus = None

        routers = create_agent_manager_router(manager)
        for r in routers:
            app.include_router(r)
        return TestClient(app)

    def test_send_message_stream(self, manager, stream_client):
        """Test streaming mode returns SSE response with [DONE] sentinel."""
        agent = manager.create_agent(
            name="streamer",
            agent_type="simple",
        )
        resp = stream_client.post(
            f"/v1/managed-agents/{agent['id']}/messages",
            json={"content": "What is 2+2?", "stream": True},
        )
        assert resp.status_code == 200
        assert "text/event-stream" in resp.headers.get("content-type", "")

        # Parse SSE events
        lines = resp.text.strip().split("\n")
        data_lines = [ln for ln in lines if ln.startswith("data:")]
        assert len(data_lines) > 0
        # Last data line must be [DONE]
        assert data_lines[-1].strip() == "data: [DONE]"

    def test_send_message_stream_real_tokens(self, manager, stream_client):
        """Content arrives as real tokens, not word-burst after completion."""
        agent = manager.create_agent(
            name="streamer_tokens",
            agent_type="simple",
        )
        resp = stream_client.post(
            f"/v1/managed-agents/{agent['id']}/messages",
            json={"content": "Hello world", "stream": True},
        )
        assert resp.status_code == 200

        # Collect content tokens from stream
        content_chunks = []
        for line in resp.text.strip().split("\n"):
            if line.startswith("data:") and "[DONE]" not in line:
                raw = line[5:].strip()
                try:
                    data = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                choices = data.get("choices", [{}])
                delta_content = choices[0].get("delta", {}).get("content")
                if delta_content:
                    content_chunks.append(delta_content)

        # Should have multiple token chunks (real streaming, not single burst)
        assert len(content_chunks) > 1
        full_content = "".join(content_chunks)
        assert "Echo:" in full_content
        assert "Hello world" in full_content

    def test_send_message_stream_stores_response(self, manager, stream_client):
        """After streaming, agent response is persisted in the DB."""
        agent = manager.create_agent(
            name="streamer3",
            agent_type="simple",
        )
        resp = stream_client.post(
            f"/v1/managed-agents/{agent['id']}/messages",
            json={"content": "persist me", "stream": True},
        )
        assert resp.status_code == 200

        # Check messages in DB
        messages = manager.list_messages(agent["id"])
        # Should have both the user message and the agent response
        assert len(messages) == 2
        directions = {m["direction"] for m in messages}
        assert "user_to_agent" in directions
        assert "agent_to_user" in directions
        agent_msg = next(m for m in messages if m["direction"] == "agent_to_user")
        assert "persist me" in agent_msg["content"]

    def test_send_message_stream_finish_reason(self, manager, stream_client):
        """The final chunk before [DONE] has finish_reason='stop'."""
        agent = manager.create_agent(
            name="streamer4",
            agent_type="simple",
        )
        resp = stream_client.post(
            f"/v1/managed-agents/{agent['id']}/messages",
            json={"content": "check finish", "stream": True},
        )
        # Collect all data chunks (excluding [DONE])
        chunks = []
        for line in resp.text.strip().split("\n"):
            if line.startswith("data:") and "[DONE]" not in line:
                raw = line[5:].strip()
                try:
                    chunks.append(json.loads(raw))
                except json.JSONDecodeError:
                    continue

        # Last chunk should have finish_reason="stop"
        assert chunks[-1]["choices"][0]["finish_reason"] == "stop"

    def test_send_message_stream_error_handling(self, manager):
        """Engine errors are reported gracefully via SSE."""

        error_engine = MagicMock()
        error_engine.engine_id = "error"

        async def _stream_full_error(messages, *, model, **kwargs):
            raise RuntimeError("LLM connection failed")
            yield  # make it a generator  # noqa: E501

        error_engine.stream_full = _stream_full_error

        from fastapi import FastAPI
        from fastapi.testclient import TestClient as TC

        from alp.server.agent_manager_routes import create_agent_manager_router

        app = FastAPI()
        app.state.engine = error_engine
        app.state.model = "test-model"
        app.state.bus = None
        routers = create_agent_manager_router(manager)
        for r in routers:
            app.include_router(r)
        client = TC(app)

        agent = manager.create_agent(name="err_agent", agent_type="simple")
        resp = client.post(
            f"/v1/managed-agents/{agent['id']}/messages",
            json={"content": "fail", "stream": True},
        )
        assert resp.status_code == 200
        assert "Error:" in resp.text or "error" in resp.text.lower()
        assert "data: [DONE]" in resp.text
        assert manager.get_agent(agent["id"])["status"] == "idle"

    def test_streaming_requests_share_tick_guard(self, manager, tmp_path, monkeypatch):
        """A second stream for the same agent must not start another tick."""
        import asyncio

        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from alp.engine._stubs import StreamChunk
        from alp.server.agent_manager_routes import (
            create_agent_manager_router,
        )

        class SlowEngine:
            engine_id = "slow"

            def __init__(self):
                self.calls = 0
                self.lock = threading.Lock()
                self.first_started = threading.Event()
                self.second_started = threading.Event()
                self.release = threading.Event()

            async def stream_full(self, messages, *, model, **kwargs):
                with self.lock:
                    self.calls += 1
                    call = self.calls
                if call == 1:
                    self.first_started.set()
                else:
                    self.second_started.set()
                while not self.release.is_set():
                    await asyncio.sleep(0.01)
                yield StreamChunk(content=f"response-{call}")
                yield StreamChunk(finish_reason="stop")

        monkeypatch.setenv("ALP_HOME", str(tmp_path / "runtime"))
        engine = SlowEngine()
        app = FastAPI()
        app.state.engine = engine
        app.state.model = "test-model"
        app.state.bus = None
        for router in create_agent_manager_router(manager):
            app.include_router(router)

        agent = manager.create_agent(name="stream-race", agent_type="simple")
        url = f"/v1/managed-agents/{agent['id']}/messages"

        def send(client):
            return client.post(url, json={"content": "hello", "stream": True})

        client1 = TestClient(app)
        client2 = TestClient(app)
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(send, client1)
            assert engine.first_started.wait(5)
            second = pool.submit(send, client2)
            try:
                assert not engine.second_started.wait(0.5)
                second_response = second.result(timeout=5)
                assert second_response.status_code == 409
            finally:
                engine.release.set()

            first_response = first.result(timeout=10)

        assert first_response.status_code == 200
        assert engine.calls == 1
        assert manager.get_agent(agent["id"])["status"] == "idle"

    def test_stream_initialization_failure_releases_tick_guard(self, manager):
        """A stream setup error must not leave the agent marked as running."""
        from fastapi import FastAPI
        from fastapi.testclient import TestClient as TC

        from alp.server.agent_manager_routes import (
            create_agent_manager_router,
        )

        app = FastAPI()
        app.state.engine = MagicMock()
        app.state.bus = None
        for router in create_agent_manager_router(manager):
            app.include_router(router)
        client = TC(app, raise_server_exceptions=False)

        agent = manager.create_agent(name="stream-init-error", agent_type="simple")
        with patch(
            "alp.server.agent_manager_routes._stream_managed_agent",
            new=AsyncMock(side_effect=RuntimeError("stream setup failed")),
        ):
            resp = client.post(
                f"/v1/managed-agents/{agent['id']}/messages",
                json={"content": "fail during setup", "stream": True},
            )

        assert resp.status_code == 500
        assert manager.get_agent(agent["id"])["status"] == "idle"


@pytest.mark.skipif(not HAS_FASTAPI, reason="fastapi not installed")
class TestResolveToolSpecs:
    """Unit tests for resolve_tool_specs — converts template string
    tool names into OpenAI-format function specs so the engine can
    actually bind them to the model.
    """

    @pytest.fixture
    def _registered_tools(self):
        """Re-register tools after the autouse conftest fixture clears them."""
        import importlib
        import sys

        from alp.core.registry import ToolRegistry

        for mod_name in list(sys.modules):
            if mod_name.startswith("alp.tools.") and not mod_name.endswith("_stubs"):
                try:
                    importlib.reload(sys.modules[mod_name])
                except Exception:
                    pass
        yield ToolRegistry

    def test_string_names_resolve_to_openai_specs(self, _registered_tools):
        from alp.agents.tool_resolver import resolve_tool_specs

        specs = resolve_tool_specs(["file_read", "think"])
        assert len(specs) == 2
        names = [s["function"]["name"] for s in specs]
        assert "file_read" in names
        assert "think" in names
        for s in specs:
            assert s["type"] == "function"
            assert "description" in s["function"]
            assert "parameters" in s["function"]

    def test_unknown_names_dropped(self, _registered_tools):
        from alp.agents.tool_resolver import resolve_tool_specs

        specs = resolve_tool_specs(["file_read", "nonexistent_tool_xyz"])
        assert len(specs) == 1
        assert specs[0]["function"]["name"] == "file_read"

    def test_dict_entries_passed_through(self, _registered_tools):
        from alp.agents.tool_resolver import resolve_tool_specs

        full_spec = {
            "type": "function",
            "function": {
                "name": "custom",
                "description": "x",
                "parameters": {"type": "object"},
            },
        }
        specs = resolve_tool_specs([full_spec, "file_read"])
        assert len(specs) == 2
        assert specs[0] is full_spec

    def test_empty_and_none_return_empty_list(self):
        from alp.agents.tool_resolver import resolve_tool_specs

        assert resolve_tool_specs(None) == []
        assert resolve_tool_specs([]) == []


class TestLightweightSystemEngineResolution:
    """Regression for #477 / #514: the managed-agent lightweight system must
    resolve the user's *configured* engine (preferred_engine, else
    engine.default), not a hardcoded OllamaEngine. We assert the key passed to
    ``get_engine`` — captured before the system is built — rather than the final
    (telemetry-wrapped) engine object.
    """

    @staticmethod
    def _cfg(preferred, default):
        # context_from_memory absent on .agent -> memory backend resolves to None
        return SimpleNamespace(
            intelligence=SimpleNamespace(preferred_engine=preferred),
            engine=SimpleNamespace(default=default, ollama=SimpleNamespace(host="")),
            agent=SimpleNamespace(),
            security=SimpleNamespace(enabled=False),
        )

    def _capture_get_engine(self, monkeypatch):
        captured = {}

        def fake_get_engine(cfg, key):
            captured["key"] = key
            return ("resolved", MagicMock())

        monkeypatch.setattr("alp.engine._discovery.get_engine", fake_get_engine)
        return captured

    def test_resolves_preferred_engine_over_default(self, monkeypatch):
        pytest.importorskip("fastapi")
        from alp.server import agent_manager_routes as amr

        captured = self._capture_get_engine(monkeypatch)
        amr._make_lightweight_system(
            engine=MagicMock(), model="m", config=self._cfg("vllm", "ollama")
        )
        assert captured["key"] == "vllm"

    def test_falls_back_to_engine_default_without_preference(self, monkeypatch):
        pytest.importorskip("fastapi")
        from alp.server import agent_manager_routes as amr

        captured = self._capture_get_engine(monkeypatch)
        amr._make_lightweight_system(
            engine=MagicMock(), model="m", config=self._cfg(None, "llamacpp")
        )
        assert captured["key"] == "llamacpp"

    def test_instrumented_engine_uses_runtime_event_bus(self, monkeypatch):
        pytest.importorskip("fastapi")
        from alp.core.events import EventBus
        from alp.server import agent_manager_routes as amr
        from alp.telemetry import instrumented_engine

        resolved_engine = MagicMock()
        wrapped_engine = MagicMock()
        runtime_bus = EventBus()
        runtime = SimpleNamespace(
            bus=runtime_bus,
            memory_backend=object(),
            channel_backend=None,
            channel_bridge=None,
            knowledge_db_path=None,
        )
        monkeypatch.setattr(
            "alp.engine._discovery.get_engine",
            MagicMock(return_value=("resolved", resolved_engine)),
        )
        instrumented = MagicMock(return_value=wrapped_engine)
        monkeypatch.setattr(instrumented_engine, "InstrumentedEngine", instrumented)

        system = amr._make_lightweight_system(
            engine=MagicMock(),
            model="m",
            config=self._cfg("vllm", "ollama"),
            runtime=runtime,
        )

        instrumented.assert_called_once_with(resolved_engine, runtime_bus)
        assert system.engine is wrapped_engine

    def test_agent_runs_get_the_configured_redaction(self, monkeypatch):
        """Regression: the engine built for agent runs sent prompts unscanned."""
        pytest.importorskip("fastapi")
        from alp.core.config import ALPConfig
        from alp.core.events import EventBus
        from alp.core.types import Message, Role
        from alp.server import agent_manager_routes as amr

        # Built at run time so secret scanners do not flag this file.
        secret = "AKIA" + "IOSFODNN7" + "EXAMPLE"
        engine = MagicMock(engine_id="vllm")
        engine.generate.return_value = {"content": "ok", "usage": {}}
        monkeypatch.setattr(
            "alp.engine._discovery.get_engine",
            MagicMock(return_value=("vllm", engine)),
        )
        runtime = SimpleNamespace(
            bus=EventBus(),
            memory_backend=object(),
            channel_backend=None,
            channel_bridge=None,
            knowledge_db_path=None,
        )

        system = amr._make_lightweight_system(
            engine=MagicMock(), model="m", config=ALPConfig(), runtime=runtime
        )
        system.engine.generate(
            [Message(role=Role.USER, content=f"my key is {secret}")], model="m"
        )

        (sent,) = engine.generate.call_args.args[0]
        assert "my key is" in sent.content
        assert secret not in sent.content

    def test_caches_tool_memory_backend_when_prompt_context_is_disabled(
        self,
        monkeypatch,
    ):
        pytest.importorskip("fastapi")
        from alp.server import agent_manager_routes as amr

        backend = object()
        resolver = MagicMock(return_value=backend)
        monkeypatch.setattr(amr, "_resolve_memory_backend", resolver)
        config = SimpleNamespace(
            agent=SimpleNamespace(context_from_memory=False),
            tools=SimpleNamespace(
                storage=SimpleNamespace(default_backend="sqlite", db_path="memory.db")
            ),
        )
        runtime = SimpleNamespace(
            memory_backend=None,
            _owns_memory_backend=False,
            channel_backend=None,
            channel_bridge=None,
            knowledge_db_path=None,
        )

        system = amr._LightweightSystem(
            engine=MagicMock(),
            model="m",
            config=config,
            runtime=runtime,
        )

        resolver.assert_called_once_with(config)
        assert system.memory_backend is backend
        assert runtime.memory_backend is backend
        assert runtime._owns_memory_backend is True

    def test_lightweight_system_carries_runtime_policy_and_limiter(self):
        from alp.server import agent_manager_routes as amr

        policy = object()
        limiter = object()
        runtime = SimpleNamespace(
            capability_policy=policy,
            rate_limiter=limiter,
            memory_backend=object(),
            channel_backend=None,
            channel_bridge=None,
            knowledge_db_path=None,
        )

        system = amr._LightweightSystem(
            engine=MagicMock(),
            model="m",
            config=SimpleNamespace(),
            runtime=runtime,
        )

        assert system.capability_policy is policy
        assert system.rate_limiter is limiter

    def test_memory_backend_lazy_init_is_synchronized(self, monkeypatch):
        pytest.importorskip("fastapi")
        from alp.server import agent_manager_routes as amr

        backend = object()
        resolver_calls = 0
        calls_lock = threading.Lock()
        duplicate_entered = threading.Event()
        start = threading.Barrier(8)

        def _resolve(config):
            nonlocal resolver_calls
            with calls_lock:
                resolver_calls += 1
                call_number = resolver_calls
                if call_number > 1:
                    duplicate_entered.set()
            # A check-then-create race lets another worker enter while the
            # first resolver is blocked here. The locked implementation times
            # out once, publishes the backend, and all other workers reuse it.
            if call_number == 1:
                duplicate_entered.wait(timeout=0.2)
            return backend

        monkeypatch.setattr(amr, "_resolve_memory_backend", _resolve)
        config = SimpleNamespace()
        runtime = SimpleNamespace(
            memory_backend=None,
            _owns_memory_backend=False,
            _managed_runtime_stopping=False,
        )

        def _get_backend():
            start.wait(timeout=2)
            return amr._get_or_create_memory_backend(runtime, config)

        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda _: _get_backend(), range(8)))

        assert resolver_calls == 1
        assert results == [backend] * 8
        assert runtime.memory_backend is backend
        assert runtime._owns_memory_backend is True

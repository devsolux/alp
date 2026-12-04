"""Host and Origin checks on the keyless server (``LocalRequestGuard``).

Without an API key, any web page could reach the loopback server three ways:
a cross-site "simple" POST (``text/plain`` bodies read with
``request.json()``), a cross-site WebSocket (browsers apply no CORS to it),
or DNS rebinding (the page's host name re-resolves to 127.0.0.1, so it reads
responses same-origin). These tests pin the rejections and that local
clients keep working.

``tests/conftest.py`` treats Starlette's ``testserver`` host as local. These
tests use other host names for every case that must be rejected.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

fastapi = pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402
from starlette.websockets import WebSocketDisconnect  # noqa: E402

from alp.server.app import create_app  # noqa: E402
from alp.server.local_guard import is_local_hostname  # noqa: E402

LOCAL = "http://127.0.0.1:8000"


def _make_engine():
    engine = MagicMock()
    engine.engine_id = "mock"
    engine.health.return_value = True
    engine.list_models.return_value = ["test-model"]

    async def _stream(messages, *, model="test-model", **kwargs):
        yield "hi"

    engine.stream = _stream
    return engine


def _app(api_key: str = "", cors_origins: list[str] | None = None):
    from alp.core.config import ALPConfig

    cfg = ALPConfig()
    cfg.traces.enabled = False
    return create_app(
        _make_engine(),
        "test-model",
        config=cfg,
        api_key=api_key,
        cors_origins=cors_origins,
    )


class TestIsLocalHostname:
    @pytest.mark.parametrize(
        "name",
        [
            "localhost",
            "LOCALHOST",
            "localhost.",
            "tauri.localhost",
            "127.0.0.1",
            "127.8.9.10",
            "::1",
        ],
    )
    def test_local(self, name):
        assert is_local_hostname(name) is True

    @pytest.mark.parametrize(
        "name",
        [
            "",
            "evil.example",
            "localhost.evil.example",
            "127.0.0.1.nip.io",
            "0.0.0.0",
            "192.168.1.10",
            "::",
        ],
    )
    def test_not_local(self, name):
        assert is_local_hostname(name) is False


class TestHostCheck:
    def test_loopback_hosts_are_served(self):
        client = TestClient(_app())
        for host in ("127.0.0.1:8000", "localhost:8000", "[::1]:8000", "localhost"):
            resp = client.get("/v1/models", headers={"Host": host})
            assert resp.status_code == 200, host

    def test_dns_rebinding_host_is_rejected(self):
        # A rebinding page on evil.example:8000 issues same-origin GETs with no
        # Origin header; only the Host header gives it away.
        client = TestClient(_app(), base_url=LOCAL)
        resp = client.get("/v1/models", headers={"Host": "evil.example:8000"})
        assert resp.status_code == 400
        assert resp.json() == {"detail": "Invalid Host header"}

    def test_spa_and_health_are_guarded_too(self):
        client = TestClient(_app(), base_url=LOCAL)
        resp = client.get("/health", headers={"Host": "evil.example"})
        assert resp.status_code == 400

    def test_webhooks_skip_the_host_check(self):
        # Tunnels forward the public host name; webhooks verify signatures.
        client = TestClient(_app(), base_url=LOCAL)
        resp = client.get(
            "/webhooks/not-a-route", headers={"Host": "abc.tunnel.example"}
        )
        assert resp.status_code != 400

    def test_api_key_mode_accepts_any_host(self):
        client = TestClient(_app(api_key="alp_sk_test"), base_url=LOCAL)
        resp = client.get(
            "/v1/models",
            headers={"Host": "alp.lan:8000", "Authorization": "Bearer alp_sk_test"},
        )
        assert resp.status_code == 200


class TestOriginCheck:
    @pytest.mark.parametrize(
        "origin",
        [
            "https://evil.example",
            "null",
            "file://",
            "http://127.0.0.1.nip.io:8000",
        ],
    )
    def test_cross_site_text_plain_post_is_rejected(self, origin):
        # The classic no-preflight CSRF: text/plain body parsed by request.json().
        client = TestClient(_app(), base_url=LOCAL)
        resp = client.post(
            "/v1/models/pull",
            content='{"model": "attacker/model"}',
            headers={"Origin": origin, "Content-Type": "text/plain"},
        )
        assert resp.status_code == 403
        assert resp.json() == {"detail": "Origin not allowed"}

    @pytest.mark.parametrize(
        "origin",
        [
            "http://localhost:5173",
            "http://localhost:5199",
            "http://127.0.0.1:8000",
            "tauri://localhost",
            "http://tauri.localhost",
            "https://tauri.localhost",
        ],
    )
    def test_local_origins_are_allowed(self, origin):
        client = TestClient(_app(), base_url=LOCAL)
        resp = client.get("/v1/models", headers={"Origin": origin})
        assert resp.status_code == 200

    def test_configured_cors_origin_is_allowed(self):
        client = TestClient(
            _app(cors_origins=["https://frontend.example"]), base_url=LOCAL
        )
        resp = client.get("/v1/models", headers={"Origin": "https://frontend.example"})
        assert resp.status_code == 200

    def test_requests_without_origin_are_allowed(self):
        # curl, SDKs and same-origin navigations send no Origin header.
        client = TestClient(_app(), base_url=LOCAL)
        assert client.get("/v1/models").status_code == 200

    def test_api_key_mode_leaves_origin_to_auth(self):
        client = TestClient(_app(api_key="alp_sk_test"), base_url=LOCAL)
        resp = client.get(
            "/v1/models",
            headers={"Origin": "https://evil.example", "Authorization": "Bearer x"},
        )
        assert resp.status_code == 401


class TestWebSocketHandshake:
    def test_cross_site_websocket_is_refused(self):
        client = TestClient(_app(), base_url=LOCAL)
        with pytest.raises(WebSocketDisconnect) as excinfo:
            with client.websocket_connect(
                "/v1/chat/stream", headers={"Origin": "https://evil.example"}
            ) as ws:
                ws.receive_text()
        assert excinfo.value.code == 1008

    def test_rebinding_host_websocket_is_refused(self):
        client = TestClient(_app(), base_url=LOCAL)
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect(
                "/v1/chat/stream", headers={"Host": "evil.example:8000"}
            ) as ws:
                ws.receive_text()

    def test_local_origin_websocket_is_accepted(self):
        client = TestClient(_app(), base_url=LOCAL)
        with client.websocket_connect(
            "/v1/chat/stream", headers={"Origin": "http://localhost:5173"}
        ) as ws:
            ws.close()

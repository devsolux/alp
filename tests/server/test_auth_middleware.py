"""Tests for API key authentication middleware."""

from __future__ import annotations

import pytest

pytest.importorskip("fastapi", reason="alp[server] not installed")

from fastapi import FastAPI
from fastapi.testclient import TestClient

from alp.server.auth_middleware import AuthMiddleware


def _make_app(api_key: str) -> FastAPI:
    app = FastAPI()
    app.add_middleware(AuthMiddleware, api_key=api_key)

    @app.get("/v1/models")
    async def models():
        return {"models": []}

    @app.get("/health")
    async def health():
        return {"status": "ok"}

    @app.post("/webhooks/twilio")
    async def twilio_webhook():
        return {"status": "received"}

    @app.get("/metrics")
    async def metrics():
        return {"requests": 0}

    return app


@pytest.fixture
def client():
    return TestClient(_make_app("alp_sk_test123"))


class TestAuthMiddleware:
    def test_rejects_missing_auth_header(self, client):
        resp = client.get("/v1/models")
        assert resp.status_code == 401
        assert "missing" in resp.json()["detail"].lower()

    def test_rejects_wrong_key(self, client):
        resp = client.get(
            "/v1/models",
            headers={"Authorization": "Bearer wrong"},
        )
        assert resp.status_code == 401
        assert "invalid" in resp.json()["detail"].lower()

    def test_accepts_valid_key(self, client):
        resp = client.get(
            "/v1/models",
            headers={"Authorization": "Bearer alp_sk_test123"},
        )
        assert resp.status_code == 200

    def test_health_exempt(self, client):
        resp = client.get("/health")
        assert resp.status_code == 200

    def test_webhooks_exempt(self, client):
        resp = client.post("/webhooks/twilio")
        assert resp.status_code == 200

    def test_metrics_requires_auth(self, client):
        resp = client.get("/metrics")
        assert resp.status_code == 401

    def test_metrics_accepts_valid_key(self, client):
        resp = client.get(
            "/metrics", headers={"Authorization": "Bearer alp_sk_test123"}
        )
        assert resp.status_code == 200

    def test_no_key_configured_allows_all(self):
        client = TestClient(_make_app(""))
        resp = client.get("/v1/models")
        assert resp.status_code == 200
        assert client.get("/metrics").status_code == 200

    def test_cors_preflight_exempt(self, client):
        """Regression for #758: browser preflights never carry Authorization,
        so AuthMiddleware must not reject OPTIONS with 401 -- otherwise the
        request never reaches CORSMiddleware and preflight fails outright."""
        resp = client.options(
            "/v1/models",
            headers={
                "Origin": "https://example.com",
                "Access-Control-Request-Method": "GET",
            },
        )
        assert resp.status_code != 401

    @pytest.mark.parametrize(
        "headers",
        [
            {},
            {"Origin": "https://example.com"},
            {"Access-Control-Request-Method": "GET"},
        ],
    )
    def test_non_preflight_options_still_requires_auth(self, client, headers):
        resp = client.options("/v1/models", headers=headers)
        assert resp.status_code == 401


class TestApiDocsAreGated:
    """The OpenAPI schema and its viewers must not be readable unauthenticated.

    On an exposed deployment they hand an attacker a complete map of every
    route and payload shape, which is useful reconnaissance even though the
    endpoints themselves are protected.
    """

    @pytest.mark.parametrize("path", ["/openapi.json", "/docs", "/redoc"])
    def test_docs_require_auth(self, path):
        app = _make_app("alp_sk_test123")
        with TestClient(app) as c:
            assert c.get(path).status_code == 401

    @pytest.mark.parametrize("path", ["/openapi.json", "/docs"])
    def test_docs_reachable_with_key(self, path):
        app = _make_app("alp_sk_test123")
        with TestClient(app) as c:
            r = c.get(path, headers={"Authorization": "Bearer alp_sk_test123"})
            assert r.status_code == 200

    @pytest.mark.parametrize("path", ["/openapi.json", "/docs"])
    def test_docs_open_when_no_key_configured(self, path):
        """Keyless local use is unchanged — the middleware no-ops without a key."""
        app = _make_app("")
        with TestClient(app) as c:
            assert c.get(path).status_code == 200

    def test_health_stays_open(self):
        app = _make_app("alp_sk_test123")
        with TestClient(app) as c:
            assert c.get("/health").status_code == 200


class TestOAuthCallbackExemption:
    """The provider's browser redirect cannot carry the API key.

    Only the exact callback route is open; it checks its single-use ``state``
    instead. Starting the flow still needs the key.
    """

    @staticmethod
    def _app() -> FastAPI:
        app = _make_app("alp_sk_test123")

        @app.get("/v1/connectors/oauth/{provider}/callback")
        async def callback(provider: str):
            return {"provider": provider}

        @app.post("/v1/connectors/{connector_id}/oauth/start")
        async def start(connector_id: str):
            return {"auth_url": "https://provider.example/auth"}

        @app.get("/v1/connectors/oauth/{provider}/callback/{rest:path}")
        async def nested(provider: str, rest: str):
            return {"rest": rest}

        @app.get("/v1/connectors/{connector_id}/oauth/callback")
        async def per_connector(connector_id: str):
            return {"connector": connector_id}

        return app

    def test_callback_needs_no_key(self):
        with TestClient(self._app()) as c:
            resp = c.get("/v1/connectors/oauth/google/callback?code=x&state=y")
        assert resp.status_code == 200

    def test_start_still_needs_the_key(self):
        with TestClient(self._app()) as c:
            assert c.post("/v1/connectors/gdrive/oauth/start").status_code == 401

    @pytest.mark.parametrize(
        "path",
        [
            "/v1/connectors/oauth/google/callback/extra",
            "/v1/connectors/oauth/a/b/callback",
            # The callback is the provider's; no per-connector path is open.
            "/v1/connectors/gdrive/oauth/callback",
        ],
    )
    def test_only_the_exact_callback_path_is_open(self, path):
        with TestClient(self._app()) as c:
            assert c.get(path).status_code == 401

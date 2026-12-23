"""Operator sessions: who may approve actions and use control tools."""

from __future__ import annotations

import os
import stat
from types import SimpleNamespace

import pytest

fastapi = pytest.importorskip("fastapi")

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from alp.server.auth_middleware import AuthMiddleware  # noqa: E402
from alp.server.operator import (  # noqa: E402
    OPERATOR_HEADER,
    OPERATOR_TOKEN_ENV,
    OWNERSHIP_PROOF_PATH,
    TOKEN_FILE_NAME,
    OperatorAuthority,
)
from alp.server.operator_routes import router  # noqa: E402

BOOTSTRAP = "b" * 40


def _config(control_tools: bool = False):
    return SimpleNamespace(server=SimpleNamespace(control_tools=control_tools))


def _app(authority: OperatorAuthority) -> TestClient:
    app = FastAPI()
    app.state.operator_authority = authority
    app.include_router(router)
    return TestClient(app)


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


# ── Authority ────────────────────────────────────────────────────


def test_exchange_and_verify() -> None:
    authority = OperatorAuthority(bootstrap=BOOTSTRAP, local=True)
    issued = authority.exchange(BOOTSTRAP)
    assert issued is not None
    token, session = issued
    assert token.startswith("alp_op_")
    assert authority.verify(token) == session
    assert authority.verify("alp_op_wrong") is None


def test_wrong_credentials_never_lock_the_operator_out() -> None:
    """Anyone who can reach the route could otherwise keep the operator out."""
    clock = _Clock()
    authority = OperatorAuthority(bootstrap=BOOTSTRAP, local=True, clock=clock)
    for _ in range(1000):
        assert authority.exchange("nope") is None

    assert authority.exchange(BOOTSTRAP) is not None


def test_piled_up_wrong_credentials_warn_once_a_window(caplog) -> None:
    clock = _Clock()
    authority = OperatorAuthority(bootstrap=BOOTSTRAP, local=True, clock=clock)

    def warnings() -> int:
        return sum("wrong operator credentials" in r.message for r in caplog.records)

    with caplog.at_level("WARNING", logger="alp.server.operator"):
        for _ in range(9):
            authority.exchange("nope")
        assert warnings() == 0
        for _ in range(50):
            authority.exchange("nope")
        assert warnings() == 1
        clock.now += 61
        for _ in range(10):
            authority.exchange("nope")
        assert warnings() == 2


def test_sessions_expire_and_can_be_revoked() -> None:
    clock = _Clock()
    authority = OperatorAuthority(
        bootstrap=BOOTSTRAP, local=True, session_ttl=60, clock=clock
    )
    token, _ = authority.exchange(BOOTSTRAP)
    clock.now += 61
    assert authority.verify(token) is None

    token, _ = authority.exchange(BOOTSTRAP)
    authority.revoke(token)
    assert authority.verify(token) is None


def test_without_a_bootstrap_credential_there_is_no_operator() -> None:
    authority = OperatorAuthority(bootstrap=None, local=True, control_tools=True)
    assert not authority.available
    assert not authority.control_tools
    assert authority.exchange("") is None


@pytest.mark.parametrize(
    ("local", "enabled", "expected"),
    [(True, True, True), (True, False, False), (False, True, False)],
)
def test_control_tools_need_local_mode_and_the_setting(local, enabled, expected):
    authority = OperatorAuthority(
        bootstrap=BOOTSTRAP, local=local, control_tools=enabled
    )
    assert authority.control_tools is expected


def test_local_serve_writes_a_private_token_file(tmp_path) -> None:
    authority = OperatorAuthority.from_runtime(
        _config(), bind_host="127.0.0.1", config_dir=tmp_path, environ={}
    )
    path = tmp_path / TOKEN_FILE_NAME
    assert authority.token_path == path
    assert path.exists()
    if os.name == "posix":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert authority.exchange(path.read_text().strip()) is not None

    authority.remove_token_file()
    assert not path.exists()


def test_only_the_server_that_wrote_the_token_file_removes_it(tmp_path) -> None:
    def start() -> OperatorAuthority:
        return OperatorAuthority.from_runtime(
            _config(), bind_host="127.0.0.1", config_dir=tmp_path, environ={}
        )

    first, second = start(), start()
    path = tmp_path / TOKEN_FILE_NAME

    first.remove_token_file()
    assert second.exchange(path.read_text().strip()) is not None

    second.remove_token_file()
    assert not path.exists()
    second.remove_token_file()  # already gone


def test_the_launcher_credential_wins_and_no_file_is_written(tmp_path) -> None:
    environ = {OPERATOR_TOKEN_ENV: BOOTSTRAP, "PATH": "/usr/bin"}
    authority = OperatorAuthority.from_runtime(
        _config(),
        bind_host="127.0.0.1",
        config_dir=tmp_path,
        environ=environ,
    )
    # Read once and removed, so no subprocess inherits it.
    assert environ == {"PATH": "/usr/bin"}
    assert authority.token_path is None
    assert not (tmp_path / TOKEN_FILE_NAME).exists()
    assert authority.exchange(BOOTSTRAP) is not None


def test_a_short_launcher_credential_turns_sessions_off(tmp_path) -> None:
    authority = OperatorAuthority.from_runtime(
        _config(),
        bind_host="0.0.0.0",
        config_dir=tmp_path,
        environ={OPERATOR_TOKEN_ENV: "short"},
    )
    assert not authority.available


@pytest.mark.parametrize("bind_host", ["0.0.0.0", "192.168.1.10", None])
def test_network_binds_are_never_local(tmp_path, bind_host) -> None:
    authority = OperatorAuthority.from_runtime(
        _config(control_tools=True),
        bind_host=bind_host,
        config_dir=tmp_path,
        environ={OPERATOR_TOKEN_ENV: BOOTSTRAP},
    )
    assert not authority.local
    assert not authority.control_tools
    # No credential file on a network-reachable server.
    assert not (tmp_path / TOKEN_FILE_NAME).exists()


# ── Routes ───────────────────────────────────────────────────────


def test_session_endpoints() -> None:
    authority = OperatorAuthority(bootstrap=BOOTSTRAP, local=True, control_tools=True)
    client = _app(authority)

    assert client.get("/v1/operator/session").json()["active"] is False
    assert client.post("/v1/operator/session", json={"token": "x"}).status_code == 401

    created = client.post("/v1/operator/session", json={"token": BOOTSTRAP}).json()
    assert created["header"] == OPERATOR_HEADER
    assert created["control_tools"] is True
    headers = {OPERATOR_HEADER: created["session"]}

    status = client.get("/v1/operator/session", headers=headers).json()
    assert status["active"] is True
    assert status["operator_id"] == created["operator_id"]

    client.delete("/v1/operator/session", headers=headers)
    assert client.get("/v1/operator/session", headers=headers).json()["active"] is False


def test_sessions_are_refused_where_unavailable() -> None:
    client = _app(OperatorAuthority(bootstrap=None, local=False))
    response = client.post("/v1/operator/session", json={"token": BOOTSTRAP})
    assert response.status_code == 403


@pytest.mark.parametrize(
    "headers",
    [
        {"Authorization": f"Bearer {BOOTSTRAP}"},
        {"X-Forwarded-For": "127.0.0.1"},
        {"X-Real-IP": "127.0.0.1", "Forwarded": "for=127.0.0.1"},
        {OPERATOR_HEADER: BOOTSTRAP},
    ],
)
def test_nothing_but_a_session_makes_a_request_the_operator(headers) -> None:
    client = _app(OperatorAuthority(bootstrap=BOOTSTRAP, local=True))
    assert client.get("/v1/operator/session", headers=headers).json()["active"] is False


# ── Launcher ownership proof ─────────────────────────────────────

# Shared with `owned_server::tests` in frontend/src-tauri: both sides must
# compute the same proof for the same credential and nonce.
PROOF_BOOTSTRAP = "0123456789abcdef" * 4
PROOF_NONCE = "fedcba9876543210" * 4
PROOF_VECTOR = "c7ad20235209ccea20db918fd5b1227dcf530d66e34748074d72ad4f3ce7fd14"


def test_the_proof_matches_the_desktop_apps_vector() -> None:
    authority = OperatorAuthority(bootstrap=PROOF_BOOTSTRAP, local=True)
    assert authority.ownership_proof(PROOF_NONCE) == PROOF_VECTOR


def test_the_proof_depends_on_the_credential_and_the_nonce() -> None:
    authority = OperatorAuthority(bootstrap=PROOF_BOOTSTRAP, local=True)
    other = OperatorAuthority(bootstrap=BOOTSTRAP, local=True)
    assert other.ownership_proof(PROOF_NONCE) != PROOF_VECTOR
    assert authority.ownership_proof("0" * 64) != PROOF_VECTOR
    # The answer is an HMAC, never the credential or its stored digest.
    assert PROOF_BOOTSTRAP not in PROOF_VECTOR


@pytest.mark.parametrize(
    "nonce",
    ["", "0" * 63, "0" * 65, "F" * 64, "g" * 64, " " + "0" * 63, "0" * 63 + "\n", None],
)
def test_malformed_nonces_get_no_proof(nonce) -> None:
    authority = OperatorAuthority(bootstrap=PROOF_BOOTSTRAP, local=True)
    assert authority.ownership_proof(nonce) is None


def test_no_proof_without_a_credential_or_off_loopback() -> None:
    keyless = OperatorAuthority(bootstrap=None, local=True)
    assert keyless.ownership_proof(PROOF_NONCE) is None
    network = OperatorAuthority(bootstrap=PROOF_BOOTSTRAP, local=False)
    assert network.ownership_proof(PROOF_NONCE) is None


def test_the_proof_route_answers_the_challenge() -> None:
    client = _app(OperatorAuthority(bootstrap=PROOF_BOOTSTRAP, local=True))
    response = client.get(OWNERSHIP_PROOF_PATH, params={"nonce": PROOF_NONCE})
    assert response.status_code == 200
    assert response.json() == {"proof": PROOF_VECTOR}


@pytest.mark.parametrize(
    ("bootstrap", "local", "params"),
    [
        (PROOF_BOOTSTRAP, True, {}),
        (PROOF_BOOTSTRAP, True, {"nonce": "x"}),
        (None, True, {"nonce": PROOF_NONCE}),
        (PROOF_BOOTSTRAP, False, {"nonce": PROOF_NONCE}),
    ],
)
def test_the_proof_route_refuses_what_it_cannot_prove(bootstrap, local, params) -> None:
    client = _app(OperatorAuthority(bootstrap=bootstrap, local=local))
    assert client.get(OWNERSHIP_PROOF_PATH, params=params).status_code == 404


def test_the_proof_route_needs_no_api_key() -> None:
    # The desktop app checks the proof before it trusts the server, so the
    # path must stay outside the API-key gate, like /health.
    assert not AuthMiddleware._requires_auth(OWNERSHIP_PROOF_PATH)


def test_the_full_app_serves_the_proof_without_an_api_key() -> None:
    # The real app: API key on, local guard, static UI fallback. The proof
    # must still answer the launcher, which holds no API key.
    from unittest.mock import MagicMock

    from alp.core.config import ALPConfig
    from alp.server.app import create_app

    engine = MagicMock()
    engine.engine_id = "mock"
    engine.health.return_value = True
    config = ALPConfig()
    config.traces.enabled = False
    app = create_app(
        engine,
        "test-model",
        config=config,
        api_key="alp_sk_test",
        bind_host="127.0.0.1",
        operator_authority=OperatorAuthority(bootstrap=PROOF_BOOTSTRAP, local=True),
    )
    with TestClient(app) as client:
        response = client.get(OWNERSHIP_PROOF_PATH, params={"nonce": PROOF_NONCE})
        assert response.status_code == 200
        assert response.json() == {"proof": PROOF_VECTOR}
        # The session exchange itself stays behind the API key.
        refused = client.post("/v1/operator/session", json={"token": "x"})
        assert refused.status_code == 401
        assert refused.json()["detail"] == "Missing Authorization header"

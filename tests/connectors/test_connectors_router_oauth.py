"""Regression tests for the connectors-router OAuth flow (issue #512).

Google Drive (and its Google siblings) must complete OAuth and appear in Data
Sources:

(A/B) ``POST /connect`` with a pasted ``client_id:client_secret`` pair must
      persist the client credentials and return an ``oauth_required`` directive
      pointing at ``/oauth/start`` — NOT silently spawn a background browser
      thread and report a perpetual ``pending`` state.
(C-1) ``GET /oauth/start`` must return a redirect to the provider's consent
      page, not HTTP 422 from ``request: Request`` being bound as a query
      param under ``from __future__ import annotations`` + a local
      ``Request`` import.
(C-2) ``GET /oauth/{provider}/callback`` must exchange the code for tokens
      without crashing (a ``request`` defaulting to ``None`` raises
      ``AttributeError``), persisting the access token to every Google
      credential file and flipping ``is_connected()`` to True.

Every Google card shares one redirect URI, ``/v1/connectors/oauth/google/
callback``: one Google sign-in connects every Google source, so an OAuth
client registered from one card must also work from the others.

All tests are hermetic: the connectors directory, the shared Google
credentials path, and every Google connector's default credentials path are
redirected to ``tmp_path`` so the suite neither depends on nor pollutes
``~/.alp/connectors``.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

import pytest

fastapi = pytest.importorskip("fastapi", reason="requires the 'server' extra")
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

_CLIENT_PAIR = "myid-123.apps.googleusercontent.com:GOCSPX-secret"
_CLIENT_ID = "myid-123.apps.googleusercontent.com"

_GOOGLE_CONNECTORS = (
    "gdrive",
    "gcalendar",
    "gcontacts",
    "gmail",
    "google_tasks",
    "gchat",
    "gdocs",
    "gsheets",
    "gslides",
)
_GOOGLE_CALLBACK = "/v1/connectors/oauth/google/callback"
_GOOGLE_REDIRECT_URI = f"http://testserver{_GOOGLE_CALLBACK}"

_ALL_GOOGLE_FILES = (
    "google.json",
    "gdrive.json",
    "gcalendar.json",
    "gcontacts.json",
    "gmail.json",
    "google_tasks.json",
    "gchat.json",
    "gdocs.json",
    "gsheets.json",
    "gslides.json",
)


@pytest.fixture()
def hermetic_connectors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Redirect all Google credential paths into *tmp_path*.

    Ensures connector instances created by the router's ``_get_or_create``
    resolve to the same directory the OAuth callback writes to, and that the
    test leaves ``~/.alp`` untouched.

    Why this is more than a one-line monkeypatch: the autouse registry-clear
    fixture causes ``_ensure_connectors_registered()`` to ``importlib.reload``
    each connector module on the first router call, which re-executes the
    module body. To survive that reload we patch ``DEFAULT_CONFIG_DIR`` at its
    *source* (``alp.core.config``) — every connector re-derives
    ``_DEFAULT_CREDENTIALS_PATH`` from it on reload, so the tmp dir sticks.
    We also pre-register + pre-reload the connectors inside the fixture so the
    reload happens while the patch is live, then reset module state on
    teardown so a later test that imports these modules fresh is unaffected.
    """
    import importlib
    import sys

    import alp.connectors.oauth as oauth_mod
    import alp.core.config as config_mod
    import alp.server.connectors_router as router_mod
    from alp.core.registry import ConnectorRegistry

    conn_dir = tmp_path / "connectors"
    conn_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(config_mod, "DEFAULT_CONFIG_DIR", tmp_path)
    monkeypatch.setattr(oauth_mod, "_CONNECTORS_DIR", conn_dir)

    # Force the connector modules to re-derive their default paths from the
    # patched DEFAULT_CONFIG_DIR now, before any request, and register them so
    # the router's lazy reload-on-empty-registry path is a no-op.
    google_mods = [
        "alp.connectors.gdrive",
        "alp.connectors.gcalendar",
        "alp.connectors.gcontacts",
        "alp.connectors.gmail",
        "alp.connectors.google_tasks",
        "alp.connectors.gchat",
        "alp.connectors.gdocs",
        "alp.connectors.gsheets",
        "alp.connectors.gslides",
        # Non-Google OAuth providers (Spotify, Strava) derive their default
        # credentials path from DEFAULT_CONFIG_DIR the same way -- reload
        # them too so the client-pair-detection tests below are hermetic.
        "alp.connectors.spotify",
        "alp.connectors.strava",
        "alp.connectors.outlook",
    ]
    # Importing ``alp.connectors.oauth`` above may be the package's first
    # import, which registers every connector; reloading would then register
    # these a second time and raise. Start from an empty registry either way.
    ConnectorRegistry.clear()
    for name in google_mods:
        module = importlib.import_module(name)
        # Always execute each decorator under the patched config root. Merely
        # reloading modules that happen to be cached made this fixture depend
        # on collection order and could leave the registry empty.
        importlib.reload(module)

    router_mod._instances.clear()
    yield conn_dir
    router_mod._instances.clear()
    ConnectorRegistry.clear()
    # Restore the config root before reloading. Fixture finalizers otherwise
    # run in dependency order (this teardown before monkeypatch's), which used
    # to bake the temporary directory back into module-level defaults.
    monkeypatch.undo()
    for name in google_mods:
        module = sys.modules.get(name)
        if module is not None:
            importlib.reload(module)


@pytest.fixture()
def client(hermetic_connectors: Path) -> Iterator[TestClient]:
    from alp.server.connectors_router import create_connectors_router

    app = FastAPI()
    app.include_router(create_connectors_router())
    with TestClient(app) as c:
        yield c


def _start_flow(client: TestClient, connector_id: str = "gdrive") -> str:
    """Run ``POST /oauth/start`` and return the ``state`` in its consent URL."""
    from urllib.parse import parse_qs, urlsplit

    resp = client.post(f"/v1/connectors/{connector_id}/oauth/start")
    assert resp.status_code == 200, resp.text
    return parse_qs(urlsplit(resp.json()["auth_url"]).query)["state"][0]


# ---------------------------------------------------------------------------
# Defect A/B — POST /connect must not silently spawn a background OAuth thread
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("connector_id", _GOOGLE_CONNECTORS)
def test_connect_client_pair_returns_oauth_required_no_browser(
    client: TestClient, hermetic_connectors: Path, connector_id: str
) -> None:
    """Pasting client_id:secret persists creds + asks the UI to run the flow.

    Covers every Google connector that shares the OAuth provider, proving the
    sibling connectors are fixed too (not just gdrive).
    """
    with patch("alp.core.open_browser") as mock_browser:
        resp = client.post(
            f"/v1/connectors/{connector_id}/connect", json={"code": _CLIENT_PAIR}
        )

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "oauth_required"
    assert body["oauth_start"] == f"/v1/connectors/{connector_id}/oauth/start"
    assert body["connected"] is False
    # No fire-and-forget browser thread (the root cause of "nothing happens").
    mock_browser.assert_not_called()

    # Client credentials persisted to EVERY Google credential file so a single
    # consent covers all Google connectors.
    for filename in _ALL_GOOGLE_FILES:
        path = hermetic_connectors / filename
        assert path.exists(), f"{filename} not written"
        assert json.loads(path.read_text())["client_id"] == _CLIENT_ID


def test_connect_malformed_client_pair_raises_400(
    client: TestClient,
) -> None:
    """A blank secret surfaces an actionable 400 — not a silent pending state."""
    resp = client.post(
        "/v1/connectors/gdrive/connect",
        json={"code": "myid-123.apps.googleusercontent.com:"},
    )
    assert resp.status_code == 400
    assert "CLIENT_ID:CLIENT_SECRET" in resp.json()["detail"]


def test_connect_pasted_code_is_exchanged_not_stored_as_token(
    client: TestClient,
    hermetic_connectors: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A value that is not a client pair goes to handle_callback, which
    exchanges it as an authorization code. Regression: gdrive stored it as
    the access token, so Drive showed connected with a token Google refuses.
    """
    monkeypatch.delenv("ALP_GOOGLE_CLIENT_ID", raising=False)
    monkeypatch.delenv("ALP_GOOGLE_CLIENT_SECRET", raising=False)

    with patch("httpx.post", side_effect=AssertionError("no network call")):
        resp = client.post(
            "/v1/connectors/gdrive/connect", json={"token": "4/pasted-code"}
        )

    assert resp.status_code == 400, resp.text
    assert "client credentials are not configured" in resp.json()["detail"]
    assert "4/pasted-code" not in resp.json()["detail"]
    gdrive_file = hermetic_connectors / "gdrive.json"
    assert not gdrive_file.exists() or "access_token" not in json.loads(
        gdrive_file.read_text()
    )


# ---------------------------------------------------------------------------
# Non-Google OAuth providers (Spotify, Strava) — the client-pair detection
# only recognized Google's client ID format (`.apps.googleusercontent.com`),
# so pasting a Spotify or Strava client_id:client_secret pair silently fell
# through to the raw-token path instead of registering credentials and
# returning oauth_required. The UI's "connect this account" flow for any
# non-Google OAuth connector was unreachable as a result.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "connector_id,credentials_file",
    [
        ("spotify", "spotify.json"),
        ("strava", "strava.json"),
        ("outlook", "outlook.json"),
    ],
)
def test_connect_client_pair_returns_oauth_required_for_non_google_providers(
    client: TestClient,
    hermetic_connectors: Path,
    connector_id: str,
    credentials_file: str,
) -> None:
    pair = f"{connector_id}-client-id:{connector_id}-client-secret"

    with patch("alp.core.open_browser") as mock_browser:
        resp = client.post(
            f"/v1/connectors/{connector_id}/connect", json={"code": pair}
        )

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "oauth_required"
    assert body["oauth_start"] == f"/v1/connectors/{connector_id}/oauth/start"
    assert body["connected"] is False
    mock_browser.assert_not_called()

    saved = json.loads((hermetic_connectors / credentials_file).read_text())
    assert saved["client_id"] == f"{connector_id}-client-id"
    assert saved["client_secret"] == f"{connector_id}-client-secret"


def test_connect_malformed_client_pair_raises_400_for_spotify(
    client: TestClient,
) -> None:
    """A blank secret surfaces an actionable 400 for non-Google providers too."""
    resp = client.post(
        "/v1/connectors/spotify/connect", json={"code": "some-client-id:"}
    )
    assert resp.status_code == 400
    assert "CLIENT_ID:CLIENT_SECRET" in resp.json()["detail"]


def test_google_client_pair_detection_unaffected_by_generalization(
    client: TestClient, hermetic_connectors: Path
) -> None:
    """Guard against regressing defect A/B: Google's pair must still only be
    recognized via its distinctive client ID suffix, not just any colon."""
    resp = client.post("/v1/connectors/gdrive/connect", json={"code": _CLIENT_PAIR})
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "oauth_required"
    saved = json.loads((hermetic_connectors / "gdrive.json").read_text())
    assert saved["client_id"] == _CLIENT_ID


# ---------------------------------------------------------------------------
# Defect C-1 — POST /oauth/start returns the consent URL (was HTTP 422)
# ---------------------------------------------------------------------------


def test_oauth_start_returns_consent_url_with_state(
    client: TestClient,
) -> None:
    from urllib.parse import parse_qs, urlsplit

    # First save client creds via the connect call.
    client.post("/v1/connectors/gdrive/connect", json={"code": _CLIENT_PAIR})

    resp = client.post("/v1/connectors/gdrive/oauth/start")
    assert resp.status_code == 200, resp.text
    auth_url = resp.json()["auth_url"]
    assert auth_url.startswith("https://accounts.google.com/o/oauth2/v2/auth")
    query = parse_qs(urlsplit(auth_url).query)
    assert query["client_id"] == [_CLIENT_ID]
    # redirect_uri must point back at OUR in-process callback.
    assert query["redirect_uri"] == [_GOOGLE_REDIRECT_URI]
    assert len(query["state"][0]) >= 32


@pytest.mark.parametrize(
    "connector_id,provider",
    [
        ("spotify", "spotify"),
        ("strava", "strava"),
        ("outlook", "microsoft"),
        ("google_tasks", "google"),
    ],
)
def test_detail_reports_the_redirect_uri_that_oauth_start_sends(
    client: TestClient, connector_id: str, provider: str
) -> None:
    """Regression: the UI showed Spotify's CLI redirect URI
    (``http://127.0.0.1:8888/callback``), which the server flow never sends."""
    from urllib.parse import parse_qs, urlsplit

    expected = f"http://testserver/v1/connectors/oauth/{provider}/callback"
    before = client.get(f"/v1/connectors/{connector_id}").json()["oauth_setup"]
    assert before["has_credentials"] is False
    assert before["redirect_uri"] == expected

    pair = (
        _CLIENT_PAIR
        if connector_id == "google_tasks"
        else f"{connector_id}-client-id:{connector_id}-client-secret"
    )
    client.post(f"/v1/connectors/{connector_id}/connect", json={"code": pair})
    resp = client.post(f"/v1/connectors/{connector_id}/oauth/start")
    assert resp.status_code == 200, resp.text
    sent = parse_qs(urlsplit(resp.json()["auth_url"]).query)["redirect_uri"]
    assert sent == [expected]


def test_oauth_start_without_creds_returns_400(client: TestClient) -> None:
    resp = client.post("/v1/connectors/gdrive/oauth/start")
    assert resp.status_code == 400
    assert "client credentials" in resp.json()["detail"].lower()


# ---------------------------------------------------------------------------
# Defect C-2 — GET /oauth/callback must exchange + persist (was 500 on None)
# ---------------------------------------------------------------------------


def test_oauth_callback_exchanges_and_connects(
    client: TestClient, hermetic_connectors: Path
) -> None:
    import alp.connectors.oauth as oauth_mod

    client.post("/v1/connectors/gdrive/connect", json={"code": _CLIENT_PAIR})

    fake_tokens = {
        "access_token": "ya29.REAL",
        "refresh_token": "1//REAL",
        "token_type": "Bearer",
        "expires_in": 3600,
    }
    state = _start_flow(client)
    with patch.object(oauth_mod, "_exchange_token", return_value=fake_tokens) as ex:
        resp = client.get(
            _GOOGLE_CALLBACK,
            params={"code": "authcode123", "state": state},
        )

    assert resp.status_code == 200, resp.text
    assert "Connected!" in resp.text
    ex.assert_called_once()
    # The exchange uses the redirect_uri the consent request was built with.
    assert ex.call_args.args[-1] == _GOOGLE_REDIRECT_URI

    # Access token written to ALL Google credential files.
    for filename in _ALL_GOOGLE_FILES:
        saved = json.loads((hermetic_connectors / filename).read_text())
        assert saved["access_token"] == "ya29.REAL"
        assert saved["refresh_token"] == "1//REAL"

    # The connector now reports connected, and GET /connectors agrees.
    from alp.connectors.gdrive import GDriveConnector

    assert GDriveConnector().is_connected() is True

    listing = client.get("/v1/connectors").json()["connectors"]
    gdrive = next(c for c in listing if c["connector_id"] == "gdrive")
    assert gdrive["connected"] is True


def test_oauth_callback_exchanges_the_code_off_the_event_loop(
    client: TestClient,
) -> None:
    """The token exchange is blocking HTTP with a 30 s timeout."""
    import asyncio

    import alp.connectors.oauth as oauth_mod

    on_loop: list[bool] = []

    def exchange(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            on_loop.append(False)
        else:
            on_loop.append(True)
        return {"access_token": "ya29.REAL", "expires_in": 3600}

    client.post("/v1/connectors/gdrive/connect", json={"code": _CLIENT_PAIR})
    state = _start_flow(client)
    with patch.object(oauth_mod, "_exchange_token", side_effect=exchange):
        resp = client.get(
            _GOOGLE_CALLBACK,
            params={"code": "authcode123", "state": state},
        )

    assert resp.status_code == 200, resp.text
    assert on_loop == [False]


def test_oauth_callback_error_param_renders_failure(client: TestClient) -> None:
    client.post("/v1/connectors/gdrive/connect", json={"code": _CLIENT_PAIR})
    state = _start_flow(client)
    resp = client.get(
        _GOOGLE_CALLBACK,
        params={"error": "access_denied", "state": state},
    )
    assert resp.status_code == 400
    assert "access_denied" in resp.text


def test_oauth_callback_exchange_failure_renders_error(
    client: TestClient,
) -> None:
    import alp.connectors.oauth as oauth_mod

    client.post("/v1/connectors/gdrive/connect", json={"code": _CLIENT_PAIR})

    def _boom(*_a: Any, **_k: Any) -> dict[str, Any]:
        raise RuntimeError("token endpoint 400")

    state = _start_flow(client)
    with patch.object(oauth_mod, "_exchange_token", side_effect=_boom):
        resp = client.get(
            _GOOGLE_CALLBACK,
            params={"code": "bad", "state": state},
        )

    assert resp.status_code == 500
    assert "Token Exchange Failed" in resp.text


def test_the_callback_page_keeps_the_language_the_sign_in_started_in(
    client: TestClient, hermetic_connectors: Path
) -> None:
    import alp.connectors.oauth as oauth_mod

    client.post("/v1/connectors/gdrive/connect", json={"code": _CLIENT_PAIR})
    started = client.post(
        "/v1/connectors/gdrive/oauth/start", headers={"Accept-Language": "ar"}
    )
    state = parse_qs(urlparse(started.json()["auth_url"]).query)["state"][0]
    with patch.object(
        oauth_mod, "_exchange_token", return_value={"access_token": "ya29.REAL"}
    ):
        # The browser asks for German; ALP itself was set to Arabic.
        page = client.get(
            _GOOGLE_CALLBACK,
            params={"code": "authcode123", "state": state},
            headers={"Accept-Language": "de-DE"},
        ).text
    assert '<html lang="ar" dir="rtl">' in page

    # The state is used up, so only the request can say which language to use.
    page = client.get(
        _GOOGLE_CALLBACK, params={"state": state}, headers={"Accept-Language": "de-DE"}
    ).text
    assert "Anmeldung abgelaufen" in page
    assert '<html lang="de" dir="ltr">' in page


def test_oauth_callback_rejects_missing_access_token_without_false_success(
    client: TestClient,
    hermetic_connectors: Path,
) -> None:
    """Client credentials alone must not complete the consent flow."""
    import alp.connectors.oauth as oauth_mod

    client.post("/v1/connectors/spotify/connect", json={"code": "id:secret"})
    state = _start_flow(client, "spotify")
    with patch.object(
        oauth_mod,
        "_exchange_token",
        return_value={"refresh_token": "refresh-only"},
    ):
        resp = client.get(
            "/v1/connectors/oauth/spotify/callback",
            params={"code": "bad-payload", "state": state},
        )

    assert resp.status_code == 500
    assert "Token Exchange Failed" in resp.text
    assert "Connected!" not in resp.text
    saved = json.loads((hermetic_connectors / "spotify.json").read_text())
    assert "access_token" not in saved

    from alp.connectors.spotify import SpotifyConnector

    assert SpotifyConnector().is_connected() is False


# ---------------------------------------------------------------------------
# OAuth state: the callback only completes a flow this server started
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("state", [None, "", "forged-state"])
def test_oauth_callback_without_a_live_state_exchanges_nothing(
    client: TestClient, state: str | None
) -> None:
    """Login CSRF: a page must not make the server redeem an attacker's code."""
    import alp.connectors.oauth as oauth_mod

    client.post("/v1/connectors/gdrive/connect", json={"code": _CLIENT_PAIR})
    params = {"code": "attacker-code"}
    if state is not None:
        params["state"] = state
    with patch.object(oauth_mod, "_exchange_token") as ex:
        resp = client.get(_GOOGLE_CALLBACK, params=params)

    assert resp.status_code == 400
    assert "invalid or has expired" in resp.text
    ex.assert_not_called()


def test_oauth_state_is_single_use(client: TestClient) -> None:
    import alp.connectors.oauth as oauth_mod

    client.post("/v1/connectors/gdrive/connect", json={"code": _CLIENT_PAIR})
    state = _start_flow(client)
    tokens = {"access_token": "ya29.REAL", "expires_in": 3600}
    with patch.object(oauth_mod, "_exchange_token", return_value=tokens) as ex:
        first = client.get(
            _GOOGLE_CALLBACK,
            params={"code": "c1", "state": state},
        )
        replay = client.get(
            _GOOGLE_CALLBACK,
            params={"code": "c2", "state": state},
        )

    assert first.status_code == 200, first.text
    assert replay.status_code == 400
    ex.assert_called_once()


def test_oauth_state_is_bound_to_its_provider(client: TestClient) -> None:
    """A Google state is refused at another provider's callback, and spent."""
    import alp.connectors.oauth as oauth_mod

    client.post("/v1/connectors/gdrive/connect", json={"code": _CLIENT_PAIR})
    client.post("/v1/connectors/spotify/connect", json={"code": "id:secret"})
    state = _start_flow(client, "gdrive")
    with patch.object(oauth_mod, "_exchange_token") as ex:
        resp = client.get(
            "/v1/connectors/oauth/spotify/callback",
            params={"code": "c", "state": state},
        )
        retry = client.get(_GOOGLE_CALLBACK, params={"code": "c", "state": state})

    assert resp.status_code == 400
    assert retry.status_code == 400
    ex.assert_not_called()


def test_oauth_state_expires(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    import alp.connectors.oauth as oauth_mod
    import alp.server.connectors_router as router_mod

    client.post("/v1/connectors/gdrive/connect", json={"code": _CLIENT_PAIR})
    state = _start_flow(client)
    real_monotonic = router_mod.time.monotonic
    monkeypatch.setattr(
        router_mod.time,
        "monotonic",
        lambda: real_monotonic() + router_mod._OAUTH_STATE_TTL_SECONDS + 1,
    )
    with patch.object(oauth_mod, "_exchange_token") as ex:
        resp = client.get(
            _GOOGLE_CALLBACK,
            params={"code": "c", "state": state},
        )

    assert resp.status_code == 400
    ex.assert_not_called()


@pytest.mark.parametrize(
    "connector_id,provider",
    [("gdrive", "google"), ("spotify", "spotify"), ("strava", "strava")],
)
def test_oauth_start_without_pkce_sends_no_challenge_or_verifier(
    client: TestClient,
    hermetic_connectors: Path,
    connector_id: str,
    provider: str,
) -> None:
    """Only a provider with ``pkce`` set (Microsoft) adds PKCE to its flow."""
    from urllib.parse import parse_qs, urlsplit

    import alp.connectors.oauth as oauth_mod

    pair = _CLIENT_PAIR if connector_id == "gdrive" else "id:secret"
    client.post(f"/v1/connectors/{connector_id}/connect", json={"code": pair})
    resp = client.post(f"/v1/connectors/{connector_id}/oauth/start")
    query = parse_qs(urlsplit(resp.json()["auth_url"]).query)
    assert "code_challenge" not in query
    assert "code_challenge_method" not in query

    tokens = {"access_token": "access", "refresh_token": "refresh"}
    with patch.object(oauth_mod, "_exchange_token", return_value=tokens) as ex:
        client.get(
            f"/v1/connectors/oauth/{provider}/callback",
            params={"code": "authcode", "state": query["state"][0]},
        )
    assert ex.call_args.kwargs["code_verifier"] == ""


# ---------------------------------------------------------------------------
# One redirect URI for every Google card
# ---------------------------------------------------------------------------


def test_every_google_card_reports_the_one_google_redirect_uri(
    client: TestClient,
) -> None:
    """Regression: each Google card showed its own redirect URI, so a client
    registered from one card failed with ``redirect_uri_mismatch`` on another."""
    for connector_id in _GOOGLE_CONNECTORS:
        setup = client.get(f"/v1/connectors/{connector_id}").json()["oauth_setup"]
        assert setup["provider"] == "google"
        assert setup["redirect_uri"] == _GOOGLE_REDIRECT_URI, connector_id


def test_google_flows_from_gmail_and_drive_send_the_same_redirect_uri(
    client: TestClient,
) -> None:
    from urllib.parse import parse_qs, urlsplit

    client.post("/v1/connectors/gmail/connect", json={"code": _CLIENT_PAIR})
    sent = []
    for connector_id in ("gmail", "gdrive"):
        resp = client.post(f"/v1/connectors/{connector_id}/oauth/start")
        assert resp.status_code == 200, resp.text
        sent.append(parse_qs(urlsplit(resp.json()["auth_url"]).query)["redirect_uri"])

    assert sent == [[_GOOGLE_REDIRECT_URI], [_GOOGLE_REDIRECT_URI]]


@pytest.mark.parametrize("card", ["gmail", "gdrive"])
def test_google_callback_connects_every_google_source_from_any_card(
    client: TestClient, hermetic_connectors: Path, card: str
) -> None:
    """The shared callback completes a sign-in started from any Google card,
    writes the token to every Google credential file and keeps the card that
    started it with the state."""
    import alp.connectors.oauth as oauth_mod
    import alp.server.connectors_router as router_mod

    client.post(f"/v1/connectors/{card}/connect", json={"code": _CLIENT_PAIR})
    state = _start_flow(client, card)
    flow = router_mod._oauth_states[state]
    assert (flow.provider, flow.connector_id) == ("google", card)

    tokens = {"access_token": f"ya29.{card}", "refresh_token": "1//REAL"}
    with patch.object(oauth_mod, "_exchange_token", return_value=tokens) as ex:
        resp = client.get(_GOOGLE_CALLBACK, params={"code": "c", "state": state})

    assert resp.status_code == 200, resp.text
    assert "Connected!" in resp.text
    assert ex.call_args.args[-1] == _GOOGLE_REDIRECT_URI
    for filename in _ALL_GOOGLE_FILES:
        saved = json.loads((hermetic_connectors / filename).read_text())
        assert saved["access_token"] == f"ya29.{card}", filename
        assert saved["client_id"] == _CLIENT_ID
    listing = {
        c["connector_id"]: c["connected"]
        for c in client.get("/v1/connectors").json()["connectors"]
    }
    assert all(listing[cid] for cid in _GOOGLE_CONNECTORS), listing


def test_google_callback_applies_the_starting_cards_disconnect_guard(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The state names the card that started the sign-in. While that card's
    disconnect waits for its sync to stop, the shared callback writes nothing."""
    import threading

    import alp.connectors.oauth as oauth_mod
    import alp.server.connectors_router as router_mod
    from alp.connectors._stubs import BaseConnector, SyncStatus

    started = threading.Event()
    released = threading.Event()
    workers: list[threading.Thread] = []

    class StuckGmail(BaseConnector):
        connector_id = "gmail"
        display_name = "Gmail"
        auth_type = "oauth"

        def is_connected(self) -> bool:
            return True

        def sync(self, **_kwargs: Any) -> Iterator[Any]:
            workers.append(threading.current_thread())
            started.set()
            released.wait(timeout=60)
            yield from ()

        def disconnect(self) -> None:
            pass

        def sync_status(self) -> SyncStatus:
            return SyncStatus()

    client.post("/v1/connectors/gmail/connect", json={"code": _CLIENT_PAIR})
    state = _start_flow(client, "gmail")
    router_mod._instances["gmail"] = StuckGmail()
    monkeypatch.setattr(router_mod, "_SYNC_STOP_TIMEOUT_SECONDS", 0.05)
    try:
        assert client.post("/v1/connectors/gmail/sync").status_code == 200
        assert started.wait(timeout=30)
        assert client.post("/v1/connectors/gmail/disconnect").status_code == 409
        with patch.object(oauth_mod, "_exchange_token") as ex:
            resp = client.get(_GOOGLE_CALLBACK, params={"code": "c", "state": state})
    finally:
        released.set()
        for worker in workers:
            worker.join(timeout=5)

    assert resp.status_code == 409
    assert "'gmail'" in resp.json()["detail"]
    ex.assert_not_called()


def test_the_per_connector_callback_path_is_gone(client: TestClient) -> None:
    client.post("/v1/connectors/gdrive/connect", json={"code": _CLIENT_PAIR})
    state = _start_flow(client, "gdrive")
    resp = client.get(
        "/v1/connectors/gdrive/oauth/callback", params={"code": "c", "state": state}
    )
    assert resp.status_code in (404, 405)

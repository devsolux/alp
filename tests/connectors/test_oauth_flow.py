"""Tests for OAuth token exchange and Google connector integration."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest


def test_exchange_google_token_calls_endpoint() -> None:
    from alp.connectors.oauth import exchange_google_token

    mock_resp = MagicMock()
    mock_resp.json.return_value = {
        "access_token": "ya29.test",
        "refresh_token": "1//test",
        "token_type": "Bearer",
        "expires_in": 3600,
    }
    mock_resp.raise_for_status = MagicMock()

    with patch("httpx.post", return_value=mock_resp) as mock_post:
        tokens = exchange_google_token(
            code="4/test-code",
            client_id="test-id.apps.googleusercontent.com",
            client_secret="test-secret",
        )

    assert tokens["access_token"] == "ya29.test"
    assert tokens["refresh_token"] == "1//test"
    mock_post.assert_called_once()


def test_generic_exchange_rejects_response_without_access_token() -> None:
    from alp.connectors.oauth import OAUTH_PROVIDERS, _exchange_token

    mock_resp = MagicMock()
    mock_resp.json.return_value = {"refresh_token": "refresh-only"}

    with (
        patch("httpx.post", return_value=mock_resp),
        pytest.raises(RuntimeError, match="access_token"),
    ):
        _exchange_token(
            OAUTH_PROVIDERS["spotify"],
            "authorization-code",
            "client-id",
            "client-secret",
            "http://127.0.0.1:8888/callback",
        )

    mock_resp.raise_for_status.assert_called_once()


def test_gdrive_is_connected_requires_access_token(tmp_path: Path) -> None:
    from alp.connectors.gdrive import GDriveConnector
    from alp.connectors.oauth import save_tokens

    creds = str(tmp_path / "gdrive.json")
    conn = GDriveConnector(credentials_path=creds)

    # Just client_id is not "connected"
    save_tokens(creds, {"client_id": "test-id"})
    assert conn.is_connected() is False

    # With access_token IS connected
    save_tokens(creds, {"access_token": "ya29.test", "client_id": "test-id"})
    assert conn.is_connected() is True


# ---------------------------------------------------------------------------
# Google handle_callback exchanges an authorization code (regression: gdrive,
# gcalendar and gcontacts stored the pasted value as the access token, so the
# source showed connected with a token Google refuses, and google_tasks had none)
# ---------------------------------------------------------------------------

_GOOGLE_CODE_CONNECTORS = [
    ("gdrive", "alp.connectors.gdrive", "GDriveConnector"),
    ("gcalendar", "alp.connectors.gcalendar", "GCalendarConnector"),
    ("gcontacts", "alp.connectors.gcontacts", "GContactsConnector"),
    # Regression: Google Tasks had no handle_callback, so a pasted code was
    # answered with "google_tasks does not use OAuth".
    ("google_tasks", "alp.connectors.google_tasks", "GoogleTasksConnector"),
    ("gchat", "alp.connectors.gchat", "GChatConnector"),
    ("gdocs", "alp.connectors.gdocs", "GDocsConnector"),
    ("gsheets", "alp.connectors.gsheets", "GSheetsConnector"),
    ("gslides", "alp.connectors.gslides", "GSlidesConnector"),
]


def _google_connector(module: str, class_name: str, credentials_path: Path):
    import importlib

    cls = getattr(importlib.import_module(module), class_name)
    return cls(credentials_path=str(credentials_path))


@pytest.fixture()
def google_connectors_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    import alp.connectors.oauth as oauth_mod

    conn_dir = tmp_path / "connectors"
    conn_dir.mkdir()
    monkeypatch.setattr(oauth_mod, "_CONNECTORS_DIR", conn_dir)
    monkeypatch.setattr(
        oauth_mod, "_SHARED_GOOGLE_CREDENTIALS_PATH", str(conn_dir / "google.json")
    )
    monkeypatch.delenv("ALP_GOOGLE_CLIENT_ID", raising=False)
    monkeypatch.delenv("ALP_GOOGLE_CLIENT_SECRET", raising=False)
    return conn_dir


@pytest.mark.parametrize(
    ("connector_id", "module", "class_name"), _GOOGLE_CODE_CONNECTORS
)
def test_google_handle_callback_exchanges_code_instead_of_storing_it(
    respx_mock,
    google_connectors_dir: Path,
    connector_id: str,
    module: str,
    class_name: str,
) -> None:
    import json
    import stat
    from urllib.parse import parse_qs

    from alp.connectors.oauth import OAUTH_PROVIDERS, save_client_credentials

    save_client_credentials(
        OAUTH_PROVIDERS["google"], "cid.apps.googleusercontent.com", "csecret"
    )
    route = respx_mock.post("https://oauth2.googleapis.com/token").respond(
        200,
        json={
            "access_token": "ya29.exchanged",
            "refresh_token": "1//refresh",
            "expires_in": 3599,
            "token_type": "Bearer",
        },
    )
    connector = _google_connector(
        module, class_name, google_connectors_dir / f"{connector_id}.json"
    )

    connector.handle_callback(" 4/auth-code ")

    form = parse_qs(route.calls[0].request.content.decode())
    assert form["code"] == ["4/auth-code"]
    assert form["grant_type"] == ["authorization_code"]
    assert form["redirect_uri"] == ["http://127.0.0.1:8789/callback"]
    for filename in OAUTH_PROVIDERS["google"].credential_files:
        path = google_connectors_dir / filename
        stored = json.loads(path.read_text(encoding="utf-8"))
        assert stored["access_token"] == "ya29.exchanged"
        assert stored["refresh_token"] == "1//refresh"
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert connector.is_connected() is True


@pytest.mark.parametrize(
    ("connector_id", "module", "class_name"), _GOOGLE_CODE_CONNECTORS
)
def test_google_handle_callback_without_client_credentials_stores_nothing(
    respx_mock,
    google_connectors_dir: Path,
    connector_id: str,
    module: str,
    class_name: str,
) -> None:
    connector = _google_connector(
        module, class_name, google_connectors_dir / f"{connector_id}.json"
    )

    with pytest.raises(RuntimeError, match="client credentials are not configured"):
        connector.handle_callback("4/auth-code")

    assert not respx_mock.calls
    assert connector.is_connected() is False
    assert list(google_connectors_dir.iterdir()) == []


@pytest.mark.parametrize(
    ("connector_id", "module", "class_name"), _GOOGLE_CODE_CONNECTORS
)
def test_google_handle_callback_rejects_client_pair_without_browser(
    tmp_path: Path, connector_id: str, module: str, class_name: str
) -> None:
    """A client pair is not a code: no browser thread, no network, nothing saved.

    Regression for issue #512: a daemon thread that pops a browser and runs
    its own localhost:8789 callback server fails silently in the bundled
    desktop context. The router turns a Google client pair into an
    ``oauth_required`` directive before ``handle_callback`` runs, so the
    connector only exchanges authorization codes.
    """
    creds = tmp_path / f"{connector_id}.json"
    connector = _google_connector(module, class_name, creds)

    with (
        patch("alp.core.open_browser") as mock_browser,
        patch("httpx.post", side_effect=AssertionError("no network call")),
        pytest.raises(ValueError, match="authorization code"),
    ):
        connector.handle_callback("test-id.apps.googleusercontent.com:test-secret")

    mock_browser.assert_not_called()
    assert not creds.exists()
    assert connector.is_connected() is False


def test_gdrive_auth_url_returns_credentials_page_without_client_id(
    tmp_path: Path,
) -> None:
    from alp.connectors.gdrive import GDriveConnector

    creds = str(tmp_path / "gdrive.json")
    conn = GDriveConnector(credentials_path=creds)

    url = conn.auth_url()
    assert url == "https://console.cloud.google.com/apis/credentials"


def test_gdrive_auth_url_returns_consent_url_with_client_id(
    tmp_path: Path,
) -> None:
    from alp.connectors.gdrive import GDriveConnector
    from alp.connectors.oauth import save_tokens

    creds = str(tmp_path / "gdrive.json")
    conn = GDriveConnector(credentials_path=creds)

    save_tokens(creds, {"client_id": "test-id.apps.googleusercontent.com"})
    url = conn.auth_url()
    assert "accounts.google.com" in url
    assert "test-id.apps.googleusercontent.com" in url


_GOOGLE_CONSENT_CONNECTORS = [
    ("gdrive", "alp.connectors.gdrive", "GDriveConnector"),
    ("gcalendar", "alp.connectors.gcalendar", "GCalendarConnector"),
    ("gcontacts", "alp.connectors.gcontacts", "GContactsConnector"),
    ("gmail", "alp.connectors.gmail", "GmailConnector"),
    ("gchat", "alp.connectors.gchat", "GChatConnector"),
    ("gdocs", "alp.connectors.gdocs", "GDocsConnector"),
]

# Every Google connector, for the checks that apply to all of them.
_ALL_GOOGLE_CONNECTORS = [
    *_GOOGLE_CODE_CONNECTORS,
    ("gmail", "alp.connectors.gmail", "GmailConnector"),
]


@pytest.mark.parametrize(
    ("connector_id", "module", "class_name"), _GOOGLE_CONSENT_CONNECTORS
)
def test_google_consent_url_and_code_exchange_use_one_redirect_uri(
    respx_mock,
    google_connectors_dir: Path,
    connector_id: str,
    module: str,
    class_name: str,
) -> None:
    """Regression: ``auth_url()`` (``GET /v1/connectors/<id>``) redirected to
    ``http://localhost:8789/callback`` while ``handle_callback`` exchanged the
    code with ``http://127.0.0.1:8789/callback``, so Google refused every code
    from that consent page with ``redirect_uri_mismatch``."""
    from urllib.parse import parse_qs, urlsplit

    from alp.connectors.oauth import (
        OAUTH_PROVIDERS,
        cli_redirect_uri,
        save_client_credentials,
    )

    save_client_credentials(
        OAUTH_PROVIDERS["google"], "cid.apps.googleusercontent.com", "csecret"
    )
    route = respx_mock.post("https://oauth2.googleapis.com/token").respond(
        200, json={"access_token": "ya29.exchanged", "expires_in": 3599}
    )
    connector = _google_connector(
        module, class_name, google_connectors_dir / f"{connector_id}.json"
    )

    consent = parse_qs(urlsplit(connector.auth_url()).query)
    connector.handle_callback("4/auth-code")
    exchange = parse_qs(route.calls[0].request.content.decode())

    assert consent["redirect_uri"] == exchange["redirect_uri"]
    assert consent["redirect_uri"] == [cli_redirect_uri(OAUTH_PROVIDERS["google"])]
    assert consent["redirect_uri"] == ["http://127.0.0.1:8789/callback"]


# ---------------------------------------------------------------------------
# One Google sign-in: scopes, connectors and credential files
# ---------------------------------------------------------------------------


def test_one_google_sign_in_covers_every_google_connector() -> None:
    from alp.connectors.oauth import OAUTH_PROVIDERS

    provider = OAUTH_PROVIDERS["google"]
    ids = [connector_id for connector_id, _, _ in _ALL_GOOGLE_CONNECTORS]
    assert sorted(provider.connector_ids) == sorted(ids)
    assert sorted(provider.credential_files) == sorted(
        ["google.json", *(f"{connector_id}.json" for connector_id in ids)]
    )


def test_google_scopes_are_the_ones_the_mcp_tools_need() -> None:
    """Google's per-server scope lists, minus the scopes of tools ALP never
    offers (create_filter, Chat's send_message), plus contacts.readonly for
    the Contacts sync."""
    from alp.connectors.oauth import GOOGLE_ALL_SCOPES

    prefix = "https://www.googleapis.com/auth/"
    assert GOOGLE_ALL_SCOPES[:3] == ["openid", "email", "profile"]
    assert {s.removeprefix(prefix) for s in GOOGLE_ALL_SCOPES[3:]} == {
        "gmail.readonly",
        "gmail.compose",
        "gmail.modify",
        "drive.readonly",
        "drive.file",
        "documents.readonly",
        "documents",
        "spreadsheets.readonly",
        "spreadsheets",
        "presentations.readonly",
        "presentations",
        "calendar.calendarlist.readonly",
        "calendar.events.freebusy",
        "calendar.events.readonly",
        "calendar.events",
        "chat.spaces.readonly",
        "chat.memberships.readonly",
        "chat.messages.readonly",
        "chat.users.readstate",
        "chat.users.spacesettings",
        "tasks.readonly",
        "tasks",
        "contacts.readonly",
        "directory.readonly",
    }
    assert all(s.startswith(prefix) for s in GOOGLE_ALL_SCOPES[3:])
    assert len(set(GOOGLE_ALL_SCOPES)) == len(GOOGLE_ALL_SCOPES)
    # Nothing calls the Calendar REST API any more, and nothing may send.
    for dropped in ("calendar", "chat.messages.create", "gmail.settings.basic"):
        assert f"{prefix}{dropped}" not in GOOGLE_ALL_SCOPES


@pytest.mark.parametrize(
    ("connector_id", "module", "class_name"), _ALL_GOOGLE_CONNECTORS
)
def test_a_disconnected_google_source_stays_disconnected(
    google_connectors_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    connector_id: str,
    module: str,
    class_name: str,
) -> None:
    """Regression: a Google connector without its own token file fell back to
    the shared google.json, so a source the user disconnected was connected
    again for every new instance (after a restart, for the agent tools)."""
    import importlib
    import json

    from alp.connectors.oauth import OAUTH_PROVIDERS, save_provider_tokens

    mod = importlib.import_module(module)
    monkeypatch.setattr(
        mod,
        "_DEFAULT_CREDENTIALS_PATH",
        str(google_connectors_dir / f"{connector_id}.json"),
    )
    if hasattr(getattr(mod, class_name), "default_credentials_path"):
        monkeypatch.setattr(
            getattr(mod, class_name),
            "default_credentials_path",
            str(google_connectors_dir / f"{connector_id}.json"),
        )
    save_provider_tokens(
        OAUTH_PROVIDERS["google"],
        {"access_token": "ya29.shared", "refresh_token": "1//r"},
        "cid.apps.googleusercontent.com",
        "csecret",
    )
    connector = getattr(mod, class_name)()
    assert connector.is_connected() is True

    connector.disconnect()

    assert not (google_connectors_dir / f"{connector_id}.json").exists()
    shared = json.loads((google_connectors_dir / "google.json").read_text())
    assert shared["access_token"] == "ya29.shared"
    assert getattr(mod, class_name)().is_connected() is False
    assert getattr(mod, class_name)().agent_tools() == []


# ---------------------------------------------------------------------------
# call_with_token_refresh / refresh_stored_token: one refresh, one retry
# ---------------------------------------------------------------------------


def _status_error(status: int) -> Exception:
    import httpx

    request = httpx.Request("GET", "https://api.example.test/resource")
    response = httpx.Response(status, request=request)
    return httpx.HTTPStatusError(f"HTTP {status}", request=request, response=response)


def _write_tokens(path: Path, **tokens: object) -> str:
    import json

    path.write_text(json.dumps(tokens), encoding="utf-8")
    return str(path)


def _read(path: str) -> dict:
    import json

    return json.loads(Path(path).read_text(encoding="utf-8"))


class _FakeApi:
    """Rejects every token except *valid* with the given status."""

    def __init__(self, valid: str, status: int = 401) -> None:
        self.valid = valid
        self.status = status
        self.tokens: list[str] = []

    def __call__(self, token: str) -> dict:
        self.tokens.append(token)
        if token != self.valid:
            raise _status_error(self.status)
        return {"ok": True}


def test_token_refresh_persists_rotated_tokens_and_retries(tmp_path: Path) -> None:
    import stat

    from alp.connectors.oauth import call_with_token_refresh

    path = _write_tokens(
        tmp_path / "svc.json",
        access_token="expired",
        refresh_token="refresh-1",
        client_id="cid",
        client_secret="csecret",
    )
    api = _FakeApi(valid="fresh")
    refresh_calls: list[tuple[str, str, str]] = []

    def refresh(client_id: str, client_secret: str, refresh_token: str) -> dict:
        refresh_calls.append((client_id, client_secret, refresh_token))
        return {
            "access_token": "fresh",
            "refresh_token": "refresh-2",
            "expires_at": 1_900_000_000,
            "expires_in": 21600,
            "token_type": "Bearer",
        }

    result = call_with_token_refresh(
        api, credentials_path=path, display_name="Svc", refresh_fn=refresh
    )

    assert result == {"ok": True}
    assert api.tokens == ["expired", "fresh"]
    assert refresh_calls == [("cid", "csecret", "refresh-1")]
    stored = _read(path)
    assert stored["access_token"] == "fresh"
    # A rotated refresh token replaces the old one (Strava invalidates it).
    assert stored["refresh_token"] == "refresh-2"
    assert stored["expires_at"] == 1_900_000_000
    assert stored["client_secret"] == "csecret"
    assert stat.S_IMODE(Path(path).stat().st_mode) == 0o600


def test_token_refresh_keeps_refresh_token_when_response_omits_it(
    tmp_path: Path,
) -> None:
    from alp.connectors.oauth import call_with_token_refresh

    path = _write_tokens(
        tmp_path / "svc.json",
        access_token="expired",
        refresh_token="long-lived",
        client_id="cid",
        client_secret="csecret",
    )

    call_with_token_refresh(
        _FakeApi(valid="fresh"),
        credentials_path=path,
        display_name="Svc",
        refresh_fn=lambda *_: {"access_token": "fresh", "expires_in": 3600},
    )

    stored = _read(path)
    assert stored["access_token"] == "fresh"
    assert stored["refresh_token"] == "long-lived"


@pytest.mark.parametrize("status", [403, 429, 500])
def test_token_refresh_only_on_401(tmp_path: Path, status: int) -> None:
    import httpx

    from alp.connectors.oauth import call_with_token_refresh

    path = _write_tokens(
        tmp_path / "svc.json",
        access_token="current",
        refresh_token="r",
        client_id="c",
        client_secret="s",
    )

    def no_refresh(*_: str) -> dict:
        raise AssertionError("only a 401 may trigger a refresh")

    with pytest.raises(httpx.HTTPStatusError) as info:
        call_with_token_refresh(
            _FakeApi(valid="other", status=status),
            credentials_path=path,
            display_name="Svc",
            refresh_fn=no_refresh,
        )
    assert info.value.response.status_code == status
    assert _read(path)["access_token"] == "current"


def test_token_refresh_without_refresh_token_asks_to_reconnect(
    tmp_path: Path,
) -> None:
    from alp.connectors.oauth import ReconnectRequiredError, call_with_token_refresh

    path = _write_tokens(tmp_path / "svc.json", access_token="pasted-secret")

    with pytest.raises(ReconnectRequiredError) as info:
        call_with_token_refresh(
            _FakeApi(valid="never"),
            credentials_path=path,
            display_name="Svc",
            refresh_fn=lambda *_: pytest.fail("nothing to refresh with"),
        )

    message = str(info.value)
    assert message.endswith("Disconnect Svc and connect it again.")
    assert "no refresh token" in message
    # The Connectors page status maps any "401" to a generic message, and a token
    # must never reach an error message.
    assert "401" not in message
    assert "pasted-secret" not in message


@pytest.mark.parametrize("status", [400, 401])
def test_token_refresh_rejected_grant_asks_to_reconnect(
    tmp_path: Path, status: int
) -> None:
    from alp.connectors.oauth import ReconnectRequiredError, call_with_token_refresh

    path = _write_tokens(
        tmp_path / "svc.json",
        access_token="expired",
        refresh_token="revoked-refresh",
        client_id="cid",
        client_secret="csecret",
    )

    def refresh(*_: str) -> dict:
        raise _status_error(status)

    with pytest.raises(ReconnectRequiredError) as info:
        call_with_token_refresh(
            _FakeApi(valid="never"),
            credentials_path=path,
            display_name="Svc",
            refresh_fn=refresh,
        )

    message = str(info.value)
    assert "refused the stored refresh token" in message
    assert "revoked-refresh" not in message and "csecret" not in message
    assert info.value.__suppress_context__
    assert _read(path)["access_token"] == "expired"


def test_token_refresh_server_error_is_not_a_reconnect(tmp_path: Path) -> None:
    """A failing token endpoint is transient: the next sync can succeed."""
    import httpx

    from alp.connectors.oauth import ReconnectRequiredError, call_with_token_refresh

    path = _write_tokens(
        tmp_path / "svc.json",
        access_token="expired",
        refresh_token="r",
        client_id="c",
        client_secret="s",
    )

    def refresh(*_: str) -> dict:
        raise _status_error(503)

    with pytest.raises(httpx.HTTPStatusError) as info:
        call_with_token_refresh(
            _FakeApi(valid="never"),
            credentials_path=path,
            display_name="Svc",
            refresh_fn=refresh,
        )
    assert not isinstance(info.value, ReconnectRequiredError)
    assert info.value.response.status_code == 503


def test_token_refresh_reuses_token_refreshed_by_another_caller(
    tmp_path: Path,
) -> None:
    """A second refresh with an already rotated refresh token would fail."""
    from alp.connectors.oauth import refresh_stored_token

    path = _write_tokens(
        tmp_path / "svc.json",
        access_token="already-fresh",
        refresh_token="r2",
        client_id="c",
        client_secret="s",
    )

    token = refresh_stored_token(
        path,
        display_name="Svc",
        refresh_fn=lambda *_: pytest.fail("the stored token is already new"),
        rejected_token="expired",
    )
    assert token == "already-fresh"


def test_token_refresh_without_stored_token_asks_to_connect(tmp_path: Path) -> None:
    from alp.connectors.oauth import ReconnectRequiredError, call_with_token_refresh

    with pytest.raises(ReconnectRequiredError, match="No Svc access token"):
        call_with_token_refresh(
            lambda _token: pytest.fail("no API call without a token"),
            credentials_path=str(tmp_path / "missing.json"),
            display_name="Svc",
            refresh_fn=lambda *_: pytest.fail("no refresh without a token"),
        )


@pytest.mark.parametrize("contents", ["not-json", "[1, 2]", '{"access_token": 5}'])
def test_stored_token_never_raises(tmp_path: Path, contents: str) -> None:
    from alp.connectors.oauth import stored_token

    path = tmp_path / "svc.json"
    path.write_text(contents, encoding="utf-8")
    assert stored_token(str(path)) == ""


# ---------------------------------------------------------------------------
# exchange_code_and_save: the code exchange behind handle_callback
# ---------------------------------------------------------------------------


@pytest.fixture()
def connectors_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    import alp.connectors.oauth as oauth_mod

    conn_dir = tmp_path / "connectors"
    conn_dir.mkdir()
    monkeypatch.setattr(oauth_mod, "_CONNECTORS_DIR", conn_dir)
    return conn_dir


def test_exchange_code_and_save_uses_cli_redirect_and_saves_everywhere(
    connectors_dir: Path, tmp_path: Path
) -> None:
    import stat

    from alp.connectors.oauth import (
        OAUTH_PROVIDERS,
        exchange_code_and_save,
        save_client_credentials,
    )

    save_client_credentials(OAUTH_PROVIDERS["strava"], "cid", "csecret")
    extra = str(tmp_path / "custom" / "strava.json")
    response = MagicMock()
    response.json.return_value = {
        "access_token": "access",
        "refresh_token": "refresh",
        "expires_in": 21600,
    }

    with patch("httpx.post", return_value=response) as post:
        exchange_code_and_save("strava", "  auth-code  ", extra_paths=(extra,))

    _, kwargs = post.call_args
    assert post.call_args.args[0] == "https://www.strava.com/oauth/token"
    assert kwargs["data"]["code"] == "auth-code"
    assert kwargs["data"]["redirect_uri"] == "http://127.0.0.1:8789/callback"
    for path in (str(connectors_dir / "strava.json"), extra):
        stored = _read(path)
        assert stored == {
            "access_token": "access",
            "refresh_token": "refresh",
            "token_type": "Bearer",
            "expires_in": 21600,
            "client_id": "cid",
            "client_secret": "csecret",
        }
        assert stat.S_IMODE(Path(path).stat().st_mode) == 0o600


def test_exchange_code_and_save_requires_client_credentials(
    connectors_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from alp.connectors.oauth import exchange_code_and_save

    monkeypatch.delenv("ALP_SPOTIFY_CLIENT_ID", raising=False)
    monkeypatch.delenv("ALP_SPOTIFY_CLIENT_SECRET", raising=False)
    with (
        patch("httpx.post", side_effect=AssertionError("no network call")),
        pytest.raises(RuntimeError, match="client credentials are not configured"),
    ):
        exchange_code_and_save("spotify", "auth-code")
    assert list(connectors_dir.iterdir()) == []


def test_exchange_code_and_save_rejects_empty_code(connectors_dir: Path) -> None:
    from alp.connectors.oauth import exchange_code_and_save

    with pytest.raises(ValueError, match="authorization code"):
        exchange_code_and_save("strava", "   ")


# ---------------------------------------------------------------------------
# PKCE (RFC 7636): Microsoft's consent URL and code exchange
# ---------------------------------------------------------------------------

_UNRESERVED = set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~")


def test_pkce_challenge_matches_the_rfc_7636_example() -> None:
    from alp.connectors.oauth import pkce_challenge

    # RFC 7636 Appendix B.
    assert (
        pkce_challenge("dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk")
        == "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"
    )


def test_pkce_pair_is_fresh_and_within_the_rfc_limits() -> None:
    from alp.connectors.oauth import pkce_challenge, pkce_pair

    pairs = [pkce_pair() for _ in range(3)]
    for verifier, challenge in pairs:
        # RFC 7636 section 4.1: 43 to 128 unreserved characters.
        assert 43 <= len(verifier) <= 128
        assert set(verifier) <= _UNRESERVED
        assert challenge == pkce_challenge(verifier)
        assert "=" not in challenge
    assert len({verifier for verifier, _ in pairs}) == 3


def test_consent_url_adds_the_challenge_and_state_only_when_given() -> None:
    from urllib.parse import parse_qs, urlsplit

    from alp.connectors.oauth import OAUTH_PROVIDERS, consent_url

    provider = OAUTH_PROVIDERS["microsoft"]
    plain = parse_qs(urlsplit(consent_url(provider, "cid", "http://cb")).query)
    assert "code_challenge" not in plain
    assert "code_challenge_method" not in plain
    assert "state" not in plain

    query = parse_qs(
        urlsplit(
            consent_url(provider, "cid", "http://cb", state="s1", code_challenge="c1")
        ).query
    )
    assert query["code_challenge"] == ["c1"]
    assert query["code_challenge_method"] == ["S256"]
    assert query["state"] == ["s1"]
    assert query["client_id"] == ["cid"]
    assert query["redirect_uri"] == ["http://cb"]
    assert query["response_type"] == ["code"]


@pytest.mark.parametrize("verifier", ["", "verifier-1"])
def test_exchange_token_sends_the_verifier_only_with_pkce(verifier: str) -> None:
    from alp.connectors.oauth import OAUTH_PROVIDERS, _exchange_token

    response = MagicMock()
    response.json.return_value = {"access_token": "access"}
    with patch("httpx.post", return_value=response) as post:
        _exchange_token(
            OAUTH_PROVIDERS["microsoft"],
            "code",
            "cid",
            "secret",
            "http://cb",
            code_verifier=verifier,
        )

    data = post.call_args.kwargs["data"]
    if verifier:
        assert data["code_verifier"] == verifier
    else:
        assert "code_verifier" not in data


@pytest.mark.parametrize("provider_name", ["google", "strava", "spotify"])
def test_other_providers_keep_their_flow_without_pkce(provider_name: str) -> None:
    from alp.connectors.oauth import OAUTH_PROVIDERS

    assert OAUTH_PROVIDERS[provider_name].pkce is False


def test_cli_sign_in_without_pkce_sends_no_challenge_or_verifier(
    connectors_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from urllib.parse import parse_qs, urlsplit

    import alp.connectors.oauth as oauth_mod

    opened: list[str] = []
    monkeypatch.setattr(oauth_mod, "open_browser", opened.append)
    monkeypatch.setattr(oauth_mod, "_wait_for_callback_code", lambda **_: "code")
    response = MagicMock()
    response.json.return_value = {"access_token": "access", "refresh_token": "r"}

    with patch("httpx.post", return_value=response) as post:
        oauth_mod.run_connector_oauth("strava", "cid", "secret")

    assert "code_challenge" not in parse_qs(urlsplit(opened[0]).query)
    assert "code_verifier" not in post.call_args.kwargs["data"]

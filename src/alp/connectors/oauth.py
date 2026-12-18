"""Shared OAuth 2.0 helpers for all connectors.

Provides:
- ``OAuthProvider`` registry with configs for Google, Microsoft, Strava, Spotify
- Generic ``run_connector_oauth()`` that opens browser + catches callback
- ``exchange_code_and_save()`` for an authorization code from the CLI redirect
- ``consent_url()`` and ``pkce_pair()``: the consent URL, with a PKCE challenge
  for providers that use one
- ``call_with_token_refresh()``: one refresh and one retry after a 401
- ``ReconnectRequiredError`` for credentials that can no longer be refreshed
- URL builder, token persistence, and token cleanup utilities
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import httpx

from alp.core import open_browser
from alp.core.config import DEFAULT_CONFIG_DIR

# ---------------------------------------------------------------------------
# Connector credentials directory
# ---------------------------------------------------------------------------

_CONNECTORS_DIR = DEFAULT_CONFIG_DIR / "connectors"

# ---------------------------------------------------------------------------
# OAuth provider registry
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class OAuthProvider:
    """Configuration for an OAuth 2.0 provider."""

    name: str  # "google", "microsoft", "strava", "spotify"
    display_name: str
    auth_endpoint: str
    token_endpoint: str
    scopes: list[str]
    setup_url: str  # URL where user creates OAuth credentials
    setup_hint: str  # One-line instruction for setup
    callback_port: int = 8789
    callback_host: str = "127.0.0.1"
    callback_path: str = "/callback"
    token_auth: str = "body"  # "body" or "basic"
    extra_auth_params: dict[str, str] = field(default_factory=dict)
    # Which connector IDs this provider covers (one flow → all connected)
    connector_ids: tuple[str, ...] = ()
    # Filenames in ~/.alp/connectors/ to save tokens to
    credential_files: tuple[str, ...] = ()
    # Proof Key for Code Exchange (RFC 7636): every consent URL carries an
    # S256 code challenge, and the code exchange sends the matching verifier.
    # Only the flow that started a sign-in holds the verifier, so a code
    # caught in transit cannot be redeemed by anyone else.
    pkce: bool = False


_GOOGLE_SCOPE = "https://www.googleapis.com/auth/"

# Every Google connector shares one consent, so this is the union of the
# scopes Google lists for each Workspace MCP server whose tools ALP uses
# (https://developers.google.com/workspace/guides/configure-mcp-servers) and
# the People API's contacts.readonly for the Google Contacts sync. Left out:
# gmail.settings.basic (only Gmail's create_filter, which ALP does not offer)
# and chat.messages.create (only Chat's send_message, which is not on the
# /mcp/v1self endpoint and would message other people).
GOOGLE_ALL_SCOPES: list[str] = [
    "openid",
    "email",
    # Also grants userinfo.profile, which People's get_user_profile reads.
    "profile",
    # Gmail
    f"{_GOOGLE_SCOPE}gmail.readonly",
    f"{_GOOGLE_SCOPE}gmail.compose",
    f"{_GOOGLE_SCOPE}gmail.modify",
    # Drive, and the Docs, Sheets and Slides servers, which open files by
    # their Drive ID
    f"{_GOOGLE_SCOPE}drive.readonly",
    f"{_GOOGLE_SCOPE}drive.file",
    f"{_GOOGLE_SCOPE}documents.readonly",
    f"{_GOOGLE_SCOPE}documents",
    f"{_GOOGLE_SCOPE}spreadsheets.readonly",
    f"{_GOOGLE_SCOPE}spreadsheets",
    f"{_GOOGLE_SCOPE}presentations.readonly",
    f"{_GOOGLE_SCOPE}presentations",
    # Calendar
    f"{_GOOGLE_SCOPE}calendar.calendarlist.readonly",
    f"{_GOOGLE_SCOPE}calendar.events.freebusy",
    f"{_GOOGLE_SCOPE}calendar.events.readonly",
    f"{_GOOGLE_SCOPE}calendar.events",
    # Chat
    f"{_GOOGLE_SCOPE}chat.spaces.readonly",
    f"{_GOOGLE_SCOPE}chat.memberships.readonly",
    f"{_GOOGLE_SCOPE}chat.messages.readonly",
    f"{_GOOGLE_SCOPE}chat.users.readstate",
    f"{_GOOGLE_SCOPE}chat.users.spacesettings",
    # Tasks
    f"{_GOOGLE_SCOPE}tasks.readonly",
    f"{_GOOGLE_SCOPE}tasks",
    # People: the Contacts sync (REST) and the People MCP server
    f"{_GOOGLE_SCOPE}contacts.readonly",
    f"{_GOOGLE_SCOPE}directory.readonly",
]

# Microsoft identity platform v2.0 endpoints. ``common`` accepts work or school
# accounts and personal Microsoft accounts (Outlook.com, Hotmail, Live).
MICROSOFT_AUTH_ENDPOINT = (
    "https://login.microsoftonline.com/common/oauth2/v2.0/authorize"
)
MICROSOFT_TOKEN_ENDPOINT = "https://login.microsoftonline.com/common/oauth2/v2.0/token"
# Delegated Microsoft Graph permission to read and change (never send) the
# signed-in user's mail, plus ``offline_access``: without it the token response
# has no refresh token. A token granted before a scope change keeps its old
# grant, so the user must sign in again.
MICROSOFT_MAIL_SCOPES: list[str] = [
    "offline_access",
    "https://graph.microsoft.com/Mail.ReadWrite",
]

OAUTH_PROVIDERS: dict[str, OAuthProvider] = {
    "google": OAuthProvider(
        name="google",
        display_name="Google",
        auth_endpoint="https://accounts.google.com/o/oauth2/v2/auth",
        token_endpoint="https://oauth2.googleapis.com/token",
        scopes=GOOGLE_ALL_SCOPES,
        setup_url="https://console.cloud.google.com/apis/credentials",
        setup_hint=(
            "Create an OAuth client ID of type Web application with the redirect "
            'URI http://127.0.0.1:8789/callback and select "Use this client for '
            'an AI-powered agent". In the same project enable the Gmail, Google '
            "Drive, Google Docs, Google Sheets, Google Slides, Google Calendar, "
            "Google Chat and Google People APIs, and the Gmail, Drive, Docs, "
            "Sheets, Slides, Calendar, Chat and Tasks MCP APIs"
        ),
        extra_auth_params={"access_type": "offline", "prompt": "consent"},
        connector_ids=(
            "gdrive",
            "gcalendar",
            "gcontacts",
            "gmail",
            "google_tasks",
            "gchat",
            "gdocs",
            "gsheets",
            "gslides",
        ),
        credential_files=(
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
        ),
    ),
    "microsoft": OAuthProvider(
        name="microsoft",
        display_name="Microsoft",
        auth_endpoint=MICROSOFT_AUTH_ENDPOINT,
        token_endpoint=MICROSOFT_TOKEN_ENDPOINT,
        scopes=MICROSOFT_MAIL_SCOPES,
        setup_url=(
            "https://portal.azure.com/#view/"
            "Microsoft_AAD_RegisteredApps/ApplicationsListBlade"
        ),
        setup_hint=(
            "Register a Web app for any organizational directory and personal "
            "Microsoft accounts, add the delegated Microsoft Graph permission "
            "Mail.ReadWrite, create a client secret, and add the redirect URI "
            "http://localhost:8789/callback"
        ),
        # Microsoft accepts plain-http redirect URIs only for localhost, and its
        # portal refuses http://127.0.0.1, so the CLI flow registers localhost.
        callback_host="localhost",
        extra_auth_params={"response_mode": "query", "prompt": "select_account"},
        connector_ids=("outlook",),
        credential_files=("outlook.json",),
        # Microsoft recommends PKCE for confidential (client secret) apps too.
        pkce=True,
    ),
    "strava": OAuthProvider(
        name="strava",
        display_name="Strava",
        auth_endpoint="https://www.strava.com/oauth/authorize",
        token_endpoint="https://www.strava.com/oauth/token",
        scopes=["activity:read_all"],
        setup_url="https://www.strava.com/settings/api",
        setup_hint="Create an API Application (callback domain: localhost)",
        connector_ids=("strava",),
        credential_files=("strava.json",),
    ),
    "spotify": OAuthProvider(
        name="spotify",
        display_name="Spotify",
        auth_endpoint="https://accounts.spotify.com/authorize",
        token_endpoint="https://accounts.spotify.com/api/token",
        scopes=["user-read-recently-played"],
        setup_url="https://developer.spotify.com/dashboard",
        setup_hint=("Create an app, add redirect URI: http://127.0.0.1:8888/callback"),
        callback_port=8888,
        token_auth="basic",
        connector_ids=("spotify",),
        credential_files=("spotify.json",),
    ),
}


def get_provider_for_connector(connector_id: str) -> OAuthProvider | None:
    """Return the OAuthProvider that covers *connector_id*, or ``None``."""
    for provider in OAUTH_PROVIDERS.values():
        if connector_id in provider.connector_ids:
            return provider
    return None


def cli_redirect_uri(provider: OAuthProvider) -> str:
    """Return the localhost redirect URI the CLI flow registers for *provider*."""
    return (
        f"http://{provider.callback_host}:{provider.callback_port}"
        f"{provider.callback_path}"
    )


# ---------------------------------------------------------------------------
# Expired credentials
# ---------------------------------------------------------------------------


class ReconnectRequiredError(RuntimeError):
    """The stored credential no longer works and cannot be refreshed.

    The message is shown to the user as written: it says what failed and asks
    them to disconnect the source and connect it again. It never contains a
    token. The Connectors page sync status shows it unchanged instead of the
    generic messages it derives from other errors.
    """

    def __init__(self, display_name: str, problem: str) -> None:
        super().__init__(f"{problem} Disconnect {display_name} and connect it again.")
        self.display_name = display_name


class SetupRequiredError(RuntimeError):
    """The provider refuses the request until the user changes their setup.

    Reconnecting alone does not help: an API is switched off in the user's
    cloud project, for example. The message says what to change and is shown
    to the user as written, like :class:`ReconnectRequiredError`. It never
    contains a token.
    """


def stored_token(path: str, key: str = "access_token") -> str:
    """Return the non-empty string stored under *key* in *path*, else ``""``.

    Never raises: a missing, unreadable or malformed file reads as no token.
    """
    tokens = load_tokens(path)
    if not isinstance(tokens, dict):
        return ""
    value = tokens.get(key)
    return value.strip() if isinstance(value, str) else ""


_refresh_locks: dict[str, threading.Lock] = {}
_refresh_locks_guard = threading.Lock()


def _refresh_lock(path: str) -> threading.Lock:
    with _refresh_locks_guard:
        return _refresh_locks.setdefault(str(Path(path).resolve()), threading.Lock())


def refresh_stored_token(
    credentials_path: str,
    *,
    display_name: str,
    refresh_fn: Callable[[str, str, str], dict[str, Any]],
    rejected_token: str,
) -> str:
    """Exchange the stored refresh token for a new access token and persist it.

    *refresh_fn(client_id, client_secret, refresh_token)* runs the provider's
    ``refresh_token`` grant and returns the token response; it raises
    ``httpx.HTTPStatusError`` on an error status.

    Refreshes of one file are serialized. If another caller already replaced
    *rejected_token* (the token the API refused), its new token is returned
    without a second refresh: providers such as Strava invalidate the old
    refresh token as soon as they issue a new one.

    Raises :class:`ReconnectRequiredError` when no refresh token or client
    credentials are stored, or when the provider refuses the refresh (HTTP 400
    or 401, for example ``invalid_grant``). Server errors and transport errors
    propagate unchanged, since a later sync can succeed.
    """
    with _refresh_lock(credentials_path):
        tokens = load_tokens(credentials_path)
        if not isinstance(tokens, dict):
            tokens = {}
        current = tokens.get("access_token")
        if isinstance(current, str) and current.strip() not in ("", rejected_token):
            return current.strip()

        refresh_token = tokens.get("refresh_token")
        client_id = tokens.get("client_id")
        client_secret = tokens.get("client_secret")
        if not (
            isinstance(refresh_token, str)
            and refresh_token
            and isinstance(client_id, str)
            and client_id
            and isinstance(client_secret, str)
            and client_secret
        ):
            raise ReconnectRequiredError(
                display_name,
                f"The {display_name} access token has expired or was revoked, "
                "and no refresh token is stored to renew it.",
            )

        try:
            response = refresh_fn(client_id, client_secret, refresh_token)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code not in (400, 401):
                raise
            raise ReconnectRequiredError(
                display_name,
                f"{display_name} refused the stored refresh token: it has "
                "expired or was revoked.",
            ) from None

        access_token = require_access_token(response)
        tokens["access_token"] = access_token
        # Strava returns a new refresh token with every refresh and invalidates
        # the old one; Spotify may omit it, and then the stored one stays valid.
        new_refresh = response.get("refresh_token")
        if isinstance(new_refresh, str) and new_refresh.strip():
            tokens["refresh_token"] = new_refresh.strip()
        for key in ("token_type", "expires_in", "expires_at"):
            if key in response:
                tokens[key] = response[key]
        save_tokens(credentials_path, tokens)
        return access_token


def call_with_token_refresh[T](
    api_fn: Callable[[str], T],
    *,
    credentials_path: str,
    display_name: str,
    refresh_fn: Callable[[str, str, str], dict[str, Any]],
) -> T:
    """Call ``api_fn(access_token)``; after a 401, refresh once and call again.

    The access token is read from *credentials_path*. A 401 runs
    :func:`refresh_stored_token`, which persists the new tokens, and retries
    the call exactly once. Every other ``httpx.HTTPStatusError`` (403, 429,
    5xx) propagates unchanged, as does an error from the retried call.

    Raises :class:`ReconnectRequiredError` when no access token is stored or
    the token cannot be refreshed.
    """
    token = stored_token(credentials_path)
    if not token:
        raise ReconnectRequiredError(
            display_name, f"No {display_name} access token is stored."
        )
    try:
        return api_fn(token)
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code != 401:
            raise
    new_token = refresh_stored_token(
        credentials_path,
        display_name=display_name,
        refresh_fn=refresh_fn,
        rejected_token=token,
    )
    return api_fn(new_token)


# ---------------------------------------------------------------------------
# Credential helpers
# ---------------------------------------------------------------------------


def get_client_credentials(
    provider: OAuthProvider,
) -> tuple[str, str] | None:
    """Load stored client_id and client_secret for *provider*.

    Checks credential files in ``~/.alp/connectors/`` and falls
    back to environment variables ``ALP_{NAME}_CLIENT_ID`` and
    ``ALP_{NAME}_CLIENT_SECRET``.
    """
    # Check credential files
    for filename in provider.credential_files:
        path = _CONNECTORS_DIR / filename
        tokens = load_tokens(str(path))
        if tokens and tokens.get("client_id") and tokens.get("client_secret"):
            return tokens["client_id"], tokens["client_secret"]

    # Check environment variables
    prefix = f"ALP_{provider.name.upper()}"
    env_id = os.environ.get(f"{prefix}_CLIENT_ID", "")
    env_secret = os.environ.get(f"{prefix}_CLIENT_SECRET", "")
    if env_id and env_secret:
        return env_id, env_secret

    return None


def save_client_credentials(
    provider: OAuthProvider,
    client_id: str,
    client_secret: str,
) -> None:
    """Persist client credentials so the user never has to enter them again."""
    for filename in provider.credential_files:
        path = _CONNECTORS_DIR / filename
        existing = load_tokens(str(path)) or {}
        existing["client_id"] = client_id
        existing["client_secret"] = client_secret
        save_tokens(str(path), existing)


# ---------------------------------------------------------------------------
# Google consent URL (the connectors' auth_url())
# ---------------------------------------------------------------------------

_GOOGLE_AUTH_ENDPOINT = "https://accounts.google.com/o/oauth2/v2/auth"
# The loopback redirect of the CLI flow (``alp connect``), which also listens
# on it. A Google consent URL built here and the exchange of its code in
# :func:`exchange_code_and_save` must name the same URI, or the token
# endpoint refuses the code with ``redirect_uri_mismatch``.
_GOOGLE_REDIRECT_URI = cli_redirect_uri(OAUTH_PROVIDERS["google"])
_DEFAULT_SCOPES: list[str] = ["openid", "email", "profile"]


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def build_google_auth_url(
    client_id: str,
    redirect_uri: str = _GOOGLE_REDIRECT_URI,
    scopes: list[str] | None = None,
) -> str:
    """Build a Google OAuth2 consent URL.

    Parameters
    ----------
    client_id:
        The OAuth 2.0 client ID from the Google Cloud Console.
    redirect_uri:
        Where Google should redirect after consent. Defaults to the CLI
        callback, ``http://127.0.0.1:8789/callback``.
    scopes:
        List of OAuth scopes to request.  Defaults to
        ``["openid", "email", "profile"]``.

    Returns
    -------
    str
        Full consent URL including query string.
    """
    if scopes is None:
        scopes = _DEFAULT_SCOPES

    params = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": " ".join(scopes),
        "access_type": "offline",
        "prompt": "consent",
    }
    return f"{_GOOGLE_AUTH_ENDPOINT}?{urlencode(params)}"


def load_tokens(path: str) -> dict[str, Any] | None:
    """Load OAuth tokens from a JSON file.

    Returns ``None`` if the file is missing, unreadable, or contains
    invalid JSON.
    """
    p = Path(path)
    if not p.exists():
        return None
    try:
        raw = p.read_text(encoding="utf-8")
        return json.loads(raw)
    except (OSError, json.JSONDecodeError):
        return None


def save_tokens(path: str, tokens: dict[str, Any]) -> None:
    """Persist *tokens* to *path* as JSON with owner-only (0o600) permissions.

    Creates parent directories as needed.
    """
    from alp.security.file_utils import secure_write_json

    secure_write_json(Path(path), tokens)


def require_access_token(tokens: Any) -> str:
    """Return a non-empty OAuth access token or reject the response.

    Client registration credentials and error-shaped token responses are not
    authenticated sessions.  Centralizing this check keeps every OAuth entry
    point from persisting a false-success credential file.
    """
    if not isinstance(tokens, dict):
        raise RuntimeError("OAuth token response was not a JSON object")
    access_token = tokens.get("access_token")
    if not isinstance(access_token, str) or not access_token.strip():
        raise RuntimeError("OAuth token response did not include an access_token")
    return access_token.strip()


def delete_tokens(path: str) -> None:
    """Delete the credentials file at *path* if it exists."""
    p = Path(path)
    if p.exists():
        p.unlink()


# ---------------------------------------------------------------------------
# CLI sign-in: loopback callback
# ---------------------------------------------------------------------------

# How long `alp connect` waits for the browser to come back.
_CALLBACK_TIMEOUT_SECONDS = 300.0
# How long one connection to the callback server may take to send its request,
# so a client that connects and stays silent cannot hold the wait past its end.
_CALLBACK_REQUEST_TIMEOUT_SECONDS = 10.0

_CALLBACK_PAGE = (
    "<html><body style='font-family:system-ui;text-align:center;padding:60px'>"
    "<h2 style='color:{color}'>{title}</h2><p>{text}</p></body></html>"
)


def _state_matches(presented: str, expected: str) -> bool:
    """Constant-time comparison of two ``state`` values."""
    return hmac.compare_digest(
        presented.encode("utf-8", "surrogateescape"),
        expected.encode("utf-8", "surrogateescape"),
    )


def _wait_for_callback_code(
    *,
    state: str,
    host: str = "127.0.0.1",
    port: int = 8789,
    path: str = "/callback",
    timeout: float = _CALLBACK_TIMEOUT_SECONDS,
) -> str:
    """Listen on *host*:*port* until the provider redirects back with a code.

    Only a ``GET`` of exactly *path* whose ``state`` equals *state* counts.
    Any other request (another path, a missing or wrong ``state``) gets a
    400 and is ignored: it neither records a code nor ends the wait, so a
    page that fires requests at the loopback port cannot plant its own
    authorization code or abort the sign-in. A matching request with
    ``error=`` ends the wait with that error.

    Raises :class:`RuntimeError` when the user denies access or when no
    matching request arrives within *timeout* seconds.
    """
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from urllib.parse import parse_qs, urlparse

    outcome: dict[str, str] = {}

    class _Handler(BaseHTTPRequestHandler):
        timeout = _CALLBACK_REQUEST_TIMEOUT_SECONDS

        def do_GET(self) -> None:  # noqa: N802
            url = urlparse(self.path)
            params = parse_qs(url.query)
            presented = params.get("state", [""])[0]
            if url.path != path or not _state_matches(presented, state):
                self._reply(400, "#ef4444", "Not a sign-in response", "")
                return
            if "error" in params:
                outcome["error"] = params["error"][0]
                self._reply(
                    400,
                    "#ef4444",
                    "Authorization Failed",
                    "Please close this tab and try again.",
                )
            elif params.get("code", [""])[0]:
                outcome["code"] = params["code"][0]
                self._reply(
                    200,
                    "#22c55e",
                    "Connected!",
                    "You can close this tab and return to ALP.",
                )
            else:
                self._reply(400, "#ef4444", "Not a sign-in response", "")

        def _reply(self, status: int, color: str, title: str, text: str) -> None:
            body = _CALLBACK_PAGE.format(color=color, title=title, text=text)
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body.encode("utf-8"))

        def log_message(self, *_args: Any) -> None:
            pass

    try:
        server = HTTPServer((host, port), _Handler)
    except OSError as exc:
        raise RuntimeError(
            f"Cannot listen on {host}:{port} for the sign-in callback: {exc}"
        ) from exc

    deadline = time.monotonic() + timeout
    with server:
        while not outcome:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RuntimeError(
                    f"Timed out after {timeout:g} seconds waiting for the "
                    "sign-in callback"
                )
            # handle_request() returns after this long with no connection.
            server.timeout = remaining
            server.handle_request()

    if "error" in outcome:
        raise RuntimeError(f"OAuth authorization denied: {outcome['error']}")
    return outcome["code"]


def pkce_challenge(verifier: str) -> str:
    """The S256 code challenge for *verifier*: BASE64URL(SHA256(verifier)).

    RFC 7636 section 4.2; the base64url encoding has no ``=`` padding.
    """
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def pkce_pair() -> tuple[str, str]:
    """A fresh PKCE code verifier and its S256 code challenge.

    The verifier is 86 characters of ``[A-Za-z0-9_-]`` (64 random bytes),
    inside RFC 7636's 43 to 128 unreserved characters.
    """
    verifier = secrets.token_urlsafe(64)
    return verifier, pkce_challenge(verifier)


def consent_url(
    provider: OAuthProvider,
    client_id: str,
    redirect_uri: str,
    *,
    state: str = "",
    code_challenge: str = "",
) -> str:
    """The provider's consent URL for an authorization-code sign-in.

    *code_challenge* comes from :func:`pkce_pair`; the caller keeps the
    verifier for the code exchange.
    """
    params: dict[str, str] = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": " ".join(provider.scopes),
        **provider.extra_auth_params,
    }
    if state:
        params["state"] = state
    if code_challenge:
        params["code_challenge"] = code_challenge
        params["code_challenge_method"] = "S256"
    return f"{provider.auth_endpoint}?{urlencode(params)}"


def _exchange_token(
    provider: OAuthProvider,
    code: str,
    client_id: str,
    client_secret: str,
    redirect_uri: str,
    *,
    code_verifier: str = "",
) -> dict[str, Any]:
    """Exchange an authorization *code* for tokens using *provider* config.

    *code_verifier* is the PKCE verifier of the sign-in that produced *code*;
    the token endpoint refuses the code without it.
    """
    import httpx

    data: dict[str, str] = {
        "code": code,
        "redirect_uri": redirect_uri,
        "grant_type": "authorization_code",
    }
    if code_verifier:
        data["code_verifier"] = code_verifier
    headers: dict[str, str] = {}

    if provider.token_auth == "basic":
        creds = base64.b64encode(f"{client_id}:{client_secret}".encode()).decode()
        headers["Authorization"] = f"Basic {creds}"
    else:
        data["client_id"] = client_id
        data["client_secret"] = client_secret

    resp = httpx.post(provider.token_endpoint, data=data, headers=headers, timeout=30.0)
    resp.raise_for_status()
    tokens = resp.json()
    require_access_token(tokens)
    return tokens


def run_connector_oauth(
    connector_id: str,
    client_id: str = "",
    client_secret: str = "",
) -> dict[str, Any]:
    """Run a complete OAuth flow for *connector_id*.

    1. Look up the ``OAuthProvider``
    2. Resolve client credentials (arg → stored → env)
    3. Build the auth URL with a fresh ``state`` and open the user's browser
    4. Start the localhost callback server and wait for the code that comes
       back with that ``state`` (:func:`_wait_for_callback_code`)
    5. Exchange the code for tokens
    6. Save tokens to all relevant credential files

    Returns the raw token response dict.
    """

    provider = get_provider_for_connector(connector_id)
    if provider is None:
        raise ValueError(f"No OAuth provider configured for '{connector_id}'")

    # Resolve credentials
    if not (client_id and client_secret):
        creds = get_client_credentials(provider)
        if creds:
            client_id, client_secret = creds
    if not (client_id and client_secret):
        raise RuntimeError(
            f"No client credentials for {provider.display_name}. "
            f"Set them up at: {provider.setup_url}"
        )

    redirect_uri = cli_redirect_uri(provider)
    code_verifier, code_challenge = pkce_pair() if provider.pkce else ("", "")
    # Ties the callback to this sign-in: the loopback server ignores any
    # request that does not carry it back.
    state = secrets.token_urlsafe(32)
    auth_url = consent_url(
        provider,
        client_id,
        redirect_uri,
        state=state,
        code_challenge=code_challenge,
    )

    # Open browser and wait for callback
    open_browser(auth_url)
    code = _wait_for_callback_code(
        state=state,
        host=provider.callback_host,
        port=provider.callback_port,
        path=provider.callback_path,
    )

    tokens = _exchange_token(
        provider,
        code,
        client_id,
        client_secret,
        redirect_uri,
        code_verifier=code_verifier,
    )
    save_provider_tokens(provider, tokens, client_id, client_secret)
    return tokens


def save_provider_tokens(
    provider: OAuthProvider,
    tokens: dict[str, Any],
    client_id: str,
    client_secret: str,
    *,
    extra_paths: tuple[str, ...] = (),
) -> None:
    """Persist a token response to every credential file of *provider*.

    The client credentials are stored next to the tokens because refreshing
    needs them. *extra_paths* adds files outside the provider's list, such as
    a connector built with a custom credentials path.
    """
    payload = {
        "access_token": require_access_token(tokens),
        "refresh_token": tokens.get("refresh_token", ""),
        "token_type": tokens.get("token_type", "Bearer"),
        "expires_in": tokens.get("expires_in", 3600),
        "client_id": client_id,
        "client_secret": client_secret,
    }
    paths = [str(_CONNECTORS_DIR / filename) for filename in provider.credential_files]
    for path in extra_paths:
        if path not in paths:
            paths.append(path)
    for path in paths:
        save_tokens(path, payload)


def pkce_sign_in_hint(provider: OAuthProvider, connector_id: str) -> str:
    """Why a pasted authorization code is refused for a PKCE provider."""
    return (
        f"{provider.display_name} sign-in uses PKCE, so a pasted authorization "
        "code cannot be redeemed. Sign in from the Connectors page or run "
        f"`alp connect {connector_id}`."
    )


def exchange_code_and_save(
    connector_id: str,
    code: str,
    *,
    extra_paths: tuple[str, ...] = (),
) -> dict[str, Any]:
    """Exchange an authorization *code* for *connector_id* and save the tokens.

    The code must come from a consent page opened with the CLI redirect URI
    (:func:`cli_redirect_uri`), because the token endpoint checks that the
    redirect URI matches. The Connectors page flow exchanges its own codes in
    ``/v1/connectors/oauth/{provider}/callback`` and does not come through
    here.

    A PKCE provider is refused: only the flow that opened the consent page
    holds the verifier its code needs.
    """
    provider = get_provider_for_connector(connector_id)
    if provider is None:
        raise ValueError(f"No OAuth provider configured for '{connector_id}'")
    if provider.pkce:
        raise ValueError(pkce_sign_in_hint(provider, connector_id))
    code = code.strip()
    if not code:
        raise ValueError("An authorization code is required")
    creds = get_client_credentials(provider)
    if not creds:
        raise RuntimeError(
            f"{provider.display_name} client credentials are not configured. "
            f"Create them at {provider.setup_url}"
        )
    client_id, client_secret = creds
    tokens = _exchange_token(
        provider, code, client_id, client_secret, cli_redirect_uri(provider)
    )
    save_provider_tokens(
        provider, tokens, client_id, client_secret, extra_paths=extra_paths
    )
    return tokens

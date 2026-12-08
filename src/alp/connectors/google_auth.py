"""OAuth helpers shared by the Google connectors.

One Google consent covers Gmail, Google Drive, Docs, Sheets, Slides,
Calendar, Chat, Contacts and Tasks: the token payload is written to
``google.json`` and to a copy per connector under ``<config dir>/connectors/``
(see ``OAUTH_PROVIDERS["google"]``). Each connector reads only its own copy,
so disconnecting one deletes its file and it stays disconnected; the shared
``google.json`` keeps the OAuth client for the next sign-in. This module
holds what every Google connector does the same way with that payload:

- :func:`google_connected`: the cheap, local ``is_connected()`` check.
- :func:`google_auth_url`: the consent URL for ``GOOGLE_ALL_SCOPES``.
- :func:`exchange_google_code`: ``handle_callback`` for a CLI-redirect code.
- :func:`refresh_google_token`: the ``refresh_token`` grant, used as the
  ``refresh_fn`` of :func:`alp.connectors.oauth.refresh_stored_token` and
  :func:`alp.connectors.oauth.call_with_token_refresh`. A refresh Google
  refuses raises :class:`~alp.connectors.oauth.ReconnectRequiredError`.
"""

from __future__ import annotations

from typing import Any

import httpx

from alp.connectors.oauth import (
    GOOGLE_ALL_SCOPES,
    build_google_auth_url,
    exchange_code_and_save,
    load_tokens,
    stored_token,
)

_GOOGLE_TOKEN_ENDPOINT = "https://oauth2.googleapis.com/token"
_GOOGLE_CREDENTIALS_CONSOLE = "https://console.cloud.google.com/apis/credentials"


def google_connected(credentials_path: str) -> bool:
    """Whether *credentials_path* holds an access token (no network call).

    A file with only ``client_id`` and ``client_secret`` is not a sign-in.
    """
    return bool(stored_token(credentials_path))


def google_auth_url(credentials_path: str) -> str:
    """Return the Google consent URL for every Google connector's scopes.

    Without a stored client ID there is nothing to sign in with yet, so the
    Google Cloud credentials page is returned instead.
    """
    tokens = load_tokens(credentials_path)
    client_id = tokens.get("client_id") if isinstance(tokens, dict) else None
    if not isinstance(client_id, str) or not client_id.strip():
        return _GOOGLE_CREDENTIALS_CONSOLE
    return build_google_auth_url(client_id=client_id.strip(), scopes=GOOGLE_ALL_SCOPES)


def exchange_google_code(connector_id: str, code: str, credentials_path: str) -> None:
    """``handle_callback`` for the Google connectors: exchange a CLI-redirect code.

    The tokens go to every Google credential file and *credentials_path*, like
    the other Google OAuth flows; the Connectors page flow exchanges its codes in
    ``/v1/connectors/oauth/google/callback`` instead. A
    ``client_id:client_secret`` pair is not a code: the connectors router
    handles a pair whose client ID ends in ``.apps.googleusercontent.com``
    before it gets here, so any other pair is rejected without a network call.
    """
    code = code.strip()
    if ":" in code:
        raise ValueError(
            "Expected a Google authorization code. To sign in with your own "
            "OAuth client, enter its Client ID (ending in "
            ".apps.googleusercontent.com) and Client Secret."
        )
    exchange_code_and_save(connector_id, code, extra_paths=(credentials_path,))


def refresh_google_token(
    client_id: str, client_secret: str, refresh_token: str
) -> dict[str, Any]:
    """Run Google's ``refresh_token`` grant and return the token response.

    Raises ``httpx.HTTPStatusError`` on an error status; Google answers 400
    ``invalid_grant`` for a refresh token that expired or was revoked.
    """
    response = httpx.post(
        _GOOGLE_TOKEN_ENDPOINT,
        data={
            "client_id": client_id,
            "client_secret": client_secret,
            "refresh_token": refresh_token,
            "grant_type": "refresh_token",
        },
        timeout=30.0,
    )
    response.raise_for_status()
    return response.json()


__all__ = [
    "exchange_google_code",
    "google_auth_url",
    "google_connected",
    "refresh_google_token",
]

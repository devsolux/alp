"""Slack connector — bulk channel message sync via the Slack Web API.

Uses a Slack **user** OAuth token (``xoxp-...``) stored locally so the
sync sees everything the user can see — including their 1:1 DMs and
multi-person DMs with other humans. A bot token (``xoxb-``) cannot see
user-to-user DMs (Slack platform constraint), so this connector
explicitly rejects bot tokens with a clear error at connect time.

All network calls are isolated in module-level functions
(``_slack_api_*``) to make them trivially mockable in tests.
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Iterator, Mapping
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import httpx

from alp.connectors._stubs import BaseConnector, Document, SyncStatus, to_utc
from alp.connectors.agent_tools import (
    ConnectorTool,
    ConnectorToolError,
    bounded_int,
    optional_str,
    require_str,
)
from alp.connectors.oauth import (
    ReconnectRequiredError,
    delete_tokens,
    save_tokens,
    stored_token,
)
from alp.core.config import DEFAULT_CONFIG_DIR
from alp.core.registry import ConnectorRegistry

if TYPE_CHECKING:
    from alp.tools._stubs import BaseTool

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_SLACK_API_BASE = "https://slack.com/api"
# Where the user creates the Slack app and copies its User OAuth Token.
_SLACK_APPS_URL = "https://api.slack.com/apps"
# The User Token Scopes the Slack app needs (the token is a user token,
# ``xoxp-``). The Connectors page steps list the same scopes.
_SLACK_USER_SCOPES = (
    "channels:read,channels:history,groups:read,groups:history,"
    "im:read,im:history,mpim:read,mpim:history,users:read"
)
_DEFAULT_CREDENTIALS_PATH = str(DEFAULT_CONFIG_DIR / "connectors" / "slack.json")
_ALL_CONVERSATION_TYPES = ("public_channel", "private_channel", "mpim", "im")
# Longest wait honored from a 429's Retry-After header.
_MAX_RETRY_WAIT = 30.0

# ``error`` codes Slack answers (HTTP 200, ``ok: false``) for a token that no
# longer works; only a new token helps.
_SLACK_AUTH_ERRORS = frozenset(
    {"invalid_auth", "not_authed", "token_revoked", "token_expired", "account_inactive"}
)
# ``conversations.history`` errors that concern one conversation only: the
# sync skips that conversation and goes on.
_SKIPPABLE_HISTORY_ERRORS = frozenset({"channel_not_found", "not_in_channel"})

# ---------------------------------------------------------------------------
# Module-level API functions (easy to patch in tests)
# ---------------------------------------------------------------------------


def _slack_api_conversations_list(
    token: str,
    *,
    cursor: str = "",
    types: str = ",".join(_ALL_CONVERSATION_TYPES),
    limit: int | None = None,
) -> dict[str, Any]:
    """Call the Slack ``conversations.list`` endpoint.

    The default *types* cover every conversation type the user can see —
    public and private channels, multi-person DMs and 1:1 DMs — so a
    "connect and sync" flow indexes everything without the user picking
    channels.
    """
    params: dict[str, str] = {"types": types, "exclude_archived": "true"}
    if cursor:
        params["cursor"] = cursor
    if limit is not None:
        params["limit"] = str(limit)
    return _slack_api_with_retry("conversations.list", token, params)


def _slack_api_conversations_history(
    token: str,
    channel_id: str,
    *,
    cursor: str = "",
    oldest: str = "",
    latest: str = "",
    limit: int | None = None,
) -> dict[str, Any]:
    """Call the Slack ``conversations.history`` endpoint.

    *oldest* and *latest* are Slack timestamps (Unix seconds as a string):
    only messages after *oldest* and before *latest* are returned.
    """
    params: dict[str, str] = {"channel": channel_id}
    if cursor:
        params["cursor"] = cursor
    if oldest:
        params["oldest"] = oldest
    if latest:
        params["latest"] = latest
    if limit is not None:
        params["limit"] = str(limit)
    return _slack_api_with_retry("conversations.history", token, params)


def _slack_api_conversations_replies(
    token: str,
    channel_id: str,
    thread_ts: str,
    *,
    cursor: str = "",
    limit: int | None = None,
) -> dict[str, Any]:
    """Call ``conversations.replies``: a thread's parent message and replies."""
    params: dict[str, str] = {"channel": channel_id, "ts": thread_ts}
    if cursor:
        params["cursor"] = cursor
    if limit is not None:
        params["limit"] = str(limit)
    return _slack_api_with_retry("conversations.replies", token, params)


def _slack_api_users_list(token: str, *, cursor: str = "") -> dict[str, Any]:
    """Call the Slack ``users.list`` endpoint (one page of ``members``)."""
    params: dict[str, str] = {}
    if cursor:
        params["cursor"] = cursor
    return _slack_api_with_retry("users.list", token, params)


def _slack_api_users_info(token: str, user_id: str) -> dict[str, Any]:
    """Call ``users.info`` for one user (scope ``users:read``)."""
    return _slack_api_with_retry("users.info", token, {"user": user_id})


def _slack_api_auth_test(token: str) -> dict[str, Any]:
    """Call the Slack ``auth.test`` endpoint.

    Returns workspace context (``team_id``, ``team``, ``url``) used to
    construct message permalinks — the workspace subdomain isn't carried
    by any other endpoint we already call.
    """
    return _slack_api_with_retry("auth.test", token)


def _retry_after_seconds(resp: httpx.Response) -> float:
    """The wait a 429 asks for, between 1 second and ``_MAX_RETRY_WAIT``."""
    try:
        wait = float(resp.headers.get("Retry-After", "5"))
    except ValueError:
        wait = 5.0
    return max(1.0, min(_MAX_RETRY_WAIT, wait))


def _slack_api_with_retry(
    method: str,
    token: str,
    params: dict[str, str] | None = None,
    max_retries: int = 3,
) -> dict[str, Any]:
    """Call a Slack API method, retrying on rate limits.

    Honors ``Retry-After`` on HTTP 429 (at most ``_MAX_RETRY_WAIT`` seconds)
    and retries an ``ok: false`` ``ratelimited`` answer. The last 429 raises
    :class:`httpx.HTTPStatusError`; the last ``ratelimited`` answer is
    returned for :func:`_slack_ok` to raise.
    """
    for attempt in range(max_retries + 1):
        resp = httpx.get(
            f"{_SLACK_API_BASE}/{method}",
            headers={"Authorization": f"Bearer {token}"},
            params=params or {},
            timeout=30.0,
        )
        if resp.status_code == 429 and attempt < max_retries:
            time.sleep(_retry_after_seconds(resp))
            continue
        resp.raise_for_status()
        data = resp.json()
        if not isinstance(data, dict):
            raise RuntimeError(
                f"Slack {method} returned a response that is not an object"
            )
        if data.get("error") == "ratelimited" and attempt < max_retries:
            time.sleep(5)
            continue
        return data
    raise AssertionError("unreachable")  # pragma: no cover


# ---------------------------------------------------------------------------
# Helper functions
# ---------------------------------------------------------------------------


class SlackTokenError(ValueError):
    """Raised when the stored Slack token isn't a usable user token.

    Surfaced via :class:`SyncStatus.error` so the UI can render the actual
    reason (e.g. ``xoxb-`` bot token rejected) instead of an empty sync.
    """


class SlackAPIError(RuntimeError):
    """Slack answered ``ok: false`` with an error code other than an auth error."""

    def __init__(self, method: str, error: str, needed: str = "") -> None:
        if error == "ratelimited":
            message = f"Slack is rate limiting {method} (HTTP 429). Try again later."
        elif error == "missing_scope":
            message = (
                f"Slack {method} needs the {needed or 'a missing'} scope. Add it "
                "to the Slack app's User Token Scopes (ALP needs "
                f"{_SLACK_USER_SCOPES.replace(',', ', ')}), reinstall the app "
                "and connect Slack again with the new User OAuth Token."
            )
        else:
            message = f"Slack {method} failed: {error}."
        super().__init__(message)
        self.method = method
        self.error = error
        self.needed = needed


def _slack_ok(method: str, resp: Mapping[str, Any]) -> Mapping[str, Any]:
    """Return *resp* when Slack answered ``ok: true``; raise otherwise.

    An auth error raises :class:`ReconnectRequiredError`: a user token cannot
    be refreshed. Any other error raises :class:`SlackAPIError`.
    """
    if resp.get("ok") is True:
        return resp
    error = str(resp.get("error") or "unknown_error")
    if error in _SLACK_AUTH_ERRORS:
        raise ReconnectRequiredError(
            "Slack", f"Slack refused the stored User OAuth Token ({error})."
        )
    raise SlackAPIError(method, error, str(resp.get("needed") or ""))


_USER_TOKEN_PREFIX = "xoxp-"
_BOT_TOKEN_PREFIX = "xoxb-"


def _validate_user_token(token: str) -> None:
    """Raise :class:`SlackTokenError` unless *token* looks like a user token.

    Slack user tokens start with ``xoxp-``. We refuse ``xoxb-`` bot tokens
    explicitly because a bot can only see DMs *to/from itself* — paste a
    bot token and your sync silently misses every human-to-human DM. The
    error message tells the user exactly which token type to provide and
    where to find it.
    """
    if not token:
        raise SlackTokenError("Slack token is empty.")
    if token.startswith(_BOT_TOKEN_PREFIX):
        raise SlackTokenError(
            "Bot tokens (xoxb-) can't read DMs. Use a User OAuth Token (xoxp-) instead."
        )
    if not token.startswith(_USER_TOKEN_PREFIX):
        raise SlackTokenError(
            "Invalid token format. Expected a Slack User OAuth Token "
            "starting with xoxp-"
        )


def _build_user_map(members: list[dict[str, Any]]) -> dict[str, dict[str, str]]:
    """Build a user_id → {name, email} map from a ``users.list`` members list."""
    user_map: dict[str, dict[str, str]] = {}
    for member in members:
        uid = member.get("id", "")
        if not uid:
            continue
        profile = member.get("profile", {})
        user_map[uid] = {
            "name": member.get("real_name", uid),
            "email": profile.get("email", ""),
        }
    return user_map


def _ts_to_datetime(ts: str) -> datetime:
    """Convert a Slack timestamp string (e.g. '1710500000.000100') to aware UTC."""
    try:
        return datetime.fromtimestamp(float(ts), tz=UTC)
    except (TypeError, ValueError, OverflowError, OSError):
        return datetime.now(UTC)


def _slack_ts(value: datetime) -> str:
    """A datetime (naive = local time) as a Slack timestamp string."""
    return f"{to_utc(value).timestamp():.6f}"


def _team_domain_from_auth(auth_resp: Mapping[str, Any]) -> str:
    """Derive the workspace subdomain ('acme' from 'https://acme.slack.com/').

    Falls back to the ``team_id`` when the workspace ``url`` is missing:
    the permalinks then lose the workspace, but doc_ids stay non-empty.
    """
    workspace_url: str = (auth_resp.get("url") or "").rstrip("/")
    if workspace_url:
        host = workspace_url.split("//", 1)[-1].split("/", 1)[0]
        suffix = ".slack.com"
        if host.endswith(suffix):
            return host[: -len(suffix)]
    return auth_resp.get("team_id", "") or ""


def _slack_archive_url(team_domain: str, channel_id: str, ts: str) -> str:
    """Build a Slack message permalink for ``team_domain``/``channel``/``ts``.

    With a workspace subdomain the link resolves directly; without one we
    fall back to ``slack.com/archives/...`` which Slack redirects only for
    logged-in members of that workspace.
    """
    ts_clean = ts.replace(".", "")
    if team_domain:
        return f"https://{team_domain}.slack.com/archives/{channel_id}/p{ts_clean}"
    return f"https://slack.com/archives/{channel_id}/p{ts_clean}"


def _channel_type(channel: Mapping[str, Any]) -> str:
    if channel.get("is_im"):
        return "im"
    if channel.get("is_mpim"):
        return "mpim"
    if channel.get("is_private"):
        return "private_channel"
    return "public_channel"


# ---------------------------------------------------------------------------
# Agent tool helpers
# ---------------------------------------------------------------------------

_SLACK_ID_RE = re.compile(r"^[A-Za-z0-9]{1,40}$")
_SLACK_TS_RE = re.compile(r"^\d{1,12}\.\d{1,8}$")


def _id_arg(params: Mapping[str, Any], key: str) -> str:
    value = require_str(params, key, max_len=40)
    if not _SLACK_ID_RE.match(value):
        raise ConnectorToolError(f"'{key}' must be a Slack ID such as C0123ABCD.")
    return value


def _ts_arg(params: Mapping[str, Any], key: str) -> str:
    value = require_str(params, key, max_len=24)
    if not _SLACK_TS_RE.match(value):
        raise ConnectorToolError(
            f"'{key}' must be a Slack message timestamp such as 1710500000.000100."
        )
    return value


def _time_arg(params: Mapping[str, Any], key: str) -> str:
    """An optional ISO 8601 argument as a Slack timestamp, ``""`` when absent."""
    raw = optional_str(params, key, max_len=64)
    if not raw:
        return ""
    try:
        return _slack_ts(datetime.fromisoformat(raw))
    except ValueError:
        raise ConnectorToolError(
            f"'{key}' must be an ISO 8601 time such as 2026-12-01T09:00:00Z."
        ) from None


def _message_summary(msg: Mapping[str, Any]) -> dict[str, Any]:
    ts = str(msg.get("ts") or "")
    summary: dict[str, Any] = {
        "ts": ts,
        "time": _ts_to_datetime(ts).isoformat() if ts else None,
        "user": msg.get("user") or msg.get("bot_id") or "",
        "text": msg.get("text") or "",
    }
    for key in ("thread_ts", "reply_count", "subtype"):
        if msg.get(key):
            summary[key] = msg[key]
    return summary


def _next_cursor(resp: Mapping[str, Any]) -> str | None:
    meta = resp.get("response_metadata")
    cursor = meta.get("next_cursor") if isinstance(meta, Mapping) else None
    return cursor if isinstance(cursor, str) and cursor else None


# ---------------------------------------------------------------------------
# SlackConnector
# ---------------------------------------------------------------------------


@ConnectorRegistry.register("slack")
class SlackConnector(BaseConnector):
    """Connector that syncs channel message history from Slack via the Web API.

    Authentication is a pasted Slack User OAuth Token, stored locally in a
    JSON credentials file.

    Parameters
    ----------
    credentials_path:
        Path to the JSON file where the token is stored.  Defaults to
        ``<config dir>/connectors/slack.json``.
    """

    connector_id = "slack"
    display_name = "Slack"
    auth_type = "oauth"

    def __init__(self, credentials_path: str = "") -> None:
        self._credentials_path = credentials_path or _DEFAULT_CREDENTIALS_PATH
        self._items_synced: int = 0
        self._items_total: int = 0
        self._last_sync: datetime | None = None
        self._last_cursor: str | None = None
        # Surfaced via sync_status().error so the UI can render the actual
        # failure reason (typically a bot-token-rejection).
        self._last_error: str | None = None

    # ------------------------------------------------------------------
    # BaseConnector interface
    # ------------------------------------------------------------------

    def is_connected(self) -> bool:
        """Return ``True`` if the credentials file holds a token."""
        return bool(stored_token(self._credentials_path, "token"))

    def disconnect(self) -> None:
        """Delete the stored credentials file."""
        delete_tokens(self._credentials_path)

    def auth_url(self) -> str:
        """Return the page where the user creates the Slack app.

        Slack has no OAuth provider in ALP: the user installs their own app
        with the User Token Scopes in ``_SLACK_USER_SCOPES`` and pastes its
        User OAuth Token (``xoxp-``), which :meth:`handle_callback` checks.
        """
        return _SLACK_APPS_URL

    def handle_callback(self, code: str) -> None:
        """Validate and persist a supplied User OAuth Token.

        The connector ``/connect`` endpoint funnels manually-pasted tokens
        through this method (the parameter is named ``code`` for OAuth-flow
        compatibility). The token is checked two ways before it is allowed
        to touch disk, so an invalid credential never overwrites a working
        one:

        1. **Shape** — must start with ``xoxp-`` (``xoxb-`` bot tokens and
           any other prefix are rejected via :func:`_validate_user_token`).
        2. **Liveness** — a live ``auth.test`` call must return ``ok`` so an
           expired or revoked token is caught at connect time.
        """
        _validate_user_token(code)

        # Verify the token actually works against Slack before persisting.
        try:
            auth_resp = _slack_api_auth_test(code)
        except Exception as exc:  # noqa: BLE001 — surface as a token error
            raise SlackTokenError(
                f"Could not verify the Slack token (auth.test failed: {exc})."
            ) from exc
        if not auth_resp.get("ok", False):
            err = str(auth_resp.get("error", "auth_failed"))
            raise SlackTokenError(
                f"Slack rejected the token (auth.test: {err}). "
                "Check that it is a current User OAuth Token."
            )

        save_tokens(self._credentials_path, {"token": code})
        self._last_error = None

    def _token(self) -> str:
        """The stored user token; raises when there is none or it is a bot's."""
        token = stored_token(self._credentials_path, "token")
        if not token:
            raise ReconnectRequiredError(
                self.display_name, "No Slack User OAuth Token is stored."
            )
        try:
            _validate_user_token(token)
        except SlackTokenError as exc:
            # The messages are fixed strings that never quote the token.
            raise ReconnectRequiredError(self.display_name, str(exc)) from None
        return token

    def _list_users(self, token: str) -> dict[str, dict[str, str]]:
        """Every workspace member, following ``users.list`` pagination."""
        members: list[dict[str, Any]] = []
        cursor = ""
        seen: set[str] = set()
        while True:
            resp = _slack_ok("users.list", _slack_api_users_list(token, cursor=cursor))
            members.extend(resp.get("members") or [])
            cursor = _next_cursor(resp) or ""
            if not cursor or cursor in seen:
                break
            seen.add(cursor)
        return _build_user_map(members)

    def _list_conversations(self, token: str) -> list[dict[str, Any]]:
        """Every conversation the user can see, following pagination."""
        channels: list[dict[str, Any]] = []
        cursor = ""
        seen: set[str] = set()
        while True:
            resp = _slack_ok(
                "conversations.list",
                _slack_api_conversations_list(token, cursor=cursor),
            )
            channels.extend(resp.get("channels") or [])
            cursor = _next_cursor(resp) or ""
            if not cursor or cursor in seen:
                break
            seen.add(cursor)
        return channels

    def sync(
        self,
        *,
        since: datetime | None = None,
        cursor: str | None = None,  # noqa: ARG002 — every run lists from the start
    ) -> Iterator[Document]:
        """Yield :class:`Document` objects for every accessible Slack message.

        With a user OAuth token (``xoxp-``) the listing returned by
        ``conversations.list`` already reflects what the user can see —
        no ``conversations.join`` step, no membership filtering. We
        enumerate every conversation first (so the per-type count can
        be logged up front), then stream history for each one.

        Raises :class:`ReconnectRequiredError` for a missing, bot or refused
        token and :class:`SlackAPIError` or :class:`httpx.HTTPStatusError`
        for other failures. A conversation Slack reports as not found or
        not joined is skipped. A conversation that needs a scope the token
        lacks is skipped too, and the run raises once every other
        conversation has been yielded.

        Parameters
        ----------
        since:
            Only messages posted after this time (naive values are local
            time), passed to ``conversations.history`` as ``oldest``.
        cursor:
            Not used: a run always walks every conversation.
        """
        try:
            token = self._token()
        except ReconnectRequiredError as exc:
            self._last_error = str(exc)
            raise
        oldest = _slack_ts(since) if since is not None else ""

        # Step 0: resolve workspace context — the subdomain is part of every
        # doc_id and permalink, so a failure here must stop the run (an empty
        # domain would re-key every message).
        auth_resp = _slack_ok("auth.test", _slack_api_auth_test(token))
        team_domain: str = _team_domain_from_auth(auth_resp)
        team_id: str = auth_resp.get("team_id", "") or ""
        workspace_name: str = auth_resp.get("team", "") or ""
        workspace_url: str = auth_resp.get("url", "") or ""

        # Step 1: build user map (so DMs render with peer names, not IDs)
        user_map = self._list_users(token)

        # Step 2: enumerate every conversation up front so we can log a
        # per-type summary before fetching history.
        all_channels = self._list_conversations(token)
        counts = {"public_channel": 0, "private_channel": 0, "im": 0, "mpim": 0}
        for c in all_channels:
            counts[_channel_type(c)] += 1
        logger.info(
            "Slack: Found %d public channels, %d private channels, "
            "%d DMs, %d group DMs",
            counts["public_channel"],
            counts["private_channel"],
            counts["im"],
            counts["mpim"],
        )

        # Step 3: fetch history per channel and yield Documents.
        synced = 0
        missing_scopes: dict[str, SlackAPIError] = {}
        for channel in all_channels:
            chan_id: str = channel.get("id", "")
            if not chan_id:
                continue
            is_im: bool = bool(channel.get("is_im", False))

            # Display name: IMs have no ``name`` field — render as
            # ``dm-<peer-name>`` so result chips show something readable.
            raw_name: str = channel.get("name", "") or ""
            if is_im:
                peer_id: str = channel.get("user", "") or ""
                peer_info = user_map.get(peer_id, {})
                peer_label = peer_info.get("name") or peer_id or "user"
                chan_name = f"dm-{peer_label}"
            else:
                chan_name = raw_name or chan_id

            channel_type = _channel_type(channel)

            history_cursor = ""
            seen_cursors: set[str] = set()
            while True:
                history_resp = _slack_api_conversations_history(
                    token, chan_id, cursor=history_cursor, oldest=oldest
                )
                if history_resp.get("ok") is not True:
                    error = str(history_resp.get("error") or "")
                    if error in _SKIPPABLE_HISTORY_ERRORS:
                        logger.info(
                            "Slack: skipping %s (%s): %s", chan_name, chan_id, error
                        )
                        break
                    if error == "missing_scope":
                        exc = SlackAPIError(
                            "conversations.history",
                            error,
                            str(history_resp.get("needed") or ""),
                        )
                        missing_scopes.setdefault(exc.needed, exc)
                        logger.warning(
                            "Slack: skipping %s (%s): missing scope %s",
                            chan_name,
                            chan_id,
                            exc.needed or "?",
                        )
                        break
                    _slack_ok("conversations.history", history_resp)
                messages: list[dict[str, Any]] = history_resp.get("messages", [])

                for msg in messages:
                    # Skip bot messages and non-content subtypes
                    if msg.get("bot_id") or msg.get("subtype") in (
                        "message_changed",
                        "message_deleted",
                        "bot_message",
                        "channel_join",
                        "channel_leave",
                    ):
                        continue

                    ts: str = msg.get("ts", "")
                    user_id: str = msg.get("user", "")
                    text: str = msg.get("text", "")
                    thread_ts: str | None = msg.get("thread_ts")

                    user_info = user_map.get(user_id, {})
                    author_name: str = user_info.get("name", user_id)
                    author_email: str = user_info.get("email", "")

                    # Participants: lowercase email when we have one, else
                    # the display name — one identity per participant, as
                    # in the Gmail connector, so cross-source queries work.
                    canonical = (author_email or author_name).lower()
                    participants = [canonical] if canonical else []
                    participants_raw = [user_id] if user_id else []

                    # Channel rows get ``#name``; DM rows get
                    # ``DM with <peer>`` (more useful than ``#dm-alice``
                    # in result chips).
                    if is_im:
                        title = f"DM with {chan_name.removeprefix('dm-')}"
                    else:
                        title = f"#{chan_name}"

                    # The workspace is part of the doc_id so research_loop
                    # can rebuild a workspace-qualified permalink from
                    # source + document_id alone.
                    yield Document(
                        doc_id=f"slack:{team_domain}:{chan_id}:{ts}",
                        source="slack",
                        doc_type="message",
                        content=text,
                        title=title,
                        author=author_email or author_name,
                        participants=participants,
                        participants_raw=participants_raw,
                        timestamp=_ts_to_datetime(ts),
                        thread_id=thread_ts,
                        channel=chan_name,
                        url=_slack_archive_url(team_domain, chan_id, ts),
                        metadata={
                            "channel_id": chan_id,
                            "channel_name": chan_name,
                            "channel_type": channel_type,
                            "user_id": user_id,
                            "ts": ts,
                            "team_id": team_id,
                            "team_domain": team_domain,
                            "workspace_name": workspace_name,
                            "workspace_url": workspace_url,
                        },
                    )
                    synced += 1

                next_history_cursor = _next_cursor(history_resp) or ""
                if (
                    not history_resp.get("has_more")
                    or not next_history_cursor
                    or next_history_cursor in seen_cursors
                ):
                    break
                seen_cursors.add(next_history_cursor)
                history_cursor = next_history_cursor

        self._items_synced = synced
        self._last_cursor = None
        if missing_scopes:
            first = next(iter(missing_scopes.values()))
            self._last_error = str(first)
            raise first
        self._last_sync = datetime.now(UTC)
        self._last_error = None

    def sync_status(self) -> SyncStatus:
        """Return sync progress from the most recent :meth:`sync` call."""
        return SyncStatus(
            state="idle",
            items_synced=self._items_synced,
            last_sync=self._last_sync,
            cursor=self._last_cursor,
            error=self._last_error,
        )

    # ------------------------------------------------------------------
    # Agent tools (read only: the token has no write or search scope)
    # ------------------------------------------------------------------

    def _api(self, method: str, call: Any) -> Mapping[str, Any]:
        """Run *call(token)* for a tool; Slack errors become tool errors."""
        token = self._token()
        try:
            return _slack_ok(method, call(token))
        except SlackAPIError as exc:
            raise ConnectorToolError(str(exc)) from None

    def _tool_list_channels(self, **params: Any) -> dict[str, Any]:
        raw_types = optional_str(params, "types", max_len=200)
        types = (
            [t.strip() for t in raw_types.split(",") if t.strip()]
            if raw_types
            else list(_ALL_CONVERSATION_TYPES)
        )
        unknown = [t for t in types if t not in _ALL_CONVERSATION_TYPES]
        if unknown or not types:
            raise ConnectorToolError(
                "'types' is a comma-separated list of: "
                + ", ".join(_ALL_CONVERSATION_TYPES)
                + "."
            )
        limit = bounded_int(params, "limit", default=100, low=1, high=500)
        cursor = optional_str(params, "cursor", max_len=500) or ""
        resp = self._api(
            "conversations.list",
            lambda token: _slack_api_conversations_list(
                token, cursor=cursor, types=",".join(types), limit=limit
            ),
        )
        channels: list[dict[str, Any]] = []
        for channel in resp.get("channels") or []:
            if not isinstance(channel, Mapping) or not channel.get("id"):
                continue
            entry: dict[str, Any] = {
                "id": channel["id"],
                "name": channel.get("name") or "",
                "type": _channel_type(channel),
            }
            if channel.get("is_im"):
                entry["user"] = channel.get("user") or ""
            if "is_member" in channel:
                entry["is_member"] = bool(channel.get("is_member"))
            topic = channel.get("topic")
            if isinstance(topic, Mapping) and topic.get("value"):
                entry["topic"] = topic["value"]
            if isinstance(channel.get("num_members"), int):
                entry["num_members"] = channel["num_members"]
            channels.append(entry)
        return {"channels": channels, "next_cursor": _next_cursor(resp)}

    def _tool_read_channel(self, **params: Any) -> dict[str, Any]:
        channel_id = _id_arg(params, "channel_id")
        limit = bounded_int(params, "limit", default=20, low=1, high=200)
        oldest = _time_arg(params, "oldest")
        latest = _time_arg(params, "latest")
        cursor = optional_str(params, "cursor", max_len=500) or ""
        resp = self._api(
            "conversations.history",
            lambda token: _slack_api_conversations_history(
                token,
                channel_id,
                cursor=cursor,
                oldest=oldest,
                latest=latest,
                limit=limit,
            ),
        )
        messages = [
            _message_summary(m)
            for m in resp.get("messages") or []
            if isinstance(m, Mapping)
        ]
        return {
            "channel_id": channel_id,
            "messages": messages,
            "has_more": bool(resp.get("has_more")),
            "next_cursor": _next_cursor(resp),
        }

    def _tool_read_thread(self, **params: Any) -> dict[str, Any]:
        channel_id = _id_arg(params, "channel_id")
        thread_ts = _ts_arg(params, "thread_ts")
        limit = bounded_int(params, "limit", default=50, low=1, high=200)
        cursor = optional_str(params, "cursor", max_len=500) or ""
        resp = self._api(
            "conversations.replies",
            lambda token: _slack_api_conversations_replies(
                token, channel_id, thread_ts, cursor=cursor, limit=limit
            ),
        )
        messages = [
            _message_summary(m)
            for m in resp.get("messages") or []
            if isinstance(m, Mapping)
        ]
        return {
            "channel_id": channel_id,
            "thread_ts": thread_ts,
            "messages": messages,
            "has_more": bool(resp.get("has_more")),
            "next_cursor": _next_cursor(resp),
        }

    def _tool_get_user(self, **params: Any) -> dict[str, Any]:
        user_id = _id_arg(params, "user_id")
        resp = self._api(
            "users.info", lambda token: _slack_api_users_info(token, user_id)
        )
        user = resp.get("user")
        if not isinstance(user, Mapping):
            raise ConnectorToolError(f"Slack returned no user for {user_id}.")
        profile = (
            user.get("profile") if isinstance(user.get("profile"), Mapping) else {}
        )
        result: dict[str, Any] = {
            "id": user.get("id") or user_id,
            "name": user.get("name") or "",
            "real_name": user.get("real_name") or profile.get("real_name") or "",
            "display_name": profile.get("display_name") or "",
        }
        for key in ("title", "email"):
            if profile.get(key):
                result[key] = profile[key]
        if user.get("tz"):
            result["tz"] = user["tz"]
        result["is_bot"] = bool(user.get("is_bot"))
        result["deleted"] = bool(user.get("deleted"))
        return result

    def agent_tools(self) -> list[BaseTool]:
        """Live read tools: channels, channel history, threads and users.

        No tool posts (it would message other people) and none searches:
        Slack's ``search.messages`` needs the ``search:read`` scope, which
        ALP's app does not request; ``connectors_search`` covers what the
        sync indexed.
        """
        cursor_param = {
            "type": "string",
            "description": "next_cursor from an earlier call, for the next page.",
        }

        def tool(name: str, description: str, handler: Any, parameters: Any) -> Any:
            return ConnectorTool(
                connector_id=self.connector_id,
                connector_name=self.display_name,
                name=name,
                description=description,
                handler=handler,
                parameters=parameters,
            )

        return [
            tool(
                "slack_list_channels",
                "List the Slack conversations the user can see: channels, "
                "private channels, group DMs and DMs, with their IDs.",
                self._tool_list_channels,
                {
                    "type": "object",
                    "properties": {
                        "types": {
                            "type": "string",
                            "description": (
                                "Comma-separated types to include: public_channel, "
                                "private_channel, mpim, im. Default: all."
                            ),
                        },
                        "limit": {
                            "type": "integer",
                            "description": "Maximum results (default 100, max 500).",
                        },
                        "cursor": cursor_param,
                    },
                },
            ),
            tool(
                "slack_read_channel",
                "Read the recent messages of a Slack channel or DM, newest "
                "first. Messages with reply_count have a thread: read it with "
                "slack_read_thread.",
                self._tool_read_channel,
                {
                    "type": "object",
                    "properties": {
                        "channel_id": {
                            "type": "string",
                            "description": "Conversation ID from slack_list_channels.",
                        },
                        "limit": {
                            "type": "integer",
                            "description": "Maximum results (default 20, max 200).",
                        },
                        "oldest": {
                            "type": "string",
                            "description": "Only messages after this ISO 8601 time.",
                        },
                        "latest": {
                            "type": "string",
                            "description": "Only messages before this ISO 8601 time.",
                        },
                        "cursor": cursor_param,
                    },
                    "required": ["channel_id"],
                },
            ),
            tool(
                "slack_read_thread",
                "Read a Slack thread: the parent message and its replies.",
                self._tool_read_thread,
                {
                    "type": "object",
                    "properties": {
                        "channel_id": {
                            "type": "string",
                            "description": "Conversation ID of the thread.",
                        },
                        "thread_ts": {
                            "type": "string",
                            "description": "ts of the thread's parent message.",
                        },
                        "limit": {
                            "type": "integer",
                            "description": "Maximum results (default 50, max 200).",
                        },
                        "cursor": cursor_param,
                    },
                    "required": ["channel_id", "thread_ts"],
                },
            ),
            tool(
                "slack_get_user",
                "Look up a Slack user by ID (the 'user' of a message): name, "
                "display name, title and time zone.",
                self._tool_get_user,
                {
                    "type": "object",
                    "properties": {
                        "user_id": {"type": "string", "description": "Slack user ID."},
                    },
                    "required": ["user_id"],
                },
            ),
        ]

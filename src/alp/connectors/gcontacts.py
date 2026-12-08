"""Google Contacts connector: contact sync through the People API v1.

Unlike Gmail, Drive, Calendar and Tasks, the Contacts sync does not use
Google's MCP server (``people.googleapis.com/mcp/v1``): its
``search_contacts`` tool needs a search query, returns at most 30 matches and
only their names and email addresses, so it cannot list an address book. The
sync calls the REST endpoint ``people/me/connections`` with the shared Google
OAuth token instead. A 401 renews the token once
(:func:`alp.connectors.oauth.call_with_token_refresh`).

Agents get the People MCP server's tools (``gpeople_get_user_profile``,
``gpeople_search_contacts``, ``gpeople_search_directory_people``; the
directory needs a Google Workspace account), through :func:`_people_mcp`.

All network calls are isolated in module-level functions (``_gcontacts_api_*``
and ``_people_mcp``) to make them trivially mockable in tests.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import httpx

from alp.connectors._stubs import BaseConnector, Document, SyncStatus
from alp.connectors.google_auth import (
    exchange_google_code,
    google_auth_url,
    google_connected,
    refresh_google_token,
)
from alp.connectors.google_mcp import GoogleMcpSession, google_agent_tools
from alp.connectors.oauth import call_with_token_refresh, delete_tokens
from alp.core.config import DEFAULT_CONFIG_DIR
from alp.core.registry import ConnectorRegistry

if TYPE_CHECKING:
    from alp.tools._stubs import BaseTool

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_GCONTACTS_API_BASE = "https://people.googleapis.com/v1"
_DEFAULT_CREDENTIALS_PATH = str(DEFAULT_CONFIG_DIR / "connectors" / "gcontacts.json")

# ---------------------------------------------------------------------------
# Module-level API functions (easy to patch in tests)
# ---------------------------------------------------------------------------


def _gcontacts_api_list(
    token: str,
    *,
    page_token: str | None = None,
) -> dict[str, Any]:
    """Call the People API ``people/me/connections`` endpoint.

    Parameters
    ----------
    token:
        OAuth access token.
    page_token:
        Pagination token from a previous response's ``nextPageToken``.

    Returns
    -------
    dict
        Raw API response containing a ``connections`` list and optional
        ``nextPageToken``.
    """
    params: dict[str, Any] = {
        "personFields": "names,emailAddresses,phoneNumbers,organizations",
        "pageSize": 100,
    }
    if page_token:
        params["pageToken"] = page_token

    resp = httpx.get(
        f"{_GCONTACTS_API_BASE}/people/me/connections",
        headers={"Authorization": f"Bearer {token}"},
        params=params,
        timeout=30.0,
    )
    resp.raise_for_status()
    return resp.json()


def _people_mcp(credentials_path: str) -> GoogleMcpSession:
    """Open a session with Google's People MCP server (agent tools only)."""
    return GoogleMcpSession(
        "people", credentials_path=credentials_path, display_name="Google Contacts"
    )


# ---------------------------------------------------------------------------
# Helper functions
# ---------------------------------------------------------------------------


def _format_contact(person: dict[str, Any]) -> str:
    """Return a human-readable text representation of a contact.

    Parameters
    ----------
    person:
        Raw person resource dict from the People API.

    Returns
    -------
    str
        Multi-line formatted text suitable for indexing.
    """
    lines: list[str] = []

    # Name
    names: list[dict[str, Any]] = person.get("names", [])
    display_name = names[0].get("displayName", "") if names else ""
    if display_name:
        lines.append(f"Name: {display_name}")

    # Email addresses
    email_addresses: list[dict[str, Any]] = person.get("emailAddresses", [])
    for email_entry in email_addresses:
        value = email_entry.get("value", "")
        if value:
            lines.append(f"Email: {value}")

    # Phone numbers
    phone_numbers: list[dict[str, Any]] = person.get("phoneNumbers", [])
    for phone_entry in phone_numbers:
        value = phone_entry.get("value", "")
        if value:
            lines.append(f"Phone: {value}")

    # Organizations
    organizations: list[dict[str, Any]] = person.get("organizations", [])
    for org_entry in organizations:
        org_name = org_entry.get("name", "")
        title = org_entry.get("title", "")
        if org_name:
            lines.append(f"Organization: {org_name}")
        if title:
            lines.append(f"Title: {title}")

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# GContactsConnector
# ---------------------------------------------------------------------------


@ConnectorRegistry.register("gcontacts")
class GContactsConnector(BaseConnector):
    """Sync Google Contacts through the People API v1.

    Parameters
    ----------
    credentials_path:
        The Google OAuth token file. Defaults to
        ``<config dir>/connectors/gcontacts.json``.
    """

    connector_id = "gcontacts"
    display_name = "Google Contacts"
    auth_type = "oauth"

    def __init__(self, credentials_path: str = "") -> None:
        self._credentials_path = credentials_path or _DEFAULT_CREDENTIALS_PATH
        self._items_synced: int = 0
        self._last_sync: datetime | None = None
        self._last_cursor: str | None = None

    # ------------------------------------------------------------------
    # BaseConnector interface
    # ------------------------------------------------------------------

    def is_connected(self) -> bool:
        """Whether an access token is stored (a client ID alone is not a sign-in)."""
        return google_connected(self._credentials_path)

    def disconnect(self) -> None:
        """Delete the stored credentials file."""
        delete_tokens(self._credentials_path)

    def auth_url(self) -> str:
        """Return a Google OAuth consent URL for all of ``GOOGLE_ALL_SCOPES``.

        One consent covers every Google connector, so the URL asks for the
        shared scope list.
        """
        return google_auth_url(self._credentials_path)

    def handle_callback(self, code: str) -> None:
        """Exchange a Google authorization code for tokens and save them.

        The code must come from a consent page that redirected to the CLI
        callback (``http://127.0.0.1:8789/callback``); see
        :func:`~alp.connectors.google_auth.exchange_google_code`. The
        connector never opens a browser or runs its own callback server: that
        cannot complete inside the bundled desktop app (issue #512).
        """
        exchange_google_code(self.connector_id, code, self._credentials_path)

    def agent_tools(self) -> list[BaseTool]:
        """The People MCP server's tools (``gpeople_<tool>``) while connected."""
        if not self.is_connected():
            return []
        return google_agent_tools(
            "people",
            credentials_path=self._credentials_path,
            connector_id=self.connector_id,
            connector_name=self.display_name,
            session_factory=lambda path: _people_mcp(path),
        )

    def sync(
        self,
        *,
        since: datetime | None = None,  # noqa: ARG002 — reserved for future use
        cursor: str | None = None,
    ) -> Iterator[Document]:
        """Yield :class:`Document` objects for Google Contacts.

        Paginates through the people/me/connections endpoint and converts
        each person resource into a Document.

        Parameters
        ----------
        since:
            Not yet used (People API does not support server-side date filtering
            for connections).
        cursor:
            ``nextPageToken`` from a previous sync to resume pagination.
        """
        page_token: str | None = cursor
        synced = 0

        while True:
            list_resp = call_with_token_refresh(
                lambda token, page=page_token: _gcontacts_api_list(
                    token, page_token=page
                ),
                credentials_path=self._credentials_path,
                display_name=self.display_name,
                refresh_fn=refresh_google_token,
            )
            connections: list[dict[str, Any]] = list_resp.get("connections", [])

            for person in connections:
                resource_name: str = person.get("resourceName", "")
                if not resource_name:
                    continue

                names: list[dict[str, Any]] = person.get("names", [])
                display_name = names[0].get("displayName", "") if names else ""

                email_addresses: list[dict[str, Any]] = person.get("emailAddresses", [])
                primary_email = (
                    email_addresses[0].get("value", "") if email_addresses else ""
                )

                content = _format_contact(person)

                doc = Document(
                    doc_id=f"gcontacts:{resource_name}",
                    source="gcontacts",
                    source_id=resource_name,
                    doc_type="contact",
                    content=content,
                    title=display_name,
                    author=primary_email,
                    timestamp=datetime.now(UTC),
                    metadata={
                        "resource_name": resource_name,
                    },
                )
                synced += 1
                yield doc

            next_page: str | None = list_resp.get("nextPageToken")
            if not next_page:
                self._last_cursor = None
                break
            page_token = next_page
            self._last_cursor = next_page

        self._items_synced = synced
        self._last_sync = datetime.now(UTC)

    def sync_status(self) -> SyncStatus:
        """Return sync progress from the most recent :meth:`sync` call."""
        return SyncStatus(
            state="idle",
            items_synced=self._items_synced,
            last_sync=self._last_sync,
            cursor=self._last_cursor,
        )

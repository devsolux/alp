"""Google Sheets connector: agent tools from Google's Sheets MCP server.

Agents get the tools of ``sheetsmcp.googleapis.com`` (``get_spreadsheet``,
``get_values``, ``update_values``, ``append_values`` and more), named
``gsheets_<tool>``; see :func:`~alp.connectors.google_mcp.google_agent_tools`.
The connector syncs nothing, because Google Drive already indexes the text of
every spreadsheet. The shared Google sign-in connects it.

All MCP calls go through :func:`_sheets_mcp`, which tests replace.
"""

from __future__ import annotations

from alp.connectors.google_mcp import GoogleMcpSession, GoogleToolsConnector
from alp.core.config import DEFAULT_CONFIG_DIR
from alp.core.registry import ConnectorRegistry

_DEFAULT_CREDENTIALS_PATH = str(DEFAULT_CONFIG_DIR / "connectors" / "gsheets.json")


def _sheets_mcp(credentials_path: str) -> GoogleMcpSession:
    """Open a session with Google's Sheets MCP server."""
    return GoogleMcpSession(
        "sheets", credentials_path=credentials_path, display_name="Google Sheets"
    )


@ConnectorRegistry.register("gsheets")
class GSheetsConnector(GoogleToolsConnector):
    """Give agents Google Sheets tools; nothing is synced.

    Parameters
    ----------
    credentials_path:
        The Google OAuth token file. Defaults to
        ``<config dir>/connectors/gsheets.json``.
    """

    connector_id = "gsheets"
    display_name = "Google Sheets"
    mcp_server = "sheets"
    default_credentials_path = _DEFAULT_CREDENTIALS_PATH

    def _mcp_session(self, credentials_path: str) -> GoogleMcpSession:
        return _sheets_mcp(credentials_path)

"""Google Docs connector: agent tools from Google's Docs MCP server.

Agents get the tools of ``docsmcp.googleapis.com`` (``read_doc`` and
``update_doc`` today), named ``gdocs_<tool>``; see
:func:`~alp.connectors.google_mcp.google_agent_tools`. The connector syncs
nothing, because Google Drive already indexes the text of every document.
The shared Google sign-in connects it.

All MCP calls go through :func:`_docs_mcp`, which tests replace.
"""

from __future__ import annotations

from alp.connectors.google_mcp import GoogleMcpSession, GoogleToolsConnector
from alp.core.config import DEFAULT_CONFIG_DIR
from alp.core.registry import ConnectorRegistry

_DEFAULT_CREDENTIALS_PATH = str(DEFAULT_CONFIG_DIR / "connectors" / "gdocs.json")


def _docs_mcp(credentials_path: str) -> GoogleMcpSession:
    """Open a session with Google's Docs MCP server."""
    return GoogleMcpSession(
        "docs", credentials_path=credentials_path, display_name="Google Docs"
    )


@ConnectorRegistry.register("gdocs")
class GDocsConnector(GoogleToolsConnector):
    """Give agents Google Docs tools; nothing is synced.

    Parameters
    ----------
    credentials_path:
        The Google OAuth token file. Defaults to
        ``<config dir>/connectors/gdocs.json``.
    """

    connector_id = "gdocs"
    display_name = "Google Docs"
    mcp_server = "docs"
    default_credentials_path = _DEFAULT_CREDENTIALS_PATH

    def _mcp_session(self, credentials_path: str) -> GoogleMcpSession:
        return _docs_mcp(credentials_path)

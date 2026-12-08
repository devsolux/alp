"""Google Slides connector: agent tools from Google's Slides MCP server.

Agents get the tools of ``slidesmcp.googleapis.com`` (``read_presentation``,
``read_slide_page``, ``read_slide_page_thumbnail`` and
``update_presentation`` today), named ``gslides_<tool>``; see
:func:`~alp.connectors.google_mcp.google_agent_tools`. The connector syncs
nothing, because Google Drive already indexes the text of every
presentation. The shared Google sign-in connects it.

All MCP calls go through :func:`_slides_mcp`, which tests replace.
"""

from __future__ import annotations

from alp.connectors.google_mcp import GoogleMcpSession, GoogleToolsConnector
from alp.core.config import DEFAULT_CONFIG_DIR
from alp.core.registry import ConnectorRegistry

_DEFAULT_CREDENTIALS_PATH = str(DEFAULT_CONFIG_DIR / "connectors" / "gslides.json")


def _slides_mcp(credentials_path: str) -> GoogleMcpSession:
    """Open a session with Google's Slides MCP server."""
    return GoogleMcpSession(
        "slides", credentials_path=credentials_path, display_name="Google Slides"
    )


@ConnectorRegistry.register("gslides")
class GSlidesConnector(GoogleToolsConnector):
    """Give agents Google Slides tools; nothing is synced.

    Parameters
    ----------
    credentials_path:
        The Google OAuth token file. Defaults to
        ``<config dir>/connectors/gslides.json``.
    """

    connector_id = "gslides"
    display_name = "Google Slides"
    mcp_server = "slides"
    default_credentials_path = _DEFAULT_CREDENTIALS_PATH

    def _mcp_session(self, credentials_path: str) -> GoogleMcpSession:
        return _slides_mcp(credentials_path)

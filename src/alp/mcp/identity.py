"""ALP's canonical MCP identity, derived from its release metadata.

One source for the ``Implementation`` objects ALP sends: the server identity
stamped on every result of ALP's own MCP server
(``_meta["io.modelcontextprotocol/serverInfo"]``) and the client identity ALP
sends with every request to an external server
(``_meta["io.modelcontextprotocol/clientInfo"]``).

The values come from the project metadata (``pyproject.toml``, ``mkdocs.yml``
and the installed version), mapped deterministically. The root
``server.json`` registry descriptor repeats the same name, description,
website and icon; ``tests/mcp/test_identity.py`` keeps the two in step.
Author (DevSolux), repository and license (Apache-2.0) have no field in
``Implementation`` and are not invented here.
"""

from __future__ import annotations

from typing import Any

from alp import __version__

NAME = "alp"
SERVER_TITLE = "ALP Tool Server"
CLIENT_TITLE = "ALP"
# ``[project] description`` in pyproject.toml (82 characters, within the
# registry's 100-character limit).
DESCRIPTION = (
    "Local-first framework for building and running AI agents on your own hardware"
)
WEBSITE_URL = "https://devsolux.github.io/alp/"
# docs/assets/logo.png as published by the documentation site: 128x128 PNG,
# sha256 95638d48e0fa97552abaa2269a1213f16fc660ac8fdec75a5dff2c40ecb8a785.
# ALP never fetches it; a host may.
ICON = {
    "src": "https://devsolux.github.io/alp/assets/logo.png",
    "mimeType": "image/png",
    "sizes": ["128x128"],
}


def _implementation(title: str) -> dict[str, Any]:
    return {
        "name": NAME,
        "title": title,
        "version": __version__,
        "description": DESCRIPTION,
        "websiteUrl": WEBSITE_URL,
        "icons": [dict(ICON, sizes=list(ICON["sizes"]))],
    }


def server_info() -> dict[str, Any]:
    """The ``Implementation`` ALP's MCP server reports."""
    return _implementation(SERVER_TITLE)


def client_info() -> dict[str, Any]:
    """The ``Implementation`` ALP reports as an MCP client."""
    return _implementation(CLIENT_TITLE)


__all__ = [
    "CLIENT_TITLE",
    "DESCRIPTION",
    "ICON",
    "NAME",
    "SERVER_TITLE",
    "WEBSITE_URL",
    "client_info",
    "server_info",
]

"""ALP's MCP identity, the root ``server.json`` and the project metadata agree."""

from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path

import alp
from alp.mcp import identity

ROOT = Path(__file__).resolve().parents[2]
SERVER_JSON = json.loads((ROOT / "server.json").read_text(encoding="utf-8"))
PYPROJECT = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))

# Constraints of the 2025-12-11 server.json schema
# (https://static.modelcontextprotocol.io/schemas/2025-12-11/server.schema.json).
_NAME = re.compile(r"^[a-zA-Z0-9.-]+/[a-zA-Z0-9._-]+$")
_SIZE = re.compile(r"^(\d+x\d+|any)$")
_ICON_TYPES = {"image/png", "image/jpeg", "image/jpg", "image/svg+xml", "image/webp"}


def test_identity_comes_from_project_metadata():
    # The normalized distribution name (PEP 503), which is also the command.
    normalized = re.sub(r"[-_.]+", "-", PYPROJECT["project"]["name"]).lower()
    assert identity.NAME == normalized
    assert "alp" in PYPROJECT["project"]["scripts"]
    assert identity.DESCRIPTION == PYPROJECT["project"]["description"]
    assert identity.WEBSITE_URL == PYPROJECT["project"]["urls"]["Documentation"]


def test_server_and_client_info():
    for info, title in (
        (identity.server_info(), "ALP Tool Server"),
        (identity.client_info(), "ALP"),
    ):
        assert info["name"] == "alp"
        assert info["title"] == title
        assert info["version"] == alp.__version__
        assert info["description"] == identity.DESCRIPTION
        assert info["websiteUrl"] == identity.WEBSITE_URL
        assert info["icons"] == [identity.ICON]


def test_info_is_a_fresh_copy():
    info = identity.server_info()
    info["icons"][0]["sizes"].append("x")
    assert identity.server_info()["icons"][0]["sizes"] == ["128x128"]


def test_icon_is_the_published_docs_logo():
    assert (ROOT / "docs" / "assets" / "logo.png").is_file()
    assert identity.ICON["src"] == identity.WEBSITE_URL + "assets/logo.png"


def test_server_json_matches_the_identity():
    assert SERVER_JSON["title"] == identity.SERVER_TITLE
    assert SERVER_JSON["description"] == identity.DESCRIPTION
    assert SERVER_JSON["websiteUrl"] == identity.WEBSITE_URL
    assert SERVER_JSON["icons"] == [identity.ICON]
    assert SERVER_JSON["name"].endswith("/" + identity.NAME)
    assert SERVER_JSON["repository"] == {
        "url": PYPROJECT["project"]["urls"]["Repository"],
        "source": "github",
    }


def test_server_json_version_is_the_release_line():
    hatch = PYPROJECT["tool"]["hatch"]["version"]["raw-options"]
    assert SERVER_JSON["version"] == hatch["fallback_version"]


def test_server_json_meets_the_registry_schema_constraints():
    assert SERVER_JSON["$schema"] == (
        "https://static.modelcontextprotocol.io/schemas/2025-12-11/server.schema.json"
    )
    for field in ("name", "description", "version"):
        assert isinstance(SERVER_JSON[field], str) and SERVER_JSON[field]
    assert _NAME.match(SERVER_JSON["name"]) and 3 <= len(SERVER_JSON["name"]) <= 200
    assert 1 <= len(SERVER_JSON["description"]) <= 100
    assert 1 <= len(SERVER_JSON["title"]) <= 100
    for icon in SERVER_JSON["icons"]:
        assert icon["src"].startswith("https://") and len(icon["src"]) <= 255
        assert icon["mimeType"] in _ICON_TYPES
        assert all(_SIZE.match(size) for size in icon["sizes"])
    allowed = {
        "$schema",
        "name",
        "title",
        "description",
        "version",
        "websiteUrl",
        "icons",
        "repository",
        "packages",
        "remotes",
        "_meta",
    }
    assert set(SERVER_JSON) <= allowed
    # No package or remote is published, so none is claimed.
    assert "packages" not in SERVER_JSON
    assert "remotes" not in SERVER_JSON

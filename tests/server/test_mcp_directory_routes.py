"""``GET /v1/mcp/directory/search``: operator only, gated, no network in tests."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

fastapi = pytest.importorskip("fastapi")

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from alp.mcp.directory import FetchResponse, McpDirectory  # noqa: E402
from alp.server.mcp_directory_routes import (  # noqa: E402
    directory_search_enabled,
    get_mcp_directory,
)
from alp.server.mcp_directory_routes import router as directory_router  # noqa: E402
from alp.server.operator import OPERATOR_HEADER, OperatorAuthority  # noqa: E402
from alp.server.operator_routes import router as operator_router  # noqa: E402

BOOTSTRAP = "d" * 40
URL = "/v1/mcp/directory/search"
FIXTURE = Path(__file__).parents[1] / "mcp" / "fixtures" / "mcpservers_search_n8n.html"
PAGE = FetchResponse(
    200, {"content-type": "text/html"}, FIXTURE.read_text(encoding="utf-8").encode()
)


class FakeFetch:
    def __init__(self) -> None:
        self.urls: list[str] = []

    def __call__(self, url, headers, timeout) -> FetchResponse:
        self.urls.append(url)
        return PAGE


class RecordingAudit:
    def __init__(self) -> None:
        self.events = []

    def log(self, event) -> None:
        self.events.append(event)


def _config(enabled: bool = True):
    return SimpleNamespace(
        tools=SimpleNamespace(mcp=SimpleNamespace(directory_search=enabled))
    )


def _app(
    *,
    enabled: bool = True,
    authority: OperatorAuthority | None = None,
    with_directory: bool = True,
):
    app = FastAPI()
    app.state.operator_authority = authority or OperatorAuthority(
        bootstrap=BOOTSTRAP, local=True
    )
    app.state.config = _config(enabled)
    app.state.audit_logger = RecordingAudit()
    fetch = FakeFetch()
    if with_directory:
        app.state.mcp_directory = McpDirectory(
            fetch=fetch, audit_logger=app.state.audit_logger
        )
    app.include_router(operator_router)
    app.include_router(directory_router)
    return app, TestClient(app), fetch


def _operator_headers(client: TestClient) -> dict[str, str]:
    response = client.post("/v1/operator/session", json={"token": BOOTSTRAP})
    assert response.status_code == 200
    body = response.json()
    return {body["header"]: body["session"]}


def test_search_needs_an_operator_session() -> None:
    _, client, fetch = _app()

    missing = client.get(URL, params={"query": "n8n"})
    wrong = client.get(
        URL, params={"query": "n8n"}, headers={OPERATOR_HEADER: "alp_op_wrong"}
    )

    assert missing.status_code == 401
    assert wrong.status_code == 401
    assert fetch.urls == []


def test_search_is_refused_where_operator_sessions_are_unavailable() -> None:
    _, client, fetch = _app(authority=OperatorAuthority(bootstrap=None, local=True))

    response = client.get(URL, params={"query": "n8n"})

    assert response.status_code == 403
    assert fetch.urls == []


def test_operator_searches_the_directory() -> None:
    app, client, fetch = _app()
    headers = _operator_headers(client)

    response = client.get(URL, params={"query": "n8n"}, headers=headers)

    assert response.status_code == 200
    data = response.json()
    assert data["outcome"] == "ok"
    assert data["source"] == "mcpservers.org"
    assert data["count"] == 5
    assert [c["verification"] for c in data["candidates"]] == ["unverified"] * 5
    assert fetch.urls == ["https://mcpservers.org/search?query=n8n"]
    (event,) = app.state.audit_logger.events
    assert event.content_preview == "source=mcpservers.org outcome=ok results=5"


def test_repeat_search_comes_from_the_cache() -> None:
    _, client, fetch = _app()
    headers = _operator_headers(client)

    client.get(URL, params={"query": "n8n"}, headers=headers)
    second = client.get(URL, params={"query": "n8n"}, headers=headers).json()

    assert second["cached"] is True
    assert second["cached_at"] is not None
    assert len(fetch.urls) == 1


def test_disabled_flag_answers_without_the_network() -> None:
    _, client, fetch = _app(enabled=False)
    headers = _operator_headers(client)

    response = client.get(URL, params={"query": "n8n"}, headers=headers)

    assert response.status_code == 200
    data = response.json()
    assert data["outcome"] == "disabled"
    assert data["manual_search_url"] == "https://mcpservers.org/search?query=n8n"
    assert data["hint"]
    assert fetch.urls == []


def test_invalid_query_is_an_outcome() -> None:
    _, client, fetch = _app()
    headers = _operator_headers(client)

    for params in ({}, {"query": " "}, {"query": "x" * 121}):
        data = client.get(URL, params=params, headers=headers).json()
        assert data["outcome"] == "invalid_query"
        assert data["manual_search_url"] == "https://mcpservers.org/search"
    assert fetch.urls == []


def test_server_keeps_one_directory_with_its_audit_logger() -> None:
    app, client, _ = _app(enabled=False, with_directory=False)
    headers = _operator_headers(client)

    client.get(URL, params={"query": "n8n"}, headers=headers)
    directory = app.state.mcp_directory
    client.get(URL, params={"query": "n8n"}, headers=headers)

    assert isinstance(directory, McpDirectory)
    assert app.state.mcp_directory is directory
    assert get_mcp_directory(app.state) is directory
    assert directory.audit_logger is app.state.audit_logger


@pytest.mark.parametrize(
    ("config", "expected"),
    [
        (_config(True), True),
        (_config(False), False),
        (None, False),
        (SimpleNamespace(tools=SimpleNamespace()), False),
        (
            SimpleNamespace(
                tools=SimpleNamespace(mcp=SimpleNamespace(directory_search="true"))
            ),
            False,
        ),
    ],
)
def test_directory_search_enabled_reads_the_flag(config, expected) -> None:
    assert directory_search_enabled(SimpleNamespace(config=config)) is expected


def test_route_is_part_of_the_server() -> None:
    from alp.server.api_routes import include_all_routes

    app = FastAPI()
    include_all_routes(app)

    paths = {getattr(route, "path", "") for route in app.routes}
    assert URL in paths

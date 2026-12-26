"""Tests for the /v1/connectors API router."""

from __future__ import annotations

import json
import os
import stat
import threading
import time
from pathlib import Path
from unittest.mock import patch

import pytest


@pytest.fixture(scope="module", autouse=True)
def _no_embedder():
    """Keep sync threads off the network for the whole module.

    Sync runs probe for an embedder before ingesting. Several tests here
    kick off a background sync and return immediately, so a function-scoped
    patch would be undone while that thread is still running and it would
    fall through to a real daemon lookup -- slow enough on some hosts to
    leave the connector "syncing" into the next test.
    """
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(
            "alp.tools.storage.embeddings.OllamaEmbedder.is_available",
            lambda self: False,
        )
        yield


# How long a test waits for a background thread. A healthy one needs milliseconds; the
# limit only ends a test that hangs, so it leaves room for a machine under full load.
_THREAD_TIMEOUT = 30


def _wait_for_sync_error(app, connector_id: str) -> str:
    """The error of the connector's sync, once its background thread has failed."""
    deadline = time.monotonic() + _THREAD_TIMEOUT
    while time.monotonic() < deadline:
        status = app.get(f"/v1/connectors/{connector_id}/sync").json()
        if status["state"] == "error":
            return status["error"]
        time.sleep(0.01)
    pytest.fail(f"the {connector_id} sync never failed: {status}")


@pytest.fixture
def app():
    try:
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
    except ImportError:
        pytest.skip("fastapi not installed")

    from alp.server import connectors_router
    from alp.server.connectors_router import create_connectors_router
    from alp.server.operator import OPERATOR_HEADER, OperatorAuthority

    # The router keeps connector instances for the life of the process; start
    # each test without one an earlier test connected (an Obsidian vault set
    # by another test made the detail test list tools).
    connectors_router._instances.clear()
    _app = FastAPI()
    router = create_connectors_router()
    # The router already carries ``prefix="/v1/connectors"``. The real
    # ``server/app.py`` mounts it with ``include_router(router)`` — adding
    # a second ``prefix="/v1"`` here would produce ``/v1/v1/connectors``
    # and every request would 404.
    _app.include_router(router)
    # Choosing a folder and connecting a private local source need the
    # operator; the client is signed in as one.
    bootstrap = "c" * 40
    authority = OperatorAuthority(bootstrap=bootstrap, local=True)
    _app.state.operator_authority = authority
    session, _ = authority.exchange(bootstrap)
    return TestClient(_app, headers={OPERATOR_HEADER: session})


def test_list_connectors(app):
    """GET /v1/connectors returns a list that includes the obsidian connector."""
    resp = app.get("/v1/connectors")
    assert resp.status_code == 200
    data = resp.json()
    assert "connectors" in data
    ids = [c["connector_id"] for c in data["connectors"]]
    assert "obsidian" in ids


def test_connector_detail(app, tmp_path, monkeypatch):
    """GET /v1/connectors/obsidian returns the expected fields."""
    # A vault folder that an earlier test saved under the session's ALP_HOME
    # would connect Obsidian here; start from an empty config dir.
    monkeypatch.setenv("ALP_HOME", str(tmp_path))
    resp = app.get("/v1/connectors/obsidian")
    assert resp.status_code == 200
    data = resp.json()
    assert data["connector_id"] == "obsidian"
    assert "display_name" in data
    assert "auth_type" in data
    assert "connected" in data
    assert data["syncs"] is True
    # A disconnected connector gives agents no tools.
    assert data["tools"] == []


def _tools_only_connector(connector_id: str, *, connected: bool = True):
    """A connected connector that only gives agents one write tool."""
    from alp.connectors._stubs import BaseConnector, SyncStatus
    from alp.connectors.agent_tools import ConnectorTool

    class ToolsOnly(BaseConnector):
        display_name = "Tools Only"
        auth_type = "local"
        syncs = False

        def __init__(self) -> None:
            self.connector_id = connector_id

        def is_connected(self) -> bool:
            return connected

        def disconnect(self) -> None:
            pass

        def sync(self, *, since=None, cursor=None):
            yield from ()

        def sync_status(self) -> SyncStatus:
            return SyncStatus()

        def agent_tools(self):
            return [
                ConnectorTool(
                    connector_id=connector_id,
                    connector_name=self.display_name,
                    name=f"{connector_id}_edit",
                    description="Edit a thing.",
                    handler=lambda **_: "edited",
                    writes=True,
                )
            ]

    return ToolsOnly


def test_tools_only_connector_lists_tools_and_never_syncs(app) -> None:
    connector_id = "test_tools_only"
    _register(connector_id, _tools_only_connector(connector_id))

    listed = {
        c["connector_id"]: c for c in app.get("/v1/connectors").json()["connectors"]
    }
    assert listed[connector_id]["syncs"] is False

    detail = app.get(f"/v1/connectors/{connector_id}").json()
    assert detail["syncs"] is False
    assert detail["tools"] == [
        {
            "name": f"{connector_id}_edit",
            "description": "[Tools Only] Edit a thing.",
            "writes": True,
        }
    ]

    refused = app.post(f"/v1/connectors/{connector_id}/sync")
    assert refused.status_code == 400
    assert "nothing to sync" in refused.json()["detail"]

    connected = app.post(f"/v1/connectors/{connector_id}/connect", json={})
    assert connected.status_code == 200
    assert connected.json()["sync_status"] is None


def test_connector_not_found(app):
    """GET /v1/connectors/nonexistent returns 404."""
    resp = app.get("/v1/connectors/nonexistent")
    assert resp.status_code == 404


def test_connect_obsidian(app, tmp_path):
    """POST /v1/connectors/obsidian/connect with a valid path marks it connected."""
    # Create a minimal vault directory so is_connected() returns True.
    vault = tmp_path / "vault"
    vault.mkdir()

    resp = app.post("/v1/connectors/obsidian/connect", json={"path": str(vault)})
    assert resp.status_code == 200
    data = resp.json()
    assert data["connector_id"] == "obsidian"
    assert data["connected"] is True


def test_disconnect(app):
    """POST /v1/connectors/obsidian/disconnect returns 200 with connected=False."""
    resp = app.post("/v1/connectors/obsidian/disconnect")
    assert resp.status_code == 200
    data = resp.json()
    assert data["connector_id"] == "obsidian"
    assert data["connected"] is False


def test_disconnect_clears_stale_sync_checkpoint(app) -> None:
    """Disconnecting a connector must reset its sync checkpoint.

    Regression: a user disconnects Obsidian from one vault and reconnects
    it to a different vault. The SyncEngine checkpoint (items_synced,
    cursor, last_sync) is keyed only by connector_id; if it survived
    disconnect, the next sync would resume from the OLD vault's watermark --
    inflating the reported item count with stale data and risking skipped
    items in the new vault whose timestamps predate the old watermark.
    """
    from alp.connectors.pipeline import IngestionPipeline
    from alp.connectors.store import KnowledgeStore
    from alp.connectors.sync_engine import SyncEngine

    with KnowledgeStore() as store:
        with SyncEngine(pipeline=IngestionPipeline(store=store)) as engine:
            engine._save_checkpoint("obsidian", 9, cursor="stale-cursor")
            assert engine.get_checkpoint("obsidian") is not None

    resp = app.post("/v1/connectors/obsidian/disconnect")
    assert resp.status_code == 200

    # A fresh SyncEngine (same default state DB) must see no checkpoint.
    with KnowledgeStore() as store:
        with SyncEngine(pipeline=IngestionPipeline(store=store)) as fresh_engine:
            assert fresh_engine.get_checkpoint("obsidian") is None


def test_disconnect_purges_previously_ingested_content(app) -> None:
    """Disconnecting a connector must purge its previously-ingested chunks.

    Regression: if disconnect cleared only credentials, reconnecting Obsidian
    to a different vault would leave the OLD vault's chunks in the
    KnowledgeStore forever. If the new vault contains a file at the same
    relative path as one in the old vault (e.g. both have a "Welcome.md"),
    the resulting doc_id collides with the orphaned old chunk, and the
    ingestion pipeline's duplicate-doc_id dedup silently discards the new
    content -- the user's real notes never get indexed, with no error
    surfaced anywhere.
    """
    from alp.connectors.store import KnowledgeStore

    with KnowledgeStore() as store:
        store.store(
            content="Stale content from a previously-connected vault",
            source="obsidian",
            doc_type="note",
            doc_id="obsidian:Welcome.md",
            title="Welcome",
            author="",
        )
        assert any(
            r.metadata.get("source") == "obsidian"
            for r in store.retrieve("stale content vault", top_k=10)
        )

    resp = app.post("/v1/connectors/obsidian/disconnect")
    assert resp.status_code == 200

    with KnowledgeStore() as fresh_store:
        assert not any(
            r.metadata.get("source") == "obsidian"
            for r in fresh_store.retrieve("stale content vault", top_k=10)
        )


def test_disconnect_cancels_inflight_sync_before_purge(app, monkeypatch) -> None:
    from alp.connectors._stubs import BaseConnector, Document, SyncStatus
    from alp.connectors.store import KnowledgeStore
    from alp.server import connectors_router
    from alp.server.connectors_router import _instances

    # The events below decide the order; the timeouts only end a broken run, so
    # they are long enough for a busy machine.
    monkeypatch.setattr(connectors_router, "_SYNC_STOP_TIMEOUT_SECONDS", 60)
    started = threading.Event()
    released = threading.Event()
    disconnect_called = threading.Event()

    class BlockingConnector(BaseConnector):
        connector_id = "obsidian"
        indexed_sources = ("obsidian",)

        def is_connected(self):
            return True

        def sync(self, **kwargs):
            started.set()
            released.wait(timeout=60)
            yield Document(
                doc_id="obsidian:late-write",
                source="obsidian",
                doc_type="note",
                content="must not survive disconnect",
            )

        def disconnect(self):
            disconnect_called.set()

        def sync_status(self):
            return SyncStatus()

    _instances["obsidian"] = BlockingConnector()
    responses = []

    def disconnect_request():
        responses.append(app.post("/v1/connectors/obsidian/disconnect"))

    disconnect_thread = threading.Thread(target=disconnect_request)
    try:
        assert app.post("/v1/connectors/obsidian/sync").status_code == 200
        assert started.wait(timeout=30)
        disconnect_thread.start()

        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if app.get("/v1/connectors/obsidian/sync").json()["state"] == "stopping":
                break
            time.sleep(0.01)
        else:
            pytest.fail("disconnect never entered the stopping state")

        # Credentials remain intact until the old writer has stopped.
        assert not disconnect_called.is_set()
        released.set()
        disconnect_thread.join(timeout=30)
        assert not disconnect_thread.is_alive()
        assert responses[0].status_code == 200
        assert disconnect_called.is_set()
        with KnowledgeStore() as store:
            assert not any(
                result.metadata.get("doc_id") == "obsidian:late-write"
                for result in store.retrieve("must survive disconnect", top_k=10)
            )
    finally:
        released.set()
        disconnect_thread.join(timeout=3)
        _instances.pop("obsidian", None)


def test_disconnect_timeout_preserves_source_and_guards_reconnect(
    app,
    monkeypatch,
    tmp_path,
) -> None:
    from alp.connectors._stubs import BaseConnector, SyncStatus
    from alp.server import connectors_router
    from alp.server.connectors_router import _instances

    started = threading.Event()
    released = threading.Event()
    sync_thread: threading.Thread | None = None
    disconnect_called = threading.Event()

    class StuckConnector(BaseConnector):
        connector_id = "obsidian"
        indexed_sources = ("obsidian",)
        auth_type = "filesystem"

        def __init__(self):
            self._connected = True
            self._vault_path = "old-vault"

        def is_connected(self):
            return self._connected

        def sync(self, **kwargs):
            nonlocal sync_thread
            sync_thread = threading.current_thread()
            started.set()
            # A safety net only: the test releases the sync itself.
            released.wait(timeout=30)
            if False:
                yield

        def disconnect(self):
            disconnect_called.set()
            self._connected = False

        def sync_status(self):
            return SyncStatus()

    connector = StuckConnector()
    _instances["obsidian"] = connector
    monkeypatch.setattr(connectors_router, "_SYNC_STOP_TIMEOUT_SECONDS", 0.05)
    new_vault = tmp_path / "new-vault"
    new_vault.mkdir()

    try:
        assert app.post("/v1/connectors/obsidian/sync").status_code == 200
        assert started.wait(timeout=10)

        response = app.post("/v1/connectors/obsidian/disconnect")
        assert response.status_code == 409
        assert connector.is_connected()
        assert connector._vault_path == "old-vault"
        assert not disconnect_called.is_set()

        reconnect = app.post(
            "/v1/connectors/obsidian/connect",
            json={"path": str(new_vault)},
        )
        assert reconnect.status_code == 409
        assert connector._vault_path == "old-vault"
        assert app.post("/v1/connectors/obsidian/sync").status_code == 409

        released.set()
        assert sync_thread is not None
        # Generator completion precedes the worker's checkpoint and cleanup.
        sync_thread.join(timeout=10)
        assert not sync_thread.is_alive()
        assert app.get("/v1/connectors/obsidian/sync").json()["state"] == "stopping"
        response = app.post("/v1/connectors/obsidian/disconnect")
        assert response.status_code == 200
        assert disconnect_called.is_set()
        assert not connector.is_connected()
    finally:
        released.set()
        if sync_thread is not None:
            sync_thread.join(timeout=10)
        _instances.pop("obsidian", None)


def test_disconnect_prevents_sync_start_racing_checkpoint_read(
    app,
    monkeypatch,
) -> None:
    """Disconnect waits for an in-progress start decision, then purges it."""
    from alp.connectors._stubs import BaseConnector, Document, SyncStatus
    from alp.connectors.sync_engine import SyncEngine
    from alp.server.connectors_router import _instances

    baseline_started = threading.Event()
    release_baseline = threading.Event()
    sync_called = threading.Event()
    gate_lock = threading.Lock()
    gate_first_call = True
    original_get_checkpoint = SyncEngine.get_checkpoint

    def gated_get_checkpoint(self, connector_id):
        nonlocal gate_first_call
        with gate_lock:
            should_gate = gate_first_call
            gate_first_call = False
        if should_gate:
            baseline_started.set()
            assert release_baseline.wait(timeout=_THREAD_TIMEOUT)
        return original_get_checkpoint(self, connector_id)

    monkeypatch.setattr(SyncEngine, "get_checkpoint", gated_get_checkpoint)

    class RacingConnector(BaseConnector):
        connector_id = "obsidian"
        indexed_sources = ("obsidian",)

        def __init__(self):
            self.connected = True

        def is_connected(self):
            return self.connected

        def sync(self, **kwargs):
            sync_called.set()
            yield Document(
                doc_id="obsidian:post-disconnect",
                source="obsidian",
                doc_type="note",
                content="must never be written",
            )

        def disconnect(self):
            self.connected = False

        def sync_status(self):
            return SyncStatus()

    _instances["obsidian"] = RacingConnector()
    sync_response = []
    disconnect_response = []
    disconnect_done = threading.Event()

    def trigger_sync():
        sync_response.append(app.post("/v1/connectors/obsidian/sync"))

    def disconnect():
        disconnect_response.append(app.post("/v1/connectors/obsidian/disconnect"))
        disconnect_done.set()

    request_thread = threading.Thread(target=trigger_sync)
    disconnect_thread = threading.Thread(target=disconnect)
    try:
        request_thread.start()
        assert baseline_started.wait(timeout=_THREAD_TIMEOUT)

        disconnect_thread.start()
        # The checkpoint snapshot and thread publication are one lifecycle
        # operation. Disconnect must not overtake it and purge too early.
        assert not disconnect_done.wait(timeout=0.1)

        release_baseline.set()
        request_thread.join(timeout=_THREAD_TIMEOUT)
        disconnect_thread.join(timeout=_THREAD_TIMEOUT)
        assert not request_thread.is_alive()
        assert not disconnect_thread.is_alive()
        assert sync_response[0].status_code == 200
        assert sync_response[0].json()["status"] == "started"
        assert disconnect_response[0].status_code == 200

        from alp.connectors.store import KnowledgeStore

        with KnowledgeStore() as store:
            assert not any(
                result.metadata.get("doc_id") == "obsidian:post-disconnect"
                for result in store.retrieve("must never be written", top_k=10)
            )
    finally:
        release_baseline.set()
        request_thread.join(timeout=_THREAD_TIMEOUT)
        disconnect_thread.join(timeout=_THREAD_TIMEOUT)
        _instances.pop("obsidian", None)


def test_disconnect_preserves_source_owned_by_connected_peer(app) -> None:
    from alp.connectors._stubs import SyncStatus
    from alp.connectors.store import KnowledgeStore
    from alp.server.connectors_router import _instances

    class FakeConnector:
        def __init__(self, connector_id, indexed_sources=()):
            self.connector_id = connector_id
            self.indexed_sources = indexed_sources
            self.connected = True

        def is_connected(self):
            return self.connected

        def disconnect(self):
            self.connected = False

        def sync_status(self):
            return SyncStatus()

    _instances["gmail"] = FakeConnector("gmail")
    _instances["gmail_imap"] = FakeConnector("gmail_imap", ("gmail",))
    try:
        with KnowledgeStore() as store:
            store.store(
                content="shared gmail ownership sentinel",
                source="gmail",
                doc_type="email",
                doc_id="gmail:shared-owner",
            )

        response = app.post("/v1/connectors/gmail_imap/disconnect")
        assert response.status_code == 200

        with KnowledgeStore() as store:
            assert any(
                result.metadata.get("doc_id") == "gmail:shared-owner"
                for result in store.retrieve("ownership sentinel", top_k=10)
            )
            store.delete_by_source("gmail")
    finally:
        _instances.pop("gmail", None)
        _instances.pop("gmail_imap", None)


def test_disconnect_restores_checkpoint_when_purge_fails(app, monkeypatch) -> None:
    from alp.connectors.pipeline import IngestionPipeline
    from alp.connectors.store import KnowledgeStore
    from alp.connectors.sync_engine import SyncEngine
    from alp.server.connectors_router import _instances

    class FakeObsidian:
        indexed_sources = ("obsidian",)

        def is_connected(self):
            return True

        def disconnect(self):
            pass

    with KnowledgeStore() as store:
        with SyncEngine(pipeline=IngestionPipeline(store=store)) as engine:
            engine._save_checkpoint("obsidian", 17, cursor="keep-me")

    def fail_purge(self, sources):
        raise RuntimeError("simulated purge failure")

    monkeypatch.setattr(KnowledgeStore, "delete_by_sources", fail_purge)
    _instances["obsidian"] = FakeObsidian()
    try:
        response = app.post("/v1/connectors/obsidian/disconnect")
        assert response.status_code == 500
        with KnowledgeStore() as store:
            with SyncEngine(pipeline=IngestionPipeline(store=store)) as engine:
                checkpoint = engine.get_checkpoint("obsidian")
                assert checkpoint is not None
                assert checkpoint["items_synced"] == 17
                assert checkpoint["cursor"] == "keep-me"
                engine.reset_checkpoint("obsidian")
    finally:
        _instances.pop("obsidian", None)


def test_sync_status(app):
    """GET /v1/connectors/obsidian/sync returns a response with a state field."""
    resp = app.get("/v1/connectors/obsidian/sync")
    assert resp.status_code == 200
    data = resp.json()
    assert "state" in data
    assert data["connector_id"] == "obsidian"


def test_trigger_sync(app, tmp_path: Path) -> None:
    """POST /v1/connectors/obsidian/sync triggers an incremental sync.

    The endpoint is intentionally fire-and-forget — it starts the sync in
    a background thread and returns immediately with ``status=started``.
    Sync progress is observable via the separate ``GET .../sync`` endpoint.
    """
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "note.md").write_text("# Test note\n\nContent here.")
    app.post("/v1/connectors/obsidian/connect", json={"path": str(vault)})
    resp = app.post("/v1/connectors/obsidian/sync")
    assert resp.status_code == 200
    data = resp.json()
    assert data["connector_id"] == "obsidian"
    assert data["status"] in {"started", "already_syncing"}


# ---------------------------------------------------------------------------
# Connect-time credential validation (GH #409): the /connect endpoint must
# reject invalid credentials with HTTP 400 and never persist (or overwrite)
# anything on disk when validation fails.
# ---------------------------------------------------------------------------


def test_connect_slack_bot_token_returns_400(app, tmp_path: Path) -> None:
    """POST connect with an xoxb- token is rejected 400 and writes nothing."""
    from alp.connectors.slack_connector import SlackConnector
    from alp.server.connectors_router import _instances

    creds = tmp_path / "slack.json"
    _instances["slack"] = SlackConnector(credentials_path=str(creds))
    try:
        resp = app.post(
            "/v1/connectors/slack/connect", json={"token": "xoxb-fake-token"}
        )
        assert resp.status_code == 400
        assert "xoxb" in resp.json()["detail"].lower()
        assert not creds.exists()
    finally:
        _instances.pop("slack", None)


def test_connect_granola_invalid_key_returns_400_keeps_existing(
    app, tmp_path: Path
) -> None:
    """A bad Granola key is rejected 400 and the existing credential survives."""
    import json
    from unittest.mock import patch

    from alp.connectors.granola import GranolaConnector, GranolaKeyError
    from alp.server.connectors_router import _instances

    # Without a registered class the router reloads the connector modules,
    # which undoes the patch below and sent the key to the real Granola API.
    _register("granola", GranolaConnector)
    creds = tmp_path / "granola.json"
    creds.write_text(json.dumps({"token": "grl_real_existing_key"}))
    _instances["granola"] = GranolaConnector(credentials_path=str(creds))
    try:
        with patch(
            "alp.connectors.granola._granola_api_validate_key",
            side_effect=GranolaKeyError(
                "Invalid API key. Check your key in Granola Settings → API."
            ),
        ):
            resp = app.post(
                "/v1/connectors/granola/connect",
                json={"code": "fake-key-12345"},
            )
        assert resp.status_code == 400
        assert "Invalid API key" in resp.json()["detail"]
        # The previously-working credential must be untouched.
        assert json.loads(creds.read_text())["token"] == "grl_real_existing_key"
    finally:
        _instances.pop("granola", None)


def _register(connector_id: str, cls: type) -> None:
    """Register *cls* so the router does not reload connector modules.

    A reload re-executes each module and would undo a monkeypatch on its
    module-level API helpers.
    """
    from alp.core.registry import ConnectorRegistry

    if not ConnectorRegistry.contains(connector_id):
        ConnectorRegistry.register_value(connector_id, cls)


def test_connect_notion_token_is_checked_and_saved(
    app, tmp_path: Path, monkeypatch
) -> None:
    """Regression: a Notion secret sent as ``token`` went into the private
    ``_token`` attribute: never checked, never saved, gone after a restart."""
    from alp.connectors.notion import NotionConnector
    from alp.server.connectors_router import _instances

    _register("notion", NotionConnector)
    creds = tmp_path / "notion.json"
    checked: list[str] = []
    monkeypatch.setattr("alp.connectors.notion._notion_api_check_token", checked.append)
    instance = NotionConnector(credentials_path=str(creds))
    instance.sync = lambda **_kwargs: iter(())
    _instances["notion"] = instance
    try:
        resp = app.post("/v1/connectors/notion/connect", json={"token": "ntn_pasted"})

        assert resp.status_code == 200, resp.text
        assert resp.json()["connected"] is True
        assert checked == ["ntn_pasted"]
        assert instance._token == ""
        assert json.loads(creds.read_text()) == {"token": "ntn_pasted"}
        assert NotionConnector(credentials_path=str(creds)).is_connected() is True
    finally:
        _instances.pop("notion", None)


def test_connect_dropbox_refused_token_returns_400_and_saves_nothing(
    app, tmp_path: Path, monkeypatch
) -> None:
    """Regression: a pasted Dropbox token was saved without a check."""
    from alp.connectors.dropbox import DropboxConnector, DropboxTokenError
    from alp.server.connectors_router import _instances

    _register("dropbox", DropboxConnector)
    creds = tmp_path / "dropbox.json"

    def refuse(token: str) -> None:
        raise DropboxTokenError("The Dropbox access token has expired.")

    monkeypatch.setattr("alp.connectors.dropbox._dropbox_api_check_token", refuse)
    sync_called = False

    def sync(**_kwargs):
        nonlocal sync_called
        sync_called = True
        return iter(())

    instance = DropboxConnector(credentials_path=str(creds))
    instance.sync = sync
    _instances["dropbox"] = instance
    try:
        resp = app.post("/v1/connectors/dropbox/connect", json={"code": "sl.expired"})

        assert resp.status_code == 400
        assert resp.json()["detail"] == "The Dropbox access token has expired."
        assert not creds.exists()
        assert sync_called is False
    finally:
        _instances.pop("dropbox", None)


def test_connect_never_writes_private_connector_fields(app) -> None:
    """Regression: a fallback branch set ``_token``, ``_email`` and
    ``_password`` on any connector that had them, bypassing its own checks."""
    from alp.connectors._stubs import SyncStatus
    from alp.server.connectors_router import _instances

    class LocalSource:
        display_name = "Local source"
        auth_type = "local"

        def __init__(self) -> None:
            self._token = ""
            self._email = ""
            self._password = ""

        def is_connected(self) -> bool:
            return False

        def local_setup_problem(self) -> None:
            return None

        def sync_status(self) -> SyncStatus:
            return SyncStatus()

    class UnroutedTokenSource(LocalSource):
        auth_type = "token"

    _register("private_fields_local", LocalSource)
    _register("private_fields_token", UnroutedTokenSource)
    local = _instances["private_fields_local"] = LocalSource()
    unrouted = _instances["private_fields_token"] = UnroutedTokenSource()
    body = {"token": "t0ken", "email": "me@example.com", "password": "pw"}
    try:
        local_resp = app.post("/v1/connectors/private_fields_local/connect", json=body)
        unrouted_resp = app.post(
            "/v1/connectors/private_fields_token/connect", json=body
        )

        # A local source that finds nothing to read is refused, opt-in undone.
        assert local_resp.status_code == 400, local_resp.text
        assert local_resp.json()["detail"] == (
            "Local source found nothing it can read on this Mac."
        )
        assert unrouted_resp.status_code == 400
        assert "cannot be connected here" in unrouted_resp.json()["detail"]
        for instance in (local, unrouted):
            assert (instance._token, instance._email, instance._password) == (
                "",
                "",
                "",
            )
    finally:
        _instances.pop("private_fields_local", None)
        _instances.pop("private_fields_token", None)


@pytest.mark.parametrize(
    ("connector_id", "filename", "payload", "expected"),
    [
        (
            "github_notifications",
            "github.json",
            {"token": "ghp_test"},
            {"token": "ghp_test"},
        ),
        ("oura", "oura.json", {"token": "oura_test"}, {"token": "oura_test"}),
        (
            "weather",
            "weather.json",
            {"token": "weather_key", "config": {"location": "Boston,US"}},
            {"api_key": "weather_key", "location": "Boston,US"},
        ),
    ],
)
def test_connect_persists_generic_token_connector_credentials(
    app,
    tmp_path: Path,
    monkeypatch,
    connector_id: str,
    filename: str,
    payload: dict,
    expected: dict,
) -> None:
    """The generic token panel must actually configure each token connector."""

    from alp.connectors.github_notifications import GitHubNotificationsConnector
    from alp.connectors.oura import OuraConnector
    from alp.connectors.weather import WeatherConnector
    from alp.core.registry import ConnectorRegistry
    from alp.server.connectors_router import _instances

    path = tmp_path / filename
    constructors = {
        "github_notifications": lambda: GitHubNotificationsConnector(
            token_path=str(path)
        ),
        "oura": lambda: OuraConnector(token_path=str(path)),
        "weather": lambda: WeatherConnector(token_path=str(path)),
    }
    instance = constructors[connector_id]()
    ConnectorRegistry.register_value(connector_id, type(instance))
    validators = {
        "github_notifications": (
            "alp.connectors.github_notifications._github_api_get",
            [],
        ),
        "oura": ("alp.connectors.oura._oura_api_get", {}),
        "weather": ("alp.connectors.weather._weather_api_get", {}),
    }
    target, result = validators[connector_id]
    monkeypatch.setattr(target, lambda *args, **kwargs: result)
    # The endpoint deliberately starts an asynchronous initial sync.  Replace
    # it with an empty iterator so this endpoint test never reaches a real API.
    instance.sync = lambda **_kwargs: iter(())
    _instances[connector_id] = instance
    try:
        resp = app.post(f"/v1/connectors/{connector_id}/connect", json=payload)
        assert resp.status_code == 200, resp.text
        assert resp.json()["connected"] is True
        assert json.loads(path.read_text()) == expected
        if os.name != "nt":
            assert stat.S_IMODE(path.stat().st_mode) == 0o600
    finally:
        _instances.pop(connector_id, None)


def test_invalid_token_is_not_persisted_or_synced(app, tmp_path, monkeypatch) -> None:
    """Validation failure preserves an existing credential byte-for-byte."""
    from alp.connectors.github_notifications import (
        GitHubNotificationsConnector,
    )
    from alp.core.registry import ConnectorRegistry
    from alp.server.connectors_router import _instances

    path = tmp_path / "github.json"
    original = '{"token":"known-good"}'
    path.write_text(original, encoding="utf-8")
    instance = GitHubNotificationsConnector(token_path=str(path))
    ConnectorRegistry.register_value("github_notifications", type(instance))
    sync_called = False

    def sync(**kwargs):
        nonlocal sync_called
        sync_called = True
        return iter(())

    instance.sync = sync
    monkeypatch.setattr(
        "alp.connectors.github_notifications._github_api_get",
        lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("401 Unauthorized")),
    )
    _instances["github_notifications"] = instance
    try:
        response = app.post(
            "/v1/connectors/github_notifications/connect",
            json={"token": "bad-token"},
        )
        assert response.status_code == 400
        assert path.read_text(encoding="utf-8") == original
        assert sync_called is False
    finally:
        _instances.pop("github_notifications", None)


def test_connect_weather_requires_location(app, tmp_path: Path) -> None:
    """Weather must not report connected with an API key it cannot use."""
    from alp.connectors.weather import WeatherConnector
    from alp.server.connectors_router import _instances

    path = tmp_path / "weather.json"
    _instances["weather"] = WeatherConnector(token_path=str(path))
    try:
        resp = app.post("/v1/connectors/weather/connect", json={"token": "weather_key"})
        assert resp.status_code == 400
        assert "location" in resp.json()["detail"].lower()
        assert not path.exists()
    finally:
        _instances.pop("weather", None)


def test_connect_news_rss_requires_and_persists_feeds(app, tmp_path: Path) -> None:
    """A local connector with required setup cannot claim success for ``{}``."""
    from alp.connectors.news_rss import NewsRSSConnector
    from alp.server.connectors_router import _instances

    path = tmp_path / "news_rss.json"
    instance = NewsRSSConnector(config_path=str(path))
    instance.sync = lambda **_kwargs: iter(())
    _instances["news_rss"] = instance
    try:
        assert app.post("/v1/connectors/news_rss/connect", json={}).status_code == 400
        resp = app.post(
            "/v1/connectors/news_rss/connect",
            json={"config": {"feeds": [{"url": "https://example.com/feed.xml"}]}},
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["connected"] is True
        assert json.loads(path.read_text())["feeds"] == [
            {"name": "example.com", "url": "https://example.com/feed.xml"}
        ]
    finally:
        _instances.pop("news_rss", None)


def test_gmail_rate_limiting_is_reported_as_rate_limited(app, monkeypatch):
    """The Google MCP session gives up on HTTP 429 with a RuntimeError that
    names the status; the router shows the short rate-limit message."""

    from alp.connectors._stubs import SyncStatus
    from alp.connectors.sync_engine import SyncEngine
    from alp.server.connectors_router import _instances

    class QuotaConnector:
        connector_id = "gmail"
        display_name = "Gmail"
        auth_type = "oauth"

        def is_connected(self):
            return True

        def sync_status(self):
            return SyncStatus()

    def fail_sync(*args, **kwargs):
        raise RuntimeError(
            "Gmail is rate limiting ALP (HTTP 429). Wait a few minutes and sync again."
        )

    monkeypatch.setattr(SyncEngine, "sync", fail_sync)
    _instances["gmail"] = QuotaConnector()
    try:
        assert app.post("/v1/connectors/gmail/sync").status_code == 200
        error_shown = _wait_for_sync_error(app, "gmail")
        assert error_shown == "Rate limited — wait a minute and try again."
    finally:
        _instances.pop("gmail", None)


def test_setup_required_error_is_shown_unchanged(app, monkeypatch) -> None:
    """A Google 403 names the APIs to enable; the generic "Permission denied"
    text derived from "403" would hide that."""
    from alp.connectors._stubs import SyncStatus
    from alp.connectors.oauth import SetupRequiredError
    from alp.connectors.sync_engine import SyncEngine
    from alp.server.connectors_router import _instances

    class DriveConnector:
        connector_id = "gdrive"
        display_name = "Google Drive"
        auth_type = "oauth"

        def is_connected(self):
            return True

        def sync_status(self):
            return SyncStatus()

    error = SetupRequiredError(
        "Google refused the Google Drive request (HTTP 403). Enable the Google "
        "Drive MCP API (drivemcp.googleapis.com)."
    )

    def fail_sync(*args, **kwargs):
        raise error

    monkeypatch.setattr(SyncEngine, "sync", fail_sync)
    _instances["gdrive"] = DriveConnector()
    try:
        assert app.post("/v1/connectors/gdrive/sync").status_code == 200
        error_shown = _wait_for_sync_error(app, "gdrive")
        assert error_shown == str(error)
    finally:
        _instances.pop("gdrive", None)


def test_oauth_callback_escapes_reflected_error(app) -> None:
    """The provider ``error`` parameter is attacker-chosen; never render it raw.

    Any page can open the loopback callback URL, and the CSP allows inline
    script, so an unescaped value runs in the ALP origin.
    """
    import alp.connectors.oauth as oauth_mod
    from alp.server.connectors_router import _issue_oauth_state

    payload = "<img src=x onerror=alert(document.domain)>"
    with patch.object(
        oauth_mod, "get_client_credentials", lambda _provider: ("cid", "secret")
    ):
        state = _issue_oauth_state("google", "gdrive", "http://testserver/cb")
    resp = app.get(
        "/v1/connectors/oauth/google/callback",
        params={"error": payload, "state": state},
    )

    assert resp.status_code == 400
    assert payload not in resp.text
    assert "&lt;img src=x onerror=alert(document.domain)&gt;" in resp.text


def test_oauth_callback_escapes_token_exchange_error(app, monkeypatch) -> None:
    """Exchange failures echo exception text, which must be escaped too."""
    import alp.connectors.oauth as oauth_mod

    payload = "<script>alert(1)</script>"

    def fail_exchange(*_args, **_kwargs):
        raise RuntimeError(payload)

    monkeypatch.setattr(
        oauth_mod, "get_client_credentials", lambda _provider: ("cid", "secret")
    )
    monkeypatch.setattr(oauth_mod, "_exchange_token", fail_exchange)
    from alp.server.connectors_router import _issue_oauth_state

    state = _issue_oauth_state("google", "gdrive", "http://testserver/cb")
    resp = app.get(
        "/v1/connectors/oauth/google/callback",
        params={"code": "c", "state": state},
    )

    assert resp.status_code == 500
    assert "Token Exchange Failed" in resp.text
    assert payload not in resp.text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in resp.text


def test_shared_google_callback_redeems_only_google_states(app) -> None:
    """Every Google card shares ``/v1/connectors/oauth/google/callback``; a
    state issued for another provider is refused there, and spent."""
    import alp.connectors.oauth as oauth_mod
    from alp.server.connectors_router import _issue_oauth_state

    state = _issue_oauth_state("microsoft", "outlook", "http://testserver/cb")
    with patch.object(oauth_mod, "_exchange_token") as exchange:
        wrong = app.get(
            "/v1/connectors/oauth/google/callback",
            params={"code": "c", "state": state},
        )
        replay = app.get(
            "/v1/connectors/oauth/microsoft/callback",
            params={"code": "c", "state": state},
        )

    assert wrong.status_code == 400
    assert "invalid or has expired" in wrong.text
    assert replay.status_code == 400
    exchange.assert_not_called()


def test_every_google_card_shows_the_same_redirect_uri(app) -> None:
    uris = {
        connector_id: app.get(f"/v1/connectors/{connector_id}").json()["oauth_setup"][
            "redirect_uri"
        ]
        for connector_id in (
            "gmail",
            "gdrive",
            "gcalendar",
            "gcontacts",
            "google_tasks",
        )
    }
    assert set(uris.values()) == {
        "http://testserver/v1/connectors/oauth/google/callback"
    }, uris


# ---------------------------------------------------------------------------
# Mail connectors own their KnowledgeStore source
# ---------------------------------------------------------------------------


def _count_chunks(source: str) -> int:
    from alp.connectors.store import KnowledgeStore

    with KnowledgeStore() as store:
        row = store._conn.execute(
            "SELECT COUNT(*) FROM knowledge_chunks WHERE source = ?", (source,)
        ).fetchone()
    return int(row[0])


@pytest.mark.parametrize(
    ("connector_id", "module", "class_name"),
    [
        ("outlook", "alp.connectors.outlook", "OutlookConnector"),
        ("imap", "alp.connectors.imap", "IMAPConnector"),
    ],
)
def test_mail_connector_counts_and_purges_its_own_source(
    app, tmp_path: Path, connector_id: str, module: str, class_name: str
) -> None:
    """Regression: outlook and imap counted ``gmail`` chunks as theirs, and
    disconnecting them purged ``gmail`` and left their own rows behind."""
    import importlib

    from alp.connectors._stubs import SyncStatus
    from alp.connectors.store import KnowledgeStore
    from alp.server.connectors_router import _instances

    class Disconnected:
        indexed_sources = ("gmail",)

        def is_connected(self):
            return False

        def sync_status(self):
            return SyncStatus()

    connector_cls = getattr(importlib.import_module(module), class_name)
    _instances[connector_id] = connector_cls(
        credentials_path=str(tmp_path / f"{connector_id}.json")
    )
    # No Gmail connector is connected, so nothing keeps ``gmail`` rows alive
    # except the mail connector no longer claiming them.
    _instances["gmail"] = Disconnected()
    _instances["gmail_imap"] = Disconnected()
    try:
        with KnowledgeStore() as store:
            for index in range(2):
                store.store(
                    content=f"{connector_id} message {index}",
                    source=connector_id,
                    doc_type="email",
                    doc_id=f"{connector_id}:<m{index}@example.org>",
                )
            store.store(
                content="gmail message that is not theirs",
                source="gmail",
                doc_type="email",
                doc_id=f"gmail:<kept-{connector_id}@example.org>",
            )
        gmail_before = _count_chunks("gmail")

        listed = {
            c["connector_id"]: c for c in app.get("/v1/connectors").json()["connectors"]
        }
        assert listed[connector_id]["chunks"] == 2

        response = app.post(f"/v1/connectors/{connector_id}/disconnect")
        assert response.status_code == 200, response.text
        assert _count_chunks(connector_id) == 0
        assert _count_chunks("gmail") == gmail_before
    finally:
        with KnowledgeStore() as store:
            store.delete_by_sources({connector_id, "gmail"})
        for key in (connector_id, "gmail", "gmail_imap"):
            _instances.pop(key, None)


# ---------------------------------------------------------------------------
# Outlook signs in with Microsoft Graph OAuth
# ---------------------------------------------------------------------------


def test_outlook_connect_runs_the_microsoft_oauth_flow(
    app, tmp_path: Path, monkeypatch
) -> None:
    """The Outlook card posts its Application (client) ID and secret the way
    every OAuth card does. That used to reach an IMAP login with the secret as
    an app password; now it registers the app and runs Microsoft's consent."""
    from urllib.parse import parse_qs, urlsplit

    import alp.connectors.oauth as oauth_mod
    from alp.connectors.outlook import OutlookConnector

    monkeypatch.setattr(oauth_mod, "_CONNECTORS_DIR", tmp_path)
    monkeypatch.delenv("ALP_MICROSOFT_CLIENT_ID", raising=False)
    monkeypatch.delenv("ALP_MICROSOFT_CLIENT_SECRET", raising=False)
    callback = "http://testserver/v1/connectors/oauth/microsoft/callback"

    # What the card's form sends (connectRequestFromInputs).
    resp = app.post(
        "/v1/connectors/outlook/connect",
        json={
            "email": "app-client-id",
            "password": "app-secret",
            "token": "app-client-id:app-secret",
            "code": "app-client-id:app-secret",
        },
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "oauth_required"
    assert resp.json()["oauth_start"] == "/v1/connectors/outlook/oauth/start"
    saved = json.loads((tmp_path / "outlook.json").read_text())
    assert saved == {"client_id": "app-client-id", "client_secret": "app-secret"}

    detail = app.get("/v1/connectors/outlook").json()
    assert detail["auth_type"] == "oauth"
    assert detail["connected"] is False
    assert detail["oauth_setup"]["provider"] == "microsoft"
    assert detail["oauth_setup"]["redirect_uri"] == callback
    assert detail["oauth_setup"]["has_credentials"] is True

    resp = app.post("/v1/connectors/outlook/oauth/start")
    assert resp.status_code == 200, resp.text
    auth_url = urlsplit(resp.json()["auth_url"])
    query = parse_qs(auth_url.query)
    assert f"{auth_url.scheme}://{auth_url.netloc}{auth_url.path}" == (
        "https://login.microsoftonline.com/common/oauth2/v2.0/authorize"
    )
    assert query["client_id"] == ["app-client-id"]
    assert query["response_type"] == ["code"]
    assert query["scope"] == [
        "offline_access https://graph.microsoft.com/Mail.ReadWrite"
    ]
    assert query["redirect_uri"] == [callback]
    assert "app-secret" not in resp.json()["auth_url"]
    # PKCE: the consent URL carries only the S256 challenge; the verifier
    # stays with the single-use state until the callback redeems the code.
    assert query["code_challenge_method"] == ["S256"]
    challenge = query["code_challenge"][0]

    tokens = {
        "access_token": "graph-access",
        "refresh_token": "graph-refresh",
        "token_type": "Bearer",
        "expires_in": 3599,
    }
    with patch.object(oauth_mod, "_exchange_token", return_value=tokens) as exchange:
        resp = app.get(
            "/v1/connectors/oauth/microsoft/callback",
            params={"code": "auth-code", "state": query["state"][0]},
        )
    assert resp.status_code == 200, resp.text
    assert "Connected!" in resp.text
    provider, code, client_id, client_secret, redirect_uri = exchange.call_args.args
    assert provider.name == "microsoft"
    assert (code, client_id, client_secret, redirect_uri) == (
        "auth-code",
        "app-client-id",
        "app-secret",
        callback,
    )
    verifier = exchange.call_args.kwargs["code_verifier"]
    assert oauth_mod.pkce_challenge(verifier) == challenge
    assert verifier not in auth_url.geturl()

    saved = json.loads((tmp_path / "outlook.json").read_text())
    assert saved["access_token"] == "graph-access"
    assert saved["refresh_token"] == "graph-refresh"
    assert saved["client_secret"] == "app-secret"
    assert OutlookConnector(
        credentials_path=str(tmp_path / "outlook.json")
    ).is_connected()


def test_outlook_sign_ins_get_their_own_pkce_verifier(
    app, tmp_path: Path, monkeypatch
) -> None:
    """Two sign-ins in flight each redeem their code with their own verifier."""
    from urllib.parse import parse_qs, urlsplit

    import alp.connectors.oauth as oauth_mod

    monkeypatch.setattr(oauth_mod, "_CONNECTORS_DIR", tmp_path)
    oauth_mod.save_client_credentials(
        oauth_mod.OAUTH_PROVIDERS["microsoft"], "app-client-id", "app-secret"
    )
    starts = [
        parse_qs(
            urlsplit(
                app.post("/v1/connectors/outlook/oauth/start").json()["auth_url"]
            ).query
        )
        for _ in range(2)
    ]
    assert starts[0]["code_challenge"] != starts[1]["code_challenge"]

    tokens = {"access_token": "graph-access", "refresh_token": "graph-refresh"}
    with patch.object(oauth_mod, "_exchange_token", return_value=tokens) as exchange:
        # Finish the second sign-in first: each state finds its own verifier.
        for query in reversed(starts):
            resp = app.get(
                "/v1/connectors/oauth/microsoft/callback",
                params={"code": "auth-code", "state": query["state"][0]},
            )
            assert resp.status_code == 200, resp.text
    redeemed = [call.kwargs["code_verifier"] for call in exchange.call_args_list]
    assert [oauth_mod.pkce_challenge(v) for v in redeemed] == [
        starts[1]["code_challenge"][0],
        starts[0]["code_challenge"][0],
    ]


def test_outlook_refuses_a_pasted_authorization_code(
    app, tmp_path: Path, monkeypatch
) -> None:
    """A bare code arrives without the PKCE verifier its sign-in kept."""
    import alp.connectors.oauth as oauth_mod
    from alp.connectors.outlook import OutlookConnector
    from alp.server.connectors_router import _instances

    monkeypatch.setattr(oauth_mod, "_CONNECTORS_DIR", tmp_path)
    path = tmp_path / "outlook.json"
    _instances["outlook"] = OutlookConnector(credentials_path=str(path))
    try:
        with patch("httpx.post") as post:
            resp = app.post(
                "/v1/connectors/outlook/connect", json={"code": "M.C507_BAY.2.U.code"}
            )
        assert resp.status_code == 400, resp.text
        assert "PKCE" in resp.json()["detail"]
        assert "alp connect outlook" in resp.json()["detail"]
        post.assert_not_called()
        assert not path.exists()
        # The detail endpoint reports no consent URL it could not honor.
        assert app.get("/v1/connectors/outlook").json()["auth_url"] is None
    finally:
        _instances.pop("outlook", None)


def test_outlook_no_longer_takes_an_email_and_app_password(
    app, tmp_path: Path, monkeypatch
) -> None:
    """Regression: an address and app password went to an IMAP login. Without
    a client pair nothing is stored, nothing signs in and no sync starts."""
    import alp.connectors.oauth as oauth_mod
    from alp.connectors.outlook import OutlookConnector
    from alp.server.connectors_router import _instances

    monkeypatch.setattr(oauth_mod, "_CONNECTORS_DIR", tmp_path)
    path = tmp_path / "outlook.json"
    _instances["outlook"] = OutlookConnector(credentials_path=str(path))
    try:
        resp = app.post(
            "/v1/connectors/outlook/connect",
            json={"email": "me@outlook.com", "password": "app-pass"},
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["connected"] is False
        assert resp.json()["status"] == "pending"
        assert resp.json()["sync_status"] is None
        assert not path.exists()
        assert not (tmp_path / "outlook.json").exists()
    finally:
        _instances.pop("outlook", None)


def test_imap_refuses_an_outlook_address_with_a_pointer_to_outlook(
    app, tmp_path: Path
) -> None:
    """Email (IMAP) no longer picks ``outlook.office365.com`` for Outlook.com,
    Hotmail and Live addresses: the answer names the Outlook source, and
    nothing is stored or synced."""
    from alp.connectors.imap import IMAPConnector
    from alp.server.connectors_router import _instances

    path = tmp_path / "imap.json"
    connector = IMAPConnector(credentials_path=str(path))
    _instances["imap"] = connector
    try:
        with patch.object(connector, "_make_imap_client") as make_client:
            resp = app.post(
                "/v1/connectors/imap/connect",
                json={"email": "me@hotmail.com", "password": "app-pass"},
            )
        assert resp.status_code == 400, resp.text
        assert "Connect the Outlook connector instead" in resp.json()["detail"]
        assert "app-pass" not in resp.text
        make_client.assert_not_called()
        assert not path.exists()
    finally:
        _instances.pop("imap", None)


# ---------------------------------------------------------------------------
# Filesystem connectors: a validated folder, saved under the config dir
# ---------------------------------------------------------------------------


def _filesystem_source(kind: str, root: Path) -> Path:
    folder = root / f"{kind}-folder"
    folder.mkdir()
    if kind == "whatsapp":
        (folder / "WhatsApp Chat with Alice.txt").write_text(
            "1/15/24, 10:30 AM - Alice: Hey, how are you?\n", encoding="utf-8"
        )
    else:
        (folder / "note.md").write_text("# Note\n\nBody.\n", encoding="utf-8")
    return folder


@pytest.mark.parametrize("connector_id", ["obsidian", "whatsapp"])
def test_connect_filesystem_connector_saves_folder_across_restart(
    app, tmp_path: Path, monkeypatch, connector_id: str
) -> None:
    """Regression: WhatsApp could not be connected from the UI (the router set
    ``_vault_path``), and neither folder survived a server restart."""
    from alp.core.registry import ConnectorRegistry
    from alp.server.connectors_router import _ensure_connectors_registered, _instances

    home = tmp_path / "alp-home"
    monkeypatch.setenv("ALP_HOME", str(home))
    folder = _filesystem_source(connector_id, tmp_path)
    _ensure_connectors_registered()
    instance = ConnectorRegistry.get(connector_id)()
    instance.sync = lambda **_kwargs: iter(())
    _instances[connector_id] = instance
    settings = home / "connectors" / f"{connector_id}.json"
    try:
        response = app.post(
            f"/v1/connectors/{connector_id}/connect", json={"path": str(folder)}
        )
        assert response.status_code == 200, response.text
        assert response.json()["connected"] is True
        assert json.loads(settings.read_text()) == {"path": str(folder.resolve())}
        if os.name != "nt":
            assert stat.S_IMODE(settings.stat().st_mode) == 0o600

        # A restart drops every cached instance; the new one reads the folder.
        _instances.pop(connector_id)
        assert app.get(f"/v1/connectors/{connector_id}").json()["connected"] is True

        assert app.post(f"/v1/connectors/{connector_id}/disconnect").status_code == 200
        assert not settings.exists()
        _instances.pop(connector_id)
        assert app.get(f"/v1/connectors/{connector_id}").json()["connected"] is False
    finally:
        _instances.pop(connector_id, None)


@pytest.mark.parametrize("connector_id", ["obsidian", "whatsapp"])
@pytest.mark.parametrize(
    ("make_path", "message"),
    [
        (lambda folder: None, "A folder path is required"),
        (lambda folder: "  ", "A folder path is required"),
        (lambda folder: "relative/folder", "relative"),
        (lambda folder: f"{folder}/../{folder.name}", "'..'"),
        (lambda folder: f"{folder}/missing", "Folder not found"),
    ],
)
def test_connect_filesystem_connector_rejects_unusable_paths(
    app, tmp_path: Path, monkeypatch, connector_id: str, make_path, message: str
) -> None:
    from alp.server.connectors_router import _instances

    home = tmp_path / "alp-home"
    monkeypatch.setenv("ALP_HOME", str(home))
    folder = _filesystem_source(connector_id, tmp_path)
    _instances.pop(connector_id, None)
    try:
        response = app.post(
            f"/v1/connectors/{connector_id}/connect",
            json={"path": make_path(folder)},
        )
        assert response.status_code == 400
        assert message in response.json()["detail"]
        assert not (home / "connectors" / f"{connector_id}.json").exists()
        assert app.get(f"/v1/connectors/{connector_id}").json()["connected"] is False
    finally:
        _instances.pop(connector_id, None)


def test_connect_whatsapp_reports_a_folder_without_exports(
    app, tmp_path: Path, monkeypatch
) -> None:
    from alp.server.connectors_router import _instances

    monkeypatch.setenv("ALP_HOME", str(tmp_path / "alp-home"))
    _instances.pop("whatsapp", None)
    try:
        response = app.post(
            "/v1/connectors/whatsapp/connect", json={"path": str(tmp_path)}
        )
        assert response.status_code == 400
        assert "No WhatsApp chat exports" in response.json()["detail"]
    finally:
        _instances.pop("whatsapp", None)


@pytest.fixture
def folder_connector(app, monkeypatch):
    """The Obsidian or WhatsApp connector as a fresh, disconnected install."""
    from alp.server.connectors_router import _ensure_connectors_registered, _instances

    monkeypatch.delenv("ALP_WORKSPACE", raising=False)
    _ensure_connectors_registered()

    def reset() -> None:
        for connector_id in ("obsidian", "whatsapp"):
            response = app.post(f"/v1/connectors/{connector_id}/disconnect")
            assert response.status_code == 200, response.text
            _instances.pop(connector_id, None)

    reset()
    yield app
    reset()


def _connect_and_sync(app, connector_id: str, payload: dict) -> dict:
    """Connect and wait for the sync that starts; returns the sync status."""
    response = app.post(f"/v1/connectors/{connector_id}/connect", json=payload)
    assert response.status_code == 200, response.text
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        status = app.get(f"/v1/connectors/{connector_id}/sync").json()
        if status["state"] != "syncing":
            assert status["error"] is None
            return status
        time.sleep(0.01)
    pytest.fail("the sync did not finish")


def _doc_ids(source: str) -> set[str]:
    from alp.connectors.store import KnowledgeStore

    with KnowledgeStore() as store:
        rows = store._conn.execute(
            "SELECT doc_id FROM knowledge_chunks WHERE source = ?", (source,)
        ).fetchall()
    return {row[0] for row in rows}


# -- Who may choose a folder ------------------------------------------------


@pytest.mark.parametrize("connector_id", ["obsidian", "whatsapp"])
@pytest.mark.parametrize("exists", [True, False])
def test_an_api_key_alone_cannot_choose_a_folder(
    folder_connector, tmp_path: Path, connector_id: str, exists: bool
) -> None:
    """Regression: any API client could connect any folder of the server and
    read its files back through chat. The answer must not even say whether
    the folder exists."""
    from fastapi.testclient import TestClient

    folder = _filesystem_source(connector_id, tmp_path)
    client = TestClient(folder_connector.app)  # no operator session
    path = folder if exists else tmp_path / "missing"

    response = client.post(
        f"/v1/connectors/{connector_id}/connect", json={"path": str(path)}
    )

    assert response.status_code == 401
    assert "operator session" in response.json()["detail"]
    detail = client.get(f"/v1/connectors/{connector_id}").json()
    assert detail["connected"] is False
    assert _doc_ids(connector_id) == set()


def test_a_server_without_operator_sessions_refuses_folders(
    folder_connector, tmp_path: Path
) -> None:
    from alp.server.operator import OperatorAuthority

    state = folder_connector.app.state
    state.operator_authority = OperatorAuthority(bootstrap=None, local=False)

    response = folder_connector.post(
        "/v1/connectors/obsidian/connect", json={"path": str(tmp_path)}
    )

    assert response.status_code == 403
    assert "not available on this server" in response.json()["detail"]


def test_workspace_roots_admit_folders_inside_and_refuse_outside(
    folder_connector, tmp_path: Path, monkeypatch
) -> None:
    from fastapi.testclient import TestClient

    work = tmp_path / "work"
    vault = work / "vault"
    vault.mkdir(parents=True)
    (vault / "in.md").write_text("inside")
    outside = tmp_path / "work-private"  # shares the root's name as a prefix
    outside.mkdir()
    (work / "link").symlink_to(outside)
    monkeypatch.setenv("ALP_WORKSPACE", os.pathsep.join(["", str(work)]))
    client = TestClient(folder_connector.app)

    for refused in (outside, work / "link", work / ".." / outside.name):
        response = client.post(
            "/v1/connectors/obsidian/connect", json={"path": str(refused)}
        )
        assert response.status_code == 403, refused
    _connect_and_sync(client, "obsidian", {"path": str(vault)})

    assert _doc_ids("obsidian") == {"obsidian:in.md"}


@pytest.mark.parametrize("connector_id", ["obsidian", "whatsapp"])
def test_alp_data_directory_is_refused_even_for_the_operator(
    folder_connector, tmp_path: Path, monkeypatch, connector_id: str
) -> None:
    home = tmp_path / "alp-home"
    (home / "connectors").mkdir(parents=True)
    (home / "notes.txt").write_text("1/15/24, 10:30 AM - Alice: secret\n")
    (tmp_path / "link").symlink_to(home)
    monkeypatch.setenv("ALP_HOME", str(home))
    paths = [home, home / "connectors", tmp_path / "link"]
    if (tmp_path / "ALP-HOME").exists():  # a case-insensitive disk
        paths.append(tmp_path / "ALP-HOME")

    for path in paths:
        response = folder_connector.post(
            f"/v1/connectors/{connector_id}/connect", json={"path": str(path)}
        )
        assert response.status_code == 403, path
        assert "own data directory" in response.json()["detail"]


# -- Who may connect a source without a credential ---------------------------


def test_only_public_local_connectors_are_open_to_every_client(app) -> None:
    """A new ``local`` connector needs the operator until it says otherwise."""
    from alp.core.registry import ConnectorRegistry
    from alp.server.connectors_router import _ensure_connectors_registered

    _ensure_connectors_registered()
    local = {
        key: connector
        for key in ConnectorRegistry.keys()
        if getattr(connector := ConnectorRegistry.get(key), "auth_type", "") == "local"
        and connector.__module__.startswith("alp.connectors.")
    }

    assert {k for k, c in local.items() if c.public_source} == {
        "hackernews",
        "news_rss",
    }
    assert {"imessage", "apple_mail", "apple_notes", "icloud_drive"} <= set(local)


@pytest.mark.parametrize("connector_id", ["imessage", "apple_notes", "icloud_drive"])
def test_an_api_key_alone_cannot_connect_a_private_local_source(
    app, connector_id: str, monkeypatch, tmp_path: Path
) -> None:
    """Regression: any API client could connect iMessage and read the messages
    back through chat and search."""
    from fastapi.testclient import TestClient

    from alp.connectors import _local_access
    from alp.server.connectors_router import _ensure_connectors_registered

    monkeypatch.setenv("ALP_HOME", str(tmp_path))
    # A workspace root admits folders, not the apps of this computer.
    monkeypatch.setenv("ALP_WORKSPACE", str(tmp_path))
    connected: list[str] = []
    monkeypatch.setattr(
        _local_access, "connect_local", lambda cid, _instance: connected.append(cid)
    )
    _ensure_connectors_registered()
    url = f"/v1/connectors/{connector_id}/connect"

    refused = TestClient(app.app).post(url, json={})

    assert refused.status_code == 401
    assert "operator session" in refused.json()["detail"]
    assert connected == []

    assert app.post(url, json={}).status_code == 200
    assert connected == [connector_id]


def test_any_client_may_connect_hacker_news(app, monkeypatch) -> None:
    from fastapi.testclient import TestClient

    from alp.connectors import _local_access
    from alp.server.connectors_router import _ensure_connectors_registered

    connected: list[str] = []
    monkeypatch.setattr(
        _local_access, "connect_local", lambda cid, _instance: connected.append(cid)
    )
    _ensure_connectors_registered()

    response = TestClient(app.app).post("/v1/connectors/hackernews/connect", json={})

    assert response.status_code == 200
    assert connected == ["hackernews"]


# -- Pointing a connected source elsewhere ----------------------------------


def test_changing_the_folder_replaces_the_index(
    folder_connector, tmp_path: Path
) -> None:
    """Regression: the new vault was synced from the old vault's watermark, so
    notes older than the last sync were never indexed, and the old vault's
    notes stayed searchable."""
    old, new = tmp_path / "old", tmp_path / "new"
    old.mkdir()
    new.mkdir()
    (old / "a.md").write_text("from the old vault")
    (new / "b.md").write_text("from the new vault")
    os.utime(new / "b.md", (1_600_000_000, 1_600_000_000))
    _connect_and_sync(folder_connector, "obsidian", {"path": str(old)})
    assert _doc_ids("obsidian") == {"obsidian:a.md"}

    status = _connect_and_sync(folder_connector, "obsidian", {"path": str(new)})

    assert _doc_ids("obsidian") == {"obsidian:b.md"}
    assert status["items_synced"] == 1


def test_connecting_the_same_folder_again_purges_nothing(
    folder_connector, tmp_path: Path
) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "a.md").write_text("kept")
    link = tmp_path / "link"
    link.symlink_to(vault)
    _connect_and_sync(folder_connector, "obsidian", {"path": str(vault)})

    with patch("alp.connectors.purge.purge_connector_data") as purge:
        _connect_and_sync(folder_connector, "obsidian", {"path": f" {vault}/ "})
        _connect_and_sync(folder_connector, "obsidian", {"path": str(link)})

    purge.assert_not_called()
    assert _doc_ids("obsidian") == {"obsidian:a.md"}


def test_a_refused_new_folder_keeps_the_old_index(
    folder_connector, tmp_path: Path
) -> None:
    exports = _filesystem_source("whatsapp", tmp_path)
    empty = tmp_path / "empty"
    empty.mkdir()
    _connect_and_sync(folder_connector, "whatsapp", {"path": str(exports)})
    indexed = _doc_ids("whatsapp")
    assert indexed

    for path in (empty, tmp_path / "missing"):
        response = folder_connector.post(
            "/v1/connectors/whatsapp/connect", json={"path": str(path)}
        )
        assert response.status_code == 400

    assert _doc_ids("whatsapp") == indexed
    assert folder_connector.get("/v1/connectors/whatsapp").json()["connected"] is True


def test_changing_the_folder_reports_a_failed_cleanup(
    folder_connector, tmp_path: Path
) -> None:
    old, new = tmp_path / "old", tmp_path / "new"
    old.mkdir()
    new.mkdir()
    _connect_and_sync(folder_connector, "obsidian", {"path": str(old)})

    with patch(
        "alp.connectors.purge.purge_connector_data",
        side_effect=RuntimeError("disk is read-only"),
    ):
        response = folder_connector.post(
            "/v1/connectors/obsidian/connect", json={"path": str(new)}
        )

    assert response.status_code == 500
    assert "disk is read-only" in response.json()["detail"]
    assert "Disconnect and connect again" in response.json()["detail"]


class _BlockingSync:
    """Replaces a connector's ``sync`` with one that waits to be released."""

    def __init__(self, instance) -> None:
        from alp.connectors._stubs import Document

        self.started = threading.Event()
        self.released = threading.Event()
        self.runs = 0
        real_sync = instance.sync

        def sync(**kwargs):
            self.runs += 1
            if self.runs > 1:
                yield from real_sync(**kwargs)
                return
            self.started.set()
            self.released.wait(timeout=10)
            yield Document(
                doc_id="obsidian:late.md",
                source="obsidian",
                doc_type="note",
                content="written by the old sync",
            )

        instance.sync = sync


def test_changing_the_folder_stops_the_running_sync_first(
    folder_connector, tmp_path: Path, monkeypatch
) -> None:
    from alp.server import connectors_router

    old, new = tmp_path / "old", tmp_path / "new"
    old.mkdir()
    new.mkdir()
    (new / "b.md").write_text("from the new vault")
    instance = _fresh_instance("obsidian")
    blocking = _BlockingSync(instance)
    connect = "/v1/connectors/obsidian/connect"
    try:
        assert folder_connector.post(connect, json={"path": str(old)}).is_success
        assert blocking.started.wait(timeout=5)

        # A sync that does not stop in time: nothing changes.
        monkeypatch.setattr(connectors_router, "_SYNC_STOP_TIMEOUT_SECONDS", 0.05)
        response = folder_connector.post(connect, json={"path": str(new)})
        assert response.status_code == 409
        assert instance._vault_path == str(old.resolve())
    finally:
        blocking.released.set()
    monkeypatch.undo()
    assert folder_connector.post("/v1/connectors/obsidian/disconnect").is_success

    # One that does stop writes nothing more, and the new folder is synced.
    blocking = _BlockingSync(instance)
    assert folder_connector.post(connect, json={"path": str(old)}).is_success
    assert blocking.started.wait(timeout=5)
    threading.Timer(0.1, blocking.released.set).start()
    _connect_and_sync(folder_connector, "obsidian", {"path": str(new)})

    assert _doc_ids("obsidian") == {"obsidian:b.md"}


def test_a_refused_new_folder_resumes_the_sync_it_stopped(
    folder_connector, tmp_path: Path
) -> None:
    exports = _filesystem_source("whatsapp", tmp_path)
    empty = tmp_path / "empty"
    empty.mkdir()
    blocking = _BlockingSync(_fresh_instance("whatsapp"))
    connect = "/v1/connectors/whatsapp/connect"
    assert folder_connector.post(connect, json={"path": str(exports)}).is_success
    assert blocking.started.wait(timeout=5)
    threading.Timer(0.1, blocking.released.set).start()

    assert folder_connector.post(connect, json={"path": str(empty)}).status_code == 400

    deadline = time.monotonic() + 5
    while not _doc_ids("whatsapp") and time.monotonic() < deadline:
        time.sleep(0.01)
    assert blocking.runs == 2
    assert len(_doc_ids("whatsapp")) == 1


def _fresh_instance(connector_id: str):
    from alp.core.registry import ConnectorRegistry
    from alp.server.connectors_router import _instances

    _instances[connector_id] = ConnectorRegistry.get(connector_id)()
    return _instances[connector_id]


@pytest.mark.parametrize(
    ("payload", "purged"),
    [
        ({"email": "other@example.com", "password": "pw"}, True),
        ({"code": "other@example.com:pw"}, True),
        (
            {
                "email": "me@example.com",
                "password": "pw",
                "host": "mail.example.net",
            },
            True,
        ),
        # A new app password for the same mailbox keeps its index.
        ({"email": " Me@Example.com ", "password": "new"}, False),
        (
            {
                "email": "me@example.com",
                "password": "new",
                "host": "IMAP.example.com",
            },
            False,
        ),
        # Nothing is saved without a password, so nothing may be deleted.
        ({"email": "other@example.com"}, False),
        ({}, False),
    ],
)
def test_changing_the_mailbox_replaces_the_index(
    folder_connector, monkeypatch, payload: dict, purged: bool
) -> None:
    """Regression: another mailbox was synced from the old one's watermark, and
    the old mail stayed searchable."""
    from alp.connectors import oauth
    from alp.connectors.imap import IMAPConnector
    from alp.connectors.pipeline import IngestionPipeline
    from alp.connectors.store import KnowledgeStore
    from alp.connectors.sync_engine import SyncEngine

    monkeypatch.setattr(
        IMAPConnector, "_open_authenticated_imap", lambda self, *args: object()
    )
    monkeypatch.setattr(IMAPConnector, "_close_imap", staticmethod(lambda imap: None))
    monkeypatch.setattr(IMAPConnector, "sync", lambda self, **kwargs: iter(()))
    instance = _fresh_instance("imap")
    saved = Path(instance._credentials_path)
    monkeypatch.setattr(oauth, "_CONNECTORS_DIR", saved.parent)
    oauth.save_tokens(
        str(saved),
        {
            "email": "me@example.com",
            "password": "pw",
            "imap_host": "imap.example.com",
            "validated": True,
        },
    )
    synced_at = "2026-10-01T08:00:00+00:00"
    with KnowledgeStore() as store:
        store.store("old mail", source="imap", doc_id="imap:1", source_id="1")
        with SyncEngine(IngestionPipeline(store)) as engine:
            engine._save_checkpoint("imap", 1, last_sync=synced_at)
    seen: list[str | None] = []
    monkeypatch.setattr(
        SyncEngine,
        "sync",
        lambda self, connector, **kwargs: seen.append(
            (self.get_checkpoint("imap") or {}).get("last_sync")
        ),
    )
    try:
        _connect_and_sync(folder_connector, "imap", payload)

        assert _doc_ids("imap") == (set() if purged else {"imap:1"})
        assert seen == [None if purged else synced_at]
    finally:
        folder_connector.post("/v1/connectors/imap/disconnect")


# ---------------------------------------------------------------------------
# Connect must not block the event loop
# ---------------------------------------------------------------------------


def _on_event_loop() -> bool:
    import asyncio

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


@pytest.mark.parametrize(
    ("connector_id", "method", "payload"),
    [
        ("github_notifications", "set_token", {"token": "test-token"}),
        ("oura", "set_token", {"token": "test-token"}),
        (
            "weather",
            "configure",
            {"token": "test-key", "config": {"location": "Boston,US"}},
        ),
        (
            "news_rss",
            "configure",
            {"config": {"feeds": [{"url": "https://example.com/feed.xml"}]}},
        ),
        ("obsidian", "set_path", {"path": "/vault"}),
        ("whatsapp", "set_path", {"path": "/exports"}),
    ],
)
def test_connect_runs_validation_off_the_event_loop(
    app, connector_id: str, method: str, payload: dict
) -> None:
    """Regression: ``set_token`` and ``configure`` (HTTP, DNS) ran on the loop."""
    from alp.core.registry import ConnectorRegistry
    from alp.server.connectors_router import _ensure_connectors_registered, _instances

    calls: list[bool] = []

    def record(*_args, **_kwargs) -> None:
        calls.append(_on_event_loop())

    _ensure_connectors_registered()
    instance = ConnectorRegistry.get(connector_id)()
    setattr(instance, method, record)
    instance.is_connected = lambda: False
    _instances[connector_id] = instance
    try:
        response = app.post(f"/v1/connectors/{connector_id}/connect", json=payload)
        assert response.status_code == 200, response.text
        assert calls == [False]
    finally:
        _instances.pop(connector_id, None)


def test_disconnect_runs_off_the_event_loop(app) -> None:
    """Disconnect joins the sync worker (up to 5 s), deletes credentials and
    purges SQLite rows; it shares the lifecycle lock with connect, which now
    validates in a worker thread. None of that may hold up the event loop."""
    from alp.connectors._stubs import SyncStatus
    from alp.server.connectors_router import _instances

    calls: list[bool] = []

    class RecordingConnector:
        indexed_sources = ("obsidian",)

        def is_connected(self):
            return False

        def disconnect(self):
            calls.append(_on_event_loop())

        def sync_status(self):
            return SyncStatus()

    _instances["obsidian"] = RecordingConnector()
    try:
        response = app.post("/v1/connectors/obsidian/disconnect")
        assert response.status_code == 200, response.text
        assert calls == [False]
    finally:
        _instances.pop("obsidian", None)


def test_read_endpoints_run_off_the_event_loop(app) -> None:
    """Regression: listing, detail and sync status were ``async def`` handlers
    that called ``is_connected()`` and ``sync_status()`` on the event loop.
    Apple Music's status runs osascript with a 10 s timeout."""
    from alp.connectors._stubs import SyncStatus
    from alp.server.connectors_router import _instances

    calls: dict[str, list[bool]] = {"is_connected": [], "sync_status": []}

    class RecordingConnector:
        connector_id = "obsidian"
        display_name = "Obsidian"
        auth_type = "local"
        indexed_sources = ("obsidian",)

        def is_connected(self):
            calls["is_connected"].append(_on_event_loop())
            return False

        def sync_status(self):
            calls["sync_status"].append(_on_event_loop())
            return SyncStatus()

        def mcp_tools(self):
            return []

    _instances["obsidian"] = RecordingConnector()
    try:
        assert app.get("/v1/connectors").status_code == 200
        assert app.get("/v1/connectors/obsidian").status_code == 200
        assert app.get("/v1/connectors/obsidian/sync").status_code == 200
    finally:
        _instances.pop("obsidian", None)
    assert calls["is_connected"] and not any(calls["is_connected"])
    assert calls["sync_status"] and not any(calls["sync_status"])


def test_reconnect_required_error_is_shown_unchanged(app, monkeypatch) -> None:
    """A credential that cannot be refreshed reaches the user as written, not
    as one of the generic messages derived from words like "Unauthorized"."""
    from alp.connectors._stubs import SyncStatus
    from alp.connectors.oauth import ReconnectRequiredError
    from alp.connectors.sync_engine import SyncEngine
    from alp.server.connectors_router import _instances

    class ExpiredConnector:
        connector_id = "strava"
        display_name = "Strava"
        auth_type = "oauth"

        def is_connected(self):
            return True

        def sync_status(self):
            return SyncStatus()

    error = ReconnectRequiredError("Strava", "Strava says Unauthorized.")

    def fail_sync(*args, **kwargs):
        raise error

    monkeypatch.setattr(SyncEngine, "sync", fail_sync)
    _instances["strava"] = ExpiredConnector()
    try:
        assert app.post("/v1/connectors/strava/sync").status_code == 200
        error_shown = _wait_for_sync_error(app, "strava")
        assert error_shown == str(error)
        assert "Disconnect Strava and connect it again." in error_shown
    finally:
        _instances.pop("strava", None)


# ---------------------------------------------------------------------------
# Local connectors: Connect is the user's opt-in
# ---------------------------------------------------------------------------


@pytest.fixture
def notes_on_a_mac(tmp_path: Path, monkeypatch):
    """Apple Notes reading a NoteStore in tmp_path, on a Mac, with no sync."""
    from alp.connectors import _apple
    from alp.connectors.apple_notes import AppleNotesConnector
    from alp.server.connectors_router import _instances

    monkeypatch.setattr(_apple, "is_macos", lambda: True)
    _register("apple_notes", AppleNotesConnector)
    synced: list[bool] = []

    def make(db_path: Path) -> AppleNotesConnector:
        instance = AppleNotesConnector(db_path=str(db_path))

        def sync(**_kwargs):
            synced.append(True)
            return iter(())

        instance.sync = sync
        _instances["apple_notes"] = instance
        return instance

    yield make, synced
    _instances.pop("apple_notes", None)


def test_connect_local_stores_the_opt_in_and_syncs(
    app, tmp_path: Path, notes_on_a_mac
) -> None:
    """Regression: a local connector counted as connected as soon as its data
    existed, so every agent got its write tools without the user asking."""
    from alp.connectors import _local_access

    make, synced = notes_on_a_mac
    db = tmp_path / "NoteStore.sqlite"
    db.touch()  # SQLite opens an empty file as an empty database
    instance = make(db)
    assert instance.is_connected() is False
    listed = app.get("/v1/connectors/apple_notes").json()
    assert listed["connected"] is False and listed["tools"] == []

    resp = app.post("/v1/connectors/apple_notes/connect", json={})

    assert resp.status_code == 200, resp.text
    assert resp.json()["connected"] is True
    assert resp.json()["sync_status"] is not None
    assert _local_access.granted("apple_notes") is True
    assert instance.is_connected() is True
    deadline = time.monotonic() + _THREAD_TIMEOUT
    while not synced and time.monotonic() < deadline:
        time.sleep(0.01)
    assert synced == [True]


def test_connect_local_refused_with_the_setup_problem(
    app, tmp_path: Path, notes_on_a_mac
) -> None:
    """macOS refuses the open (no Full Disk Access): 400 with what to fix."""
    from alp.connectors import _local_access

    make, synced = notes_on_a_mac
    refused = tmp_path / "NoteStore.sqlite"
    refused.mkdir()  # exists, but SQLite can't open it
    make(refused)

    resp = app.post("/v1/connectors/apple_notes/connect", json={})

    assert resp.status_code == 400
    assert "Full Disk Access" in resp.json()["detail"]
    assert _local_access.granted("apple_notes") is False
    assert synced == []


def test_connect_local_refused_when_the_data_is_missing(
    app, tmp_path: Path, notes_on_a_mac
) -> None:
    from alp.connectors import _local_access

    make, _ = notes_on_a_mac
    make(tmp_path / "missing" / "NoteStore.sqlite")

    resp = app.post("/v1/connectors/apple_notes/connect", json={})

    assert resp.status_code == 400
    assert resp.json()["detail"].startswith("The Notes data was not found")
    assert _local_access.granted("apple_notes") is False


def test_disconnect_local_revokes_the_opt_in_and_purges(
    app, tmp_path: Path, notes_on_a_mac
) -> None:
    from alp.connectors import _local_access
    from alp.connectors.store import KnowledgeStore

    make, _ = notes_on_a_mac
    db = tmp_path / "NoteStore.sqlite"
    db.touch()
    instance = make(db)
    _local_access.grant("apple_notes")
    with KnowledgeStore() as store:
        store.store(
            content="Indexed note",
            source="apple_notes",
            doc_type="note",
            doc_id="apple_notes:1",
        )

    resp = app.post("/v1/connectors/apple_notes/disconnect")

    assert resp.status_code == 200, resp.text
    assert _local_access.granted("apple_notes") is False
    assert instance.is_connected() is False
    with KnowledgeStore() as store:
        row = store._conn.execute(
            "SELECT COUNT(*) FROM knowledge_chunks WHERE source = 'apple_notes'"
        ).fetchone()
    assert row[0] == 0

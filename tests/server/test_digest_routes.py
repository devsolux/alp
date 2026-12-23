"""Tests for /api/digest endpoints."""

from __future__ import annotations

import asyncio
import threading
from datetime import UTC, datetime

import pytest

pytest.importorskip("fastapi", reason="alp[server] not installed")

from alp.agents.digest_store import DigestArtifact, DigestStore


@pytest.fixture()
def store(tmp_path):
    db_path = str(tmp_path / "digest.db")
    s = DigestStore(db_path=db_path)
    s.save(
        DigestArtifact(
            text="Good morning sir.",
            audio_path=tmp_path / "digest.mp3",
            sections={"messages": "3 emails"},
            sources_used=["gmail"],
            generated_at=datetime.now(UTC),
            model_used="test",
            voice_used="alp",
        )
    )
    # Write fake audio file
    (tmp_path / "digest.mp3").write_bytes(b"fake-mp3")
    yield s
    s.close()


def _make_app(db_path: str):
    """Create a FastAPI app with the digest router using get_latest as fallback."""
    from unittest.mock import patch

    from fastapi import FastAPI

    from alp.agents.digest_store import DigestStore
    from alp.server.digest_routes import create_digest_router

    # Patch get_today to fall back to get_latest — avoids timezone issues in CI
    original_get_today = DigestStore.get_today

    def _get_today_or_latest(self, timezone_name="UTC"):
        result = original_get_today(self, timezone_name=timezone_name)
        if result is None:
            return self.get_latest()
        return result

    app = FastAPI()
    with patch.object(DigestStore, "get_today", _get_today_or_latest):
        app.include_router(create_digest_router(db_path=db_path))
    return app


def test_get_digest(store, tmp_path):
    from fastapi.testclient import TestClient

    app = _make_app(str(tmp_path / "digest.db"))
    client = TestClient(app)
    resp = client.get("/api/digest")
    assert resp.status_code == 200
    data = resp.json()
    assert data["text"] == "Good morning sir."
    assert data["sources_used"] == ["gmail"]


def test_get_digest_audio(store, tmp_path):
    from fastapi.testclient import TestClient

    app = _make_app(str(tmp_path / "digest.db"))
    client = TestClient(app)
    resp = client.get("/api/digest/audio")
    assert resp.status_code == 200
    assert resp.content == b"fake-mp3"


def test_get_digest_404(tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from alp.server.digest_routes import create_digest_router

    app = FastAPI()
    app.include_router(create_digest_router(db_path=str(tmp_path / "empty.db")))

    client = TestClient(app)
    resp = client.get("/api/digest")
    assert resp.status_code == 404


def test_get_history(store, tmp_path):
    from fastapi.testclient import TestClient

    app = _make_app(str(tmp_path / "digest.db"))
    client = TestClient(app)
    resp = client.get("/api/digest/history")
    assert resp.status_code == 200
    data = resp.json()
    assert len(data) == 1
    assert data[0]["voice_used"] == "alp"


def test_generate_runs_entire_alp_lifecycle_on_one_worker(tmp_path, monkeypatch):
    """Construction, ask, and cleanup all stay off the event-loop thread."""
    from alp.server import digest_routes

    calls: list[tuple[str, int]] = []

    class FakeALP:
        def __init__(self):
            calls.append(("init", threading.get_ident()))

        def __enter__(self):
            calls.append(("enter", threading.get_ident()))
            return self

        def ask(self, prompt, *, agent):
            calls.append(("ask", threading.get_ident()))
            assert prompt == "Generate my morning digest"
            assert agent == "morning_digest"
            return "digest"

        def __exit__(self, exc_type, exc, tb):
            calls.append(("exit", threading.get_ident()))

    monkeypatch.setattr("alp.sdk.ALP", FakeALP)
    router = digest_routes.create_digest_router(db_path=str(tmp_path / "digest.db"))
    endpoint = next(
        route.endpoint for route in router.routes if route.path.endswith("/generate")
    )

    async def exercise():
        loop_thread = threading.get_ident()
        response = await endpoint()
        return loop_thread, response

    loop_thread, response = asyncio.run(exercise())

    assert response == {"status": "ok", "text": "digest"}
    assert [name for name, _thread in calls] == ["init", "enter", "ask", "exit"]
    assert len({thread for _name, thread in calls}) == 1
    assert calls[0][1] != loop_thread


@pytest.fixture()
def schedule_client(tmp_path, monkeypatch):
    """Digest router whose config writes and scheduler calls stay in tmp_path."""
    from fastapi.testclient import TestClient

    config_path = tmp_path / "config.toml"
    config_path.write_text('[server]\nhost = "127.0.0.1"\n', encoding="utf-8")
    monkeypatch.setattr("alp.cli.digest_cmd.DEFAULT_CONFIG_PATH", config_path)
    scheduled: list[str] = []
    monkeypatch.setattr(
        "alp.server.digest_routes._create_scheduler_task",
        lambda cron, _tz: scheduled.append(cron),
    )
    monkeypatch.setattr("alp.server.digest_routes._cancel_scheduler_tasks", lambda: 0)
    client = TestClient(_make_app(str(tmp_path / "digest.db")))
    return client, config_path, scheduled


def test_a_digest_without_audio_is_a_404(tmp_path):
    """An empty path reads back as ``.``, a directory that exists."""
    from pathlib import Path

    from fastapi.testclient import TestClient

    db_path = str(tmp_path / "digest.db")
    store = DigestStore(db_path=db_path)
    store.save(
        DigestArtifact(
            text="No voice today.",
            audio_path=Path(""),
            sections={},
            sources_used=[],
            generated_at=datetime.now(UTC),
            model_used="test",
            voice_used="",
        )
    )
    store.close()
    client = TestClient(_make_app(db_path), raise_server_exceptions=False)

    assert client.get("/api/digest").json()["audio_available"] is False
    assert client.get("/api/digest/audio").status_code == 404


def test_the_schedule_reads_back_what_was_saved(schedule_client, monkeypatch):
    from alp.core.config import load_config

    client, config_path, _ = schedule_client
    monkeypatch.setenv("ALP_CONFIG", str(config_path))
    load_config.cache_clear()
    try:
        assert client.get("/api/digest/schedule").json()["enabled"] is False

        client.post(
            "/api/digest/schedule", json={"enabled": True, "cron": "30 6 * * 1-5"}
        )

        assert client.get("/api/digest/schedule").json() == {
            "enabled": True,
            "cron": "30 6 * * 1-5",
        }
    finally:
        load_config.cache_clear()


def test_update_schedule_persists_valid_cron(schedule_client):
    import tomllib

    client, config_path, scheduled = schedule_client

    resp = client.post(
        "/api/digest/schedule", json={"enabled": True, "cron": "30 6 * * 1-5"}
    )

    assert resp.status_code == 200
    saved = tomllib.loads(config_path.read_text(encoding="utf-8"))
    assert saved["digest"] == {"enabled": True, "schedule": "30 6 * * 1-5"}
    assert saved["server"]["host"] == "127.0.0.1"
    assert scheduled == ["30 6 * * 1-5"]


@pytest.mark.parametrize(
    "cron",
    [
        # Closes the TOML string and appends a table of the caller's choosing.
        '0 7 * * *"\n[server]\nhost = "0.0.0.0',
        'every "morning"',
        "0 7 * * *\\",
        "not a cron",
        "",
    ],
)
def test_update_schedule_rejects_invalid_cron_without_writing(schedule_client, cron):
    client, config_path, scheduled = schedule_client
    before = config_path.read_text(encoding="utf-8")

    resp = client.post("/api/digest/schedule", json={"enabled": True, "cron": cron})

    assert resp.status_code == 422
    assert config_path.read_text(encoding="utf-8") == before
    assert scheduled == []

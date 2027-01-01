"""Regressions for blocking work exposed through async server routes."""

from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace
from unittest.mock import patch

import pytest

pytest.importorskip("fastapi", reason="alp[server] not installed")

from alp.cli.scan_cmd import PrivacyScanner  # noqa: E402
from alp.server.api_routes import _iterate_sync_stream  # noqa: E402
from alp.server.routes import security_scan  # noqa: E402


def test_security_scan_runs_on_worker_thread() -> None:
    calls: list[int] = []

    def run_all(_self):
        calls.append(threading.get_ident())
        return [
            SimpleNamespace(
                name="test",
                status="ok",
                message="safe",
                platform="all",
            )
        ]

    async def exercise():
        loop_thread = threading.get_ident()
        result = await security_scan()
        return loop_thread, result

    with patch.object(PrivacyScanner, "run_all", run_all):
        loop_thread, result = asyncio.run(exercise())

    assert calls and calls[0] != loop_thread
    assert result["findings"][0]["name"] == "test"


def test_sync_stream_cancellation_waits_for_next_before_close() -> None:
    started = threading.Event()
    release = threading.Event()
    closed = threading.Event()
    executing = threading.Event()

    class BlockingIterator:
        def __iter__(self):
            return self

        def __next__(self):
            executing.set()
            started.set()
            release.wait(timeout=2)
            executing.clear()
            return "late token"

        def close(self):
            assert not executing.is_set()
            closed.set()

    async def exercise() -> None:
        stream = _iterate_sync_stream(BlockingIterator())
        pending = asyncio.create_task(anext(stream))
        while not started.is_set():
            await asyncio.sleep(0)

        pending.cancel()
        timer = threading.Timer(0.05, release.set)
        timer.start()
        try:
            with pytest.raises(asyncio.CancelledError):
                await pending
        finally:
            timer.cancel()

        assert closed.is_set()

    asyncio.run(exercise())


def _served(engine, **kwargs):
    from alp.core.config import ALPConfig
    from alp.server.app import create_app

    config = ALPConfig()
    config.traces.enabled = False
    config.security.enabled = False
    return create_app(engine, "m", config=config, **kwargs)


def _client(app):
    import httpx

    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://localhost"
    )


def _request(app, method: str, path: str, body=None) -> None:
    """Send one request with the event loop in this thread."""

    async def exercise() -> None:
        async with _client(app) as client:
            await client.request(method, path, json=body)

    asyncio.run(exercise())


def test_health_checks_share_one_engine_probe_off_the_event_loop() -> None:
    from unittest.mock import MagicMock

    calls: list[int] = []
    release = threading.Event()

    def slow_health() -> bool:
        calls.append(threading.get_ident())
        assert release.wait(timeout=10)
        return True

    engine = MagicMock(engine_id="ollama")
    engine.health.side_effect = slow_health
    app = _served(engine)

    async def exercise() -> list[int]:
        async with _client(app) as client:
            probes = [asyncio.create_task(client.get("/health")) for _ in range(5)]
            while not calls:
                await asyncio.sleep(0.01)
            # The engine is still being asked, and the server answers others.
            info = await asyncio.wait_for(client.get("/v1/info"), timeout=5)
            assert info.status_code == 200
            release.set()
            return [(await probe).status_code for probe in probes]

    assert asyncio.run(exercise()) == [200] * 5
    assert len(calls) == 1
    assert calls[0] != threading.get_ident()


def test_health_asks_the_engine_again_once_the_answer_expires(monkeypatch) -> None:
    from alp.server.routes import HealthProbe

    answers = iter([False, True])
    engine = SimpleNamespace(health=lambda: next(answers))
    monkeypatch.setattr(HealthProbe, "TTL_SECONDS", 0.0)
    probe = HealthProbe()

    async def exercise() -> tuple[bool, bool]:
        return await probe.check(engine), await probe.check(engine)

    assert asyncio.run(exercise()) == (False, True)


def test_memory_context_is_built_off_the_event_loop() -> None:
    from unittest.mock import MagicMock

    threads: dict[str, int] = {}
    engine = MagicMock(engine_id="ollama")
    engine.generate.return_value = {"content": "ok", "usage": {}}
    memory_service = MagicMock()

    def list_facts():
        threads["facts"] = threading.get_ident()
        return []

    memory_service.list_facts.side_effect = list_facts
    app = _served(engine, memory_backend=MagicMock(), memory_service=memory_service)
    app.state.config.agent.context_from_memory = True

    def inject_context(query, messages, backend, **kwargs):
        threads["context"] = threading.get_ident()
        return messages

    async def exercise() -> int:
        async with _client(app) as client:
            response = await client.post(
                "/v1/chat/completions",
                json={"model": "m", "messages": [{"role": "user", "content": "hi"}]},
            )
        return response.status_code

    with patch("alp.tools.storage.context.inject_context", inject_context):
        assert asyncio.run(exercise()) == 200

    assert set(threads) == {"facts", "context"}
    assert threading.get_ident() not in threads.values()


def test_a_slow_channel_does_not_stop_other_requests() -> None:
    from unittest.mock import MagicMock

    started, release = threading.Event(), threading.Event()
    bridge = MagicMock()

    def slow_send(channel, content, *, conversation_id=""):
        started.set()
        # Times out when the send itself holds up the event loop.
        return release.wait(timeout=2)

    bridge.send.side_effect = slow_send
    app = _served(MagicMock(engine_id="ollama"), channel_bridge=bridge)

    async def exercise() -> tuple[int, int]:
        async with _client(app) as client:
            message = {"channel": "sendblue", "content": "hi"}
            sending = asyncio.create_task(
                client.post("/v1/channels/send", json=message)
            )
            while not started.is_set():
                await asyncio.sleep(0.01)
            info = await client.get("/v1/info")
            release.set()
            return info.status_code, (await sending).status_code

    assert asyncio.run(exercise()) == (200, 200)


@pytest.mark.parametrize(
    ("method", "path", "body", "blocking_call"),
    [
        ("GET", "/v1/telemetry/stats", None, "alp.server.api_routes.telemetry_db_path"),
        (
            "GET",
            "/v1/telemetry/energy",
            None,
            "alp.server.api_routes.telemetry_db_path",
        ),
        ("GET", "/metrics", None, "alp.server.api_routes.telemetry_db_path"),
        ("GET", "/v1/usage", None, "alp.server.storage_paths.telemetry_db_path"),
        (
            "POST",
            "/v1/telemetry/reset",
            None,
            "alp.server.storage_paths.telemetry_db_path",
        ),
        (
            "POST",
            "/v1/feedback",
            {"trace_id": "t", "score": 1},
            "alp.server.api_routes.traces_db_path",
        ),
    ],
)
def test_database_routes_run_off_the_event_loop(
    tmp_path, method, path, body, blocking_call
) -> None:
    from unittest.mock import MagicMock

    threads: list[int] = []

    def db_path(config):
        threads.append(threading.get_ident())
        return tmp_path / "missing.db"

    app = _served(MagicMock(engine_id="ollama"))

    with patch(blocking_call, db_path):
        _request(app, method, path, body)

    assert threads
    assert threading.get_ident() not in threads


@pytest.mark.parametrize(
    ("path", "blocking_call"),
    [
        ("/v1/speech/health", "speech_backend.health"),
        ("/v1/traces", "trace_store.list_traces"),
        ("/v1/traces/t", "trace_store.get"),
        ("/v1/approvals/pending", "approval_broker.store.expire_stale"),
        ("/v1/approvals/a", "approval_broker.store.get_action"),
    ],
)
def test_routes_ask_their_backend_off_the_event_loop(path, blocking_call) -> None:
    """Whisper's health check, for one, can download the model."""
    from unittest.mock import MagicMock

    threads: list[int] = []

    def record(*args, **kwargs):
        threads.append(threading.get_ident())
        return None

    app = _served(MagicMock(engine_id="ollama"))
    name, _, method = blocking_call.partition(".")
    backend = MagicMock(backend_id="whisper")
    backend.configure_mock(**{f"{method}.side_effect": record})
    setattr(app.state, name, backend)

    _request(app, "GET", path)

    assert threads
    assert threading.get_ident() not in threads


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        (
            "POST",
            "/v1/chat/completions",
            {"model": "new:1b", "messages": [{"role": "user", "content": "hi"}]},
        ),
        (
            "POST",
            "/v1/chat/completions",
            {
                "model": "new:1b",
                "messages": [{"role": "user", "content": "hi"}],
                "tools": [{"type": "function", "function": {"name": "f"}}],
            },
        ),
        ("POST", "/v1/models/load", {"model": "new:1b"}),
        ("GET", "/v1/models", None),
    ],
)
def test_engines_list_their_models_off_the_event_loop(method, path, body) -> None:
    """A model that ``MultiEngine`` does not know yet makes it ask every engine."""
    from unittest.mock import MagicMock

    from alp.engine._stubs import StreamChunk
    from alp.engine.multi import MultiEngine

    threads: list[int] = []
    known: list[str] = []

    def list_models() -> list[str]:
        threads.append(threading.get_ident())
        return list(known)

    async def stream_full(messages, **kwargs):
        yield StreamChunk(content="ok")

    async def local_models() -> list[str]:
        return ["new:1b"]

    engine = MagicMock(engine_id="lmstudio", is_cloud=False)
    engine.list_models.side_effect = list_models
    engine.stream_full = stream_full
    app = _served(MultiEngine([("lmstudio", engine)]))
    threads.clear()
    if method == "POST":
        known.append("new:1b")
        if path == "/v1/chat/completions":
            body = {**body, "stream": True}

    with patch("alp.server.cloud_router.list_local_models", local_models):
        _request(app, method, path, body)

    assert threads
    assert threading.get_ident() not in threads

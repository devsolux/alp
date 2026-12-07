"""App-level MCP runtime: lazy creation, shared use and shutdown order.

Also covers the app-owned memory backend, which shares the same shutdown
sequence (drain managed workers, then close what the app owns).
"""

from __future__ import annotations

import json
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

pytest.importorskip("fastapi", reason="fastapi required for server route tests")

FAKE_SERVER = str(Path(__file__).resolve().parents[1] / "mcp" / "fake_mcp_server.py")


def _config_with_fake_server(tmp_path):
    from alp.core.config import ALPConfig

    config = ALPConfig()
    config.traces.enabled = False
    config.tools.mcp.servers = json.dumps(
        [
            {
                "name": "cfg",
                "command": sys.executable,
                "args": [FAKE_SERVER],
                "env": {"FAKE_MCP_NAME": "cfg"},
            }
        ]
    )
    config._config_dir = tmp_path
    return config


def test_lazy_runtime_is_created_once_and_shared(tmp_path, monkeypatch) -> None:
    from alp.mcp.secrets import McpSecretStore
    from alp.server.mcp_routes import get_mcp_runtime

    monkeypatch.setattr(
        "alp.mcp.secrets.default_secrets_path", lambda: tmp_path / "s.json"
    )
    state = SimpleNamespace(
        mcp_runtime=None,
        config=_config_with_fake_server(tmp_path),
        agent_manager=None,
        mcp_bind_host=None,
        _mcp_runtime_lock=threading.Lock(),
    )
    results: list = []
    threads = [
        threading.Thread(target=lambda: results.append(get_mcp_runtime(state)))
        for _ in range(4)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    try:
        assert len(results) == 4
        assert len({id(r) for r in results}) == 1
        runtime = results[0]
        assert state.mcp_runtime is runtime
        assert isinstance(runtime.secret_store, McpSecretStore)
        # An unknown bind address is treated as reachable from the network.
        assert runtime.policy.mode == "restricted"
        assert [t.spec.name for t in runtime.config_tools()] == ["echo"]
    finally:
        results[0].close()


def test_no_runtime_is_created_while_shutting_down() -> None:
    from alp.server.mcp_routes import get_mcp_runtime

    state = SimpleNamespace(
        mcp_runtime=None,
        _managed_runtime_stopping=True,
        _mcp_runtime_lock=threading.Lock(),
    )
    assert get_mcp_runtime(state) is None


def test_explicit_bind_host_selects_local_policy(tmp_path, monkeypatch) -> None:
    from alp.server.mcp_routes import get_mcp_runtime

    monkeypatch.setattr(
        "alp.mcp.secrets.default_secrets_path", lambda: tmp_path / "s.json"
    )
    state = SimpleNamespace(
        mcp_runtime=None,
        config=_config_with_fake_server(tmp_path),
        mcp_bind_host="127.0.0.1",
        _mcp_runtime_lock=threading.Lock(),
    )
    runtime = get_mcp_runtime(state)
    try:
        assert runtime.policy.mode == "local"
    finally:
        runtime.close()


def test_app_shutdown_stops_scheduler_before_closing_the_mcp_runtime() -> None:
    """Shutdown quiesces and drains every user of the shared MCP runtime."""

    from fastapi.testclient import TestClient

    from alp.core.config import ALPConfig
    from alp.server.agent_manager_routes import _start_managed_worker
    from alp.server.app import create_app

    events: list[str] = []
    release_worker = threading.Event()
    worker_finished = threading.Event()

    class _Scheduler:
        def request_stop(self):
            events.append("scheduler-stop")

        def wait_stopped(self, timeout=10):
            events.append("scheduler-wait")
            return True

    runtime = MagicMock()
    memory_backend = MagicMock()
    channel_bridge = MagicMock()

    def _close_runtime():
        events.append("mcp")
        release_worker.set()

    runtime.close.side_effect = _close_runtime
    memory_backend.close.side_effect = lambda: events.append("memory")
    channel_bridge.disconnect.side_effect = lambda: events.append("channel")
    config = ALPConfig()
    config.traces.enabled = False

    app = create_app(
        MagicMock(),
        "test-model",
        config=config,
        channel_bridge=channel_bridge,
        agent_scheduler=_Scheduler(),
        mcp_runtime=runtime,
        memory_backend=memory_backend,
        own_memory_backend=True,
    )

    def _worker():
        release_worker.wait(timeout=2)
        events.append("worker-finished")
        worker_finished.set()

    _start_managed_worker(app.state, _worker, name="test-managed-worker")

    with TestClient(app):
        pass

    runtime.close.assert_called_once_with()
    memory_backend.close.assert_called_once_with()
    channel_bridge.disconnect.assert_called_once_with()
    assert worker_finished.is_set()
    assert app.state._managed_runtime_stopping is True
    assert app.state._managed_workers == set()
    assert events.index("channel") < events.index("mcp")
    assert events.index("scheduler-stop") < events.index("mcp")
    assert events.index("mcp") < events.index("worker-finished")
    assert events.index("worker-finished") < events.index("memory")
    with pytest.raises(RuntimeError, match="shutting down"):
        _start_managed_worker(app.state, lambda: None, name="too-late-worker")


def test_shutdown_interrupts_a_server_that_hangs_during_initialize(
    tmp_path, monkeypatch
) -> None:
    """Closing the runtime aborts a handshake blocked on transport I/O."""

    from fastapi.testclient import TestClient

    from alp.core.config import ALPConfig
    from alp.mcp import runtime as runtime_module
    from alp.mcp.loader import create_config_runtime
    from alp.server.agent_manager_routes import _start_managed_worker
    from alp.server.app import create_app

    hanging = tmp_path / "hang.py"
    hanging.write_text("import sys, time\nsys.stdin.readline()\ntime.sleep(30)\n")
    mcp_cfg = SimpleNamespace(
        enabled=True,
        servers=json.dumps(
            [{"name": "hang", "command": sys.executable, "args": [str(hanging)]}]
        ),
    )
    runtime = create_config_runtime(mcp_cfg, config_dir=tmp_path, connect=False)
    started = threading.Event()
    real_initialize = runtime_module.MCPClient.initialize

    def _initialize(self, *args, **kwargs):
        started.set()
        return real_initialize(self, *args, **kwargs)

    monkeypatch.setattr(runtime_module.MCPClient, "initialize", _initialize)
    discovery_done = threading.Event()
    outcome: list = []

    def _discover():
        try:
            outcome.append(runtime.config_tools())
        finally:
            discovery_done.set()

    config = ALPConfig()
    config.traces.enabled = False
    app = create_app(MagicMock(), "test-model", config=config, mcp_runtime=runtime)
    _start_managed_worker(app.state, _discover, name="blocking-mcp-discovery")
    assert started.wait(timeout=5)

    with TestClient(app):
        pass

    assert discovery_done.wait(timeout=5)
    assert outcome == [[]]
    assert runtime.closed
    assert runtime.live_clients() == []
    assert app.state._managed_workers == set()


def test_app_shutdown_closes_lazily_created_memory_backend(monkeypatch) -> None:
    """A backend opened by a managed route is owned and closed by the app."""

    from fastapi.testclient import TestClient

    from alp.core.config import ALPConfig
    from alp.server import agent_manager_routes as routes
    from alp.server.app import create_app

    backend = MagicMock()
    monkeypatch.setattr(routes, "_resolve_memory_backend", lambda config: backend)
    config = ALPConfig()
    config.traces.enabled = False
    app = create_app(MagicMock(), "test-model", config=config)

    assert routes._get_or_create_memory_backend(app.state, config) is backend
    assert app.state._owns_memory_backend is True

    with TestClient(app):
        pass

    backend.close.assert_called_once_with()
    assert app.state.memory_backend is None


def test_app_shutdown_keeps_owned_memory_open_for_live_worker(monkeypatch) -> None:
    """A timed-out worker must never resume against a closed backend."""

    from fastapi.testclient import TestClient

    from alp.core.config import ALPConfig
    from alp.server import app as app_module
    from alp.server.agent_manager_routes import _start_managed_worker

    monkeypatch.setattr(app_module, "_MANAGED_SHUTDOWN_GRACE_SECONDS", 0.01)
    monkeypatch.setattr(app_module, "_MANAGED_SHUTDOWN_DRAIN_SECONDS", 0.01)

    release_worker = threading.Event()
    worker_holds_memory_lock = threading.Event()
    shutdown_finished = threading.Event()
    shutdown_errors: list[BaseException] = []
    backend = MagicMock()
    config = ALPConfig()
    config.traces.enabled = False
    app = app_module.create_app(
        MagicMock(),
        "test-model",
        config=config,
        memory_backend=backend,
        own_memory_backend=True,
    )

    def _hold_memory_lock():
        with app.state._memory_backend_lock:
            worker_holds_memory_lock.set()
            release_worker.wait(timeout=2)

    worker = _start_managed_worker(
        app.state,
        _hold_memory_lock,
        name="memory-using-straggler",
    )
    assert worker_holds_memory_lock.wait(timeout=2)

    def _shutdown_app():
        try:
            with TestClient(app):
                pass
        except BaseException as exc:
            shutdown_errors.append(exc)
        finally:
            shutdown_finished.set()

    shutdown_thread = threading.Thread(target=_shutdown_app, daemon=True)
    shutdown_thread.start()

    try:
        assert shutdown_finished.wait(timeout=1)
        assert shutdown_errors == []
        backend.close.assert_not_called()
        assert app.state.memory_backend is backend
        assert app.state._owns_memory_backend is True
    finally:
        release_worker.set()
        worker.join(timeout=2)
        shutdown_thread.join(timeout=2)


def test_app_shutdown_leaves_borrowed_memory_backend_open() -> None:
    """An injected backend remains owned by its caller unless opted in."""

    from fastapi.testclient import TestClient

    from alp.core.config import ALPConfig
    from alp.server.app import create_app

    backend = MagicMock()
    config = ALPConfig()
    config.traces.enabled = False
    app = create_app(
        MagicMock(),
        "test-model",
        config=config,
        memory_backend=backend,
    )

    with TestClient(app):
        pass

    backend.close.assert_not_called()
    assert app.state.memory_backend is backend

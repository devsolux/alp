"""Regression tests for tool selection during ``alp serve`` startup."""

from __future__ import annotations

from pathlib import Path

import pytest

from alp.cli.serve import _resolve_allowed_tools, _resolve_server_cors_origins
from alp.core.config import ALPConfig


@pytest.mark.parametrize(
    "configured",
    [
        "code_interpreter,file_read",
        ["code_interpreter", "file_read"],
    ],
)
def test_tools_enabled_is_used_by_serve(configured):
    config = ALPConfig()
    config.tools.enabled = configured

    allowed, explicit = _resolve_allowed_tools(config)

    assert allowed == {"code_interpreter", "file_read"}
    assert explicit is True


def test_tools_enabled_takes_precedence_over_agent_tools():
    config = ALPConfig()
    config.tools.enabled = "file_read"
    config.agent.tools = "calculator"

    allowed, explicit = _resolve_allowed_tools(config)

    assert allowed == {"file_read"}
    assert explicit is True


def test_agent_tools_is_used_when_tools_enabled_is_unset():
    config = ALPConfig()
    config.agent.tools = "file_read"

    allowed, explicit = _resolve_allowed_tools(config)

    assert allowed == {"file_read"}
    assert explicit is True


def test_serve_defaults_tools_when_no_selection_is_configured():
    allowed, explicit = _resolve_allowed_tools(ALPConfig())

    assert allowed == {"think", "calculator", "web_search"}
    assert explicit is False


def test_cors_environment_overrides_configured_defaults(monkeypatch):
    monkeypatch.setenv(
        "ALP_CORS_ORIGINS",
        " https://frontend.example, https://admin.example ",
    )

    origins = _resolve_server_cors_origins(["http://localhost:5173"])

    assert origins == ["https://frontend.example", "https://admin.example"]


def test_cors_config_is_used_without_environment(monkeypatch):
    monkeypatch.delenv("ALP_CORS_ORIGINS", raising=False)

    origins = _resolve_server_cors_origins(["http://localhost:5173"])

    assert origins == ["http://localhost:5173"]


def _repopulate_cli_registries() -> None:
    """Re-run module registration cleared between tests by conftest."""
    import importlib
    import sys

    import alp.agents  # noqa: F401
    import alp.tools  # noqa: F401
    import alp.tools.storage  # noqa: F401
    from alp.core.registry import AgentRegistry, MemoryRegistry, ToolRegistry

    if not AgentRegistry.keys():
        # Reload only the modules that register agent types. Reloading the
        # others (the manager, the executor) would replace their exception
        # classes while other test modules still hold the old ones.
        for mod_name in list(sys.modules):
            if not mod_name.startswith("alp.agents.") or mod_name.endswith("_stubs"):
                continue
            module = sys.modules[mod_name]
            source = getattr(module, "__file__", None)
            try:
                if source and "AgentRegistry.register" in Path(source).read_text():
                    importlib.reload(module)
            except Exception:
                pass

    if not ToolRegistry.keys():
        for mod_name in list(sys.modules):
            if (
                mod_name.startswith("alp.tools.")
                and not mod_name.endswith("_stubs")
                and not mod_name.endswith("agent_tools")
            ):
                try:
                    importlib.reload(sys.modules[mod_name])
                except Exception:
                    pass

    if not MemoryRegistry.keys():
        for mod_name in list(sys.modules):
            if mod_name.startswith("alp.tools.storage.") and not mod_name.endswith(
                "_stubs"
            ):
                try:
                    importlib.reload(sys.modules[mod_name])
                except Exception:
                    pass


def test_build_serve_tools_wires_memory_llm_and_channel_deps():
    from unittest.mock import MagicMock

    from alp.cli.serve import _build_serve_tools
    from alp.tools.storage._stubs import MemoryBackend, RetrievalResult

    class _InMemoryBackend(MemoryBackend):
        backend_id = "in-memory-test"

        def __init__(self) -> None:
            self._docs: dict[str, str] = {}

        def store(self, content: str, *, source: str = "", metadata=None) -> str:
            doc_id = f"doc-{len(self._docs) + 1}"
            self._docs[doc_id] = content
            return doc_id

        def retrieve(self, query: str, *, top_k: int = 5, **kwargs):
            return [
                RetrievalResult(content=text, score=1.0, source=doc_id)
                for doc_id, text in self._docs.items()
                if query.lower() in text.lower()
            ][:top_k]

        def delete(self, doc_id: str) -> bool:
            return self._docs.pop(doc_id, None) is not None

        def clear(self) -> None:
            self._docs.clear()

    _repopulate_cli_registries()

    config = ALPConfig()
    config.agent.tools = (
        "memory_store,memory_retrieve,memory_search,memory_index,"
        "retrieval,llm,channel_send"
    )
    engine = MagicMock(name="engine")
    channel = MagicMock(name="channel")
    backend = _InMemoryBackend()

    tools = _build_serve_tools(
        config,
        engine=engine,
        model_name="test-model",
        memory_backend=backend,
        channel_backend=channel,
    )
    by_name = {t.spec.name: t for t in tools}

    for name in (
        "memory_store",
        "memory_retrieve",
        "memory_search",
        "memory_index",
        "retrieval",
    ):
        assert by_name[name]._backend is backend

    assert by_name["llm"]._engine is engine
    assert by_name["llm"]._model == "test-model"
    assert by_name["channel_send"]._channel is channel

    stored = by_name["memory_store"].execute(content="remember my car is a blue Beetle")
    assert stored.success, stored.content

    found = by_name["memory_search"].execute(query="blue Beetle")
    assert found.success, found.content
    assert "blue Beetle" in found.content

    retrieved = by_name["retrieval"].execute(query="blue Beetle")
    assert retrieved.success, retrieved.content
    assert "blue Beetle" in retrieved.content


def test_serve_injects_memory_and_channel_backends_into_resolved_tools(
    tmp_path, monkeypatch
):
    import importlib
    from unittest.mock import MagicMock, patch

    from click.testing import CliRunner

    pytest.importorskip("fastapi")
    pytest.importorskip("uvicorn")

    from alp.cli import cli
    from alp.system import ALPSystem

    serve_mod = importlib.import_module("alp.cli.serve")
    _repopulate_cli_registries()

    config = ALPConfig()
    config.agent.tools = "memory_store,memory_search,retrieval,channel_send"
    config.server.agent = "orchestrator"
    config.agent_manager.enabled = True
    config.agent_manager.db_path = str(tmp_path / "agents.db")
    config.sessions.enabled = True
    config.sessions.db_path = str(tmp_path / "sessions.db")
    config.tools.storage.db_path = str(tmp_path / "memory.db")
    config.telemetry.enabled = False
    config.traces.enabled = False
    config.skills.enabled = False
    config.channel.enabled = True
    config.channel.default_channel = "test-channel"
    config.channel.default_agent = "orchestrator"
    config.intelligence.default_model = "test-model"

    engine = MagicMock()
    engine.list_models.return_value = ["test-model"]
    engine.health.return_value = True
    engine.name = "mock"

    memory_backend = MagicMock(name="memory_backend")
    channel_backend = MagicMock(channel_id="test-channel")
    monkeypatch.setattr(
        "alp.tools.storage.factory.create_memory_backend",
        lambda config, key=None: memory_backend,
    )
    monkeypatch.setattr(serve_mod, "load_config", lambda *a, **k: config)
    monkeypatch.setattr(serve_mod, "inject_credentials", lambda: None)
    monkeypatch.setattr(serve_mod, "get_engine", lambda *a, **k: ("mock", engine))
    monkeypatch.setattr(serve_mod, "discover_engines", lambda *a, **k: {})
    monkeypatch.setattr(serve_mod, "discover_models", lambda *a, **k: {})
    monkeypatch.setattr(
        "alp.system.builder.SystemBuilder._resolve_channel",
        lambda *args, **kwargs: channel_backend,
    )

    sec = MagicMock()
    sec.engine = engine
    sec.capability_policy = None
    sec.rate_limiter = None
    sec.audit_logger = None
    monkeypatch.setattr("alp.security.setup_security", lambda *a, **k: sec)

    captured: dict = {}

    def _capture_wire(self, channel):
        captured["channel_system"] = self

    monkeypatch.setattr(ALPSystem, "wire_channel", _capture_wire)
    create_app = MagicMock(return_value=MagicMock())

    with (
        patch("alp.server.app.create_app", create_app),
        patch("alp.server.daemon.run_server", lambda *a, **k: None),
    ):
        result = CliRunner().invoke(cli, ["serve"], catch_exceptions=False)

    assert result.exit_code == 0, result.output

    served_agent = create_app.call_args.kwargs["agent"]
    assert served_agent is not None
    served_tools = {t.spec.name: t for t in served_agent._tools}
    for name in ("memory_store", "memory_search", "retrieval"):
        assert served_tools[name]._backend is memory_backend
    assert served_tools["channel_send"]._channel is channel_backend

    channel_system = captured["channel_system"]
    assert channel_system.memory_backend is memory_backend
    channel_tools = {t.spec.name: t for t in channel_system.tools}
    for name in ("memory_store", "memory_search", "retrieval"):
        assert channel_tools[name]._backend is memory_backend
    assert channel_tools["channel_send"]._channel is channel_backend

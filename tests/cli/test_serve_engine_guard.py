"""``alp serve`` guards and measures all of its engines, each exactly once."""

from __future__ import annotations

import importlib
from unittest.mock import MagicMock, patch

import pytest
from click.testing import CliRunner

from alp.cli import cli
from alp.core.config import ALPConfig
from alp.engine.multi import MultiEngine
from alp.security.guardrails import GuardrailsEngine
from alp.telemetry.instrumented_engine import InstrumentedEngine

pytest.importorskip("fastapi")
pytest.importorskip("uvicorn")

serve_mod = importlib.import_module("alp.cli.serve")


def _engine(name: str, model: str) -> MagicMock:
    engine = MagicMock(name=name)
    engine.engine_id = name
    engine.list_models.return_value = [model]
    engine.health.return_value = True
    return engine


def test_the_composed_engine_has_one_guard_and_one_telemetry_layer(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("ALP_HOME", str(tmp_path))
    config = ALPConfig()
    config.server.host = "127.0.0.1"
    config.agent_manager.enabled = False
    config.telemetry.enabled = False
    config.traces.enabled = False
    config.security.audit_log_path = str(tmp_path / "audit.db")
    config.security.capabilities.enabled = True
    config.tools.storage.db_path = str(tmp_path / "memory.db")
    config.intelligence.default_model = "model-a"
    first, second, cloud = (
        _engine("ollama", "model-a"),
        _engine("vllm", "model-b"),
        _engine("cloud", "gpt-5-mini"),
    )
    monkeypatch.setattr(serve_mod, "load_config", lambda *a, **k: config)
    monkeypatch.setattr(serve_mod, "inject_credentials", lambda: None)
    monkeypatch.setattr(serve_mod, "get_engine", lambda *a, **k: ("ollama", first))
    monkeypatch.setattr(
        serve_mod,
        "discover_engines",
        lambda *a, **k: [("ollama", first), ("vllm", second)],
    )
    monkeypatch.setattr("alp.engine.cloud.provider_key_present", lambda: True)
    monkeypatch.setattr("alp.engine.cloud.CloudEngine", lambda: cloud)
    monkeypatch.setattr(
        "alp.telemetry.energy_monitor.create_energy_monitor", lambda: None
    )
    apps = []

    with patch("alp.server.daemon.run_server", lambda app, **kwargs: apps.append(app)):
        result = CliRunner().invoke(cli, ["serve"], catch_exceptions=False)

    assert result.exit_code == 0, result.output
    telemetry = apps[0].state.engine
    assert isinstance(telemetry, InstrumentedEngine)
    guard = telemetry._inner
    assert isinstance(guard, GuardrailsEngine)
    composed = guard._engine
    assert isinstance(composed, MultiEngine)
    assert composed._engines == [("ollama", first), ("vllm", second), ("cloud", cloud)]

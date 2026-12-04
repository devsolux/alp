"""End-to-end tests for ``alp ask``."""

from __future__ import annotations

import importlib
import json
import logging
from pathlib import Path
from unittest import mock

from click.testing import CliRunner

from alp.cli import cli
from alp.core.config import ALPConfig

# Import the actual module (not the Click command attribute)
_ask_mod = importlib.import_module("alp.cli.ask")


def _mock_engine_response():
    """Return a mock engine that generates a fixed response."""
    return {
        "content": "The answer is 4.",
        "usage": {
            "prompt_tokens": 10,
            "completion_tokens": 5,
            "total_tokens": 15,
        },
        "model": "test-model",
        "finish_reason": "stop",
    }


def _patch_ask(
    monkeypatch, tmp_path, *, engine_result=None, no_engine=False, telemetry=False
):
    """Set up common mocks for ask tests. Telemetry is off unless asked for."""
    # Re-register SimpleAgent after the autouse `_clean_registries` conftest
    # fixture clears it. ``ALPConfig().agent.default_agent`` defaults to
    # ``"simple"``, so ``alp ask "..."`` (no --agent) routes through it.
    from alp.agents.simple import SimpleAgent
    from alp.core.registry import AgentRegistry

    if not AgentRegistry.contains("simple"):
        AgentRegistry.register_value("simple", SimpleAgent)

    cfg = ALPConfig()
    cfg.telemetry.enabled = telemetry
    cfg.telemetry.db_path = str(tmp_path / "telemetry.db")
    cfg.traces.enabled = False

    monkeypatch.setattr(_ask_mod, "load_config", lambda: cfg)

    if no_engine:
        monkeypatch.setattr(_ask_mod, "get_engine", lambda *a, **kw: None)
    else:
        fake_engine = mock.MagicMock()
        fake_engine.engine_id = "mock"
        fake_engine.health.return_value = True
        fake_engine.generate.return_value = engine_result or _mock_engine_response()
        fake_engine.list_models.return_value = ["test-model"]
        monkeypatch.setattr(
            _ask_mod,
            "get_engine",
            lambda *a, **kw: ("mock", fake_engine),
        )
        monkeypatch.setattr(
            _ask_mod,
            "discover_engines",
            lambda c: [("mock", fake_engine)],
        )
        monkeypatch.setattr(
            _ask_mod,
            "discover_models",
            lambda e: {"mock": ["test-model"]},
        )


class TestAskCommand:
    def test_basic_response(self, monkeypatch, tmp_path: Path) -> None:
        _patch_ask(monkeypatch, tmp_path)
        result = CliRunner().invoke(cli, ["ask", "What is 2+2?"])
        assert result.exit_code == 0
        assert "The answer is 4" in result.output

    def test_no_engine_error(self, monkeypatch, tmp_path: Path) -> None:
        _patch_ask(monkeypatch, tmp_path, no_engine=True)
        result = CliRunner().invoke(cli, ["ask", "Hello"])
        assert result.exit_code != 0

    def test_model_override(self, monkeypatch, tmp_path: Path) -> None:
        _patch_ask(monkeypatch, tmp_path)
        result = CliRunner().invoke(cli, ["ask", "-m", "custom-model", "Hello"])
        assert result.exit_code == 0

    def test_json_output(self, monkeypatch, tmp_path: Path) -> None:
        _patch_ask(monkeypatch, tmp_path)
        cfg = _ask_mod.load_config()

        # A startup warning (e.g. missing alp_rust) goes to stderr and
        # must not end up in the JSON on stdout (#1115).
        def _load_config_with_warning():
            logging.getLogger("alp.security").warning("Failed to set up rate limiter")
            return cfg

        monkeypatch.setattr(_ask_mod, "load_config", _load_config_with_warning)
        result = CliRunner().invoke(cli, ["ask", "--json", "Hello"])
        assert result.exit_code == 0
        assert "Failed to set up rate limiter" in result.stderr
        data = json.loads(result.stdout)
        assert "content" in data

    def test_telemetry_recorded(self, monkeypatch, tmp_path: Path) -> None:
        _patch_ask(monkeypatch, tmp_path, telemetry=True)
        CliRunner().invoke(cli, ["ask", "Hello"])
        db_path = tmp_path / "telemetry.db"
        assert db_path.exists()

    def test_telemetry_off_by_default_records_nothing(
        self, monkeypatch, tmp_path: Path
    ) -> None:
        _patch_ask(monkeypatch, tmp_path)
        result = CliRunner().invoke(cli, ["ask", "Hello"])
        assert result.exit_code == 0, result.output
        assert not (tmp_path / "telemetry.db").exists()

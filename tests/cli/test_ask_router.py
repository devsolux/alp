"""Tests for model resolution fallback chain in alp ask."""

from __future__ import annotations

import importlib
import time
from pathlib import Path
from unittest import mock

import pytest
from click.testing import CliRunner

from alp.cli import cli
from alp.core.config import ALPConfig
from alp.core.types import Trace
from alp.traces.store import TraceStore

_ask_mod = importlib.import_module("alp.cli.ask")


def _mock_engine():
    """Create a mock engine that returns a simple response."""
    engine = mock.MagicMock()
    engine.engine_id = "mock"
    engine.health.return_value = True
    engine.list_models.return_value = ["test-model"]
    engine.generate.return_value = {
        "content": "Hello!",
        "usage": {"prompt_tokens": 5, "completion_tokens": 3, "total_tokens": 8},
        "model": "test-model",
        "finish_reason": "stop",
    }
    return engine


def _register_agents():
    """Re-register agents after the conftest registry clear.

    The default ``ALPConfig().agent.default_agent`` is ``"simple"``,
    so ``alp ask "..."`` (without ``--agent``) routes through SimpleAgent.
    Without this re-registration, that path raises ``Unknown agent: simple``.
    """
    from alp.agents.simple import SimpleAgent
    from alp.core.registry import AgentRegistry

    if not AgentRegistry.contains("simple"):
        AgentRegistry.register_value("simple", SimpleAgent)


def _patch_engine(engine):
    """Return context managers that patch engine discovery to use our mock."""
    _register_agents()
    return (
        mock.patch.object(
            _ask_mod,
            "get_engine",
            return_value=("mock", engine),
        ),
        mock.patch.object(
            _ask_mod,
            "discover_engines",
            return_value={"mock": engine},
        ),
        mock.patch.object(
            _ask_mod,
            "discover_models",
            return_value={"mock": ["test-model"]},
        ),
        mock.patch.object(_ask_mod, "register_builtin_models"),
        mock.patch.object(_ask_mod, "merge_discovered_models"),
        mock.patch.object(_ask_mod, "TelemetryStore"),
    )


class TestAskModelResolution:
    def test_default_model_from_config(self) -> None:
        """When no -m flag, uses config.intelligence.default_model."""
        engine = _mock_engine()
        patches = _patch_engine(engine)
        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5]:
            result = CliRunner().invoke(cli, ["ask", "Hello"])
        assert result.exit_code == 0
        assert "Hello!" in result.output

    def test_explicit_model_flag(self) -> None:
        """The -m flag directly selects a model, bypassing fallback chain."""
        engine = _mock_engine()
        patches = _patch_engine(engine)
        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5]:
            result = CliRunner().invoke(
                cli,
                ["ask", "-m", "test-model", "Hello"],
            )
        assert result.exit_code == 0
        assert "Hello!" in result.output

    def test_fallback_to_engine_models(self) -> None:
        """When default_model is empty, falls back to first engine model."""
        engine = _mock_engine()
        patches = _patch_engine(engine)
        with (
            patches[0],
            patches[1],
            patches[2],
            patches[3],
            patches[4],
            patches[5],
            mock.patch.object(
                _ask_mod,
                "load_config",
                return_value=ALPConfig(),
            ) as mock_config,
        ):
            cfg = mock_config.return_value
            cfg.telemetry.enabled = False
            cfg.intelligence.default_model = ""
            cfg.intelligence.fallback_model = ""
            cfg.intelligence.temperature = 0.7
            cfg.intelligence.max_tokens = 1024
            cfg.agent.context_from_memory = False
            cfg.agent.default_agent = ""
            result = CliRunner().invoke(cli, ["ask", "Hello"])
        assert result.exit_code == 0, result.output
        assert engine.generate.call_args.kwargs["model"] == "test-model"

    def test_fallback_to_fallback_model(self) -> None:
        """When default_model is empty and no engine models, uses fallback_model."""
        engine = _mock_engine()
        patches = _patch_engine(engine)
        # Override discover_models to return empty list
        with (
            patches[0],
            patches[1],
            mock.patch.object(
                _ask_mod,
                "discover_models",
                return_value={"mock": []},
            ),
            patches[3],
            patches[4],
            patches[5],
            mock.patch.object(
                _ask_mod,
                "load_config",
                return_value=ALPConfig(),
            ) as mock_config,
        ):
            cfg = mock_config.return_value
            cfg.telemetry.enabled = False
            cfg.intelligence.default_model = ""
            cfg.intelligence.fallback_model = "fallback-model"
            cfg.intelligence.temperature = 0.7
            cfg.intelligence.max_tokens = 1024
            cfg.agent.context_from_memory = False
            cfg.agent.default_agent = ""
            result = CliRunner().invoke(cli, ["ask", "Hello"])
        assert result.exit_code == 0, result.output
        assert engine.generate.call_args.kwargs["model"] == "fallback-model"

    def test_router_selects_code_model_for_code_query(self) -> None:
        """When routing is enabled, a code query routes to coder model."""
        engine = _mock_engine()
        patches = _patch_engine(engine)
        models = ["llama3.2:3b", "deepseek-coder-v2:16b"]
        with (
            patches[0],
            patches[1],
            mock.patch.object(
                _ask_mod,
                "discover_models",
                return_value={"mock": models},
            ),
            patches[3],
            patches[4],
            patches[5],
            mock.patch.object(
                _ask_mod,
                "load_config",
                return_value=ALPConfig(),
            ) as mock_config,
        ):
            cfg = mock_config.return_value
            cfg.telemetry.enabled = False
            cfg.learning.enabled = True
            cfg.learning.routing.policy = "heuristic"
            cfg.intelligence.default_model = "llama3.2:3b"
            cfg.agent.default_agent = ""
            result = CliRunner().invoke(
                cli,
                ["ask", "Write a Python function to parse JSON: def parse(): pass"],
            )
        assert result.exit_code == 0, result.output
        assert engine.generate.call_args.kwargs["model"] == "deepseek-coder-v2:16b"

    @pytest.mark.parametrize("unavailable_setting", ["default", "fallback"])
    def test_router_excludes_models_missing_from_active_engine(
        self, unavailable_setting: str
    ) -> None:
        """Routing must not choose a configured model absent from this engine."""
        engine = _mock_engine()
        patches = _patch_engine(engine)
        available_model = "llama3.2:3b"
        unavailable_model = "deepseek-coder-v2:16b"
        with (
            patches[0],
            patches[1],
            mock.patch.object(
                _ask_mod,
                "discover_models",
                return_value={"mock": [available_model]},
            ),
            patches[3],
            patches[4],
            patches[5],
            mock.patch.object(
                _ask_mod,
                "load_config",
                return_value=ALPConfig(),
            ) as mock_config,
        ):
            cfg = mock_config.return_value
            cfg.telemetry.enabled = False
            cfg.learning.enabled = True
            cfg.learning.routing.policy = "heuristic"
            cfg.intelligence.default_model = (
                unavailable_model
                if unavailable_setting == "default"
                else available_model
            )
            cfg.intelligence.fallback_model = (
                unavailable_model
                if unavailable_setting == "fallback"
                else available_model
            )
            cfg.agent.default_agent = ""
            result = CliRunner().invoke(
                cli,
                ["ask", "Write a Python function to parse JSON: def parse(): pass"],
            )
        assert result.exit_code == 0, result.output
        assert engine.generate.call_args.kwargs["model"] == available_model

    def test_router_selects_small_model_for_simple_query(self) -> None:
        """When routing is enabled, a low complexity query routes to smallest model."""
        from alp.intelligence.model_catalog import register_builtin_models

        register_builtin_models()
        engine = _mock_engine()
        patches = _patch_engine(engine)
        models = ["llama3.2:3b", "deepseek-coder-v2:16b"]
        with (
            patches[0],
            patches[1],
            mock.patch.object(
                _ask_mod,
                "discover_models",
                return_value={"mock": models},
            ),
            patches[3],
            patches[4],
            patches[5],
            mock.patch.object(
                _ask_mod,
                "load_config",
                return_value=ALPConfig(),
            ) as mock_config,
        ):
            cfg = mock_config.return_value
            cfg.telemetry.enabled = False
            cfg.learning.enabled = True
            cfg.learning.routing.policy = "heuristic"
            cfg.intelligence.default_model = "deepseek-coder-v2:16b"
            cfg.agent.default_agent = ""
            result = CliRunner().invoke(cli, ["ask", "hi"])
        assert result.exit_code == 0, result.output
        assert engine.generate.call_args.kwargs["model"] == "llama3.2:3b"

    def test_cli_route_flag_overrides_config(self) -> None:
        """The --route flag enables router even when learning is disabled in config."""
        engine = _mock_engine()
        patches = _patch_engine(engine)
        models = ["llama3.2:3b", "deepseek-coder-v2:16b"]
        with (
            patches[0],
            patches[1],
            mock.patch.object(
                _ask_mod,
                "discover_models",
                return_value={"mock": models},
            ),
            patches[3],
            patches[4],
            patches[5],
            mock.patch.object(
                _ask_mod,
                "load_config",
                return_value=ALPConfig(),
            ) as mock_config,
        ):
            cfg = mock_config.return_value
            cfg.telemetry.enabled = False
            cfg.learning.enabled = False
            cfg.intelligence.default_model = "llama3.2:3b"
            cfg.agent.default_agent = ""
            result = CliRunner().invoke(
                cli,
                [
                    "ask",
                    "--route",
                    "heuristic",
                    "Write a Python function to parse JSON: def parse(): pass",
                ],
            )
        assert result.exit_code == 0, result.output
        assert engine.generate.call_args.kwargs["model"] == "deepseek-coder-v2:16b"

    def test_explicit_model_flag_bypasses_router(self) -> None:
        """The -m flag overrides router policy completely."""
        engine = _mock_engine()
        patches = _patch_engine(engine)
        models = ["llama3.2:3b", "deepseek-coder-v2:16b"]
        with (
            patches[0],
            patches[1],
            mock.patch.object(
                _ask_mod,
                "discover_models",
                return_value={"mock": models},
            ),
            patches[3],
            patches[4],
            patches[5],
            mock.patch.object(
                _ask_mod,
                "load_config",
                return_value=ALPConfig(),
            ) as mock_config,
        ):
            cfg = mock_config.return_value
            cfg.telemetry.enabled = False
            cfg.learning.enabled = True
            cfg.learning.routing.policy = "heuristic"
            cfg.agent.default_agent = ""
            result = CliRunner().invoke(
                cli,
                [
                    "ask",
                    "-m",
                    "forced-model",
                    "Write a Python function: def parse(): pass",
                ],
            )
        assert result.exit_code == 0, result.output
        assert engine.generate.call_args.kwargs["model"] == "forced-model"


class TestLearnedRouting:
    """``learned`` routes by the traces that are on disk."""

    MODELS = ["default-model", "better-model"]
    CODE = "Write a Python function to parse JSON: def parse(): pass"

    @pytest.fixture
    def config(self, tmp_path):
        config = ALPConfig()
        config.telemetry.enabled = False
        config.traces.enabled = False
        config.traces.db_path = str(tmp_path / "traces.db")
        config.learning.enabled = True
        config.learning.routing.policy = "learned"
        config.learning.routing.min_samples = 3
        config.intelligence.default_model = "default-model"
        config.agent.default_agent = ""
        config.agent.context_from_memory = False
        return config

    @staticmethod
    def _record(config, *runs: tuple[str, str, int]) -> None:
        store = TraceStore(config.traces.db_path)
        for model, outcome, count in runs:
            for _ in range(count):
                store.save(
                    Trace(
                        query=TestLearnedRouting.CODE,
                        model=model,
                        outcome=outcome,
                        started_at=time.time(),
                    )
                )
        store.close()

    def _ask(self, config) -> str:
        """The model that answers the code question."""
        return self._run(config)[0]

    def _run(self, config) -> tuple[str, str]:
        """The model that answers the code question, and what was printed."""
        engine = _mock_engine()
        patches = _patch_engine(engine)
        with (
            patches[0],
            patches[1],
            patches[3],
            patches[4],
            patches[5],
            mock.patch.object(
                _ask_mod, "discover_models", return_value={"mock": self.MODELS}
            ),
            mock.patch.object(_ask_mod, "load_config", return_value=config),
        ):
            result = CliRunner().invoke(cli, ["ask", self.CODE])
        assert result.exit_code == 0, result.output
        return engine.generate.call_args.kwargs["model"], result.stderr

    def test_uses_the_model_that_did_best(self, config) -> None:
        self._record(
            config, ("default-model", "failure", 3), ("better-model", "success", 3)
        )
        assert self._ask(config) == "better-model"

    def test_too_few_samples_keep_the_default(self, config) -> None:
        self._record(config, ("better-model", "success", 2))
        assert self._ask(config) == "default-model"

    def test_without_traces_no_database_is_created(self, config) -> None:
        model, stderr = self._run(config)
        assert model == "default-model"
        assert not Path(config.traces.db_path).exists()
        assert "alp config set traces.enabled true" in " ".join(stderr.split())

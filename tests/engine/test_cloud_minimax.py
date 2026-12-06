"""Tests for MiniMax cloud provider support."""

from __future__ import annotations

from types import SimpleNamespace
from unittest import mock

import pytest

from alp.core.registry import EngineRegistry
from alp.core.types import Message, Role
from alp.engine._base import EngineConnectionError
from alp.engine.cloud import (
    _MINIMAX_MODELS,
    CloudEngine,
    _is_minimax_model,
)
from alp.intelligence.model_catalog import BUILTIN_MODELS
from tests.engine.conftest import CLOUD_KEY_ENV_VARS


def _make_cloud_engine(monkeypatch: pytest.MonkeyPatch) -> CloudEngine:
    """Create a CloudEngine with all API keys cleared."""
    for var in CLOUD_KEY_ENV_VARS:
        monkeypatch.delenv(var, raising=False)
    if not EngineRegistry.contains("cloud"):
        EngineRegistry.register_value("cloud", CloudEngine)
    return CloudEngine()


def _fake_minimax_response(
    content: str = "Hello from MiniMax!",
    model: str = "MiniMax-M3",
    prompt_tokens: int = 10,
    completion_tokens: int = 5,
    tool_calls: list | None = None,
) -> SimpleNamespace:
    usage = SimpleNamespace(
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        total_tokens=prompt_tokens + completion_tokens,
    )
    message = SimpleNamespace(content=content, tool_calls=tool_calls)
    choice = SimpleNamespace(message=message, finish_reason="stop")
    return SimpleNamespace(choices=[choice], usage=usage, model=model)


# ---------------------------------------------------------------------------
# Routing tests
# ---------------------------------------------------------------------------


class TestMiniMaxRouting:
    def test_is_minimax_model(self) -> None:
        assert _is_minimax_model("MiniMax-M4") is True
        assert _is_minimax_model("MiniMax-M3.1-Flash") is True
        assert _is_minimax_model("MiniMax-M3") is True
        assert _is_minimax_model("minimax-m3") is True
        assert _is_minimax_model("gpt-6.2-sol") is False
        assert _is_minimax_model("claude-opus-4-6") is False
        assert _is_minimax_model("gemini-4-carbon") is False

    def test_minimax_models_list(self) -> None:
        # MiniMax's model page lists M4 and M3.1-Flash as current, M3 as legacy.
        assert _MINIMAX_MODELS == ["MiniMax-M4", "MiniMax-M3.1-Flash", "MiniMax-M3"]


# ---------------------------------------------------------------------------
# Init tests
# ---------------------------------------------------------------------------


class TestMiniMaxInit:
    def test_init_with_api_key(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("MINIMAX_API_KEY", "test-minimax-key")
        monkeypatch.delenv("OPENAI_API_KEY", raising=False)
        monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
        fake_openai = mock.MagicMock()
        with mock.patch.dict("sys.modules", {"openai": fake_openai}):
            if not EngineRegistry.contains("cloud"):
                EngineRegistry.register_value("cloud", CloudEngine)
            engine = CloudEngine()
        assert engine._minimax_client is not None

    def test_health_with_minimax_key(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("MINIMAX_API_KEY", "test-minimax-key")
        monkeypatch.delenv("OPENAI_API_KEY", raising=False)
        monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
        fake_openai = mock.MagicMock()
        with mock.patch.dict("sys.modules", {"openai": fake_openai}):
            engine = CloudEngine()
        assert engine.health() is True

    def test_no_minimax_key_no_client(self, monkeypatch: pytest.MonkeyPatch) -> None:
        engine = _make_cloud_engine(monkeypatch)
        assert engine._minimax_client is None


# ---------------------------------------------------------------------------
# Generate tests
# ---------------------------------------------------------------------------


class TestMiniMaxGenerate:
    def test_m3_generate(self, monkeypatch: pytest.MonkeyPatch) -> None:
        engine = _make_cloud_engine(monkeypatch)
        fake_client = mock.MagicMock()
        fake_client.chat.completions.create.return_value = _fake_minimax_response(
            content="I am MiniMax M3", model="MiniMax-M3"
        )
        engine._minimax_client = fake_client

        result = engine.generate(
            [Message(role=Role.USER, content="Hi")], model="MiniMax-M3"
        )
        assert result["content"] == "I am MiniMax M3"
        assert result["model"] == "MiniMax-M3"
        assert result["usage"]["prompt_tokens"] == 10
        assert result["usage"]["completion_tokens"] == 5

    @pytest.mark.parametrize("model", ["MiniMax-M4", "MiniMax-M3.1-Flash"])
    def test_current_models_generate(
        self, monkeypatch: pytest.MonkeyPatch, model: str
    ) -> None:
        engine = _make_cloud_engine(monkeypatch)
        fake_client = mock.MagicMock()
        fake_client.chat.completions.create.return_value = _fake_minimax_response(
            content=f"I am {model}", model=model
        )
        engine._minimax_client = fake_client

        result = engine.generate([Message(role=Role.USER, content="Hi")], model=model)

        assert result["content"] == f"I am {model}"
        assert result["model"] == model

    def test_temperature_clamped_above_zero(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """MiniMax requires temperature in (0.0, 1.0]; verify zero is clamped."""
        engine = _make_cloud_engine(monkeypatch)
        fake_client = mock.MagicMock()
        fake_client.chat.completions.create.return_value = _fake_minimax_response()
        engine._minimax_client = fake_client

        engine.generate(
            [Message(role=Role.USER, content="Hi")],
            model="MiniMax-M3",
            temperature=0.0,
        )
        call_kwargs = fake_client.chat.completions.create.call_args
        actual_temp = call_kwargs.kwargs.get("temperature") or call_kwargs[1].get(
            "temperature"
        )
        assert actual_temp >= 0.01, "Temperature should be clamped above zero"

    def test_temperature_clamped_at_max(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """MiniMax requires temperature <= 1.0; verify high values are clamped."""
        engine = _make_cloud_engine(monkeypatch)
        fake_client = mock.MagicMock()
        fake_client.chat.completions.create.return_value = _fake_minimax_response()
        engine._minimax_client = fake_client

        engine.generate(
            [Message(role=Role.USER, content="Hi")],
            model="MiniMax-M3",
            temperature=2.0,
        )
        call_kwargs = fake_client.chat.completions.create.call_args
        actual_temp = call_kwargs.kwargs.get("temperature") or call_kwargs[1].get(
            "temperature"
        )
        assert actual_temp <= 1.0, "Temperature should be clamped at 1.0"

    def test_tool_calls_extraction(self, monkeypatch: pytest.MonkeyPatch) -> None:
        engine = _make_cloud_engine(monkeypatch)
        fake_tool_call = SimpleNamespace(
            id="call_minimax_123",
            type="function",
            function=SimpleNamespace(name="search", arguments='{"q":"test"}'),
        )
        fake_resp = _fake_minimax_response(content="", model="MiniMax-M3")
        fake_resp.choices[0].message.tool_calls = [fake_tool_call]

        fake_client = mock.MagicMock()
        fake_client.chat.completions.create.return_value = fake_resp
        engine._minimax_client = fake_client

        result = engine.generate(
            [Message(role=Role.USER, content="Search")], model="MiniMax-M3"
        )
        assert "tool_calls" in result
        assert len(result["tool_calls"]) == 1
        tc = result["tool_calls"][0]
        assert tc["id"] == "call_minimax_123"
        assert tc["name"] == "search"

    def test_no_tool_calls_when_absent(self, monkeypatch: pytest.MonkeyPatch) -> None:
        engine = _make_cloud_engine(monkeypatch)
        fake_client = mock.MagicMock()
        fake_client.chat.completions.create.return_value = _fake_minimax_response(
            content="Just text"
        )
        engine._minimax_client = fake_client

        result = engine.generate(
            [Message(role=Role.USER, content="Hi")], model="MiniMax-M3"
        )
        assert "tool_calls" not in result

    def test_no_client_raises(self, monkeypatch: pytest.MonkeyPatch) -> None:
        engine = _make_cloud_engine(monkeypatch)
        assert engine._minimax_client is None

        with pytest.raises(EngineConnectionError, match="MiniMax client not available"):
            engine.generate([Message(role=Role.USER, content="Hi")], model="MiniMax-M3")


# ---------------------------------------------------------------------------
# Model discovery tests
# ---------------------------------------------------------------------------


class TestMiniMaxModelDiscovery:
    def test_list_models_includes_minimax(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        engine = _make_cloud_engine(monkeypatch)
        engine._minimax_client = mock.MagicMock()
        models = engine.list_models()
        for m in _MINIMAX_MODELS:
            assert m in models

    def test_only_minimax_client(self, monkeypatch: pytest.MonkeyPatch) -> None:
        engine = _make_cloud_engine(monkeypatch)
        engine._minimax_client = mock.MagicMock()
        models = engine.list_models()
        assert set(models) == set(_MINIMAX_MODELS)


# ---------------------------------------------------------------------------
# Catalog
# ---------------------------------------------------------------------------


class TestMiniMaxCatalog:
    def test_catalog_lists_the_current_models(self) -> None:
        specs = {
            spec.model_id: spec for spec in BUILTIN_MODELS if spec.provider == "minimax"
        }
        assert set(specs) == set(_MINIMAX_MODELS)
        assert specs["MiniMax-M3"].context_length == 1_000_000


# ---------------------------------------------------------------------------
# Close tests
# ---------------------------------------------------------------------------


class TestMiniMaxClose:
    def test_close_minimax_client(self, monkeypatch: pytest.MonkeyPatch) -> None:
        engine = _make_cloud_engine(monkeypatch)
        fake_client = mock.MagicMock()
        engine._minimax_client = fake_client
        engine.close()
        assert engine._minimax_client is None
        fake_client.close.assert_called_once()

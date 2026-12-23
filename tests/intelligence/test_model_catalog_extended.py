"""Tests for the extended model catalog -- all new ModelSpec entries."""

from __future__ import annotations

import pytest

from alp.core.registry import ModelRegistry
from alp.core.types import ModelSpec
from alp.intelligence.model_catalog import (
    BUILTIN_MODELS,
    merge_discovered_models,
    register_builtin_models,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _get_spec(model_id: str) -> ModelSpec:
    """Lookup a spec from the BUILTIN_MODELS list (not registry)."""
    for spec in BUILTIN_MODELS:
        if spec.model_id == model_id:
            return spec
    raise KeyError(model_id)


# ---------------------------------------------------------------------------
# Local models
# ---------------------------------------------------------------------------


class TestLocalModelSpecs:
    """Verify every new local model has correct fields."""

    def test_gpt_oss_120b_model_id(self) -> None:
        spec = _get_spec("gpt-oss:120b")
        assert spec.model_id == "gpt-oss:120b"

    def test_gpt_oss_120b_params(self) -> None:
        spec = _get_spec("gpt-oss:120b")
        assert spec.parameter_count_b == 117.0
        assert spec.active_parameter_count_b == 5.1

    def test_gpt_oss_120b_context(self) -> None:
        spec = _get_spec("gpt-oss:120b")
        assert spec.context_length == 131072

    def test_gpt_oss_120b_engines(self) -> None:
        spec = _get_spec("gpt-oss:120b")
        assert "vllm" in spec.supported_engines
        assert "ollama" in spec.supported_engines

    def test_gpt_oss_120b_architecture(self) -> None:
        spec = _get_spec("gpt-oss:120b")
        assert spec.metadata["architecture"] == "moe"

    def test_glm_47_flash_params(self) -> None:
        spec = _get_spec("glm-4.7-flash")
        assert spec.parameter_count_b == 30.0
        assert spec.active_parameter_count_b == 3.0

    def test_glm_47_flash_context(self) -> None:
        spec = _get_spec("glm-4.7-flash")
        assert spec.context_length == 131072

    def test_glm_47_flash_engines(self) -> None:
        spec = _get_spec("glm-4.7-flash")
        assert "vllm" in spec.supported_engines
        assert "sglang" in spec.supported_engines

    def test_trinity_mini_params(self) -> None:
        spec = _get_spec("trinity-mini")
        assert spec.parameter_count_b == 26.0
        assert spec.active_parameter_count_b == 3.0

    def test_trinity_mini_context(self) -> None:
        spec = _get_spec("trinity-mini")
        assert spec.context_length == 128000

    def test_trinity_mini_engines(self) -> None:
        spec = _get_spec("trinity-mini")
        assert "vllm" in spec.supported_engines
        assert "llamacpp" in spec.supported_engines


# ---------------------------------------------------------------------------
# Cloud models
# ---------------------------------------------------------------------------


class TestCloudModelSpecs:
    """Verify the cloud entries follow the providers' current catalogs."""

    @pytest.mark.parametrize(
        ("model_id", "provider", "context_length"),
        [
            ("gpt-6.2-sol", "openai", 1_050_000),
            ("gpt-6-luna", "openai", 1_050_000),
            ("gpt-5.4", "openai", 1_050_000),
            ("claude-opus-5-6", "anthropic", 1_000_000),
            ("claude-sonnet-5-6", "anthropic", 1_000_000),
            ("claude-opus-5-5", "anthropic", 1_000_000),
            ("claude-sonnet-5-5", "anthropic", 1_000_000),
            ("claude-haiku-5-5", "anthropic", 1_000_000),
            ("claude-opus-4-6", "anthropic", 1_000_000),
            ("claude-haiku-4-5", "anthropic", 200_000),
            ("gemini-4-carbon", "google", 1_048_576),
            ("gemini-3.8-flash", "google", 1_048_576),
            ("gemini-3.5-flash-lite", "google", 1_048_576),
            ("deepseek-flash", "deepseek", 1_000_000),
            ("deepseek-v4-pro", "deepseek", 1_000_000),
            ("MiniMax-M4", "minimax", 1_000_000),
        ],
    )
    def test_current_cloud_model(
        self, model_id: str, provider: str, context_length: int
    ) -> None:
        spec = _get_spec(model_id)
        assert spec.provider == provider
        assert spec.requires_api_key is True
        assert spec.supported_engines == ("cloud",)
        assert spec.context_length == context_length

    @pytest.mark.parametrize(
        "model_id",
        [
            "gpt-4o",
            "gpt-4o-mini",
            "gpt-5",
            "gpt-5-mini",
            "gpt-5-mini-2025-08-07",
            "codex/gpt-4o",
            "codex/o3-mini",
            "claude-sonnet-4-20250514",
            "claude-opus-4-20250514",
            "gemini-2.5-pro",
            "gemini-2.5-flash",
            "gemini-3-pro",
            "gemini-3-flash",
            "MiniMax-M2.5",
            "MiniMax-M2.7",
            "deepseek-v4-flash",
        ],
    )
    def test_retired_cloud_model_is_gone(self, model_id: str) -> None:
        with pytest.raises(KeyError):
            _get_spec(model_id)

    def test_cloud_catalog_matches_cloud_engine_lists(self) -> None:
        from alp.engine import cloud

        catalog = {
            s.model_id for s in BUILTIN_MODELS if s.supported_engines == ("cloud",)
        }
        for listed in (
            cloud._OPENAI_MODELS,
            [m for m in cloud._ANTHROPIC_MODELS if not m[-8:].isdigit()],
            cloud._GOOGLE_MODELS,
            cloud._MINIMAX_MODELS,
            cloud._DEEPSEEK_MODELS,
            cloud._CODEX_MODELS,
            cloud._ATLASCLOUD_POPULAR,
        ):
            assert set(listed) <= catalog


# ---------------------------------------------------------------------------
# Discovery / invariant tests
# ---------------------------------------------------------------------------


class TestQwenModelSpecs:
    """Verify the current Qwen Ollama tags."""

    @pytest.mark.parametrize(
        ("model_id", "parameter_count_b", "download_size_gb"),
        [
            ("qwen3.5:0.8b", 0.8, 1.3),
            ("qwen3.5:2b", 2.0, 2.7),
            ("qwen3.5:4b", 4.0, 3.4),
            ("qwen3.5:9b", 9.0, 6.6),
            ("qwen3.8:27b", 27.0, 18.0),
        ],
    )
    def test_dense_models_have_no_active_parameter_count(
        self, model_id: str, parameter_count_b: float, download_size_gb: float
    ) -> None:
        spec = _get_spec(model_id)
        assert spec.parameter_count_b == parameter_count_b
        assert spec.active_parameter_count_b is None
        assert spec.metadata["architecture"] == "dense"
        assert spec.metadata["download_size_gb"] == download_size_gb
        assert spec.context_length == 262144

    def test_qwen35_2b(self) -> None:
        spec = _get_spec("qwen3.5:2b")
        assert spec.provider == "alibaba"
        for e in ("ollama", "vllm", "llamacpp", "sglang"):
            assert e in spec.supported_engines

    @pytest.mark.parametrize(
        ("model_id", "context_length", "download_size_gb"),
        [
            ("qwen3.6:35b", 262144, 23.0),
            ("qwen4:35b-a3b", 1_048_576, 36.0),
        ],
    )
    def test_35b_a3b_moe_tags(
        self, model_id: str, context_length: int, download_size_gb: float
    ) -> None:
        spec = _get_spec(model_id)
        assert spec.parameter_count_b == 35.0
        assert spec.active_parameter_count_b == 3.0
        assert spec.metadata["architecture"] == "moe"
        assert spec.context_length == context_length
        assert spec.metadata["download_size_gb"] == download_size_gb
        assert "ollama" in spec.supported_engines

    def test_every_qwen_tag_has_vision_tools_and_thinking(self) -> None:
        for model_id in (
            "qwen3.5:0.8b",
            "qwen3.5:2b",
            "qwen3.5:4b",
            "qwen3.5:9b",
            "qwen3.8:27b",
            "qwen3.6:35b",
            "qwen4:35b-a3b",
            "qwen3.5:122b",
        ):
            assert _get_spec(model_id).metadata["capabilities"] == (
                "vision",
                "tools",
                "thinking",
            )

    def test_qwen35_122b(self) -> None:
        spec = _get_spec("qwen3.5:122b")
        assert spec.parameter_count_b == 122.0
        assert spec.active_parameter_count_b == 10.0
        assert spec.min_vram_gb == 70.0
        assert spec.metadata["download_size_gb"] == 81.0

    def test_qwen35_397b(self) -> None:
        spec = _get_spec("qwen3.5:397b")
        assert spec.parameter_count_b == 397.0
        assert spec.active_parameter_count_b == 17.0
        assert spec.min_vram_gb == 220.0
        assert "ollama" not in spec.supported_engines
        assert "vllm" in spec.supported_engines

    @pytest.mark.parametrize(
        "model_id",
        [
            "qwen3:0.6b",
            "qwen3:1.7b",
            "qwen3:4b",
            "qwen3:8b",
            "qwen3:14b",
            "qwen3:30b",
            "qwen3:32b",
            "qwen3.5:27b",
            "qwen3.5:35b",
            "qwen3.5:35b-a3b",
        ],
    )
    def test_superseded_qwen_tags_are_gone(self, model_id: str) -> None:
        with pytest.raises(KeyError):
            _get_spec(model_id)


class TestIBMGraniteModelSpecs:
    """Verify IBM Granite model entries."""

    def test_granite33_8b(self) -> None:
        spec = _get_spec("granite3.3:8b")
        assert spec.parameter_count_b == 8.0
        assert spec.context_length == 128000
        assert spec.provider == "ibm"
        assert spec.metadata["architecture"] == "dense"
        assert "ollama" in spec.supported_engines
        assert "vllm" in spec.supported_engines

    def test_granite40_micro(self) -> None:
        spec = _get_spec("granite4.0-micro")
        assert spec.parameter_count_b == 3.0
        assert spec.context_length == 128000
        assert spec.provider == "ibm"
        assert spec.metadata["architecture"] == "dense"

    def test_granite40_h_small(self) -> None:
        spec = _get_spec("granite4.0-h-small")
        assert spec.parameter_count_b == 32.0
        assert spec.active_parameter_count_b == 9.0
        assert spec.context_length == 128000
        assert spec.provider == "ibm"
        assert spec.metadata["architecture"] == "moe"

    def test_granite_models_have_url(self) -> None:
        for mid in ("granite3.3:8b", "granite4.0-micro", "granite4.0-h-small"):
            spec = _get_spec(mid)
            assert "url" in spec.metadata
            assert "ibm.com" in spec.metadata["url"]


class TestModelDiscovery:
    def test_local_models_have_engine_compat(self) -> None:
        """Every local model has at least one supported engine."""
        for spec in BUILTIN_MODELS:
            if not spec.requires_api_key:
                assert len(spec.supported_engines) >= 1, (
                    f"{spec.model_id} has no supported engines"
                )

    def test_cloud_models_require_api_key(self) -> None:
        """All cloud models have requires_api_key=True."""
        for spec in BUILTIN_MODELS:
            if spec.supported_engines == ("cloud",):
                assert spec.requires_api_key is True, (
                    f"{spec.model_id} should require API key"
                )

    def test_moe_models_have_active_params(self) -> None:
        """MoE models have active_parameter_count_b set."""
        moe_ids = {
            "gpt-oss:120b",
            "glm-4.7-flash",
            "trinity-mini",
            "qwen3.6:35b",
            "qwen4:35b-a3b",
            "qwen3.5:122b",
            "qwen3.5:397b",
            "granite4.0-h-small",
        }
        for spec in BUILTIN_MODELS:
            if spec.model_id in moe_ids:
                assert spec.active_parameter_count_b is not None
                assert spec.active_parameter_count_b > 0

    def test_all_models_have_context_length(self) -> None:
        """No model has zero or None context length."""
        for spec in BUILTIN_MODELS:
            assert spec.context_length > 0, (
                f"{spec.model_id} has context_length={spec.context_length}"
            )

    def test_merge_discovered_preserves_new(self) -> None:
        """merge_discovered_models works for all new model IDs."""
        register_builtin_models()
        new_ids = [
            "gpt-oss:120b",
            "glm-4.7-flash",
            "trinity-mini",
            "gpt-6.1-terra",
            "claude-opus-5-5",
            "gemini-4-carbon",
        ]
        # Merging known IDs should not raise
        merge_discovered_models("vllm", new_ids)
        for mid in new_ids:
            assert ModelRegistry.contains(mid)

    def test_register_builtin_is_idempotent(self) -> None:
        """Calling register_builtin_models twice does not raise."""
        register_builtin_models()
        register_builtin_models()  # should not raise
        assert ModelRegistry.contains("qwen3.5:9b")

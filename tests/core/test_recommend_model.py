"""Tests for ``recommend_model()`` hardware-aware model recommendation."""

from __future__ import annotations

import pytest

from alp.core.config import GpuInfo, HardwareInfo, recommend_model


class TestRecommendModelTiers:
    """Tier-based model recommendation (the Qwen ladder)."""

    def test_8gb_ram_picks_qwen35_0_8b(self) -> None:
        hw = HardwareInfo(platform="linux", ram_gb=8.0, gpu=None)
        result = recommend_model(hw, "llamacpp")
        # available = (8 - 4) * 0.8 = 3.2 GB → <6 → qwen3.5:0.8b
        assert result == "qwen3.5:0.8b"

    def test_16gb_ram_picks_qwen35_4b(self) -> None:
        hw = HardwareInfo(platform="linux", ram_gb=16.0, gpu=None)
        result = recommend_model(hw, "llamacpp")
        # available = (16 - 4) * 0.8 = 9.6 GB → 8-12 → qwen3.5:4b
        assert result == "qwen3.5:4b"

    def test_32gb_ram_picks_qwen35_9b(self) -> None:
        hw = HardwareInfo(platform="linux", ram_gb=32.0, gpu=None)
        result = recommend_model(hw, "llamacpp")
        # available = (32 - 4) * 0.8 = 22.4 GB → 12-24 → qwen3.5:9b
        assert result == "qwen3.5:9b"

    def test_64gb_ram_picks_qwen4_on_ollama(self) -> None:
        hw = HardwareInfo(platform="linux", ram_gb=64.0, gpu=None)
        result = recommend_model(hw, "ollama")
        # available = (64 - 4) * 0.8 = 48 GB → 48-96 → qwen4:35b-a3b
        assert result == "qwen4:35b-a3b"

    def test_64gb_ram_steps_down_for_llamacpp(self) -> None:
        hw = HardwareInfo(platform="linux", ram_gb=64.0, gpu=None)
        result = recommend_model(hw, "llamacpp")
        # qwen4, qwen3.6 and qwen3.8 are Ollama tags; the largest model
        # below them that llama.cpp runs is qwen3.5:9b.
        assert result == "qwen3.5:9b"

    @pytest.mark.parametrize(
        ("available_gb", "expected"),
        [
            (5.9, "qwen3.5:0.8b"),
            (6.0, "qwen3.5:2b"),
            (7.9, "qwen3.5:2b"),
            (8.0, "qwen3.5:4b"),
            (12.0, "qwen3.5:9b"),
            (24.0, "qwen3.8:27b"),
            (32.0, "qwen3.6:35b"),
            (48.0, "qwen4:35b-a3b"),
            (95.9, "qwen4:35b-a3b"),
            (96.0, "qwen3.5:122b"),
        ],
    )
    def test_ladder_bounds_on_ollama(self, available_gb: float, expected: str) -> None:
        # One NVIDIA GPU: available = vram * 0.9.
        hw = HardwareInfo(
            platform="linux",
            ram_gb=256.0,
            gpu=GpuInfo(
                vendor="nvidia", name="RTX", vram_gb=available_gb / 0.9, count=1
            ),
        )
        assert recommend_model(hw, "ollama") == expected


class TestRecommendModelGpu:
    """GPU-based model recommendation."""

    def test_24gb_gpu_picks_qwen35_9b(self) -> None:
        hw = HardwareInfo(
            platform="linux",
            ram_gb=64.0,
            gpu=GpuInfo(vendor="nvidia", name="RTX 4090", vram_gb=24.0, count=1),
        )
        result = recommend_model(hw, "ollama")
        # available = 24 * 0.9 = 21.6 GB → 12-24 → qwen3.5:9b
        assert result == "qwen3.5:9b"

    def test_8gb_gpu_picks_qwen35_2b(self) -> None:
        hw = HardwareInfo(
            platform="linux",
            ram_gb=32.0,
            gpu=GpuInfo(vendor="nvidia", name="RTX 3070", vram_gb=8.0, count=1),
        )
        result = recommend_model(hw, "ollama")
        # available = 8 * 0.9 = 7.2 GB → 6-8 → qwen3.5:2b
        assert result == "qwen3.5:2b"

    def test_4gb_gpu_picks_qwen35_0_8b(self) -> None:
        hw = HardwareInfo(
            platform="linux",
            ram_gb=16.0,
            gpu=GpuInfo(vendor="nvidia", name="GTX 1650", vram_gb=4.0, count=1),
        )
        result = recommend_model(hw, "ollama")
        # available = 4 * 0.9 = 3.6 GB → <6 → qwen3.5:0.8b
        assert result == "qwen3.5:0.8b"

    def test_multi_gpu_picks_qwen35_122b(self) -> None:
        hw = HardwareInfo(
            platform="linux",
            ram_gb=256.0,
            gpu=GpuInfo(vendor="nvidia", name="A100", vram_gb=80.0, count=2),
        )
        result = recommend_model(hw, "vllm")
        # available = 80 * 2 * 0.9 = 144 GB → ≥96 → qwen3.5:122b
        assert result == "qwen3.5:122b"

    def test_huge_vram_picks_largest_compatible(self) -> None:
        hw = HardwareInfo(
            platform="linux",
            ram_gb=512.0,
            gpu=GpuInfo(vendor="nvidia", name="H100", vram_gb=80.0, count=4),
        )
        result = recommend_model(hw, "vllm")
        # available = 288 GB → tier fallback qwen3.5:122b, valid for vllm
        assert result == "qwen3.5:122b"

    def test_amd_lemonade_picks_qwen36_35b_a3b(self) -> None:
        hw = HardwareInfo(
            platform="linux",
            ram_gb=64.0,
            gpu=GpuInfo(
                vendor="amd",
                name="Radeon RX 7900 XTX",
                vram_gb=24.0,
                count=1,
            ),
        )
        result = recommend_model(hw, "lemonade")
        assert result == "Qwen3.6-35B-A3B-GGUF"


class TestRecommendModelEdgeCases:
    """Edge cases."""

    def test_no_ram_no_gpu(self) -> None:
        hw = HardwareInfo(platform="linux", ram_gb=0.0, gpu=None)
        assert recommend_model(hw, "ollama") == ""

    def test_6gb_ram_picks_qwen35_0_8b(self) -> None:
        hw = HardwareInfo(platform="linux", ram_gb=6.0, gpu=None)
        result = recommend_model(hw, "llamacpp")
        # available = (6 - 4) * 0.8 = 1.6 GB → <6 → qwen3.5:0.8b
        assert result == "qwen3.5:0.8b"

    def test_very_low_ram_returns_empty(self) -> None:
        hw = HardwareInfo(platform="linux", ram_gb=4.0, gpu=None)
        result = recommend_model(hw, "llamacpp")
        # available = (4 - 4) * 0.8 = 0 → nothing
        assert result == ""

    def test_engine_without_catalog_models_returns_empty(self) -> None:
        hw = HardwareInfo(platform="linux", ram_gb=32.0, gpu=None)
        assert recommend_model(hw, "no-such-engine") == ""

    def test_never_recommends_superseded_tags(self) -> None:
        for ram_gb in (8.0, 16.0, 32.0, 64.0, 128.0, 256.0):
            hw = HardwareInfo(platform="linux", ram_gb=ram_gb, gpu=None)
            for engine in ("ollama", "vllm", "llamacpp", "mlx", "sglang"):
                result = recommend_model(hw, engine)
                assert not result.startswith("qwen3:")
                assert result not in ("qwen3.5:27b", "qwen3.5:35b")


class TestRecommendModelMlx:
    """Apple Silicon (MLX) model recommendation."""

    def test_apple_silicon_8gb_mlx(self) -> None:
        hw = HardwareInfo(
            platform="darwin",
            ram_gb=8.0,
            gpu=GpuInfo(vendor="apple", name="Apple M1", vram_gb=8.0, count=1),
        )
        result = recommend_model(hw, "mlx")
        # available = 8 * 0.9 = 7.2 GB → 6-8 → qwen3.5:2b
        assert result == "qwen3.5:2b"

    def test_apple_silicon_16gb_mlx(self) -> None:
        hw = HardwareInfo(
            platform="darwin",
            ram_gb=16.0,
            gpu=GpuInfo(vendor="apple", name="Apple M2", vram_gb=16.0, count=1),
        )
        result = recommend_model(hw, "mlx")
        # available = 16 * 0.9 = 14.4 GB → 12-24 → qwen3.5:9b
        assert result == "qwen3.5:9b"

    def test_apple_silicon_32gb_mlx_steps_down(self) -> None:
        hw = HardwareInfo(
            platform="darwin",
            ram_gb=32.0,
            gpu=GpuInfo(vendor="apple", name="Apple M2 Pro", vram_gb=32.0, count=1),
        )
        result = recommend_model(hw, "mlx")
        # available = 28.8 GB → qwen3.8:27b, which MLX has no build of in the
        # catalog → largest smaller MLX model, qwen3.5:9b
        assert result == "qwen3.5:9b"

    def test_apple_silicon_32gb_ollama(self) -> None:
        hw = HardwareInfo(
            platform="darwin",
            ram_gb=32.0,
            gpu=GpuInfo(vendor="apple", name="Apple M2 Pro", vram_gb=32.0, count=1),
        )
        result = recommend_model(hw, "ollama")
        # available = 28.8 GB → 24-32 → qwen3.8:27b
        assert result == "qwen3.8:27b"

    def test_apple_silicon_64gb_ollama(self) -> None:
        hw = HardwareInfo(
            platform="darwin",
            ram_gb=64.0,
            gpu=GpuInfo(vendor="apple", name="Apple M2 Max", vram_gb=64.0, count=1),
        )
        result = recommend_model(hw, "ollama")
        # available = 64 * 0.9 = 57.6 GB → 48-96 → qwen4:35b-a3b
        assert result == "qwen4:35b-a3b"

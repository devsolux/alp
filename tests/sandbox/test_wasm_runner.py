"""Tests for WASM sandbox (Phase 16.4)."""

from __future__ import annotations

import pytest

from alp.sandbox.wasm_runner import WasmResult, WasmRunner


class TestWasmRunner:
    def test_runner_creation(self):
        runner = WasmRunner(fuel_limit=500_000, memory_limit_mb=128, timeout=10)
        assert runner._fuel_limit == 500_000

    def test_available_check(self):
        result = WasmRunner.available()
        assert isinstance(result, bool)

    @pytest.mark.skipif(
        not WasmRunner.available(),
        reason="wasmtime not installed",
    )
    def test_validate_invalid_bytes(self):
        runner = WasmRunner()
        assert not runner.validate(b"not wasm")

    def test_run_without_wasmtime(self):
        runner = WasmRunner()
        if not runner.available():
            result = runner.run(b"fake wasm")
            assert not result.success
            assert "wasmtime" in result.output.lower()

    def test_wasm_result_dataclass(self):
        result = WasmResult(success=True, output="done", duration_seconds=0.1)
        assert result.success
        assert result.output == "done"
        assert result.duration_seconds == 0.1

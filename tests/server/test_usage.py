"""Tests for the token usage summary behind ``GET /v1/usage``.

routes.py aggregates by summing per-turn full prompts, which counts the
system prompt N times in an N-turn conversation. So `compute_usage`
never falls back from `prompt_tokens_evaluated` to `prompt_tokens` for
the FLOPs and energy estimates; these tests pin that conservative
behaviour, and that the summary carries token counts and no prices.
"""

from __future__ import annotations

import re

import pytest

from alp.server.usage import CLOUD_REFERENCE_MODELS, compute_usage, usage_to_dict


class TestUsageSummaryShape:
    def test_dict_has_token_counts_and_no_prices(self) -> None:
        data = usage_to_dict(
            compute_usage(prompt_tokens=1_200, completion_tokens=340, total_calls=3)
        )
        assert set(data) == {
            "total_calls",
            "total_prompt_tokens",
            "total_completion_tokens",
            "total_tokens",
            "session_start_ts",
            "session_duration_hours",
            "per_provider",
        }
        assert data["total_calls"] == 3
        assert data["total_prompt_tokens"] == 1_200
        assert data["total_completion_tokens"] == 340
        assert data["total_tokens"] == 1_540
        assert [p["provider"] for p in data["per_provider"]] == list(
            CLOUD_REFERENCE_MODELS
        )
        for provider in data["per_provider"]:
            assert set(provider) == {
                "provider",
                "label",
                "energy_wh",
                "energy_joules",
                "flops",
            }

    def test_reference_models_carry_no_prices(self) -> None:
        for reference in CLOUD_REFERENCE_MODELS.values():
            assert set(reference) == {
                "label",
                "provider",
                "params_b",
                "energy_wh_per_1k_tokens",
                "flops_per_token",
            }

    def test_energy_follows_flops(self) -> None:
        result = compute_usage(
            prompt_tokens=1_000, completion_tokens=500, prompt_tokens_evaluated=500
        )
        for p in result.per_provider:
            reference = CLOUD_REFERENCE_MODELS[p.provider]
            assert p.flops == pytest.approx(2.0 * reference["params_b"] * 1e9 * 1_000)
            assert p.energy_joules == pytest.approx(p.energy_wh * 3600)

    def test_energy_matches_the_per_flop_formula(self) -> None:
        """Energy is FLOPs times each model's Wh per FLOP, and both are positive.

        ``prompt_tokens_evaluated`` is set so FLOPs can't collapse to 0 and
        make the comparison pass trivially.
        """
        result = compute_usage(10_000, 0, prompt_tokens_evaluated=10_000)
        for p in result.per_provider:
            reference = CLOUD_REFERENCE_MODELS[p.provider]
            wh_per_flop = reference["energy_wh_per_1k_tokens"] / (
                1000 * reference["flops_per_token"]
            )
            assert p.flops > 0
            assert p.energy_wh == pytest.approx(p.flops * wh_per_flop)

    def test_energy_scales_linearly_with_evaluated_tokens(self) -> None:
        one = compute_usage(1_000, 0, prompt_tokens_evaluated=1_000)
        ten = compute_usage(10_000, 0, prompt_tokens_evaluated=10_000)
        for p1, p10 in zip(one.per_provider, ten.per_provider, strict=True):
            assert p10.energy_wh == pytest.approx(10 * p1.energy_wh)

    def test_completion_tokens_alone_give_positive_energy(self) -> None:
        result = compute_usage(500, 500)
        for p in result.per_provider:
            assert p.energy_wh > 0, p.provider

    def test_session_duration_follows_the_session_start(self) -> None:
        import time

        result = compute_usage(
            100_000, 50_000, total_calls=100, session_start=time.time() - 3600
        )
        assert result.session_duration_hours == pytest.approx(1.0, abs=0.01)
        assert compute_usage(1, 1).session_duration_hours == 0.0


class TestPromptTokensEvaluatedFallback:
    def test_fallback_does_not_inflate_with_summed_prompt_tokens(self) -> None:
        """When prompt_tokens_evaluated is 0 (missing), FLOPs must NOT
        be derived from the full `prompt_tokens` sum.

        In a 10-turn conversation with a 100-token system prompt, the
        aggregator sums prompt_tokens = 10 × (sys + history) ≈ 10× the
        true input. The estimate uses only completion_tokens then, which
        is conservative but at least not 10× too high.
        """
        with_evaluated = compute_usage(
            prompt_tokens=5000,
            completion_tokens=200,
            total_calls=10,
            prompt_tokens_evaluated=600,  # known KV-cache-aware count
        )
        without_evaluated = compute_usage(
            prompt_tokens=5000,
            completion_tokens=200,
            total_calls=10,
            prompt_tokens_evaluated=0,  # missing → fallback path
        )

        for missing_p, known_p in zip(
            without_evaluated.per_provider, with_evaluated.per_provider
        ):
            assert missing_p.flops <= known_p.flops + 1, (
                f"Fallback inflated FLOPs for {missing_p.provider}: "
                f"missing_evaluated={missing_p.flops}, "
                f"known_evaluated={known_p.flops}."
            )

    def test_prompt_tokens_are_reported_unchanged(self) -> None:
        """The reported prompt tokens stay the full prompt size, as a cloud
        provider counts them, even when the local engine hit its KV cache."""
        result = compute_usage(
            prompt_tokens=1_000_000,
            completion_tokens=100_000,
            total_calls=10,
            prompt_tokens_evaluated=0,
        )
        assert result.total_prompt_tokens == 1_000_000
        assert result.total_tokens == 1_100_000

    def test_zero_tokens_returns_zero_estimates(self) -> None:
        """Edge case: no work done → no FLOPs, no energy, no negatives."""
        result = compute_usage(prompt_tokens=0, completion_tokens=0)
        assert result.total_tokens == 0
        for p in result.per_provider:
            assert p.flops == 0.0
            assert p.energy_wh == 0.0


class TestUsageRoute:
    """``GET /v1/usage`` reads the session's local rows from telemetry.db."""

    @pytest.fixture
    def client(self, tmp_path, monkeypatch):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from alp.server.routes import router

        monkeypatch.setenv("ALP_HOME", str(tmp_path))
        app = FastAPI()
        app.include_router(router)
        return TestClient(app)

    def test_without_a_database_every_count_is_zero(self, client) -> None:
        resp = client.get("/v1/usage")

        assert resp.status_code == 200
        data = resp.json()
        assert data["total_calls"] == 0
        assert data["total_tokens"] == 0

    def test_counts_local_tokens_and_leaves_cloud_models_out(
        self, client, tmp_path
    ) -> None:
        import time

        from alp.core.types import TelemetryRecord
        from alp.telemetry.store import TelemetryStore

        store = TelemetryStore(tmp_path / "telemetry.db", flush_interval_seconds=0)
        for model_id, prompt, completion in (
            ("qwen3.5:9b", 1_000, 200),
            ("qwen3.5:9b", 200, 140),
            ("gpt-6-luna", 5_000, 5_000),
        ):
            store.record(
                TelemetryRecord(
                    timestamp=time.time(),
                    model_id=model_id,
                    prompt_tokens=prompt,
                    prompt_tokens_evaluated=prompt,
                    completion_tokens=completion,
                    total_tokens=prompt + completion,
                )
            )
        store.close()

        data = client.get("/v1/usage").json()

        assert data["total_calls"] == 2
        assert data["total_prompt_tokens"] == 1_200
        assert data["total_completion_tokens"] == 340
        assert data["total_tokens"] == 1_540
        assert all(p["flops"] > 0 for p in data["per_provider"])

    def test_usage_and_reset_follow_the_configured_path(self, client, tmp_path) -> None:
        import time
        from types import SimpleNamespace

        from alp.core.types import TelemetryRecord
        from alp.telemetry.store import TelemetryStore

        db_path = tmp_path / "custom" / "telemetry.sqlite"
        db_path.parent.mkdir()
        store = TelemetryStore(db_path)
        store.record(
            TelemetryRecord(
                timestamp=time.time(),
                model_id="qwen3.5:9b",
                prompt_tokens=4,
                completion_tokens=3,
                total_tokens=7,
            )
        )
        store.close()
        client.app.state.config = SimpleNamespace(
            telemetry=SimpleNamespace(db_path=str(db_path))
        )

        assert client.get("/v1/usage").json()["total_tokens"] == 7
        assert client.post("/v1/telemetry/reset").json()["records_cleared"] == 1
        assert client.get("/v1/usage").json()["total_tokens"] == 0


class TestUsageDashboardPage:
    def test_dashboard_reads_usage_and_shows_no_prices(self) -> None:
        from alp.server.dashboard import dashboard_page

        page = dashboard_page("en")
        assert "fetch('/v1/usage')" in page
        assert "$" not in page
        for word in ("Savings", "Cost", "per 1M tokens", "monthly"):
            assert word not in page

    def test_dashboard_is_in_the_language_of_the_request(self) -> None:
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from alp.server.dashboard import dashboard_router

        app = FastAPI()
        app.include_router(dashboard_router)
        client = TestClient(app)

        def page(accept: str, query: str = "") -> str:
            response = client.get(
                f"/dashboard{query}", headers={"Accept-Language": accept}
            )
            assert response.status_code == 200
            assert response.headers["vary"] == "Accept-Language"
            assert not re.search(r"\[\[|__[A-Z]+__", response.text)
            return response.text

        german = page("it-IT, de-AT;q=0.9, fr-FR;q=0.8")
        assert '<html lang="de" dir="ltr">' in german
        assert "Anfragen insgesamt" in german
        arabic = page("ar-EG")
        assert '<html lang="ar" dir="rtl">' in arabic
        assert '<html lang="es-ES" dir="ltr">' in page("es-MX")
        # The choice in ALP's settings wins, also when it is English.
        assert '<html lang="en" dir="ltr">' in page("de-DE", "?language=en")
        # The next request without a choice is not affected, nor by a bad one.
        assert '<html lang="tr" dir="ltr">' in page("tr-TR", "?language=<script>")
        assert '<html lang="en" dir="ltr">' in page("it-IT")

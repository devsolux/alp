"""Hybrid agents account for usage in tokens and route on unitless cost tiers."""

from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from alp.agents.hybrid import _model_quirks as quirks
from alp.agents.hybrid import runner
from alp.agents.hybrid import toolorchestra as toolorch
from alp.agents.hybrid._base import (
    COST_TIERS,
    LocalCloudAgent,
    TokenUsage,
    cost_tier_label,
    resolve_cost_tier,
)
from alp.agents.hybrid.baseline_cloud import BaselineCloudAgent
from alp.agents.hybrid.baseline_local import BaselineLocalAgent
from alp.agents.hybrid.conductor import _default_pool as conductor_default_pool
from alp.agents.hybrid.conductor import _resolve_worker_pool as conductor_resolve_pool
from alp.agents.hybrid.minions import _prefetch_context
from alp.agents.hybrid.skillorchestra import orchestrator as skill_orchestrator
from alp.agents.hybrid.skillorchestra.prompts import format_baseline_tool_info
from alp.agents.hybrid.skillorchestra.stage_router import StageSkillHandbook
from alp.agents.hybrid.skillorchestra.types import AgentProfile, UsageStats

_TOKEN_KEYS = {
    "tokens_local",
    "tokens_cloud",
    "cloud_prompt_tokens",
    "cloud_completion_tokens",
}
_HANDBOOK_SEED = (
    Path(__file__).resolve().parents[2]
    / "src/alp/agents/hybrid/skillorchestra/handbook_seed.json"
)


# --- TokenUsage -------------------------------------------------------------


def test_token_usage_splits_local_and_cloud_tokens():
    usage = TokenUsage()
    usage.add(10, 5, is_local=True)
    usage.add(100, 40, is_local=False)
    usage.add_cloud(7, 3)
    usage.add_local(1, None)  # type: ignore[arg-type]

    assert usage.as_metadata() == {
        "tokens_local": 16,
        "tokens_cloud": 150,
        "cloud_prompt_tokens": 107,
        "cloud_completion_tokens": 43,
    }


def test_soft_fail_metadata_carries_zero_tokens():
    meta = LocalCloudAgent._soft_fail_metadata("broken json")

    assert _TOKEN_KEYS <= set(meta)
    assert all(meta[key] == 0 for key in _TOKEN_KEYS)


# --- Cost tiers -------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("cheap", 0.25),
        ("Medium", 0.5),
        (" premium ", 1.0),
        (None, 0.5),
        ("", 0.5),
        (0.75, 0.75),
        (1, 1.0),
    ],
)
def test_resolve_cost_tier_for_cloud_workers(value, expected):
    assert resolve_cost_tier(value, is_local=False) == expected


def test_local_workers_always_weigh_zero():
    assert resolve_cost_tier("premium", is_local=True) == 0.0
    assert resolve_cost_tier(None, is_local=True) == COST_TIERS["local"] == 0.0


@pytest.mark.parametrize("value", ["pricey", 1.5, -0.1, True, ["cheap"]])
def test_resolve_cost_tier_rejects_unknown_values(value):
    with pytest.raises(ValueError, match="cost_tier"):
        resolve_cost_tier(value, is_local=False)


@pytest.mark.parametrize(
    ("weight", "label"),
    [(0.0, "local"), (0.25, "cheap"), (0.5, "medium"), (0.9, "premium")],
)
def test_cost_tier_label_names_the_nearest_tier(weight, label):
    assert cost_tier_label(weight) == label


# --- Model quirks -----------------------------------------------------------


@pytest.mark.parametrize(
    "model", ["claude-opus-5-5", "claude-sonnet-4-6", "claude-haiku-4-5"]
)
def test_claude_models_take_no_temperature(model):
    assert not quirks.supports_temperature(model)


@pytest.mark.parametrize(
    ("model", "expected"),
    [
        ("claude-opus-5-6", "auto"),
        ("claude-opus-5-5", "auto"),
        ("claude-opus-5", "any"),
    ],
)
def test_no_tool_is_forced_on_a_model_that_refuses_it(monkeypatch, model, expected):
    """Regression: the web search of these agents failed with a 400."""
    anthropic = pytest.importorskip("anthropic")
    from unittest.mock import MagicMock

    from alp.agents.hybrid._base import LocalCloudAgent

    client = MagicMock()
    client.messages.create.return_value = MagicMock(content=[])
    monkeypatch.setattr(anthropic, "Anthropic", lambda **_: client)
    client.messages.create.return_value.usage = MagicMock(
        input_tokens=1, output_tokens=1, server_tool_use=None
    )

    LocalCloudAgent._call_anthropic(
        model, user="q", tools=[{"name": "web_search"}], tool_choice={"type": "any"}
    )

    sent = client.messages.create.call_args.kwargs
    assert sent["tool_choice"] == {"type": expected}


@pytest.mark.parametrize("model", ["gpt-6.1-terra", "gemini-3.8-flash", "qwen3.5-9b"])
def test_other_models_take_temperature(model):
    assert quirks.supports_temperature(model)


@pytest.mark.parametrize(
    ("model", "expected"),
    [
        ("gpt-6.2-sol", True),
        ("gpt-5.4", True),
        ("claude-opus-5-5", False),
        ("gemini-3.8-flash", False),
    ],
)
def test_openai_reasoning_models(model, expected):
    assert quirks.is_openai_reasoning_model(model) is expected


@pytest.mark.parametrize(
    ("model", "budget"),
    [
        ("gpt-6.1-terra", 16384),
        ("gemini-3.8-flash", 16384),
        ("google/gemini-4-carbon", 16384),
        ("claude-sonnet-4-6", 4096),
        ("Qwen/Qwen3.5-27B-FP8", 4096),
    ],
)
def test_reasoning_models_get_a_larger_output_budget(model, budget):
    assert quirks.default_max_output_tokens(model) == budget


# --- Baselines and minions --------------------------------------------------


def test_baseline_cloud_reports_cloud_prompt_and_completion_tokens():
    agent = BaselineCloudAgent(MagicMock(), "claude-sonnet-4-6")
    agent._call_cloud = MagicMock(return_value=("answer", 120, 30))

    text, meta = agent._run_paradigm("question", None)

    assert text == "answer"
    assert {k: meta[k] for k in _TOKEN_KEYS} == {
        "tokens_local": 0,
        "tokens_cloud": 150,
        "cloud_prompt_tokens": 120,
        "cloud_completion_tokens": 30,
    }


def test_baseline_local_reports_zero_cloud_tokens():
    agent = BaselineLocalAgent(
        MagicMock(),
        "unused",
        local_model="qwen3.5-9b",
        local_endpoint="http://127.0.0.1:8001/v1",
    )
    agent._call_vllm = MagicMock(return_value=("answer", 50, 20))

    _, meta = agent._run_paradigm("question", None)

    assert meta["tokens_local"] == 70
    assert meta["cloud_prompt_tokens"] == meta["cloud_completion_tokens"] == 0


def test_minions_tavily_prefetch_counts_searches(monkeypatch):
    import alp.agents.hybrid.minions as minions_module

    monkeypatch.setattr(
        minions_module,
        "tavily_search_context",
        MagicMock(
            return_value={
                "text": "docs",
                "success": True,
                "engine": "tavily",
                "n_searches": 1,
                "error": None,
            }
        ),
    )

    out = _prefetch_context(
        "q", "anthropic", "claude-opus-5-5", search_backend="tavily"
    )

    assert out["text"] == "docs"
    assert out["n_searches"] == 1
    assert out["tokens_in"] == out["tokens_out"] == 0


# --- Conductor --------------------------------------------------------------


def test_conductor_default_pool_uses_current_models():
    pool = conductor_default_pool()

    models = {worker["model"] for worker in pool}
    assert "qwen/qwen4-max" in models


def test_conductor_accepts_any_named_cloud_model():
    cfg = {
        "worker_pool": [
            {"id": 0, "name": "mid", "endpoint": "openai", "model": "gpt-6.1-terra"}
        ]
    }

    pool = conductor_resolve_pool(cfg, None, None, "claude-opus-5-5")

    assert pool[0]["model"] == "gpt-6.1-terra"


# --- ToolOrchestra ----------------------------------------------------------


def _pool_cfg(**extra):
    return {
        "worker_pool": [
            {"id": 0, "name": "search", "type": "anthropic-web-search"},
            {
                "id": 1,
                "name": "solver",
                "type": "openai",
                "model": "gpt-6.1-terra",
                **extra,
            },
        ]
    }


def test_toolorchestra_worker_pool_accepts_cost_tier_and_rank():
    pool = toolorch._resolve_worker_pool(
        _pool_cfg(cost_tier="premium", rank=3), None, None, "claude-opus-5-5"
    )

    assert pool[1]["cost_tier"] == "premium"
    assert pool[1]["rank"] == 3


def test_toolorchestra_rejects_unknown_cost_tier():
    with pytest.raises(
        ValueError, match=r"Invalid worker_pool entry \[1\]: unknown cost_tier"
    ):
        toolorch._resolve_worker_pool(
            _pool_cfg(cost_tier="pricey"), None, None, "claude-opus-5-5"
        )


@pytest.mark.parametrize("rank", ["high", 2.5, True])
def test_toolorchestra_rejects_non_int_rank(rank):
    with pytest.raises(ValueError, match=r"Invalid worker_pool entry \[1\]: 'rank'"):
        toolorch._resolve_worker_pool(
            _pool_cfg(rank=rank), None, None, "claude-opus-5-5"
        )


def test_toolorchestra_fallback_prefers_rank_then_cost_tier():
    workers = [
        {"id": 0, "type": "vllm", "model": "local", "rank": 1},
        {"id": 1, "type": "openai", "model": "mid", "cost_tier": "premium"},
        {
            "id": 2,
            "type": "openai",
            "model": "frontier",
            "cost_tier": "cheap",
            "rank": 2,
        },
    ]
    assert max(workers, key=toolorch._worker_strength)["id"] == 2

    unranked = [
        {"id": 0, "type": "openai", "model": "a", "cost_tier": "cheap"},
        {"id": 1, "type": "anthropic", "model": "b", "cost_tier": "premium"},
        {"id": 2, "type": "vllm", "model": "c"},
    ]
    assert max(unranked, key=toolorch._worker_strength)["id"] == 1


def test_toolorchestra_default_pool_shows_tiers():
    pool = toolorch._default_pool("qwen3.5-9b", "http://127.0.0.1:8001/v1")

    assert max(
        (w for w in pool if w["type"] not in toolorch._TOOLORCH_SEARCH_TYPES),
        key=toolorch._worker_strength,
    )["name"].startswith("frontier-")
    block = toolorch._build_pool_block(pool)
    assert "local cost tier" in block
    assert "premium cost tier" in block
    assert "medium cost tier" in block


def test_toolorchestra_rl_tool_spec_lists_cost_tiers():
    spec = json.dumps(toolorch.RL_TOOLS_SPEC)

    assert "relative cost tier" in spec


@pytest.mark.parametrize(
    ("slot", "model"),
    [
        ("reasoner-1", toolorch._FRONTIER_OPENAI_MODEL),
        ("answer-2", toolorch._MID_TIER_OPENAI_MODEL),
        ("answer-3", toolorch._PAPER_GENERALIST_TIER3_OPENROUTER),
        ("answer-math-1", toolorch._PAPER_CODER_OPENROUTER),
        ("search-1", "tavily"),
    ],
)
def test_toolorchestra_paper_experts(slot, model):
    worker = toolorch._paper_expert_for(slot, None, None, "claude-opus-5-5")

    assert worker["model"] == model


def test_toolorchestra_call_worker_returns_tokens_and_search_count(monkeypatch):
    monkeypatch.setattr(
        toolorch,
        "tavily_search_context",
        MagicMock(return_value={"text": "hits", "n_searches": 1}),
    )

    result = toolorch._call_worker(
        {"type": "tavily-search", "model": "tavily"}, "q", {}
    )

    assert result == ("hits", 0, 0, False, 1)


# --- SkillOrchestra ---------------------------------------------------------


def test_skillorchestra_baseline_tool_info_names_tiers():
    info = format_baseline_tool_info()

    assert "$" not in info
    assert "search-1 (premium)" in info
    assert "answer-math-2 (cheap)" in info


def test_usage_stats_round_trip():
    stats = UsageStats()
    stats.update(100, 20, 1.5)
    stats.update(300, 40, 2.5)

    data = stats.to_dict()
    assert data == {
        "avg_prompt_tokens": 200.0,
        "avg_completion_tokens": 30.0,
        "avg_latency_s": 2.0,
        "total_executions": 2,
    }
    assert UsageStats.from_dict(data) == stats

    profile = AgentProfile(agent_id="a", usage_stats=stats)
    dumped = profile.to_dict()
    assert dumped["usage_stats"] == data
    assert AgentProfile.from_dict(dumped).usage_stats == stats


def test_handbook_seed_loads():
    assert StageSkillHandbook.load(str(_HANDBOOK_SEED)) is not None


def test_skillorchestra_counts_search_tokens_as_cloud(monkeypatch):
    agent = SimpleNamespace(
        _cloud_endpoint="anthropic",
        _cloud_model="claude-opus-5-5",
        _local_model="qwen3.5-9b",
        _local_endpoint="http://127.0.0.1:8001/v1",
        record_trace_event=lambda event: None,
    )
    steps = iter(
        [
            ("", [{"name": "search", "input": {"model": "search-3"}}], 10, 2),
            ("", [{"name": "answer", "input": {"model": "answer-3"}}], 20, 4),
        ]
    )
    monkeypatch.setattr(
        skill_orchestrator, "_orchestrate_step", lambda *a, **k: next(steps)
    )
    monkeypatch.setattr(
        skill_orchestrator,
        "run_search",
        MagicMock(
            return_value={
                "query": "q",
                "search_results_data": ["doc"],
                "tokens_in": 5,
                "tokens_out": 1,
                "search_cloud_prompt_tokens": 300,
                "search_cloud_completion_tokens": 50,
                "web_search_uses": 1,
                "is_local": True,
            }
        ),
    )
    monkeypatch.setattr(
        skill_orchestrator,
        "run_answer",
        MagicMock(
            return_value={
                "alias": "answer-3",
                "pred": "42",
                "tokens_in": 7,
                "tokens_out": 3,
                "is_local": True,
            }
        ),
    )

    answer, meta = skill_orchestrator.run_orchestrator(
        agent, "problem", cfg={}, handbook=None, strategy="none"
    )

    assert answer == "42"
    assert meta["tokens_local"] == 5 + 1 + 7 + 3
    assert meta["cloud_prompt_tokens"] == 10 + 20 + 300
    assert meta["cloud_completion_tokens"] == 2 + 4 + 50


# --- Runner -----------------------------------------------------------------


def test_runner_rows_carry_cloud_tokens(tmp_path):
    agent = MagicMock()
    agent.run.return_value = SimpleNamespace(
        content="answer",
        metadata={
            "tokens_local": 9,
            "tokens_cloud": 15,
            "cloud_prompt_tokens": 10,
            "cloud_completion_tokens": 5,
            "latency_s": 1.0,
        },
    )

    row = runner._run_one_inner(
        agent, "gaia", {"task_id": "t1", "question": "q"}, str(tmp_path)
    )

    assert row["cloud_prompt_tokens"] == 10
    assert row["cloud_completion_tokens"] == 5
    assert "cost_usd" not in row
    error_row = runner._error_row({"task_id": "t2"}, time.time(), "boom")
    assert error_row["cloud_prompt_tokens"] == error_row["cloud_completion_tokens"] == 0


def test_runner_summary_totals_tokens(tmp_path, capsys):
    rows = [
        {
            "task_id": "a",
            "tokens_local": 100,
            "tokens_cloud": 30,
            "cloud_prompt_tokens": 20,
            "cloud_completion_tokens": 10,
            "score": {"success": True},
        },
        {
            "task_id": "b",
            "tokens_local": 50,
            "tokens_cloud": 12,
            "cloud_prompt_tokens": 9,
            "cloud_completion_tokens": 3,
            "score": {"success": False},
        },
    ]
    (tmp_path / "results.jsonl").write_text("\n".join(json.dumps(r) for r in rows))
    cell = {"method": "baseline_cloud", "bench": "gaia", "n": 2}

    runner._write_summary(tmp_path, "cell", cell, [{}, {}], time.time())

    summary = json.loads((tmp_path / "summary.json").read_text())
    assert summary["tokens_local_total"] == 150
    assert summary["tokens_cloud_total"] == 42
    assert summary["cloud_prompt_tokens_total"] == 29
    assert summary["cloud_completion_tokens_total"] == 13
    assert not any("cost" in key for key in summary)
    assert "$" not in capsys.readouterr().out

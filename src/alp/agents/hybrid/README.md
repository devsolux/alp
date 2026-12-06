# Hybrid local+cloud paradigm agents

Six paradigms ported from the original ``hybrid-local-cloud-compute``
harness — each is registered as a standard ALP agent so the rest
of the platform (SDK, CLI, distillation, evals) can use them like any
other agent. Results live under ``$ALP_HYBRID_EXPERIMENTS_DIR``
(defaults to ``~/.alp/experiments/hybrid/``).

| Agent             | Plan shape      | Trains what?         | Workers                   |
|-------------------|-----------------|----------------------|---------------------------|
| `minions`         | reactive loop   | nothing              | 1 local + 1 cloud         |
| `conductor`       | static DAG      | (paper: 7B planner)  | up to 5 frontier+open     |
| `archon`          | static recipe   | nothing (search)     | K local + cloud rank/fuse |
| `advisors`        | reactive loop   | (paper: local model) | 1 local + 1 cloud         |
| `skillorchestra`  | per-query pick  | (paper: profiler)    | 1 local + 1 cloud         |
| `toolorchestra`   | reactive loop   | (paper: 8B RL)       | local + tools + LLM pool  |

Items in parentheses are what the *paper* trains. These ALP ports
are **inference-only** — none modify weights. The trained variants (advisor
RL, Orchestrator-8B, SkillOrchestra learn-phase) stay TODOs; the prompted
lower-bounds get you 80-90% of the headline accuracy with no training.

## What's where

```
src/alp/agents/hybrid/
├── _base.py          LocalCloudAgent ABC + SDK helpers, TokenUsage, cost tiers
├── _model_quirks.py  per-family request quirks (temperature, reasoning budgets)
├── _prompts.py       GAIA / SWE-bench answer-format instructions
├── advisors.py       executor ↔ advisor ↔ executor (3-step)
├── conductor.py      static DAG planner
├── minions.py        HazyResearch Minions wrapper
├── archon.py         Archon (generator → ranker → fuser)
├── skillorchestra/   SkillOrchestra eval-orchestrator port (see its README)
├── toolorchestra.py  prompted multi-turn tool dispatcher
├── runner.py         CLI: python -m ...hybrid.runner --cell NAME
├── registry/         <method>.toml — one cell per (bench, local, cloud, N)
└── scripts/
    └── new_experiment.sh   scaffold a new cell, run instructions
```

The Modal-backed SWE-bench-Verified scorer is in
`src/alp/evals/scorers/swebench_harness.py` (next to the existing
structural scorer).

## Quickstart

```bash
cd alp
source .env                                           # API keys

# 1. Start vLLM in another shell (see your local launch recipe)
#    CUDA_VISIBLE_DEVICES=0 .venv/bin/python -m vllm.entrypoints.openai.api_server \
#       --model Qwen/Qwen3.5-27B-FP8 --port 8001 ...

# 2. (Optional) for Minions: install the upstream library
.venv/bin/uv pip install -e path/to/minions

# 3. Run a smoke cell
.venv/bin/python -m alp.agents.hybrid.runner \
    --cell minions-gaia-qwen27b-opus-3
```

Outputs land in
`$ALP_HYBRID_EXPERIMENTS_DIR/runs/<cell>/{results.jsonl,summary.json,config.json,logs/}`
(defaults to `~/.alp-hybrid/experiments/`). The schema follows the
hybrid harness and reports usage in tokens: each row carries
`tokens_local`, `tokens_cloud`, `cloud_prompt_tokens` and
`cloud_completion_tokens`, and `summary.json` carries the matching
`*_total` fields.

## Cost tiers

Routing that weighs one worker against another uses a unitless relative
cost tier, not a price: local workers are `local` (0.0), and cloud workers
are `cheap` (0.25), `medium` (0.5, the default) or `premium` (1.0).
ToolOrchestra reads it from `cost_tier` in each `worker_pool` entry and
shows it to the prompted orchestrator next to the worker. It also takes an
int `rank` per worker: when the orchestrator never answers, the fallback
calls the non-search worker with the highest `rank`, then the highest tier.
The ToolOrchestra and SkillOrchestra tool tables name the same tiers where
upstream listed per-token prices.

## Adding a cell

```bash
src/alp/agents/hybrid/scripts/new_experiment.sh \
    --method conductor --bench gaia \
    --local qwen3.5-27b --cloud claude-opus-4-7 --n 30
```

That appends a `[cells.<name>]` block to
`registry/conductor.toml` and prints the runner invocation.

## How good is each paradigm?

Numbers from the upstream hybrid harness at full N —
GAIA val n=165, SWE-bench-Verified n=500. Local = Qwen-3.5-27B-FP8, cloud
= Opus 4.7. Cloud-only baseline: GAIA 0.570, SWE 0.238.

| paradigm           | shape                | GAIA acc | SWE acc | verdict                                          |
|--------------------|----------------------|----------|---------|--------------------------------------------------|
| **minions**        | reactive 1L+1C loop  | 0.576    | 0.276   | **keep** — matches cloud on GAIA, wins SWE       |
| **skillorchestra** | per-query router     | 0.570    | 0.298   | **keep** — cloud-level accuracy on both          |
| conductor          | static DAG planner   | 0.503    | 0.296   | mixed — wins SWE, −7pp on GAIA                   |
| advisors           | exec ↔ advisor loop  | 0.497    | 0.302   | mixed — wins SWE, −7pp on GAIA                   |
| archon             | gen → rank → fuse    | 0.376    | 0.288   | dominated on GAIA (−19pp); only mid on SWE       |
| toolorchestra      | RL'd 8B + tool pool  | —        | —       | port lands but untested at full N (heavy infra)  |

Compare token usage across cells with the `summary.json` token totals
(`tokens_local_total`, `cloud_prompt_tokens_total`,
`cloud_completion_tokens_total`).

Cell configs in `registry/` are copies of the hybrid harness's
`experiments/registry/` — same models, same N, same `method_cfg` — so
these ALP cells should reproduce the harness numbers within
noise. Until that's validated, the harness stays the authoritative
reference.

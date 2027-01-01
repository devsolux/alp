---
title: Skills Workflow
description: End-to-end tutorial — install skills, use them with an agent, discover patterns from traces, and optimize with DSPy
---

# Skills Workflow Tutorial

This tutorial walks through the complete skills lifecycle: installing skills from public sources, using them with a local agent, discovering patterns from trace history, and optimizing skill descriptions with DSPy. By the end you will have a working skills setup that improves over time.

!!! note "Before you begin"
    This tutorial assumes ALP is installed with Ollama running and a model available (e.g., `qwen3.5:9b`). If you have not completed setup yet, start with the [Quick Start guide](../getting-started/quickstart.md).

## Step 1: Install Skills from Hermes Agent

ALP can import skills from the [Hermes Agent](https://github.com/NousResearch/hermes-agent) skill library maintained by NousResearch. Add it as a source in `~/.alp/config.toml`:

```toml
[[skills.sources]]
source = "hermes"
```

Download its catalog. This is the only step that uses the network: it clones the Hermes repo to `~/.alp/skill-cache/hermes/` (~5s the first time).

```bash
alp skill refresh hermes
```

Now install a few skills from the cached catalog:

```bash
# Install individual skills
alp skill install hermes:llm-wiki
alp skill install hermes:arxiv

# Or bulk install an entire category (shows the plan and asks first)
alp skill sync hermes --category research
```

Verify what's installed:

```bash
alp skill list
```

You should see a table with each package's ID (such as `imported:hermes/llm-wiki`), its description and its status.

## Step 2: Inspect an Installed Skill

Let's look at what the `llm-wiki` skill contains:

```bash
alp skill info imported:hermes/llm-wiki
```

This shows the skill's metadata — author, description, tags, capabilities, requirements, whether it has structured steps or markdown instructions, and where it came from.

You can also inspect the raw SKILL.md:

```bash
cat ~/.alp/skills/hermes/llm-wiki/SKILL.md | head -40
```

The `.source` file is the install record ALP wrote:

```bash
cat ~/.alp/skills/hermes/llm-wiki/.source
```

It shows the source (`hermes`), the git commit it was imported from, digests of the upstream and installed files, which tool names were translated (e.g., `Edit->apply_patch`), and the install timestamp. If the package's files change after the install, ALP stops using it until you reinstall it.

## Step 3: Use Skills with an Agent

Installing a skill does not hand it to chat. Choose the skills chat may use:

```bash
alp config set skills.active "imported:hermes/llm-wiki,imported:hermes/arxiv"
```

Now let's ask the agent a question that should trigger skill usage:

```bash
alp ask --agent orchestrator "Use the llm-wiki skill to explain how model entries should be organized" \
  --engine ollama --model qwen3.5:9b
```

The agent will:
1. See the skill catalog and `skill_llm-wiki` tool definition
2. Decide to invoke `skill_llm-wiki`
3. Receive the markdown instructions from the skill
4. Follow those instructions in its answer

Try the other installed skill too:

```bash
alp ask --agent orchestrator "Use the arxiv skill to outline how you would research transformer efficiency" \
  --engine ollama --model qwen3.5:9b
```

The `simple` agent intentionally cannot call tools. Use `orchestrator` or another tool-capable agent whenever you want a skill to be invoked.

## Step 4: Create Your Own Skill

Write the instructions to a file:

```bash
cat > reviewer.md << 'EOF'
When asked to review code, follow this approach:

1. **Security scan first** — check for injection vulnerabilities, hardcoded secrets, unsafe deserialization
2. **Correctness** — verify logic, edge cases, error handling
3. **Style** — naming, structure, consistency with surrounding code
4. **Summary** — one paragraph with the verdict: approve, request changes, or block

Always start with security. If you find a security issue, flag it as BLOCKING regardless of other concerns.
EOF
```

Create the skill as a local package and check it:

```bash
alp skill new my-reviewer \
  --description "Review code changes with a security-first approach" \
  --body-file reviewer.md
alp skill validate local:my-reviewer
```

ALP writes it to `~/.alp/skills/local/my-reviewer/SKILL.md`. Add it to the active skills and try it:

```bash
alp config set skills.active "imported:hermes/llm-wiki,imported:hermes/arxiv,local:my-reviewer"
```

```bash
alp ask --agent orchestrator "Use the my-reviewer skill to review this function: def login(user, pwd): return db.query(f'SELECT * FROM users WHERE name={user} AND pass={pwd}')" \
  --engine ollama --model qwen3.5:9b
```

The agent should follow the security-first approach and flag the SQL injection vulnerability.

## Step 5: Generate Traces

For the learning loop to work, we need traces. Run several queries that use skills:

```bash
# Tracing is disabled in the generated config until you opt in
alp config set traces.enabled true

# Generate a few traces
alp ask --agent orchestrator "Use llm-wiki to describe a model entry"
alp ask --agent orchestrator "Use my-reviewer to review: def add(a,b): return a+b"
alp ask --agent orchestrator "Use llm-wiki to describe an evaluation entry"
alp ask --agent orchestrator "Use my-reviewer to review: lambda x: x**2"
alp ask --agent orchestrator "Use llm-wiki to describe a dataset entry"
alp ask --agent orchestrator "Use my-reviewer to review: def square(x): return x*x"
```

Each query produces one trace in `~/.alp/traces.db`. An invoked skill's tool-call step includes the `skill`, `skill_source`, and `skill_kind` metadata tags.

## Step 6: Discover Patterns from Traces

Mine the trace store for recurring tool sequences:

```bash
# Preview without writing
alp skill discover --dry-run --min-frequency 2 --min-outcome 0

# Save discovered patterns as local packages
alp skill discover --min-frequency 2 --min-outcome 0
```

Each discovered pattern becomes a local package (`local:<name>`) and appears in `alp skill list`. Add its ID to `[skills] active` to use it in chat.

Discovery requires recurring sequences of at least two tool calls. `--min-outcome 0` includes new traces that have not yet been scored.

## Step 7: Optimize Skills with DSPy

Once you have enough traces (at least 3-5 per skill), run the optimizer:

```bash
# Preview what would be optimized
alp optimize skills --dry-run --min-traces 3

# Run DSPy optimization
alp optimize skills --policy dspy --min-traces 3
```

This produces overlay files at `~/.alp/learning/skills/<skill-name>/optimized.toml` with improved descriptions and few-shot examples extracted from your best traces.

Inspect what was produced:

```bash
alp skill show-overlay llm-wiki
alp skill show-overlay my-reviewer
```

The next time you run a query, the agent sees the optimized descriptions and few-shot examples in its system prompt.

## Step 8: Benchmark the Impact

Run a quick benchmark to see if skills + optimization actually help:

```bash
# Smoke test: 4 conditions × 1 seed × 5 tasks
alp bench skills --max-samples 5 --seeds 42
```

This runs the PinchBench benchmark in four conditions (no skills, skills on, DSPy-optimized, GEPA-optimized) and produces a markdown report in `~/.alp/results/skill-benchmark/`.

## Step 9: Configure Sources and Auto-Optimization

Add this to `~/.alp/config.toml`:

```toml
[skills]
enabled = true
active = "imported:hermes/llm-wiki,local:my-reviewer"

[[skills.sources]]
source = "hermes"
filter = { category = ["research", "coding"] }

[learning.skills]
optimizer = "dspy"
min_traces_per_skill = 20
```

Run `alp skill refresh` and then `alp skill sync` to keep the research and coding skills from Hermes up to date; ALP never downloads skills on its own. Once enough traces have accumulated (they need `[traces] enabled = true`), run `alp optimize skills` to improve the skills from them.

## What You Learned

| Concept | What you did |
|---------|-------------|
| **Installing skills** | `alp skill refresh hermes`, then `alp skill install hermes:arxiv` — imported from public sources |
| **Choosing skills** | `[skills] active` — the package IDs chat may use |
| **Using skills** | `alp ask --agent orchestrator "Use the llm-wiki skill..."` — a tool-capable agent invokes skills |
| **Creating skills** | `alp skill new` — wrote a local package with Markdown instructions |
| **Generating traces** | Enabled tracing and ran skill-using queries to populate the trace store |
| **Discovering patterns** | `alp skill discover` — mined traces for recurring tool sequences |
| **Optimizing skills** | `alp optimize skills --policy dspy` — improved descriptions + few-shot examples |
| **Benchmarking** | `alp bench skills` — measured the impact across 4 conditions |
| **Configuration** | Added `[skills]`, `[[skills.sources]]` and `[learning.skills]` config sections |

## Next Steps

- Browse the [full skills user guide](../user-guide/skills.md) for all CLI commands and configuration options
- Read the [skills architecture](../architecture/skills.md) for the technical deep-dive
- Explore the [Hermes Agent skill library](https://github.com/NousResearch/hermes-agent/tree/main/skills) for more skills to install
- Try [OpenClaw skills](https://github.com/openclaw/skills) for community-contributed skills

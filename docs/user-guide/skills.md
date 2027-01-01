---
title: Skills
description: Skill packages — install them from catalogs, write your own, choose the ones chat uses, optimize and share them
search.boost: 2.0
---

# Skills

Skills teach agents **how to better use tools and improve their reasoning**. A skill is a package of agent instructions (`SKILL.md`), a pipeline of tool calls (`skill.toml`), or both.

Every skill an agent can use is offered to it as a tool. The skills appear in a short catalog in the system prompt. When the agent invokes one, its pipeline results, its Markdown instructions or both are added to the conversation.

## Overview

| Concept | Description |
|---------|-------------|
| **Skill package** | A folder with `SKILL.md`, `skill.toml` or both, plus optional `references/`, `assets/`, `templates/` and `scripts/`. Every package has a stable **package ID**. |
| **Package service** | `SkillPackageService` (`alp.skills.packages`) lists, installs, writes, syncs, validates and removes packages. `alp skill`, the `/v1/skills` API and the `skill_manage` chat tool all use it. |
| **Source** | A catalog to install skills from: Hermes Agent, OpenClaw or a GitHub repository, configured under `[[skills.sources]]`. |
| **Active skills** | The packages chat may use, chosen with `[skills] active`. |
| **Overlay** | A file in `~/.alp/learning/skills/` with an optimized description and few-shot examples. |

## Quick Start

```bash
# List installed packages and their IDs
alp skill list

# Write your own skill
alp skill new code-explainer -d "Explain code in plain language" --body-file explainer.md

# Download a source's catalog, then search and install from it
alp skill refresh hermes
alp skill search notes
alp skill install hermes:apple-notes

# Let chat use them
alp config set skills.active "local:code-explainer,imported:hermes/apple-notes"

# Run a stepped skill directly
alp skill run builtin:email-draft -a context="..." -a intent="..."
```

`alp skill run` executes a skill's tool steps, including nested skills. It
loads only the tools that the pipeline needs; a nonempty `tools.enabled` list
restricts that selection. Capability checks, rate limits, and audit events use
the `skill:cli` identity, and sensitive tools ask for confirmation. Instruction-only
skills have no executable pipeline and exit with an explanation instead of
reporting success. A failed step also produces a nonzero exit status.

## Package IDs and Where Packages Live

Every package has an ID that says what kind it is. Kinds never shadow each
other: two packages can share a name, and you tell them apart by ID.

| Kind | ID | Location | Can be edited / removed |
|------|----|----------|-------------------------|
| Built-in | `builtin:<name>` | Shipped with ALP | No / no |
| Workspace | `workspace:<name>` | `./skills/<name>/` in the directory you run ALP from | Edit the files yourself / no |
| Local | `local:<name>` | `<skills_dir>/local/<name>/` | Yes / yes |
| Imported | `imported:<source>/<name>` | `<skills_dir>/<source>/<name>/` | No (reinstall it) / yes |

`skills_dir` defaults to `~/.alp/skills`. Names are 1 to 64 lowercase letters,
digits and single hyphens, such as `apple-notes`.

Only these folders hold packages. A `*.toml` file or a skill folder placed
directly in `skills_dir` is not loaded; write a local package with
`alp skill new` instead, or move the folder to `<skills_dir>/local/<name>/`.

Commands that take a package accept its ID, or its name when only one installed
package has that name.

## Skill Definition Format

### Directory Structure

```
research-and-summarize/
├── SKILL.md              # Markdown instructions (loaded on invocation)
├── skill.toml            # Structured pipeline steps
├── templates/            # Optional templates
├── references/           # Optional detailed docs
├── assets/               # Optional static resources
└── scripts/              # Optional executable helpers (see Scripts below)
```

A package holds at most 256 files and 5 MiB, no file larger than 1 MiB, no
symbolic links and nothing nested deeper than 8 folders. A package that breaks
these limits is listed with a problem and is not used.

### skill.toml (Structured Pipeline)

Pipeline skills define a sequence of tool calls that execute deterministically:

```toml
[skill]
name = "research-and-summarize"
version = "0.1.0"
description = "Search the web and produce a structured summary"
author = "alp"
tags = ["research", "summarization"]
required_capabilities = ["network:fetch"]
depends = ["summarize"]

[[skill.steps]]
tool_name = "web_search"
arguments_template = '{"query": "{query}"}'
output_key = "search_results"

[[skill.steps]]
skill_name = "summarize"
arguments_template = '{"text": "{search_results}"}'
output_key = "summary"
```

Steps can call tools (`tool_name`) or other skills (`skill_name`). Template placeholders like `{query}` become the skill's input parameters. Output keys chain between steps.

`arguments_template` is a JSON object with placeholders:

- Inside quotes, as in `"{query}"`, the value is inserted as text. Quotes, backslashes and line breaks in it need no care.
- Outside quotes, as in `{"max_results": {count}}`, the value becomes one JSON value: a number, a list, an object, or a string when it is none of these. The step fails if there is no value for it.

JSON quoting does not protect a shell command or code. A step that puts a value into the `command` of `shell_exec` or the `code` of `code_interpreter` runs whatever that value contains, so do not insert another step's output there.

When an agent calls a skill, the whole pipeline may take as long as the time limits of its tools added up, with at least 30 seconds and at most 15 minutes. A step that calls another skill counts as 15 minutes.

### SKILL.md (Instructional Content)

Instructional skills provide Markdown guidance that agents follow using their other tools:

```markdown
---
name: code-explainer
description: Explain code in plain language with examples
license: MIT
metadata:
  alp:
    version: "0.1.0"
    author: alp
    tags: [coding, explanation]
    requires:
      tools: [file_read]
---

When asked to explain code, follow this approach:

1. Identify the programming language
2. Break the code into logical sections
3. Explain each section in plain language
4. Provide a one-sentence summary at the end
```

The YAML frontmatter follows the [agentskills.io](https://agentskills.io/specification) open standard. Required fields: `name`, `description`. Optional: `license`, `compatibility`, `metadata`, `allowed-tools`.

### Requirements

`metadata.alp.requires` lists what a skill cannot work without and
`metadata.alp.optional` what it can use when present. Each may name `tools`,
`connectors` and `mcp` slots (`mcp: [{slot: notes, tools: [search]}]`); a
managed agent binds each slot to one of its MCP servers. Chat skips a skill
whose required tools or connectors it does not have, and every skill that
requires an MCP slot. Declaring a requirement grants nothing: what a skill may
use is decided by the agent's tools and the security policy.

### What Happens on Invocation

| Skill has | On invocation |
|-----------|---------------|
| `skill.toml` steps only | Execute the pipeline, return results |
| `SKILL.md` only | Return the Markdown instructions — the agent follows them in later turns |
| Both | Execute the pipeline steps and return the Markdown guidance alongside the results |

When the skill's folder holds more than its definition (`references/`, `scripts/`, `assets/`), the instructions start with the folder's absolute path, so the agent can open linked files with `file_read`. If you restrict file access with `[security] allowed_dirs`, include your `skills_dir` there.

## Writing Your Own Skills

```bash
alp skill new code-explainer \
  --description "Explain code in plain language with examples" \
  --body-file explainer.md \
  --allowed-tool file_read \
  --requirements-file requirements.yaml
```

This writes `local:code-explainer` to `<skills_dir>/local/code-explainer/SKILL.md`.
`--body-file -` reads the instructions from standard input. The requirements
file is YAML or JSON with `requires` and `optional`:

```yaml
requires:
  tools: [file_read]
optional:
  connectors: [notion]
```

Check a package before you use it:

```bash
alp skill validate local:code-explainer   # an installed package
alp skill validate ./my-draft             # a package folder anywhere
```

Validation loads the package, checks its requirements and capabilities, and
warns about tools and connectors this installation does not know.

You can also keep skills with a project: a folder `./skills/<name>/` in the
directory you run ALP from is the package `workspace:<name>`.

The web UI and the `skill_manage` chat tool edit local packages too. Every edit
sends the digest of the version it read, so an edit made from an old copy is
refused instead of overwriting a newer one.

## Installing Skills From Catalogs

### Configure Sources

```toml
[[skills.sources]]
source = "hermes"
filter = { category = ["research", "coding"] }

[[skills.sources]]
source = "openclaw"
filter = { search = "web3|crypto" }

[[skills.sources]]
source = "github"
url = "https://github.com/myorg/internal-skills"
```

Each source has an ID: `hermes`, `openclaw`, or `github-<repository name>` for
a GitHub source (`github-internal-skills` above). `alp skill sources` lists
them. Packages installed from a source live under `<skills_dir>/<source ID>/`.

### Refresh, Search, Install

Only `alp skill refresh` downloads anything. It clones or updates each source's
catalog in `~/.alp/skill-cache/`. Search, install and sync read that cache.

```bash
alp skill refresh            # every source
alp skill refresh hermes     # one source

alp skill search notes
alp skill search arxiv --source hermes

alp skill install hermes:apple-notes
alp skill install hermes:research/arxiv   # pick a category when names repeat
alp skill install hermes:apple-notes --refresh   # refresh the source first
```

If a refresh fails but the source already has a cached catalog, ALP keeps using
it and says it may be stale. A source that has never been refreshed has no
catalog; search, install and sync tell you to refresh it.

`alp skill install` shows what it will install (files, size, commit,
capabilities) and installs exactly the files it showed: if the catalog changed
in between, it refuses. An installed package is not overwritten unless you pass
`--replace`, and a folder that holds a different package is never overwritten.

Each install writes an install record, `.source`, next to the package. It notes
the source, commit, the digest of the upstream files and of the installed
files, the trust tier and which tool names were translated. ALP writes this
record itself; a `.source` file or `metadata.alp.source` inside the upstream
package is ignored. If an installed package's files change afterwards, or the
record is missing, the package is listed with a problem and is not used until
you reinstall it. The `.DS_Store` files that Finder writes are not part of a
package: an install does not copy them, and one that appears later changes
nothing.

### Sync a Whole Source

```bash
alp skill sync hermes --dry-run           # show the plan only
alp skill sync hermes                     # show the plan, ask, then apply it
alp skill sync hermes --category research --yes
alp skill sync                            # every source
```

Sync compares the cached catalog with what is installed and plans new, updated
and unchanged packages. It then applies exactly that plan, one package at a
time: a package whose upstream or installed files changed since the plan was
made fails on its own, and if the source's commit moved, nothing is applied.
`--category` and `--search` replace the source's configured `filter`.

## Choosing the Skills Chat Uses

Chat (`alp ask` and chats on `alp serve`) uses only the packages named in
`[skills] active`:

```toml
[skills]
enabled = true
active = "builtin:email-draft,local:code-explainer,imported:hermes/apple-notes"
```

| `active` | Chat uses |
|----------|-----------|
| `""` (default) | No skills |
| Comma-separated package IDs | Those packages |
| `"*"` | Every installed package without problems |

Chat skips, with a warning in the log, a listed package that is not installed or
has problems, a package whose required tools or connectors the chat does not
have, and a package that requires an MCP slot. If two selected packages share a
name, both are skipped; select one of them by ID. `alp skill list` shows which
packages chat uses. Installing a package never activates it.

Managed agents do not use `active`: each agent uses the skills assigned to it.
A package assigned to an agent cannot be removed until it is unassigned.

## Managing Skills From Chat and the Web

The `skill_manage` chat tool offers `list`, `info`, `search` and `validate`
(reads) and `refresh`, `install`, `sync_preview`, `sync_apply`, `create`,
`update` and `remove` (changes). It is a control tool: it is offered only in
chats started with an operator session, and every change waits for your
approval. Chat never imports scripts and never confirms dangerous capabilities.

The web UI talks to `/v1/skills`:

| Method and path | What it does | Needs an operator session |
|-----------------|--------------|---------------------------|
| `GET /v1/skills` | Installed packages and the `active` selection | No |
| `GET /v1/skills/{id}` | One package, its instructions as plain text, files and assigned agents | No |
| `GET /v1/skills/sources` | Configured sources and their IDs | No |
| `GET /v1/skills/catalog?query=&source=` | Search the cached catalogs | No |
| `POST /v1/skills/validate` | Validate a package (`id`) or a `draft` | No |
| `POST /v1/skills/install/preview` | What an install would do | No |
| `POST /v1/skills/sync/preview` | A sync plan (`snapshot`) | No |
| `POST /v1/skills/catalog/refresh` | Download catalogs | Yes |
| `POST /v1/skills/install` | Install a catalog skill (never its scripts) | Yes |
| `POST /v1/skills/sync/apply` | Apply a `snapshot` from the preview | Yes |
| `POST /v1/skills/local` | Write a local package | Yes |
| `PUT /v1/skills/{id}` | Edit a local package (`expected_digest` required) | Yes |
| `DELETE /v1/skills/{id}` | Remove a local or imported package | Yes |

Errors return `{"detail": {"code", "message", "details"}}`, for example
`not_found` (404), `digest_mismatch`, `assigned` or `changed` (409), and
`not_editable` or `not_removable` (403).

## How Agents Use Skills

### Skill Catalog in the System Prompt

The skills an agent may use appear as a short XML catalog in its system prompt:

```xml
<available_skills>
  <skill name="research-and-summarize" description="Search the web and produce a structured summary" />
  <skill name="code-explainer" description="Explain code in plain language with examples" />
</available_skills>
```

The agent reads this catalog and decides when to invoke a skill based on the user's request.

### Invocation Control

Per-skill flags control visibility:

```toml
[skill]
user_invocable = true              # expose as CLI command (default: true)
disable_model_invocation = false   # hide from agent catalog (default: false)
```

| `user_invocable` | `disable_model_invocation` | CLI command? | Agent discovers? |
|---|---|---|---|
| true (default) | false (default) | Yes | Yes |
| true | true | Yes | No |
| false | false | No | Yes |
| false | true | No | No (dormant) |

### Pipeline vs. Instructional Skills

- **Pipeline skills** (with `skill.toml` steps) execute deterministically and return computed results. The agent uses the result directly in its answer.
- **Instructional skills** (with `SKILL.md` only) return Markdown describing how to do a task. The agent follows the instructions with its other tools.

## Skill Discovery from Traces

ALP can mine your trace history for recurring tool sequences and save them as
local packages:

```bash
# Preview discovered patterns without creating anything
alp skill discover --dry-run --min-frequency 3

# Save each pattern as local:<name>
alp skill discover
```

Discovered skills become ordinary local packages. Add their IDs to
`[skills] active` to use them in chat.

## Skill Optimization

### Optimizing with DSPy or GEPA

The skills learning loop uses your trace history to optimize skill descriptions and extract few-shot examples:

```bash
# Preview what would be optimized
alp optimize skills --dry-run

# Run DSPy optimization
alp optimize skills --policy dspy --min-traces 3

# Run GEPA evolutionary optimization
alp optimize skills --policy gepa --min-traces 3

# Inspect what optimization produced
alp skill show-overlay research-and-summarize
```

Optimization results are stored as sidecar overlays at `~/.alp/learning/skills/<skill-name>/optimized.toml`. They override the skill's description and add few-shot examples to the agent's system prompt. The original skill files are never modified.

### Auto-Optimization

```toml
[learning.skills]
auto_optimize = false       # set to true to enable
optimizer = "dspy"          # "dspy" or "gepa"
min_traces_per_skill = 20
```

This applies to a learning cycle that you run from Python with `LearningOrchestrator`. No `alp` command
and no server starts one, so on the command line use `alp optimize skills`.

## Benchmarking Skills

```bash
# Full sweep: 4 conditions × 3 seeds
alp bench skills

# Smoke test: 4 conditions × 1 seed × 5 tasks
alp bench skills --max-samples 5 --seeds 42

# Single condition
alp bench skills --condition skills_optimized_dspy
```

| Condition | What it tests |
|---|---|
| `no_skills` | Skills disabled (control) |
| `skills_on` | Skills enabled, no optimization |
| `skills_optimized_dspy` | DSPy-optimized overlays |
| `skills_optimized_gepa` | GEPA-optimized overlays |

Results are written to `~/.alp/results/skill-benchmark/pinchbench-skills-eval-{date}.md` (change it with `--output-dir`) with a summary table, per-task breakdown, deltas, and skill invocation counts.

## Security & Trust

### Trust Tiers

| Tier | Packages | Notes |
|------|----------|-------|
| **Bundled** | `builtin:` | Ships with ALP |
| **Workspace** | `workspace:` | Your project's own files |
| **Unreviewed** | `local:`, `imported:` | Written through ALP or installed from a catalog |

Installing or writing a skill grants it nothing. A skill can only use the tools
of the agent that runs it, under the same capability policy and approvals.

### Capability Enforcement

Skills declare the capabilities they need in `required_capabilities`, using
ALP's labels. When a capability policy is on, calling a skill checks its declared
capabilities against the policy, and each tool the skill then calls is checked
again, exactly as if the agent had called it directly:

- `file:read` / `file:write` — file access
- `network:fetch` — outbound HTTP requests
- `code:execute` — run code or shell commands
- `memory:read` / `memory:write` — memory backend access
- `channel:send` — send messages through a channel
- `tool:invoke` — call other tools
- `schedule:create` — create scheduled tasks
- `system:admin` — change system settings

Installing or writing an unreviewed skill that asks for `code:execute`, `file:write` or `system:admin` needs explicit confirmation (`--yes-dangerous` on the CLI). ALP refuses a skill that names any other label.

### Scripts

Imported skills may include a `scripts/` folder with executable code. It is
**not imported by default**. Only the CLI can import it, and only when you ask:

```bash
alp skill install hermes:arxiv --with-scripts
```

The install prints a warning before it copies scripts. The web UI and chat
never import scripts.

## Skill Composition

Skills can invoke other skills as sub-steps. Such a step returns the result of the other skill's last step, or the error of the step that failed. The other skill needs steps of its own: a skill with only instructions cannot be a sub-step.

```toml
[[skill.steps]]
skill_name = "summarize"
arguments_template = '{"text": "{search_results}"}'
output_key = "summary"
```

The SkillManager validates the dependency graph when it loads skills:

1. **No cycles** — skills in a cycle such as `A → B → C → A` are skipped with a warning
2. **Max depth** — 5 levels; a deeper chain logs a warning

Capabilities are checked per package, when it is installed or written. A skill
that calls another does not re-declare the other skill's capabilities.

## Configuration Reference

### `[skills]` Section

```toml
[skills]
enabled = true                    # turn the skill system on or off
skills_dir = "~/.alp/skills"      # local and imported packages
active = ""                       # package IDs chat uses, or "*"
```

### `[[skills.sources]]` Section

```toml
[[skills.sources]]
source = "hermes"                 # "hermes", "openclaw" or "github"
url = ""                          # required when source = "github"
filter = { category = ["research", "coding"] }   # or { search = "regex" }
```

### `[learning.skills]` Section

```toml
[learning.skills]
auto_optimize = false             # opt-in automatic optimization
optimizer = "dspy"                # "dspy" or "gepa"
min_traces_per_skill = 20         # minimum traces before optimizing
overlay_dir = "~/.alp/learning/skills/"
```

## CLI Reference

| Command | Description |
|---------|-------------|
| `alp skill list [--json]` | List installed packages, their status and whether chat uses them |
| `alp skill info <id or name>` | Show a package: provenance, requirements, problems, assigned agents |
| `alp skill validate <id, name or path>` | Check a package without using it |
| `alp skill new <name> -d <text> --body-file <file>` | Write a local package |
| `alp skill remove <id or name> [--yes]` | Remove a local or imported package |
| `alp skill run <id or name> [-a key=value]` | Execute a stepped skill directly |
| `alp skill sources` | List configured sources and their IDs |
| `alp skill refresh [<source>]` | Download source catalogs (the only command that does) |
| `alp skill search <query> [--source S]` | Search the cached catalogs |
| `alp skill install <source>:[<category>/]<name>` | Install from a catalog (`--replace`, `--refresh`, `--yes-dangerous`, `--with-scripts`) |
| `alp skill sync [<source>]` | Install and update from catalogs (`--dry-run`, `--yes`, `--category`, `--search`) |
| `alp skill discover [--dry-run]` | Mine traces for recurring tool patterns |
| `alp skill show-overlay <name>` | Inspect optimization output for a skill |
| `alp optimize skills [--policy dspy\|gepa]` | Optimize skill descriptions + few-shot examples |
| `alp bench skills [--condition C]` | Run the PinchBench skills benchmark |

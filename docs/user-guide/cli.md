# CLI Reference

ALP provides a command-line interface through the `alp` command. Built on [Click](https://click.palletsprojects.com/), it offers subcommands for querying models, managing memory, running benchmarks, and serving an OpenAI-compatible API.

## Global Options

```bash
alp --version   # Print the ALP version
alp --help      # Show top-level help with all subcommands
```

## `alp init`

Detect local hardware (CPU, GPU, RAM) and generate a configuration file at `~/.alp/config.toml`.

```bash
alp init           # Interactive — refuses to overwrite existing config
alp init --force   # Overwrite existing config without prompting
```

| Option    | Description                                   |
|-----------|-----------------------------------------------|
| `--force` | Overwrite existing configuration without prompting |

The `init` command auto-detects:

- **Platform** (Linux, macOS, Windows)
- **CPU** brand and core count
- **RAM** in GB
- **GPU** vendor, model, VRAM, and count (via `nvidia-smi`, `rocm-smi`, or `system_profiler`)

Based on the detected hardware, it recommends an appropriate inference engine and writes a pre-configured TOML file.

**Example output:**

```
Detecting hardware...
  Platform : linux
  CPU      : AMD Ryzen 9 7950X (32 cores)
  RAM      : 64 GB
  GPU      : NVIDIA RTX 4090 (24.0 GB VRAM, x1)

Config written successfully.
```

---

## `alp ask`

Send a query to the inference engine (directly or through an agent) and print the response.

```bash
alp ask "What is the capital of France?"
```

### Options

| Option                        | Type    | Default    | Description                                           |
|-------------------------------|---------|------------|-------------------------------------------------------|
| `-m`, `--model MODEL`         | string  | auto       | Model to use for inference                             |
| `-e`, `--engine ENGINE`       | string  | auto       | Engine backend (ollama, vllm, llamacpp, etc.)          |
| `-t`, `--temperature TEMP`    | float   | `0.7`      | Sampling temperature                                   |
| `--max-tokens N`              | int     | `1024`     | Maximum tokens to generate                             |
| `--json`                      | flag    | off        | Output raw JSON result instead of plain text           |
| `--no-stream`                 | flag    | off        | Disable streaming (synchronous mode)                   |
| `--no-context`                | flag    | off        | Skip automatic recall of indexed documents and saved facts |
| `-a`, `--agent AGENT`         | string  | config (`simple`) | Agent to use; `""` selects direct mode            |
| `--tools TOOLS`               | string  | none       | Comma-separated tool names to enable                   |
| `--yes`                       | flag    | off        | Approve every tool call that needs approval without asking; each one is still recorded in the audit log. Without it, a terminal asks for each one and a run without a terminal doesn't run them ([Approvals](approvals.md)) |
| `-i`, `--image PATH`          | path    | none       | Image file for a vision model (e.g. `gemma3:4b`); repeatable |
| `-S`, `--screen`              | flag    | off        | Capture the current screen and send it to the vision model  |

### Direct Mode vs Agent Mode

**Agent mode** is the default for text queries. When `--agent` is omitted, the CLI uses `agent.default_agent` from configuration, which defaults to `simple`. `SimpleAgent` makes a single inference call without a tool loop, while applying the configured system prompt and persona files (`SOUL.md`, `MEMORY.md`, and `USER.md`).

`--no-context` skips automatic recall in both agent and direct mode. In agent
mode, the configured system prompt, persona files, and enabled tools still apply.

```bash
alp ask "Explain quantum computing"
```

Use `--agent` to select an agent explicitly. Agents such as `orchestrator` can use tools and manage multi-turn interactions:

```bash
alp ask --agent orchestrator "What is 2+2?"
alp ask --agent orchestrator --tools calculator,think "Calculate sqrt(144) + 3^2"
alp ask --agent simple "Hello"
```

**Direct mode** sends the query straight to the inference engine with optional memory context, bypassing the agent's system prompt and persona handling. Pass an empty agent name to select it:

```bash
alp ask --agent "" "Explain quantum computing"
```

To make direct mode the default, set `default_agent = ""` in the `[agent]` section of `~/.alp/config.toml`.

### Usage Examples

```bash
# Basic query
alp ask "What is machine learning?"

# Specify a model
alp ask -m qwen3.5:9b "Summarize this concept"

# Use the orchestrator agent with tools
alp ask --agent orchestrator --tools calculator "What is 15% of 340?"

# Get JSON output
alp ask --json "Hello"

# Disable memory context injection
alp ask --no-context "Tell me about Python"

# Set maximum token generation
alp ask --max-tokens 2048 "Write a detailed essay about AI"
```

### Vision Input

Vision-capable models (such as `gemma3:4b`) can read images alongside your
text prompt. Attach one or more image files with `-i`/`--image`, or capture
the current screen with `-S`/`--screen`:

```bash
# Ask about a local image
alp ask -i screenshot.png "What is shown in this image?"

# Send multiple images (the flag is repeatable)
alp ask -i chart-a.png -i chart-b.png "Compare these two charts"

# Capture the current screen and ask about it
alp ask --screen "Summarize what's on my screen"
```

Vision runs in **direct mode** only. When `--agent` is omitted, image and screen
queries automatically use direct mode, overriding the configured default agent.
If you explicitly select an agent, the image is
ignored and a note is printed — re-run with `--agent ""` to force direct mode.

The Ollama context window can be tuned for large images or long prompts with
the `ALP_NUM_CTX` environment variable (default `16384`):

```bash
ALP_NUM_CTX=8192 alp ask --screen "What's on my screen?"
```

!!! note "Keep vision on-device"
    Images are sensitive. ALP prints a privacy warning before sending
    an image to a non-local engine, so a screenshot never leaves your machine
    unnoticed. Use a local engine (e.g. `ollama` with `gemma3:4b`) to keep
    vision fully local.

### JSON Output Format

When using `--json` in **direct mode**, the output includes:

```json
{
  "content": "The response text...",
  "usage": {
    "prompt_tokens": 12,
    "completion_tokens": 85,
    "total_tokens": 97
  }
}
```

When using `--json` in **agent mode**, the output includes:

```json
{
  "content": "The response text...",
  "turns": 3,
  "tool_results": [
    {
      "tool_name": "calculator",
      "content": "51.0",
      "success": true
    }
  ]
}
```

---

## `alp model`

Manage and inspect language models available on running engines.

### `alp model list`

List all models available from running inference engines, displayed as a Rich table with model parameters, context length, and VRAM requirements.

```bash
alp model list
```

**Example output:**

```
                       Available Models
┌────────┬─────────────┬────────┬────────┬─────────┬──────┬───────┐
│ Engine │ Model       │ Params │ Active │ Context │ VRAM │ Arch  │
├────────┼─────────────┼────────┼────────┼─────────┼──────┼───────┤
│ ollama │ qwen3.5:9b  │ 9.0B   │ -      │ 262,144 │ -    │ dense │
│ ollama │ llama3.2:3b │ 3.0B   │ -      │ 131,072 │ -    │ dense │
└────────┴─────────────┴────────┴────────┴─────────┴──────┴───────┘
```

### `alp model info <model>`

Show detailed information about a specific model.

```bash
alp model info qwen3.5:9b
```

**Example output:**

```
╭─────────────────────── Qwen3.5 9B ───────────────────────╮
│ Model ID:       qwen3.5:9b                               │
│ Name:           Qwen3.5 9B                               │
│ Parameters:     9.0B                                     │
│ Active Params:  -                                        │
│ Context:        262,144                                  │
│ Quantization:   none                                     │
│ Min VRAM:       -                                        │
│ Engines:        ollama, vllm, llamacpp, sglang, mlx      │
│ Provider:       alibaba                                  │
│ API Key:        not required                             │
│ Architecture:  dense                                     │
│ HuggingFace:   https://huggingface.co/Qwen/Qwen3.5-9B    │
│ Download:      6.6 GB                                    │
│ Capabilities:  vision, tools, thinking                   │
│ gguf_file:     qwen3.5-9b-q4_k_m.gguf                    │
│ mlx_repo:      mlx-community/Qwen3.5-9B-MLX-4bit         │
╰──────────────────────────────────────────────────────────╯
```

### `alp model pull <model>`

Download a model via Ollama. Shows a progress bar during download.

```bash
alp model pull qwen3.5:9b
```

!!! note
    The `pull` command requires a running Ollama instance. It connects to the Ollama API at the host configured in your `config.toml`.

---

## `alp pearl`

Access Pearl's native node, wallet, and RPC tools from the ALP CLI.

```bash
alp pearl doctor
alp pearl node -- <pearld args>
alp pearl wallet -- <oyster args>
alp pearl ctl -- <prlctl args>
alp pearl address
```

All Pearl wrapper commands use the `alp pearl <command>` shape. The
pass-through commands map to Pearl's native binaries:

| ALP command | Pearl binary | Use |
|--------------------|--------------|-----|
| `alp pearl doctor` | n/a | Check whether `pearld`, `oyster`, and `prlctl` are discoverable |
| `alp pearl node` | `pearld` | Run the Pearl full node |
| `alp pearl wallet` | `oyster` | Run the Oyster wallet daemon |
| `alp pearl ctl` | `prlctl` | Query Pearl node or wallet RPC |
| `alp pearl address` | `prlctl --wallet getnewaddress` | Generate a wallet address from Oyster |

Use `PEARL_HOME=/path/to/pearl` or `--pearl-home /path/to/pearl` if Pearl's
`bin/` directory is not on `PATH`. See the [Pearl CLI guide](pearl.md) for
examples.

---

## `alp memory`

Manage the document memory store for retrieval-augmented generation.

### `alp memory index <path>`

Index documents from a file or directory into the memory store.

```bash
alp memory index ./docs/
alp memory index ./notes.md
alp memory index ./data/ --chunk-size 256 --chunk-overlap 32
alp memory index ./docs/ --backend sqlite
```

| Option                      | Type   | Default | Description                          |
|-----------------------------|--------|---------|--------------------------------------|
| `--backend`, `-b`           | string | config  | Override the default memory backend  |
| `--chunk-size`              | int    | config  | Chunk size in words (`[tools.storage] chunk_size`, 512) |
| `--chunk-overlap`           | int    | config  | Overlap between chunks in words (`[tools.storage] chunk_overlap`, 64) |

The ingestion pipeline supports text, markdown, code files, and PDF (with `pdfplumber` installed). Binary files and hidden directories are automatically skipped.

### `alp memory search <query>`

Search the memory store for relevant document chunks.

```bash
alp memory search "machine learning basics"
alp memory search -k 10 "neural networks"
alp memory search --backend faiss "embeddings"
```

| Option             | Type   | Default | Description                          |
|--------------------|--------|---------|--------------------------------------|
| `--top-k`, `-k`    | int    | `5`     | Number of results to return          |
| `--backend`, `-b`  | string | config  | Override the default memory backend  |

Results are displayed in a table with rank, score, source file, and a content preview.

### `alp memory stats`

Show memory store statistics including document count and database size.

```bash
alp memory stats
alp memory stats --backend sqlite
```

| Option             | Type   | Default | Description                          |
|--------------------|--------|---------|--------------------------------------|
| `--backend`, `-b`  | string | config  | Override the default memory backend  |

---

## `alp telemetry`

Query and manage inference telemetry data stored in SQLite. Recording is off
by default; turn it on with `alp config set telemetry.enabled true` and restart
`alp serve` or the app.

With nothing recorded yet, these commands report an empty result.

### `alp telemetry stats`

Show aggregated telemetry statistics including total calls, tokens and latency, broken down by model and engine.

```bash
alp telemetry stats
alp telemetry stats -n 5    # Show top 5 models
```

| Option          | Type | Default | Description                   |
|-----------------|------|---------|-------------------------------|
| `-n`, `--top`   | int  | `10`    | Number of top models to show  |

### `alp telemetry export`

Export raw telemetry records in JSON or CSV format.

```bash
alp telemetry export                          # JSON to stdout
alp telemetry export --format csv             # CSV to stdout
alp telemetry export --format json -o data.json  # JSON to file
alp telemetry export -f csv -o metrics.csv    # CSV to file
```

| Option                | Type   | Default  | Description                     |
|-----------------------|--------|----------|---------------------------------|
| `-f`, `--format`      | choice | `json`   | Output format: `json` or `csv`  |
| `-o`, `--output`      | path   | stdout   | Output file path                |

### `alp telemetry clear`

Delete all telemetry records from the database.

```bash
alp telemetry clear         # Interactive confirmation
alp telemetry clear --yes   # Skip confirmation
```

| Option         | Type | Default | Description                   |
|----------------|------|---------|-------------------------------|
| `-y`, `--yes`  | flag | off     | Skip confirmation prompt      |

!!! warning
    This permanently deletes all stored telemetry data. Use `--yes` to skip the confirmation prompt in automated scripts.

---

## `alp bench`

Run inference benchmarks against a running engine.

### `alp bench run`

Execute benchmarks and report results.

```bash
alp bench run                               # Run all benchmarks, 10 samples
alp bench run -n 20                         # 20 samples per benchmark
alp bench run -b latency                    # Only the latency benchmark
alp bench run -b throughput -n 50 --json    # Throughput, 50 samples, JSON output
alp bench run -o results.jsonl              # Write JSONL results to file
alp bench run -m qwen3.5:9b -e ollama         # Specific model and engine
```

| Option                     | Type   | Default | Description                              |
|----------------------------|--------|---------|------------------------------------------|
| `-m`, `--model MODEL`      | string | auto    | Model to benchmark                       |
| `-e`, `--engine ENGINE`    | string | auto    | Engine backend                           |
| `-n`, `--samples N`        | int    | `10`    | Number of samples per benchmark          |
| `-b`, `--benchmark NAME`   | string | all     | Specific benchmark to run                |
| `-o`, `--output PATH`      | path   | none    | Write JSONL results to file              |
| `--json`                   | flag   | off     | Output JSON summary to stdout            |

Available benchmarks:

- **latency** -- Measures per-call inference latency (mean, p50, p95, min, max)
- **throughput** -- Measures tokens-per-second throughput

---

## `alp channel`

Manage messaging channels for multi-platform communication. Channels connect directly to platform APIs (Telegram, Discord, Slack, etc.) -- no gateway required.

### `alp channel list`

List registered channel backends and their connection status.

```bash
alp channel list
```

### `alp channel send`

Send a message to a chat, channel or person on a messaging platform.

```bash
alp channel send C012AB3CD "Hello from ALP!" --channel-type slack
alp channel send 123456789 "Build complete"                # through default_channel
```

| Argument    | Type   | Description                          |
|-------------|--------|--------------------------------------|
| `TARGET`    | string | Where to send it: a chat, channel or user ID, a phone number or an email address |
| `MESSAGE`   | string | Message content                      |

`--channel-type` chooses the platform; without it `default_channel` of `[channel]` applies.

### `alp channel status`

Show connection status for configured channels.

```bash
alp channel status
```

!!! note "Channel Dependencies"
    Each channel requires its platform-specific credentials (bot tokens, API keys) configured in the `[channel.<platform>]` section of your config. See [Configuration](../getting-started/configuration.md) for details.

---

## `alp agents`

Create and manage persistent (managed) agents. A managed agent uses only the skills, MCP
servers and connectors you grant it; see
[Grants](agents.md#grants-what-a-managed-agent-may-use). Commands that take `AGENT` accept
the agent's ID or its exact name (case-insensitive).

### Creating, granting and archiving

```bash
alp agents create --name researcher --instruction "Track new papers on reasoning" \
  --connector notion --mcp <server id> --config-mcp <name> --skill <skill id>
alp agents access researcher
alp agents grant researcher --mcp <server id> --tools search,fetch
alp agents grant researcher --skill <skill id> --slot docs=<server id>
alp agents revoke researcher --connector notion
alp agents ungranted
alp agents delete researcher
```

| Command | What it does |
|---|---|
| `create --name NAME` | Creates an agent with the grants you name. Also `--template`, `--type` (default `monitor_operative`), `--instruction`, `--model`. |
| `access AGENT` | Shows the agent's revision and every grant: kind, ID, whether it is active, and its tools, slots or search flag. |
| `grant AGENT` | Grants skills, MCP servers or connectors, or changes an existing grant. |
| `revoke AGENT` | Takes skills, MCP servers or connectors away. |
| `ungranted` | Lists the live agents with no grant at all. |
| `delete AGENT` | Archives the agent: its schedule stops and its grants stop giving access. |

Options of `create`, `grant` and `revoke`, each repeatable:

| Option | Grants |
|---|---|
| `--connector ID` | A connector. It must be connected first. |
| `--mcp SERVER_ID` | A managed MCP server (from the MCP Servers page or `/v1/mcp/servers`). |
| `--config-mcp NAME` | A `[tools.mcp] servers` entry, by name. |
| `--skill ID` | A skill package. |

`grant` also takes:

| Option | Meaning |
|---|---|
| `--tools a,b` | Only these tools, for exactly one `--mcp`, `--config-mcp` or `--connector`. `--tools ""` grants none. Without it a new grant gives every tool the service permits. |
| `--slot SLOT=SERVER_ID` | Binds a slot of exactly one `--skill` to a server; `config:<name>` names a `[tools.mcp]` server, and `SLOT=` unbinds it. |
| `--search` / `--no-search` | Whether the agent's `connectors_search` covers what exactly one `--connector` synced (on for a new grant). |

`grant`, `revoke` and `delete` show the plan (what changes, warnings, the revision) and ask
before they apply it; `--yes` (`-y`) skips the question, and `--dry-run` shows the plan and
changes nothing. `create` shows the plan and applies it without asking; `create --dry-run` only shows it. A change applies only to the revision it
was planned against: if the agent changed in the meantime, the command fails with
`revision_conflict` and changes nothing.

### Scheduling

An agent with a cron or interval schedule runs while `alp serve` or `alp agents daemon` is
running. These commands take the agent's ID:

| Command | What it does |
|---|---|
| `start ID` | Turns the agent's schedule on, or fails if it has none. |
| `stop ID` | Turns the schedule off until you start the agent again. |
| `pause ID` / `resume ID` | Set the same state, also for an agent without a schedule. |

A running `alp serve` or daemon follows these at once; an agent that is running right now finishes
its run first. It picks up an agent created with
`alp agents create` when it next starts.

### Asking an agent

```bash
alp agents ask researcher "Summarize this week's findings"
alp agents ask researcher "Clean up the notes folder" --yes
```

On a terminal, each call that needs approval asks first. `--yes` approves them all up front
and records each one in the audit log. Without a terminal and without `--yes`, such calls
don't run and return `approval_required`. `alp agents run AGENT` (one tick) never asks: its
guarded calls return `approval_required`. See [Approvals](approvals.md).

---

## `alp team`

Teams of managed agents: a lead hands tasks to its members. See [Teams](teams.md). Commands
that take `TEAM` or `AGENT` accept an ID or the exact name (case-insensitive).

```bash
alp team create Marketing --lead "Marketing Lead" --member Writer --member Publisher \
  --tools Publisher=instagram_publish_post --share-context Writer
alp team show Marketing
alp team run Marketing "Plan the spring launch"
alp team runs Marketing
alp team run-show <run id>
```

| Command | What it does |
|---|---|
| `list` | Teams that are not archived; `--all` adds archived ones. |
| `show TEAM` | Members, what a run may reach, effective limits and recent runs. |
| `create NAME --lead AGENT` | Creates a team. `--member AGENT`, `--tools AGENT=a,b`, `--share-context AGENT` and `--link AGENT=TEAM` repeat; also `--description` and `--allow-remote-models`. |
| `edit TEAM` | Changes `--name`, `--description`, `--lead`, `--allow-remote-models`, a `--setting KEY=VALUE` (instructions or a lower limit; `KEY=` clears it), or the schedule (`--schedule`, `--schedule-value`, `--schedule-task`). |
| `member add\|update\|remove TEAM AGENT` | Adds, changes (`--tools`, `--description`, `--share-context`, `--link`; `--link ""` removes the link) or removes one member. |
| `pause TEAM`, `resume TEAM`, `archive TEAM` | Changes the team's status. Archiving is final; the run history stays. |
| `run TEAM TASK` | Runs the team here and shows each delegation as it happens. Ctrl+C cancels the run. |
| `runs TEAM` | The team's runs, newest first (`--limit`, default 20). |
| `run-show RUN_ID` | A run's record and delegation tree. |
| `export TEAM` | The team as a template, with agent names and no IDs or credentials (`-o FILE`). |
| `import SOURCE` | Imports a template file or a built-in template; `--map KEY=AGENT` picks the agent for a member key, `--name` names the team. |
| `templates` | The templates that ship with ALP. |

`create`, `edit`, `member`, `pause`, `resume`, `archive` and `import` show the plan and ask
before they apply it; `--yes` (`-y`) applies without asking. Without a terminal nothing
changes without `--yes`. A change applies only to the revision it was planned against.

`run` asks on the terminal for each call that needs approval. `--yes` approves them all and
records each one in the audit log; without a terminal and without `--yes`, such calls don't
run and the run ends `review_needed`. `--idempotency-key KEY` starts at most one run per key:
a repeat shows the run the key started.

---

## `alp serve`

Start an OpenAI-compatible API server.

```bash
alp serve                                 # Default host/port from config
alp serve --port 8000                     # Custom port
alp serve --host 0.0.0.0 --port 9000      # Bind to all interfaces
alp serve --model qwen3.5:9b                # Specify default model
alp serve --agent orchestrator            # Route requests through an agent
```

| Option                   | Type   | Default | Description                              |
|--------------------------|--------|---------|------------------------------------------|
| `--host HOST`            | string | config  | Bind address                             |
| `--port PORT`            | int    | config  | Port number                              |
| `-e`, `--engine ENGINE`  | string | auto    | Engine backend                           |
| `-m`, `--model MODEL`    | string | config  | Default model for inference              |
| `-a`, `--agent AGENT`    | string | none    | Agent for non-streaming requests         |

On a loopback address without `ALP_OPERATOR_TOKEN`, the server creates an operator
credential at each start and prints where it is (`~/.alp/operator-token`). Sign in with it
in the web UI under **Settings → Operator** to approve actions from chat. See
[Approvals](approvals.md#the-operator-session).

One server runs per ALP directory. While one is running, a second `alp serve` stops with an
error, also with another `--port`, and leaves the running server alone. To run two, set
`ALP_HOME` to another directory for the second one.

!!! note "Server Dependencies"
    The `serve` command requires the server extra:

    ```bash
    uv sync --extra server
    ```

    This installs FastAPI, uvicorn, and related dependencies.

### API Endpoints

The server exposes the following OpenAI-compatible endpoints:

| Method | Path                     | Description                    |
|--------|--------------------------|--------------------------------|
| POST   | `/v1/chat/completions`   | Chat completions (streaming & non-streaming) |
| GET    | `/v1/models`             | List available models          |
| GET    | `/health`                | Health check                   |
| GET    | `/v1/channels`           | List available messaging channels    |
| POST   | `/v1/channels/send`      | Send a message to a channel          |
| GET    | `/v1/channels/status`    | Channel bridge connection status     |

**Example with curl:**

```bash
curl http://localhost:8000/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{
    "model": "qwen3.5:9b",
    "messages": [{"role": "user", "content": "Hello!"}]
  }'
```

When an agent is configured (e.g., `--agent orchestrator`), non-streaming requests are routed through the agent with access to all registered tools. For tool-capable agents (`orchestrator`, `react`, `openhands`), all registered tools are automatically loaded and made available.

---

## `alp mcp serve`

Serve ALP's tools to another MCP client (Claude Code, Codex CLI and others) over
MCP 2026-07-28. It is separate from `alp serve`. Setup per client, the tool rules and
the security model are in [Use ALP from another MCP client](mcp-server.md).

```bash
alp mcp serve                                         # stdio (the client starts ALP)
alp mcp serve --tool calculator --tool file_read      # serve other tools (stdio)
alp mcp serve --transport streamable-http             # http://127.0.0.1:8765/mcp
alp mcp serve --transport streamable-http --port 0    # any free loopback port
```

| Option                  | Default               | Description |
|-------------------------|-----------------------|-------------|
| `--transport`           | `stdio`               | `stdio` or `streamable-http` |
| `--tool NAME`           | `calculator`, `think` | A tool to serve (repeatable). Only read-only tools that need no approval; over HTTP, no capability either |
| `--host HOST`           | `127.0.0.1`           | HTTP: a loopback address; others are refused |
| `--port PORT`           | `8765`                | HTTP: `0` picks a free port |
| `--path PATH`           | `/mcp`                | HTTP: the endpoint path |
| `--allow-origin ORIGIN` | none                  | HTTP: a browser `Origin` that may call the endpoint (repeatable) |

The Streamable HTTP transport needs the `server` extra (uvicorn), like `alp serve`.

---

## LLM-guided spec search (no CLI yet)

LLM-guided spec search (the frontier-driven harness-learning subsystem)
is exposed as a Python library only — there is currently no top-level
`alp` subcommand for it. Construct a `SpecSearchOrchestrator`
directly from `alp.learning.spec_search.orchestrator` and call
`.run(trigger)` with a trigger from
`alp.learning.spec_search.triggers`. See
[`docs/user-guide/llm-guided-spec-search.md`](llm-guided-spec-search.md)
for the architecture and the building blocks
(`splits.py`, external corpora, `external_adapter`).

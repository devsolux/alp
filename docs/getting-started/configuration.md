---
title: Configuration
description: Complete reference for ALP configuration
---

# Configuration

ALP uses a TOML configuration file to control engine selection, model identity, memory backends, agent behavior, and more. This page is the complete reference for every configuration option, organized by primitive.

## Config File Location

The configuration file lives at:

```
~/.alp/config.toml
```

ALP creates the `~/.alp/` directory and populates it with a default config when you run `alp init`.

## Relocating the ALP directory

ALP keeps **all** of its state — config, databases, caches, logs,
credentials, skills, recipes, connectors — under a **single root** so it never
clutters your home directory beyond one folder. By default that root is
`~/.alp`, but you can move it.

The root is resolved in priority order:

1. **`$ALP_HOME`** — explicit override. Honored by both the installer
   and the Python runtime.
2. **`$XDG_DATA_HOME/alp`** — used when `$XDG_DATA_HOME` is set (a single
   `alp` directory nested under it, per the XDG Base Directory spec).
3. **`~/.alp`** — the default when neither variable is set.

```bash
# Relocate the whole install + runtime tree at install time:
curl -fsSL https://devsolux.github.io/alp/install.sh | ALP_HOME=~/apps/alp bash

# Or for a single run / your shell profile:
export ALP_HOME=~/apps/alp
```

Confirm where your data lives with:

```bash
alp config path
```

!!! note "Moving existing data"
    ALP does not move data when the root changes. If you set `ALP_HOME` (or
    `XDG_DATA_HOME`) on a machine that already has data in `~/.alp`, ALP
    looks only in the new location. Move the folder yourself to keep it:
    `mv ~/.alp "$ALP_HOME"`.

`$ALP_CONFIG` points at an explicit `config.toml` file
independently of the root, if you need to override just the config file path.

## Changing One Setting

`alp config set KEY VALUE` changes one key and keeps the rest of the file, comments
included. A list takes a TOML array or comma-separated values:

```bash
alp config set engine.default ollama
alp config set digest.sections messages,calendar
alp config set security.allowed_dirs '["~/Documents", "~/Projects"]'
```

An unknown key, or a value that doesn't fit the key's type, is an error and changes nothing.

## Generating Configuration

### First-Time Setup

```bash
alp init
```

This command:

1. Runs hardware auto-detection (GPU vendor/model/VRAM, CPU brand/cores, RAM)
2. Selects the recommended engine based on your hardware
3. Writes `~/.alp/config.toml` with sensible defaults

### Regenerating Configuration

To overwrite an existing config:

```bash
alp init --force
```

!!! warning
    `--force` overwrites your existing config file. Back up your config first if you have custom settings.

## Configuration Sections

The config file is organized into TOML sections corresponding to the five primitives. Every field has a default value, so you only need to specify values you want to change.

ALP logs a warning for any section or key it does not recognise and ignores it, so a misspelt or unsupported setting never changes behaviour silently. Run `alp serve` or `alp doctor` after editing and check the log.

---

### `[engine]` — Inference Engine

Controls which inference engine is used and how each engine is reached. Engine settings are **nested** under per-engine sub-sections.

```toml
[engine]
default = "ollama"

[engine.ollama]
host = "http://localhost:11434"

[engine.vllm]
host = "http://localhost:8000"

[engine.sglang]
host = "http://localhost:30000"

# [engine.llamacpp]
# host = "http://localhost:8080"
# binary_path = ""
```

**`[engine]` top-level:**

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `default` | string | Auto-detected | Default engine backend. Registered keys include `ollama`, `vllm`, `sglang`, `llamacpp`, `mlx`, `lmstudio`, `exo`, `nexa`, `uzu`, `apple_fm`, `afm`, `lemonade`, `nim`, `cloud`, `litellm`, and `gemma_cpp`. Optional engines are available only when their dependencies are installed. |

**`[engine.ollama]`:**

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `host` | string | `http://localhost:11434` | Base URL for the Ollama API server. |

**`[engine.vllm]`:**

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `host` | string | `http://localhost:8000` | Base URL for the vLLM OpenAI-compatible server. |

**`[engine.sglang]`:**

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `host` | string | `http://localhost:30000` | Base URL for the SGLang server. |

**`[engine.llamacpp]`:**

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `host` | string | `http://localhost:8080` | Base URL for the llama.cpp HTTP server (`llama-server`). |
| `binary_path` | string | `""` | Path to the llama.cpp binary, if not on `$PATH`. |

**Other engines.** `[engine.lmstudio]` (default `http://localhost:1234`), `[engine.mlx]`
(`http://localhost:8080`), `[engine.exo]`, `[engine.nexa]`, `[engine.uzu]`,
`[engine.apple_fm]` and `[engine.lemonade]` take a `host` the same way. Discovery, `alp doctor`
and `alp serve` use the configured `host` for every one of them, so several servers can run
side by side, each on its own address:

```toml
[engine.lmstudio]
host = "http://192.168.1.20:1234"

[engine.vllm]
host = "http://gpu-box:8001"
```

In the desktop app, **Settings → Models → Local Models** writes the same `host` for LM Studio,
vLLM, SGLang, llama.cpp and MLX, and keeps each server's optional key in the system keychain
(`LMSTUDIO_API_KEY`, `VLLM_API_KEY`, `SGLANG_API_KEY`, `LLAMACPP_API_KEY`, `MLX_API_KEY`). A
change applies after ALP restarts.

!!! tip "Engine fallback"
    If the configured default engine is unreachable, ALP automatically probes all registered engines and falls back to any healthy one.

---

### `[intelligence]` — Model Identity and Generation Defaults

Controls which model is used, its weight paths, quantization, and the default sampling parameters for generation. Generation parameters such as `temperature` and `max_tokens` live here.

```toml
[intelligence]
default_model = ""
fallback_model = ""
# model_path = ""
# checkpoint_path = ""
# quantization = "none"
# preferred_engine = ""
# provider = ""
temperature = 0.7
max_tokens = 1024
# top_p = 0.9
# top_k = 40
# repetition_penalty = 1.1
# stop_sequences = ""
```

**Model identity fields:**

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `default_model` | string | `""` | Preferred model identifier (e.g., `qwen3.5:9b`). When empty, the router policy selects the model dynamically. |
| `fallback_model` | string | `""` | Model to use if the default is unavailable. |
| `model_path` | string | `""` | Path or HuggingFace repo ID for local weights (e.g., `"./models/qwen3.5-9b-q4_k_m.gguf"` or `"Qwen/Qwen3.5-9B"`). |
| `checkpoint_path` | string | `""` | Path to a fine-tuned checkpoint or LoRA adapter directory. |
| `quantization` | string | `"none"` | Quantization format. Accepted values: `none`, `fp8`, `int8`, `int4`, `gguf_q4`, `gguf_q8`. |
| `preferred_engine` | string | `""` | Override engine for this model (e.g., `"vllm"`). Takes priority over `engine.default`. |
| `provider` | string | `""` | Model provider hint: `local`, `openai`, `anthropic`, `google`, `minimax`. Used by the Cloud engine to route API calls. |

**Generation default fields** (overridable per-call):

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `temperature` | float | `0.7` | Sampling temperature. Lower values produce more deterministic output. |
| `max_tokens` | int | `1024` | Maximum number of tokens to generate per call. |
| `top_p` | float | unset | Nucleus sampling probability mass. |
| `top_k` | int | unset | Top-k sampling: only consider the top-k tokens at each step. |
| `repetition_penalty` | float | unset | Penalize repeated tokens. Values > 1 reduce repetition. |
| `stop_sequences` | string | `""` | Comma-separated stop strings. Generation halts when any stop string is produced. |

`top_p`, `top_k`, `repetition_penalty` and `stop_sequences` are sent only when you set them; otherwise the model's own defaults apply. Each engine sends the ones its provider supports and leaves out the rest: Anthropic, for example, gets only `stop_sequences`, and OpenAI gets `top_p` and `stop_sequences`.

When both `default_model` and `fallback_model` are empty, ALP uses the configured router policy (see `[learning]`) to select a model from those available on the active engine.

### Engine Selection Priority

When resolving which engine to use for a model, `SystemBuilder`, `sdk.py`, and `cli/ask.py` check fields in this order:

```
1. Explicit --engine CLI flag or engine_key= SDK parameter
2. config.intelligence.preferred_engine
3. config.engine.default
4. First healthy engine discovered at runtime
```

This lets you pin a specific model to a specific engine without changing the global engine default:

```toml
[engine]
default = "ollama"

[intelligence]
default_model = "llama3.2:3b"
model_path = "./models/llama-3.2-3b.Q4_K_M.gguf"
quantization = "gguf_q4"
preferred_engine = "llamacpp"
```

---

### `[agent]` — Agent Behavior

Controls the default agent, turn limits, tool selection, system prompt, and memory context injection.

```toml
[agent]
default_agent = "simple"
max_turns = 10
# tools = ""
# objective = ""
# system_prompt = ""
# system_prompt_path = ""
context_from_memory = true
```

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `default_agent` | string | `"simple"` | Default agent to use. Available: `simple`, `orchestrator`, `react`, `operative`, `monitor_operative`. |
| `max_turns` | int | `10` | Maximum number of tool-calling turns for the orchestrator agent before it must produce a final answer. |
| `tools` | string | `""` | Comma-separated list of tools to enable by default (e.g., `"calculator,think"`). |
| `objective` | string | `""` | Concise purpose string for routing, learning, and documentation. |
| `system_prompt` | string | `""` | Inline system prompt for the agents that `alp ask` and the Python SDK run. Takes precedence over `system_prompt_path` when set. A managed agent has its own. |
| `system_prompt_path` | string | `""` | Path to a system prompt file (`.txt` or `.md`), relative to the config file's directory. `~` is expanded. A file that cannot be read is reported in the log and skipped. |
| `context_from_memory` | bool | `true` | Whether to automatically inject relevant memory context into queries. |

!!! note "Generation parameters"
    `temperature` and `max_tokens` belong to `[intelligence]`, not `[agent]`.

!!! info "Context injection"
    When `context_from_memory = true` and documents have been indexed, every query automatically searches memory for relevant chunks and prepends them as system context. This gives the model access to your indexed knowledge base without any extra steps. Disable with `--no-context` on the CLI or `context=False` in the SDK.

---

### `[system_prompt]` — Current Time and Time Zone

```toml
[system_prompt]
include_current_time = true
timezone = "America/New_York"
```

When enabled, prompts include the current local time and zone after the cached
prefix. The web UI sends the device's zone, or the choice in **Settings →
Appearance → Time zone**, with chat and managed-agent requests. That zone applies
to the request and immediate workers it starts. Unknown zones are ignored.

Queued and scheduled runs without a request use `timezone` from this section,
then the server's local zone if it is unset. A previous browser request does not
change this default. Set `include_current_time = false` to omit the time section.

---

### `[learning]` — Learning Policies

Controls whether the learning system is enabled and configures per-primitive policies through nested sub-sections.

```toml
[learning]
enabled = false
update_interval = 100
# auto_update = false

[learning.routing]
policy = "heuristic"
# min_samples = 5

# [learning.intelligence]
# policy = "none"

# [learning.agent]
# policy = "none"

# [learning.metrics]
# accuracy_weight = 0.6
# latency_weight = 0.2
# token_weight = 0.1
# efficiency_weight = 0.1
```

**`[learning]` top-level:**

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `enabled` | bool | `false` | Whether the learning system is active. |
| `update_interval` | int | `100` | Number of traces between automatic policy updates. |
| `auto_update` | bool | `false` | Whether to trigger policy updates automatically when the interval is reached. |

**`[learning.routing]` — Router policy:**

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `policy` | string | `"heuristic"` | Router policy for model selection. Available: `heuristic`, `learned` (trace-driven). |
| `min_samples` | int | `5` | Number of recent traces a model needs before the `learned` policy considers it. |

**`[learning.intelligence]` — Intelligence learning policy:**

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `policy` | string | `"none"` | Intelligence learning policy. Available: `none`, `sft`. Use `sft` to learn model routing from accumulated traces. |

**`[learning.agent]` — Agent learning policy:**

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `policy` | string | `"none"` | Agent learning policy. Available: `none`, `dspy`, `gepa`, `ace`. |

**`[learning.metrics]` — Reward / optimization metric weights:**

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `accuracy_weight` | float | `0.6` | Weight for outcome accuracy in the composite reward score. |
| `latency_weight` | float | `0.2` | Weight for inference latency in the composite reward score. |
| `token_weight` | float | `0.1` | Weight for tokens used in the composite reward score. |
| `efficiency_weight` | float | `0.1` | Weight for token efficiency in the composite reward score. |

**Router policies:**

| Policy | Description |
|--------|-------------|
| `heuristic` | Rule-based selection using 6 priority rules. Considers model availability, parameter count, context length, and query characteristics. Default. |
| `learned` | Trace-driven policy. Each `alp ask` learns from the newest 100 traces in `[traces] db_path`, and uses the default model while there are too few. |

**Agent policies:**

| Policy | Description |
|--------|-------------|
| `dspy` | Bootstraps few-shot examples from traces. Settings: `[learning.agent.dspy]`. |
| `gepa` | Evolves prompts and settings from traces. Settings: `[learning.agent.gepa]`. |
| `ace` | Writes a playbook of strategies from traces. Settings: `[learning.agent.ace]` ([ACE](../learning/ace.md)). |

You can also override the router policy per-query via the CLI:

```bash
alp ask --router heuristic "Hello"
```

---

### `[tools]` — Agent Tools

```toml
[tools]
enabled = ["code_interpreter", "web_search", "file_read", "shell_exec"]
max_advertised_tools = 40
```

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `enabled` | string or list | `""` | Default tools of agents that name none. |
| `max_advertised_tools` | integer | `40` | A managed agent gets the tools of the connectors and MCP servers it is [granted](../user-guide/agents.md#grants-what-a-managed-agent-may-use). When an agent has more of those than this, the model sees two tools instead, `find_tools` (search them by keywords, with their input schemas) and `call_tool` (run one by name), plus `connectors_search`. `0` always uses `find_tools` and `call_tool`. |

### `[tools.storage]` — Storage Backend

Controls the storage backend used for document memory and context injection, and the automatic long-term memory service. Whether retrieved context is injected into prompts is set by `agent.context_from_memory`.

```toml
[tools.storage]
default_backend = "sqlite"
db_path = "~/.alp/memory.db"
embedding_model = "nomic-embed-text"
context_top_k = 5
context_min_score = 0.0
context_max_tokens = 2048
chunk_size = 512
chunk_overlap = 64

# Automatic long-term memory service
enabled = false
backend = "local"
extraction_model = ""
max_facts = 1000
facts_path = "~/.alp/memory_facts.jsonl"
```

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `default_backend` | string | `"sqlite"` | Storage backend. Available: `sqlite` (FTS5), `faiss`, `colbert`, `bm25`, `hybrid`. |
| `db_path` | string | `~/.alp/memory.db` | Path to the SQLite memory database. Used by the `sqlite` backend. |
| `embedding_model` | string | `"nomic-embed-text"` | Ollama model that embeds memories and synced knowledge for search by meaning. Ollama at `[engine.ollama] host` runs it. Knowledge embedded by another model is found by keyword until you re-embed it (Settings → Embeddings → **Re-embed**). The `dense`, `faiss` and `hybrid` memory backends pick up a new model after a restart. |
| `context_top_k` | int | `5` | Number of top memory results to inject as context. |
| `context_min_score` | float | `0.0` | Minimum relevance score for a memory result to be included in context. |
| `context_max_tokens` | int | `2048` | Maximum number of tokens to use for injected context. |
| `chunk_size` | int | `512` | Size of document chunks (in tokens) when indexing documents. |
| `chunk_overlap` | int | `64` | Overlap between adjacent chunks (in tokens) when indexing. |
| `enabled` | bool | `false` | Start the automatic memory service with `alp serve` and `alp chat`. It extracts durable facts from conversations in the background. |
| `backend` | string | `"local"` | Fact-store backend for the memory service (`local` = on-disk JSONL). |
| `extraction_model` | string | `""` | Model used for fact extraction. Empty means the active model. |
| `max_facts` | int | `1000` | Maximum stored facts; the oldest are evicted past the cap. |
| `facts_path` | string | `~/.alp/memory_facts.jsonl` | Where the memory service stores facts. |

**Memory backends:**

| Backend | Extra Required | Description |
|---------|---------------|-------------|
| `sqlite` | None | SQLite with FTS5 full-text search. Zero dependencies. Default. |
| `faiss` | `memory-faiss` | Facebook AI Similarity Search with sentence-transformer embeddings. |
| `colbert` | `memory-colbert` | ColBERTv2 late-interaction retrieval. Requires PyTorch. |
| `bm25` | None | BM25 sparse retrieval, kept in memory. |
| `hybrid` | Depends on sub-backends | Reciprocal Rank Fusion combining multiple backends. |

Settings → Embeddings and Settings → Memory in the app change `embedding_model` and the
`context_*` fields, together with `agent.context_from_memory`, and save them here.

Recommended embedding models:

| Model | Dimensions | Languages |
|-------|-----------|-----------|
| `nomic-embed-text` | 768 | English |
| `mxbai-embed-large` | 1024 | English |
| `bge-m3` | 1024 | Many |
| `embeddinggemma` | 768 | Many |
| `qwen3-embedding:0.6b` | 1024 | Many |

Any other embedding model you download in Ollama works too.

---

### `[speech]` — Dictation and Spoken Replies

Speech-to-text for dictation and text-to-speech for replies read aloud. Settings → Dictation
and Settings → Spoken Replies change these fields; the server applies them at once.

```toml
[speech]
backend = "auto"
model = "base"
language = ""
device = "auto"
compute_type = "float16"
tts_backend = "kokoro"
voice_id = "bm_george"
voice_speed = 1.0
```

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `backend` | string | `"auto"` | Speech-to-text engine: `auto`, `faster-whisper`, `openai` or `deepgram`. `auto` uses Whisper on this device, then a cloud engine that has a key. |
| `model` | string | `"base"` | Whisper model: `tiny`, `base`, `small`, `medium`, `large-v3-turbo` or `large-v3`. Larger is more accurate and slower; ALP downloads it on first use. |
| `language` | string | `""` | Language you speak, as a code such as `de`. Empty detects it. |
| `device` | string | `"auto"` | Where Whisper runs: `auto`, `cpu` or `cuda`. |
| `compute_type` | string | `"float16"` | Whisper precision: `float16`, `int8` or `float32`. |
| `tts_backend` | string | `"kokoro"` | Text-to-speech engine: `kokoro` (on this device), `openai_tts`, `cartesia` or `elevenlabs`. |
| `voice_id` | string | `"bm_george"` | Voice of `tts_backend`. Voice IDs differ between engines; Settings lists each engine's voices. |
| `voice_speed` | float | `1.0` | Speaking rate, from `0.5` to `2.0`. |

The cloud engines read `OPENAI_API_KEY`, `DEEPGRAM_API_KEY`, `CARTESIA_API_KEY` and
`ELEVENLABS_API_KEY`. In the app, add the Deepgram, Cartesia and ElevenLabs keys under the
engine in Settings and the OpenAI key under Settings → Models → Cloud Providers. A cloud engine
sends the audio you dictate, or the reply text it reads, to its provider.

---

### `[tools.mcp]` — MCP (Model Context Protocol)

Controls ALP's connections to external MCP servers. ALP speaks only MCP
2026-07-28, over stdio and Streamable HTTP; a server that does not support it
is reported as `unsupported_protocol`. Most servers are added on the **MCP Servers** page or with
`alp add`; see [External MCP servers](../user-guide/mcp-external-servers.md).

```toml
[tools.mcp]
enabled = true
# servers = "mcp-servers.json"   # inline JSON or a path to a JSON file
management = "auto"
# allowed_hosts = ["mcp.example.com", "*.example.org"]
auto_update = false               # daily same-major package updates in `alp serve`
update_min_age_days = 3           # a release must be this old before ALP pins it
directory_search = false          # let the operator's chat search mcpservers.org
```

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `enabled` | bool | `true` | Turns external MCP servers on. `false` disconnects config servers and turns management off. |
| `servers` | string | `""` | Operator-defined servers: inline JSON or a path (relative to the ALP home directory) to a JSON file. Their tools go to the server's chat agent, `alp ask` and `alp chat`, and to a managed agent once it is granted the server by name. They are read-only in the web UI. |
| `management` | string | `"auto"` | Who may manage servers from the web UI. `auto` is `local` when `alp serve` listens on loopback and `restricted` otherwise. `local` allows commands (stdio) and any HTTP endpoint. `restricted` allows only public HTTPS endpoints and no commands. `off` hides management and keeps managed servers disconnected. |
| `allowed_hosts` | list of strings | `[]` | Restricted mode only: the hosts managed HTTP servers may reach. `*.example.com` matches subdomains. When set, only these hosts are allowed. |
| `auto_update` | bool | `false` | While `alp serve` runs, check the npm and PyPI packages of `npx`/`uvx` servers once a day and move pinned ones to the newest release in the same major line (UI-managed servers and the servers file; not inline `servers`). Contacts `registry.npmjs.org` and `pypi.org`. See [Package updates](../user-guide/mcp-external-servers.md#package-updates). |
| `update_min_age_days` | int | `3` | How many days old a release must be before `alp add`, `alp add --update`, **Check for Updates** or `auto_update` pins it, so a broken or compromised release can be pulled first. `0` to `365`; another value logs a warning and uses `3`. |
| `directory_search` | bool | `false` | Gives the operator's chat the `mcp_directory_search` tool, which searches the public directory at `mcpservers.org` for servers to add. Sends only the search words. See [Telemetry and network calls](../telemetry.md). |

Each entry of `servers` is an object with `name`, then either `command`
(with optional `args`, `cwd` and `env`) for a stdio server or `url` (with an
optional `token` for a bearer token) for a Streamable HTTP server. Optional
`include_tools` and `exclude_tools` lists filter the server's tools.

---

### `[tools.weather]` — Native Weather Tool

Controls defaults for the `get_weather` native tool. The requested location,
unit system, and language remain overridable on every tool call.

```toml
[tools]
enabled = "get_weather"

[tools.weather]
provider = "openweathermap"
default_location = ""
units = "metric"
lang = "en"
```

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `provider` | string | `"openweathermap"` | Weather provider; currently only OpenWeatherMap is supported. |
| `default_location` | string | `""` | Optional fallback when a tool call omits its location. |
| `units` | string | `"metric"` | Default unit system: `metric` or `imperial`. |
| `lang` | string | `"en"` | Default OpenWeatherMap response language. |

Keep the API key out of `config.toml`. Set `OPENWEATHERMAP_API_KEY`, save it
through the tool credentials API/UI, or connect the Weather connector. The
native tool reuses the connector's stored credential when no tool credential or
environment variable is present.

---

### `[server]` — API Server

Controls the OpenAI-compatible API server started by `alp serve`.

```toml
[server]
host = "127.0.0.1"
port = 8000
agent = "orchestrator"
model = ""
workers = 1
control_tools = false
```

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `host` | string | `"127.0.0.1"` | Bind address for the server. Configure API authentication before using `"0.0.0.0"` for LAN access. |
| `port` | int | `8000` | Port number for the server. |
| `agent` | string | `"orchestrator"` | Agent to use for chat completion requests. |
| `model` | string | `""` | Default model for the server. When empty, uses `intelligence.default_model` or the first available model. |
| `workers` | int | `1` | Number of uvicorn worker processes. |
| `control_tools` | bool | `false` | Offers the chat tools that manage agents, skills, MCP servers, connector grants and teams. They are offered only when the server listens on a loopback address and only to runs started with an operator session, and every change they make asks for your approval first. See [Approvals and the operator session](../user-guide/approvals.md). |

CLI options override config values:

```bash
alp serve --host 127.0.0.1 --port 9000 --model qwen3.5:9b --agent simple
```

---

### `[telemetry]` — Local Telemetry

Controls whether inference telemetry is recorded and where it is stored. It is
**off by default**. Turn it on for the energy dashboard, `alp telemetry stats`
and energy-aware evaluations:

```bash
alp config set telemetry.enabled true   # then restart alp serve or the app
```

```toml
[telemetry]
enabled = false
db_path = "~/.alp/telemetry.db"
```

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `enabled` | bool | `false` | Whether to record telemetry for each inference call: timing, token counts, model, engine and energy. |
| `db_path` | string | `~/.alp/telemetry.db` | Path to the SQLite telemetry database. |

!!! info "Telemetry is local-only"
    Telemetry data stays in a SQLite database on your machine. It is never sent to an external
    service. Treat `telemetry.db` as sensitive: it records which models you used and when.

---

### `[traces]` — Trace Recording

Controls the trace system that records full interaction sequences for the learning system.

```toml
[traces]
enabled = false
db_path = "~/.alp/traces.db"
```

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `enabled` | bool | `false` | Whether to record traces for each agent interaction. |
| `db_path` | string | `~/.alp/traces.db` | Path to the SQLite trace database. |

---

### `[skills]` — Skills System

Controls skill packages: reusable agent instructions and tool pipelines. See the [Skills User Guide](../user-guide/skills.md) for full documentation.

```toml
[skills]
enabled = true
skills_dir = "~/.alp/skills"
active = "builtin:email-draft,local:code-explainer"
```

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `enabled` | bool | `true` | Whether to enable skills. When disabled, chat loads no skills. |
| `skills_dir` | string | `~/.alp/skills` | Where packages live: local ones in `local/<name>/`, imported ones in `<source ID>/<name>/`. Files placed directly in this folder are not loaded. |
| `active` | string | `""` | The packages chat (`alp ask`, chats on `alp serve`) uses: comma-separated package IDs such as `"builtin:email-draft,imported:hermes/apple-notes"`, or exactly `"*"` for every installed package without problems. Empty uses none. `alp skill list` shows the IDs. Managed agents use their own skill assignments instead. |

#### `[[skills.sources]]` — Skill Catalog Sources

Each `[[skills.sources]]` entry is a catalog that `alp skill search`, `install` and `sync` read. Only `alp skill refresh` downloads a catalog.

```toml
[[skills.sources]]
source = "hermes"
filter = { category = ["research", "coding", "productivity"] }

[[skills.sources]]
source = "openclaw"
filter = { search = "web3|crypto" }

[[skills.sources]]
source = "github"
url = "https://github.com/myorg/internal-skills"
```

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `source` | string | `""` | Source type: `"hermes"`, `"openclaw"`, or `"github"`. The source ID is `hermes`, `openclaw`, or `github-<repository name>` (`github-internal-skills` above); installed packages are `imported:<source ID>/<name>`. |
| `url` | string | `""` | Repository URL. Required when `source = "github"`. |
| `filter` | table | `{}` | What `alp skill sync` picks. Supported keys: `category` (list of strings), `search` (regex string). |

#### `[learning.skills]` — Skills Learning Loop

Controls the automatic optimization of skill descriptions and few-shot examples from trace data. Requires `[traces] enabled = true` to collect the traces that the optimizer analyzes.

```toml
[learning.skills]
auto_optimize = false
optimizer = "dspy"
min_traces_per_skill = 20
optimization_interval_seconds = 86400
overlay_dir = "~/.alp/learning/skills/"
```

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `auto_optimize` | bool | `false` | Whether to run skill optimization automatically after each learning cycle. |
| `optimizer` | string | `"dspy"` | Optimization policy: `"dspy"` (bootstrap few-shot) or `"gepa"` (evolutionary). |
| `min_traces_per_skill` | int | `20` | Minimum trace count for a skill to be eligible for optimization. |
| `optimization_interval_seconds` | int | `86400` | Run optimization at most once per this interval (default: once per day). |
| `overlay_dir` | string | `~/.alp/learning/skills/` | Where optimized skill overlays are stored. |

---

### `[channel]` — Channel Messaging

Controls the channel messaging bridge for multi-platform communication. Each supported platform has its own nested sub-section.

```toml
[channel]
enabled = false
default_channel = ""
default_agent = "simple"

# [channel.telegram]
# bot_token = ""
# allowed_senders = []   # Telegram user IDs, e.g. ["123456789"]

# [channel.discord]
# bot_token = ""
# allowed_senders = []   # Discord user IDs

# [channel.slack]
# bot_token = ""
# app_token = ""
# allowed_senders = []   # Slack member IDs, e.g. ["U012AB3CD"]

# [channel.email]
# smtp_host = ""
# imap_host = ""
# username = ""
# allowed_senders = []   # Email addresses

# [channel.sendblue]
# api_key_id = ""
# api_secret_key = ""
# from_number = ""
# webhook_secret = ""
# allowed_senders = []   # Phone numbers or Apple ID email addresses

# [channel.webhook]
# url = ""
# secret = ""
# method = "POST"
```

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `enabled` | bool | `false` | Whether to enable channel messaging support. |
| `default_channel` | string | `""` | Default channel to use when not specified. |
| `default_agent` | string | `"simple"` | Default agent for handling channel messages. |

#### Who a channel answers: `allowed_senders`

Every channel that receives messages has an `allowed_senders` list:
`[channel.telegram]`, `[channel.discord]`, `[channel.slack]`, `[channel.email]`,
`[channel.gmail]`, `[channel.whatsapp]`, `[channel.whatsapp_baileys]`,
`[channel.bluebubbles]`, `[channel.twilio]`, `[channel.sendblue]` and `[channel.twitter]`.
A webhook signature or a bot token only proves that the platform delivered a message, not
who wrote it, so ALP checks the sender before any agent, tool or chat command runs.

| Value | Effect |
|-------|--------|
| `[]` (default) | Answers nobody. |
| `["+15551234567", "you@example.com"]` | Answers only these senders. |
| `["*"]` | Answers anyone who can reach the channel. Use it only on a channel that strangers cannot reach. |

- **Phone numbers** (Twilio, SendBlue, WhatsApp, BlueBubbles): E.164, such as
  `"+15551234567"`. Spaces, dashes and brackets are ignored, as is a `whatsapp:` prefix
  or a WhatsApp `@s.whatsapp.net` address.
- **Email addresses** (email, Gmail, SendBlue and BlueBubbles Apple IDs): compared on the
  address alone and without regard to case, so `"You <You@Example.com>"` matches
  `"you@example.com"`.
- **Platform user IDs** (Telegram, Discord, Slack, X): compared exactly. On Telegram it
  is the user ID, not a group's chat ID, so only listed people can use the bot in a
  group.

A message from anyone else gets no reply and runs nothing. The server logs one `INFO` line
with the channel and the sender ID, never the message, so you can copy the ID into the
list:

```text
Ignored a telegram message from '123456789': add this sender to [channel.telegram] allowed_senders to answer it
```

The list also covers the chat commands (`/agents`, `/agent <id> pause`, `/notify` and the
rest) and the notification targets registered with `/notify`.

An email `From` address can be forged. Use `[channel.email]` and `[channel.gmail]` only with
a mail provider that enforces SPF, DKIM and DMARC on incoming mail.

#### `[channel.sendblue]`

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `api_key_id` | string | `""` | SendBlue API key ID. Or set `SENDBLUE_API_KEY_ID`. |
| `api_secret_key` | string | `""` | SendBlue API secret key. Or set `SENDBLUE_API_SECRET_KEY`. |
| `from_number` | string | `""` | The SendBlue number that sends replies. Or set `SENDBLUE_FROM_NUMBER`. |
| `webhook_secret` | string | `""` | The secret SendBlue sends in the `sb-signing-secret` header of each webhook. Or set `SENDBLUE_WEBHOOK_SECRET`. Without it, `/webhooks/sendblue` refuses every request. |
| `allowed_senders` | list | `[]` | See above. |

---

### `[teams]` — Agent Teams

Limits for [teams](../user-guide/teams.md): a lead agent that delegates tasks to member
agents. Each team's settings can lower the run limits for that team, never raise them.

```toml
[teams]
enabled = true
max_members = 8
max_depth = 2
max_delegations = 12
max_active_delegations = 3
max_root_runs = 2
run_timeout_seconds = 600
run_token_budget = 40000
delegation_token_reservation = 4000
schedule_poll_seconds = 5
```

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `enabled` | bool | `true` | Teams on this install: `/v1/teams`, `alp team`, the `team_manage` chat tool and scheduled team runs. |
| `max_members` | int | `8` | Agents on one team, the lead included. |
| `max_depth` | int | `2` | Delegation depth: lead → member → member of a team that member leads. |
| `max_delegations` | int | `12` | Delegations in one run, at every depth. |
| `max_active_delegations` | int | `3` | Member tasks running at once in one run. |
| `max_root_runs` | int | `2` | Team runs at once on this server; more are refused with `429`. |
| `run_timeout_seconds` | int | `600` | Wall-clock time of one run, approvals included. |
| `run_token_budget` | int | `40000` | Tokens all members of one run may use. |
| `delegation_token_reservation` | int | `4000` | Tokens reserved for each delegation, and the most one member reply may use. |
| `schedule_poll_seconds` | float | `5` | How often `alp serve` checks for scheduled team runs that are due. |

A value that is not a positive number falls back to its default, with a warning in the log.

---

### `[security]` — Security Guardrails

Controls the security scanning pipeline for input/output content.

```toml
[security]
enabled = true
mode = "redact"
scan_input = true
scan_output = true
secret_scanner = true
pii_scanner = true
enforce_tool_confirmation = true
approval_timeout_seconds = 300
max_approval_waiters = 8
trusted_read_tools = []
```

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `enabled` | bool | `true` | Whether to enable security guardrails. |
| `mode` | string | `"redact"` | Action on findings: `"warn"` (log only), `"redact"` (replace sensitive content), or `"block"` (raise error). |
| `scan_input` | bool | `true` | Whether to scan user input messages. |
| `scan_output` | bool | `true` | Whether to scan model output. |
| `secret_scanner` | bool | `true` | Enable secret detection (API keys, tokens, passwords). |
| `pii_scanner` | bool | `true` | Enable PII detection (emails, SSNs, credit cards). |
| `enforce_tool_confirmation` | bool | `true` | Asks before tools that declare they need confirmation. Sends, connector and MCP writes, admin changes and privileged tools (shell, code) always ask, whatever this says. See [Approvals and the operator session](../user-guide/approvals.md). |
| `approval_timeout_seconds` | int | `300` | How long a guarded call waits for your decision before it expires and changes nothing. Also capped by the run's own deadline. `10` to `3600`; another value logs a warning and uses `300`. |
| `max_approval_waiters` | int | `8` | How many guarded calls may wait for a decision at once. Another call is refused as busy. `1` to `64`; another value logs a warning and uses `8`. |
| `trusted_read_tools` | list of strings | `[]` | MCP tools you trust to only read, as `"mcp:<server>/<tool>"`: a managed server's ID, or `config:<name>` for a `[tools.mcp] servers` entry. They run without asking. Every other MCP tool counts as a write and asks first; a server's own read-only annotation is not trusted. |

!!! tip "Choosing a security mode"
    The default, `"redact"`, replaces sensitive content before a model sees it.
    Use `"warn"` during development to see what would be flagged without changing any text.
    Use `"block"` for strict environments where any sensitive data should halt generation; the
    API server then answers `400`.

---

## Hardware Auto-Detection

When you run `alp init`, ALP probes your system to detect available hardware. The detection runs in this order:

### GPU Detection

1. **NVIDIA GPU** — Checks for `nvidia-smi` on `$PATH`. If found, queries GPU name, VRAM (in MB), and GPU count via:

    ```
    nvidia-smi --query-gpu=name,memory.total,count --format=csv,noheader,nounits
    ```

2. **AMD GPU** — Checks for `rocm-smi` on `$PATH`. If found, queries the product name via:

    ```
    rocm-smi --showproductname
    ```

3. **Apple Silicon** — On macOS only. Runs `system_profiler SPDisplaysDataType` and looks for "Apple" in the chipset model line.

If none of these detect a GPU, the system is treated as CPU-only.

### CPU and RAM Detection

- **CPU brand**: Reads from `sysctl -n machdep.cpu.brand_string` on macOS, or parses `model name` from `/proc/cpuinfo` on Linux.
- **CPU count**: Uses Python's `os.cpu_count()`.
- **RAM**: Reads from `sysctl -n hw.memsize` on macOS, or parses `MemTotal` from `/proc/meminfo` on Linux.

### Detected Hardware Dataclass

The detection result is stored as a `HardwareInfo` dataclass:

```python
@dataclass
class HardwareInfo:
    platform: str      # "linux", "darwin", "windows"
    cpu_brand: str     # e.g., "AMD EPYC 7763"
    cpu_count: int     # e.g., 128
    ram_gb: float      # e.g., 512.0
    gpu: GpuInfo | None

@dataclass
class GpuInfo:
    vendor: str             # "nvidia", "amd", "apple"
    name: str               # e.g., "NVIDIA A100-SXM4-80GB"
    vram_gb: float          # e.g., 80.0
    compute_capability: str # (NVIDIA only)
    count: int              # e.g., 8
```

---

## Engine Recommendation Logic

Based on the detected hardware, `recommend_engine()` selects the optimal default engine:

```mermaid
graph TD
    A[detect_hardware] --> B{GPU detected?}
    B -->|No| C[llamacpp]
    B -->|Yes| D{GPU vendor?}
    D -->|Apple| E[mlx]
    D -->|NVIDIA| F{Datacenter GPU?}
    D -->|AMD| G{Datacenter GPU?}
    F -->|Yes: A100, H100, H200, L40, A10, A30| H[vllm]
    F -->|No: consumer GPU| I[ollama]
    G -->|Yes: MI300, MI325, MI350, MI355| J[vllm]
    G -->|No: consumer GPU| K[lemonade]
```

| Hardware | Recommended Engine | Reason |
|----------|--------------------|--------|
| No GPU | `llamacpp` | Efficient CPU inference with GGUF quantized models |
| Apple Silicon | `mlx` | Native inference through the MLX framework |
| NVIDIA consumer GPU (RTX 3090, 4090, etc.) | `ollama` | Simple setup, good performance for single-user |
| NVIDIA datacenter GPU (A100, H100, H200, L40, A10, A30) | `vllm` | High-throughput batched serving, continuous batching |
| AMD consumer GPU | `lemonade` | Optimized support for AMD GPUs and Ryzen AI NPUs |
| AMD datacenter GPU (MI300, MI325, MI350, MI355) | `vllm` | High-throughput serving on supported datacenter accelerators |

---

## Example Configurations

### Apple Silicon Mac

Start an MLX server with the same model ID used in the configuration:

```bash
alp host mlx-community/Qwen3.5-9B-MLX-4bit --backend mlx --port 8080
```

```toml
# ~/.alp/config.toml
# Apple Silicon MacBook Pro (M3 Max, 128 GB unified memory)

[engine]
default = "mlx"

[engine.mlx]
host = "http://localhost:8080"

[intelligence]
default_model = "mlx-community/Qwen3.5-9B-MLX-4bit"
fallback_model = ""
temperature = 0.7
max_tokens = 1024

[agent]
default_agent = "simple"
max_turns = 10
context_from_memory = true

[tools.storage]
default_backend = "sqlite"

[server]
host = "127.0.0.1"
port = 8000
agent = "orchestrator"

[learning]
enabled = false

[learning.routing]
policy = "heuristic"

[telemetry]
enabled = true   # opt-in; the default is false
```

### NVIDIA Datacenter (Multi-GPU)

```toml
# ~/.alp/config.toml
# 8x NVIDIA A100 80GB server

[engine]
default = "vllm"

[engine.vllm]
host = "http://localhost:8000"

[engine.ollama]
host = "http://localhost:11434"

[intelligence]
default_model = "Qwen/Qwen3.5-122B-A10B"
fallback_model = "Qwen/Qwen3.5-9B"
temperature = 0.5
max_tokens = 4096

[agent]
default_agent = "orchestrator"
max_turns = 15
tools = "calculator,think,retrieval"
context_from_memory = true

[tools.storage]
default_backend = "faiss"
context_top_k = 10
context_min_score = 0.05
context_max_tokens = 4096
chunk_size = 1024
chunk_overlap = 128

[server]
host = "0.0.0.0"
port = 8000
agent = "orchestrator"
model = "Qwen/Qwen3.5-122B-A10B"
workers = 1

[learning]
enabled = false

[learning.routing]
policy = "heuristic"

[telemetry]
enabled = true   # opt-in; the default is false
```

### CPU-Only (No GPU)

```toml
# ~/.alp/config.toml
# CPU-only machine

[engine]
default = "llamacpp"

[engine.llamacpp]
host = "http://localhost:8080"

[intelligence]
default_model = ""
fallback_model = ""
temperature = 0.7
max_tokens = 512

[agent]
default_agent = "simple"
max_turns = 5
context_from_memory = true

[tools.storage]
default_backend = "sqlite"
context_top_k = 3
context_max_tokens = 1024
chunk_size = 256
chunk_overlap = 32

[server]
host = "127.0.0.1"
port = 8000

[learning]
enabled = false

[learning.routing]
policy = "heuristic"

[telemetry]
enabled = true   # opt-in; the default is false
```

### Trace-Driven Learning Enabled

```toml
# ~/.alp/config.toml
# Research setup with trace-driven learning active

[engine]
default = "ollama"

[engine.ollama]
host = "http://localhost:11434"

[intelligence]
default_model = "qwen3.5:9b"
temperature = 0.7
max_tokens = 1024

[agent]
default_agent = "orchestrator"
max_turns = 10
context_from_memory = true

[tools.storage]
default_backend = "sqlite"

[learning]
enabled = true
update_interval = 50
auto_update = true

[learning.routing]
policy = "learned"
min_samples = 10

[learning.intelligence]
policy = "sft"

[learning.agent]
policy = "dspy"

[learning.metrics]
accuracy_weight = 0.6
latency_weight = 0.2
token_weight = 0.1
efficiency_weight = 0.1

[traces]
enabled = true

[telemetry]
enabled = true   # opt-in; the default is false
```

---

## Programmatic Configuration

You can configure ALP entirely from Python without a TOML file:

```python
from alp import ALP
from alp.core.config import (
    AgentConfig,
    EngineConfig,
    IntelligenceConfig,
    ALPConfig,
    LearningConfig,
    OllamaEngineConfig,
    StorageConfig,
    ToolsConfig,
)

config = ALPConfig(
    engine=EngineConfig(
        default="ollama",
        ollama=OllamaEngineConfig(host="http://my-server:11434"),
    ),
    intelligence=IntelligenceConfig(
        default_model="qwen3.5:9b",
        temperature=0.7,
        max_tokens=2048,
    ),
    agent=AgentConfig(
        default_agent="orchestrator",
        max_turns=15,
        context_from_memory=True,
    ),
    tools=ToolsConfig(
        storage=StorageConfig(
            default_backend="sqlite",
            context_top_k=10,
        ),
    ),
)

j = ALP(config=config)
response = j.ask("Hello")
j.close()
```

Or load from a custom path:

```python
j = ALP(config_path="/path/to/my-config.toml")
```

---

## Environment Variables

ALP respects the following environment variables:

| Variable | Description |
|----------|-------------|
| `OPENAI_API_KEY` | API key for OpenAI cloud inference. Required for the `cloud` engine with OpenAI models. |
| `ELEVENLABS_API_KEY` | API key for ElevenLabs cloud text-to-speech. Keep this in the environment of the ALP process. |
| `ELEVENLABS_VOICE_ID` | Optional voice ID for ElevenLabs synthesis when no voice ID is supplied. The built-in default is Eldrin (`6WwXjDDEMyNmFG95zycZ`). |
| `ELEVENLABS_MODEL` | Optional ElevenLabs model override. Defaults to `eleven_multilingual_v2`. |
| `ANTHROPIC_API_KEY` | API key for Anthropic cloud inference. Required for the `cloud` engine with Claude models. |
| `GOOGLE_API_KEY` | API key for Google Gemini inference. Required for the `google` engine. |
| `MINIMAX_API_KEY` | API key for MiniMax cloud inference. Required for the `cloud` engine with MiniMax models (MiniMax-M4, MiniMax-M3.1-Flash, MiniMax-M3). |
| `DEEPSEEK_API_KEY` | API key for DeepSeek cloud inference. Required for the `cloud` engine with DeepSeek models (`deepseek-flash`, `deepseek-v4-pro`). |
| `OPENROUTER_API_KEY` | API key for OpenRouter. Required for the `cloud` engine with `openrouter/`-prefixed models (e.g. `openrouter/anthropic/claude-sonnet-5.6`). |
| `ATLASCLOUD_API_KEY` | API key for [Atlas Cloud](https://www.atlascloud.ai) inference. Required for the `cloud` engine with `atlascloud/`-prefixed models (e.g. `atlascloud/openai/gpt-5.4-mini`, `atlascloud/deepseek-ai/deepseek-v4-pro`). Atlas Cloud is an OpenAI-compatible aggregator — `GET https://api.atlascloud.ai/v1/models` lists every routable ID. |
| `TAVILY_API_KEY` | API key for the Tavily web search engine. Optional — when set, `auto` engine selection prefers Tavily. |
| `NIM_API_KEY` | API key for NVIDIA's hosted NIM (`nim` engine). Without it ALP sends NVIDIA nothing. |
| `NIM_HOST` | Address of your own NIM, which needs no key. Default: NVIDIA's hosted NIM. |
| `YOUDOTCOM_API_KEY` | API key for the You.com web search engine. Optional — raises the keyless free-tier limits and enables You.com Contents extraction for URL queries. |
| `SERPLY_API_KEY` | API key for the Serply web search engine, which proxies Google. Optional. When set and no other search key is, `auto` engine selection prefers Serply over the keyless tier. Keys: [serply.io](https://serply.io). |
| `SERPLY_PROXY_LOCATION` | Two-letter country code asking Serply for that country's Google result set, for example `DE`. Optional. Unset means the API answers from its own default region. See [serply.io/docs](https://serply.io/docs). |
| `FXMACRODATA_API_KEY` | API key for the `fx_macro_data` tool. Optional: recent USD releases, the USD release calendar and every currency's indicator catalogue work without it. The key unlocks other currencies, full history and FX rates. Keys: [fxmacrodata.com](https://fxmacrodata.com/subscribe). |
| `FIRECRAWL_API_KEY` | API key for the Firecrawl web search engine. Optional. When set and no other search key is, `auto` engine selection prefers Firecrawl over the keyless tier, and URL queries return the page or PDF as markdown. Keys: [firecrawl.dev](https://www.firecrawl.dev/app/api-keys?utm_source=alp&utm_medium=integration). |
| `FIRECRAWL_API_URL` | Base URL of the Firecrawl API, for example a [self-hosted Firecrawl](https://docs.firecrawl.dev/contributing/self-host). Optional. Defaults to `https://api.firecrawl.dev`. Any other URL enables the Firecrawl engine without a key, for instances that run without auth. |
| `ALP_WEB_SEARCH_ENGINE` | Web search engine for the `web_search` tool: `auto` (default), `youcom`, `tavily`, `serply`, `firecrawl`, or `duckduckgo`. |

In the desktop app, you can save `ATLASCLOUD_API_KEY` and the other cloud keys in
**Settings → Models → Cloud Providers** instead of setting an environment variable.

### ElevenLabs speech output

To select ElevenLabs, set `tts_backend = "elevenlabs"` in `[speech]` and provide
`ELEVENLABS_API_KEY` in the process environment. To choose a different voice,
add `voice_id` with an ID available to your account. ElevenLabs [recommends
Eldrin to replace George](https://elevenlabs.io/docs/help-center/product/voices/my-voices/what-are-default-voices),
which retires on December 31, 2026. If your config explicitly selects George,
update that ID before the retirement date. [Voice access depends on your
ElevenLabs plan](https://elevenlabs.io/docs/eleven-creative/voices/voice-library).

When the API key is set, chat and web speech can also select ElevenLabs as a
fallback if the preferred and other earlier backends are unavailable. That
fallback uses the built-in voice. Synthesis sends the text being spoken to
ElevenLabs. Leave the API key unset if you do not want this provider used.

## Next Steps

- [Quick Start](quickstart.md) — Run your first query
- [CLI Reference](../user-guide/cli.md) — Full reference for all CLI commands
- [Architecture Overview](../architecture/overview.md) — Understand how the pieces fit together
- [Intelligence Primitive](../architecture/intelligence.md) — Model identity and generation defaults
- [Learning & Traces](../architecture/learning.md) — Router policies and the trace-driven feedback loop

---

## Learning & spec search

LLM-guided spec search uses a frontier model to automatically improve your local agent configuration. See the [user guide](../user-guide/llm-guided-spec-search.md) for a full walkthrough.

### `[learning.spec_search]`

| Key | Type | Default | Description |
|-----|------|---------|-------------|
| `enabled` | bool | `false` | Whether spec search is on |
| `teacher_model` | string | `"claude-opus-4-6"` | Frontier model for diagnosis and planning |
| `teacher_engine` | string | `"cloud"` | Engine that runs the teacher model |
| `autonomy_mode` | string | `"tiered"` | `auto`, `tiered`, or `manual` |
| `min_traces` | int | `20` | Minimum traces before a session starts |
| `max_tokens_per_session` | int | `1000000` | Teacher tokens (prompt + completion) per session |
| `max_tool_calls_per_diagnosis` | int | `30` | Max teacher tool calls in diagnosis phase |
| `stagnation_k` | int | `5` | Stop after this many sessions in a row without progress |
| `stagnation_eps` | float | `0.001` | A gate-score change below this is no progress |
| `max_total_tokens` | int | `10000000` | Teacher tokens across all sessions |
| `min_improvement` | float | `0.0` | Minimum overall score improvement to accept an edit |
| `max_regression` | float | `0.01` | Maximum per-cluster score drop before an edit is rejected |
| `benchmark_subsample_size` | int | `50` | Tasks per gate run |
| `benchmark_version` | string | `"personal_v1"` | Benchmark the gate scores against |

The risk tier of an edit is fixed per operation and has no setting.

### `[learning.spec_search.composite_reward]`

Reward weights for the training that an edit to the Intelligence primitive triggers.

| Key | Type | Default | Description |
|-----|------|---------|-------------|
| `alpha` | float | `0.5` | Weight for accuracy |
| `beta` | float | `0.1` | Penalty for energy |
| `gamma` | float | `0.1` | Penalty for latency |
| `delta` | float | `0.3` | Penalty for tokens |

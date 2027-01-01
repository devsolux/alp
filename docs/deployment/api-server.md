# API Server

ALP includes an OpenAI-compatible API server built on FastAPI and uvicorn. It exposes chat completion, model listing, and health check endpoints, making it a drop-in replacement for the OpenAI API when working with local models.

## Starting the Server

The server requires the `[server]` extra (FastAPI + uvicorn):

```bash
git clone https://github.com/devsolux/alp.git
cd alp
uv sync --extra server
```

Start with default settings:

```bash
alp serve
```

For a cloud-hosted example, see [Deploy on Render](render.md). Its free-tier
Blueprint is intended for evaluation only because local ALP state is
ephemeral.

The server reads defaults from `~/.alp/config.toml` and auto-detects available engines and models. Override any option via CLI flags:

```bash
alp serve --host 0.0.0.0 --port 8000 --engine ollama --model qwen3.5:9b --agent orchestrator
```

### CLI Options

| Option               | Description                                                                  | Default           |
|----------------------|------------------------------------------------------------------------------|--------------------|
| `--host`             | Network address to bind to                                                   | From config (`0.0.0.0`) |
| `--port`             | Port number to listen on                                                     | From config (`8000`)    |
| `-e` / `--engine`    | Inference engine backend (`ollama`, `vllm`, `llamacpp`, `sglang`)            | Auto-detected      |
| `-m` / `--model`     | Default model for completions                                                | First available     |
| `-a` / `--agent`     | Agent for non-streaming requests (`simple`, `orchestrator`, `react`, `openhands`) | From config (`orchestrator`) |

On startup, the server prints a summary:

```
Starting ALP API server
  Engine: ollama
  Model:  qwen3.5:9b
  Agent:  orchestrator
  URL:    http://0.0.0.0:8000
```

!!! warning "Server dependency check"
    If the `[server]` extra is not installed, `alp serve` exits with a clear error message explaining how to install the required dependencies.

## Endpoints

### `POST /v1/chat/completions`

The primary endpoint for generating chat completions. Accepts the same request format as the OpenAI Chat Completions API.

#### Request Body

```json
{
  "model": "qwen3.5:9b",
  "messages": [
    {"role": "system", "content": "You are a helpful assistant."},
    {"role": "user", "content": "What is the capital of France?"}
  ],
  "temperature": 0.7,
  "max_tokens": 1024,
  "stream": false,
  "tools": null
}
```

| Parameter     | Type              | Default | Description                                                  |
|---------------|-------------------|---------|--------------------------------------------------------------|
| `model`       | `string`          | --      | **Required.** Model identifier to use for generation.        |
| `messages`    | `array`           | --      | **Required.** Array of message objects with `role` and `content`. |
| `temperature` | `float`           | `0.7`   | Sampling temperature (0.0 to 2.0).                           |
| `max_tokens`  | `integer`         | `1024`  | Maximum number of tokens to generate.                        |
| `stream`      | `boolean`         | `false` | Whether to stream the response via SSE.                      |
| `tools`       | `array` or `null` | `null`  | Tool definitions in OpenAI function-calling format.          |
| `top_p`, `top_k`, `min_p`, `repetition_penalty`, `frequency_penalty`, `presence_penalty` | `number` or `null` | `null` | Sampling options. |
| `stop`        | `string`, `array` or `null` | `null` | Strings that end the answer.                        |

A sampling option or `stop` that the request leaves out takes its value from
[`[intelligence]`](../getting-started/configuration.md), and then from the model's own
default. Each provider gets the options it supports, and `temperature` only for models that
accept one: Claude and OpenAI's o1 and o3 models do not. The sampling options do not apply to
answers from an agent.

Each message object:

| Field          | Type              | Description                                           |
|----------------|-------------------|-------------------------------------------------------|
| `role`         | `string`          | One of `system`, `user`, `assistant`, or `tool`.      |
| `content`      | `string` or `null`| The message content. `null` only in an assistant message, as OpenAI clients send it with `tool_calls`. |
| `name`         | `string` or `null`| Optional name for the message author.                 |
| `tool_calls`   | `array` or `null` | Tool calls made by the assistant (in assistant messages). |
| `tool_call_id` | `string` or `null`| ID of the tool call this message responds to (in tool messages). |

#### Response (Non-Streaming)

```json
{
  "id": "chatcmpl-abc123def456",
  "object": "chat.completion",
  "created": 1740100800,
  "model": "qwen3.5:9b",
  "choices": [
    {
      "index": 0,
      "message": {
        "role": "assistant",
        "content": "The capital of France is Paris.",
        "tool_calls": null
      },
      "finish_reason": "stop"
    }
  ],
  "usage": {
    "prompt_tokens": 25,
    "completion_tokens": 8,
    "total_tokens": 33
  }
}
```

`finish_reason` says why the answer ended, in streamed answers too:

| Value            | Meaning                                                                  |
|------------------|--------------------------------------------------------------------------|
| `stop`           | The answer is complete, or it failed and `content` holds what there is.  |
| `length`         | The answer reached `max_tokens` or the model's limit and is cut off.     |
| `tool_calls`     | The model asks the client to run tools.                                  |
| `content_filter` | The provider withheld the answer or part of it.                          |

With `[security] mode = "block"`, a message that contains a secret or personal data answers
`400` with the reason in `detail`, and no model receives it
([Security](../user-guide/security.md#the-api-server)).

When an agent is configured on the server, non-streaming requests are routed through the agent, which can perform multi-turn reasoning with tool calls before returning a final response. When no agent is configured, requests go directly to the inference engine.

#### Tool Calls

When `tools` are provided in the request, the engine may return `tool_calls` in the assistant message:

```json
{
  "choices": [
    {
      "message": {
        "role": "assistant",
        "content": "",
        "tool_calls": [
          {
            "id": "call_abc123",
            "type": "function",
            "function": {
              "name": "calculator",
              "arguments": "{\"expression\": \"2 + 2\"}"
            }
          }
        ]
      },
      "finish_reason": "tool_calls"
    }
  ]
}
```

### `GET /v1/models`

Lists the models of every inference engine the server runs: the engines it discovered at
startup, such as Ollama and OpenAI-compatible servers, and the cloud engine when it has a key.

#### Response

```json
{
  "object": "list",
  "data": [
    {
      "id": "qwen3.5:9b",
      "object": "model",
      "created": 1740100800,
      "owned_by": "alp",
      "location": "local",
      "engine": "ollama"
    },
    {
      "id": "meta/llama-3.1-70b-instruct",
      "object": "model",
      "created": 1740100800,
      "owned_by": "nim",
      "location": "cloud",
      "engine": "nim"
    }
  ]
}
```

`owned_by` is `litellm` or `nim` for models from those engines and `alp` for the rest.

`engine` is an ALP addition that names the engine serving the model, such as `ollama`,
`lmstudio`, `vllm` or `cloud`. The app groups models by it in Settings → Models.

`location` is an ALP addition to the OpenAI model object and is always `local` or `cloud`:

- `local`: the engine serving the model runs on this machine or the local network, such as
  Ollama or a self-hosted NIM.
- `cloud`: requests for the model go to a hosted provider, such as LiteLLM or NVIDIA's hosted
  NIM.

A NIM model is `local` when `NIM_HOST` is a loopback or private-network address, or a `.local`
name, and `cloud` otherwise. The default host, `https://integrate.api.nvidia.com`, is `cloud`.

### `GET /v1/cloud/models`

Lists each cloud provider's chat models. The app uses it to offer the models of every provider
with a key in Settings → Models → Cloud Providers, and the desktop overlay uses it too.

```json
{
  "providers": [
    {
      "id": "anthropic",
      "name": "Anthropic",
      "key_configured": true,
      "source": "live",
      "models": ["claude-sonnet-5-6", "claude-opus-5-6", "claude-haiku-5-5", "claude-fable-5-2"]
    },
    {
      "id": "deepseek",
      "name": "DeepSeek",
      "key_configured": false,
      "source": "builtin",
      "models": ["deepseek-flash", "deepseek-v4-pro"]
    }
  ]
}
```

The list has one entry per provider: Anthropic, OpenAI, Google Gemini, OpenRouter, DeepSeek,
MiniMax and Atlas Cloud.

- With the provider's key in the server's environment, the server asks the provider's own
  model-list endpoint, on its fixed HTTPS host and without following redirects. `source` is
  `live`, and `models` puts ALP's suggestions that the provider still lists first, then the
  provider's other chat models. Embedding, image, audio, speech and moderation models, and
  models the cloud engine would not route to that provider, are left out. At most 1,000 models
  are kept, and at most 4 MiB of the answer is read. OpenRouter's list is public, so the server
  sends no key with it.
- Without a key, or when the provider can't be asked or lists nothing, `source` is `builtin`
  and `models` is ALP's own list. The server makes no request for a provider without a key.

Answers are cached per provider and key for 10 minutes; a failed request keeps the last good
list. `?refresh=true` asks the providers again once the cached list is 30 seconds old. The
response never contains a key.

### `POST /v1/models/load`

Loads a model into memory before the first message, so the first answer doesn't wait for it.
The web UI calls this when you choose a model.

```json
{ "model": "qwen3.5:9b" }
```

The server finds the engine that serves the model, the same way a chat request does:

- An Ollama engine loads the model on its own host and keeps it for 5 minutes. The response
  is `{"status": "loaded", "model": "qwen3.5:9b"}`.
- Any other engine, such as LiteLLM, NVIDIA NIM or LM Studio, and any model sent straight to a
  cloud provider, has nothing to load. The response is `{"status": "skipped", "model": "..."}`,
  and the server makes no network call.

Errors: `400` without a `model`, `422` for a body that is not such a JSON object, `502` when Ollama is unreachable, `504` when loading takes
longer than 120 seconds, and Ollama's own status (such as `404` for a model it doesn't have)
with its message in `detail`.

### `GET /health`

Health check endpoint that verifies the inference engine is responsive. The answer is reused
for 2 seconds, so frequent probes don't each contact the engine.

#### Response (Healthy)

HTTP 200:

```json
{"status": "ok"}
```

#### Response (Unhealthy)

HTTP 503:

```json
{"detail": "Engine unhealthy"}
```

### `GET /v1/sessions`

Lists the active chat sessions, newest activity first, at most `?limit=` of them (20 by
default). `GET /v1/sessions/{id}` returns one session with its `messages`, or `404`. Both read
the database in `[sessions] db_path`.

### `GET /v1/usage`

Returns the token usage of the current server session: local inference only, counted from
local telemetry (`[telemetry] enabled = true`). ALP counts tokens and never estimates prices.
`per_provider` estimates the energy and compute the same tokens would take on a few cloud
reference models.

#### Response

```json
{
  "total_calls": 12,
  "total_prompt_tokens": 9840,
  "total_completion_tokens": 2410,
  "total_tokens": 12250,
  "session_start_ts": 1796544000.0,
  "session_duration_hours": 0.75,
  "per_provider": [
    {
      "provider": "gpt-6.2-sol",
      "label": "GPT-6.2 Sol",
      "energy_wh": 0.653,
      "energy_joules": 2352.0,
      "flops": 4.9e15
    }
  ]
}
```

`per_provider` has one entry for each reference model: `gpt-6.2-sol`, `claude-fable-5-2` and
`gemini-3.1-pro-preview` (the example shows the first). FLOPs are `2 × parameters × tokens
evaluated`, where tokens evaluated leaves out prompt tokens served from the KV cache; energy is
derived from the same FLOPs. Without a telemetry database every count is `0`.

### `GET /dashboard`

Serves the built-in Usage Dashboard, an HTML page that shows the session's requests and token
counts, and the estimated energy and compute of the same tokens on cloud models. It refreshes
every 5 seconds from `GET /v1/usage`.

The optional query parameter `language` (`en`, `de`, `tr`, `es`, `fr` or `ar`) sets the language
of the page. Without it, the page uses the language chosen in the web UI at the same address,
then the first supported language of the `Accept-Language` header, then English.

### `POST /v1/speech/transcribe`

Upload an audio `file` as multipart form data. An optional text field named
`language` overrides the server's `[speech].language` setting. If both are
empty, the speech backend detects the language. Supported codes depend on
the configured backend. A recording over 25 MiB gets `413`, and a `file` that is not
an uploaded file gets `400`.

### `/v1/settings`

The settings the app changes on the server. Each change is written to `~/.alp/config.toml`
and applied without a restart.

| Request | What it does |
|---|---|
| `GET /v1/settings` | `{"values": {...}}`: the editable settings by their config key, such as `speech.voice_id`. |
| `PATCH /v1/settings` | Body `{"values": {"speech.voice_speed": 1.2}}`. Validates every value first and writes none when one is wrong: `422` with `{"detail": {"errors": {key: reason}}}`. Returns `values`, the keys that `changed`, and the keys in `restart_required`. |
| `GET /v1/settings/embeddings` | The embedding model, whether Ollama runs and has it, the models to choose from, how many knowledge passages it has embedded (`coverage`), and the re-embedding progress (`reindex`). |
| `POST /v1/settings/embeddings/reindex` | Re-embeds the passages another model embedded, in the background. `202`; `409` when it already runs or the model isn't downloaded; `503` when Ollama can't be reached. |
| `DELETE /v1/settings/embeddings/reindex` | Stops re-embedding. |
| `GET /v1/settings/speech` | The speech-to-text and text-to-speech engines, what each still needs (`missing`: `package`, `key` or empty), the Whisper models and the engines in use. |
| `POST /v1/settings/speech/reload` | Restarts dictation and spoken replies, for example after a speech key changed. |
| `GET /v1/settings/speech/voices?engine=kokoro` | The engine's voices with name, language and gender. Cartesia and ElevenLabs are asked with the saved key; their lists are cached for 10 minutes. |

Editable keys: `tools.storage.embedding_model`, `agent.context_from_memory`,
`tools.storage.context_top_k` (1–50), `tools.storage.context_min_score` (0–1),
`tools.storage.context_max_tokens` (128–32768), `speech.backend`, `speech.model`,
`speech.language`, `speech.tts_backend`, `speech.voice_id` and `speech.voice_speed` (0.5–2).

### `/v1/mcp` — external MCP servers

Manage the servers on the MCP Servers page and the managed agents' grants of them (see
[External MCP Servers](../user-guide/mcp-external-servers.md)). Errors are
`{"detail": {"code": ..., "message": ..., "field": ...}}`; secrets are never returned.

Changes that alter what an agent can run need an operator session in the `X-ALP-Operator`
header besides the API key (see [`/v1/operator/session`](#v1operatorsession-and-v1approvals)):
adding, editing, activating or deactivating, updating and deleting a catalog server, and
granting, changing or revoking an agent's servers. An edit reaches every agent the server is
granted to, so a `PUT` that rewrites the command or URL is as strong as a new grant. Two
connection tests need it too: a draft `stdio` server, because the test runs its command, and a
draft that names a saved server, because the test may use its saved secrets. Without
a session these answer `401`, and on a server that offers no operator sessions `403`;
nothing is changed. Reads, other connection tests, refreshes and the update check need only
the API key: they save no settings.

| Request | What it does | Needs an operator session |
|---|---|---|
| `GET /v1/mcp/policy` | The management mode (`local`, `restricted` or `off`), whether stdio servers are allowed, `allowed_hosts` and the supported auth methods. | No |
| `GET /v1/mcp/servers` | Managed servers, then the read-only servers from `config.toml`, each with transport, `active`, health (`status`) and the agents using it. | No |
| `POST /v1/mcp/servers` | Creates a server. Body: `{"transport": "stdio", "name", "command", "args", "cwd", "env": [{"name", "value"}]}` or `{"transport": "streamable_http", "name", "url", "auth": "none" \| "bearer", "token": {"action": "replace", "value"}}`, plus optional `include_tools`, `exclude_tools` and `active`. `201`; `409 name_taken`; `403` when the policy forbids it; `422` names the `field`. | Yes |
| `POST /v1/mcp/servers/test` | Tests unsaved values (`{"server": {...}, "server_id"?}`): `server/discover` and tool list, no tool call, nothing saved. | For a `stdio` draft and with a `server_id` |
| `PUT /v1/mcp/servers/{id}` | Replaces a server's settings (`{"server": {...}, "expected_revision"?}`). A token uses `keep`, `replace` or `clear`; an `env` entry without `value` keeps the saved value, and so does a URL query value sent back as `***`. `409 revision_conflict` when it changed meanwhile. | Yes |
| `PATCH /v1/mcp/servers/{id}` | Renames, activates or deactivates (`{"name"?, "active"?}`). | Yes |
| `DELETE /v1/mcp/servers/{id}` | Deletes the server, every agent's grant of it and every skill slot bound to it; each affected agent gets a new revision. Returns the `detached_agents`. | Yes |
| `POST /v1/mcp/servers/{id}/test` | Tests a saved server and records the result as its health. | No |
| `POST /v1/mcp/servers/{id}/refresh` | Reconnects and lists the tools again. | No |
| `POST /v1/mcp/updates/check` | Looks up the newest eligible release of every server that runs an npm or PyPI package; changes nothing (see [Package updates](../user-guide/mcp-external-servers.md#package-updates)). | No |
| `POST /v1/mcp/servers/{id}/update` | Pins a UI-managed server's package to a release: `{"version", "expected_revision"?}`. `400 not_a_package`, `409 revision_conflict` or `read_only`, `422 invalid_version`. | Yes |
| `GET /v1/managed-agents/{id}/mcp-servers` | The agent's grants of managed servers (`attachments`, with their tools and `effective_state`), the managed servers it isn't granted (`available_servers`), the `config.toml` servers with the agent's `grant` of each or `null` (`config_servers`), its `revision`, whether it is archived, whether its type uses tools, and whether its config sets `mcp_tools = false` (`mcp_opt_out`). | No |
| `POST /v1/managed-agents/{id}/mcp-servers` | Creates a server and grants it to this agent in one step (`{"server": {...}, "active"?, "tools"?}`). | Yes |
| `PUT /v1/managed-agents/{id}/mcp-servers/{server_id}` | Grants (`201`) or updates the grant (`200`): `{"active"?, "tools"?: {"mode": "all" \| "selected", "names": [...]}}`. Without `tools`, a new grant gives every tool the server's filters permit. `409 agent_archived` for archived agents. | Yes |
| `DELETE /v1/managed-agents/{id}/mcp-servers/{server_id}` | Revokes this agent's grant; its next call of the server's tools fails. `404 attachment_not_found` when it has none. | Yes |
| `PUT /v1/managed-agents/{id}/mcp-servers/config/{server_name}` | Grants a `[tools.mcp] servers` entry by name, or updates the grant (same body). Returns the agent's view as `GET` does. | Yes |
| `DELETE /v1/managed-agents/{id}/mcp-servers/config/{server_name}` | Revokes the grant of a `config.toml` server. | Yes |

### `/v1/managed-agents` — managed agents and their grants

A managed agent uses only the skills, MCP servers and connectors it is granted (see
[Grants](../user-guide/agents.md#grants-what-a-managed-agent-may-use)). Creating, editing,
granting and archiving go through one service, the same one the CLI and the operator's
control tools use. Each change is planned first and applies in one transaction; every
change gives the agent a new `revision`. Errors are `{"detail": {"code", "message", ...}}`:
`404` for a missing agent, server, connector, skill or grant, `409` for `revision_conflict`,
`agent_archived`, `agent_running` and `connector_not_connected`, and `422` for an invalid request.

Creating, editing, granting, archiving and connecting or disconnecting a messaging channel
change what an agent can reach, so besides the API key they need an operator session in the
`X-ALP-Operator` header (see
[`/v1/operator/session`](#v1operatorsession-and-v1approvals)). Without one they answer
`401`, and on a server that offers no operator sessions `403`; nothing is changed. The
agent's revision log names the operator (`operator:<id>`). A `dry_run` needs only the API
key: it writes nothing and returns the plan, which the reads show too. Reads, runs,
messages, tasks, pause, resume and recover need only the API key.

`POST /v1/managed-agents/{id}/pause` and `/resume` answer `{"status", "pause_pending"}`. During a
run the status stays `running`, and `pause_pending` says that the agent pauses when the run ends;
`resume` takes that back. `/recover` answers `409 agent_running` while the agent runs.

| Request | What it does | Needs an operator session |
|---|---|---|
| `GET /v1/managed-agents` | The agents that are not archived. | No |
| `POST /v1/managed-agents` | Creates an agent: `{"name", "agent_type"?, "config"?, "template_id"?, "grants"?, "dry_run"?}`. Returns the agent and its `plan`; with `dry_run`, only the `plan`. `POST /v1/templates/{id}/instantiate` does the same from a template. | Yes, except a `dry_run` |
| `GET /v1/managed-agents/{id}` | One agent, with its `revision`. | No |
| `GET /v1/managed-agents/{id}/access` | The agent, its `grants`, its `revisions` (who changed what, when) and whether each assigned skill is ready. | No |
| `PATCH /v1/managed-agents/{id}` | Edits `name`, `agent_type`, `config` and `grants` together: `{..., "expected_revision"?, "dry_run"?}`. `config` is a merge: named fields change, `null` clears a field that can be cleared, others are kept, and an unknown field is refused with `422 unknown_config_field`. | Yes, except a `dry_run` |
| `POST /v1/managed-agents/{id}/grants` | Grants, updates or revokes several things at once: `{"grants": {...}, "expected_revision"?, "dry_run"?}`. Returns the `agent`, its `grants` and the `plan`. | Yes, except a `dry_run` |
| `DELETE /v1/managed-agents/{id}` | Archives the agent (`?expected_revision=&dry_run=`): its schedule stops and its grants stop giving access. An archived agent can't be changed. | Yes, except a `dry_run` |
| `GET /v1/managed-agents/access/ungranted` | The live agents with no grant at all. | No |
| `GET /v1/managed-agents/{id}/channels` | The agent's messaging channel bindings. Secrets are left out of `config`; `secrets_set` names the saved ones. | No |
| `POST /v1/managed-agents/{id}/channels` | Connects a messaging channel (Slack, iMessage, SendBlue and so on) to the agent: `{"channel_type", "config"?, "routing_mode"?}`. Messages on that channel reach the agent, and its replies go out there. For SendBlue, leaving out `api_secret_key` connects the saved binding again. | Yes |
| `DELETE /v1/managed-agents/{id}/channels/{binding_id}` | Disconnects the channel. | Yes |

`grants` holds up to four lists, each entry with an `id`:

```json
{
  "grants": {
    "connectors": [{"id": "notion"}, {"id": "gmail_imap", "tools": ["gmail_imap_search"], "search": false}],
    "mcp": [{"id": "<server id>", "tools": null}],
    "config_mcp": [{"id": "<[tools.mcp] server name>"}],
    "skills": [{"id": "<skill id>", "slots": {"docs": "<server id>"}}]
  },
  "expected_revision": 3
}
```

`"tools": null` grants every tool the service permits, a list grants exactly those and `[]`
none; leaving `tools` out keeps an existing grant's choice and gives a new one every tool.
`"active": false` keeps a grant but turns it off, and `"remove": true` revokes it. A
connector must be connected before it is granted. In a skill's `slots`, a value
`config:<name>` names a `[tools.mcp]` server and `null` unbinds the slot.

The `plan` lists the settings and grant changes, a before and after `diff`, `warnings`
and the `expected_revision` it was prepared against. Send that revision back to apply
exactly what was reviewed: if the agent changed in between, the request fails with `409
revision_conflict` and changes nothing. Without `expected_revision`, the change applies to
the agent as it is.

`POST /v1/managed-agents/{id}/messages` with `"stream": true` streams the agent's answer
with `tool_call_start`, `tool_call_end` and, with an operator session, the approval events
([Managed Agent Streaming](../user-guide/agents.md#managed-agent-streaming)).

### `/v1/tools` — tools and their keys

Some tools need a key, such as a web search provider's (`TAVILY_API_KEY`). In the browser
the key is saved by the local server in `credentials.toml`; the desktop app keeps it in the
system keychain instead. A saved key changes what every agent's tool can reach and on whose
account, so saving and removing one need an operator session besides the API key, like the
changes to a managed agent. Without one they answer `401`, and on a server that offers no
operator sessions `403`. Responses never contain a key.

| Request | What it does | Needs an operator session |
|---|---|---|
| `GET /v1/tools` | Every tool with its category, whether it needs keys (`credential_keys`) and whether they are set (`configured`). | No |
| `GET /v1/tools/{tool}/credentials/status` | Whether each of the tool's keys is set: `{"TAVILY_API_KEY": true, ...}`. | No |
| `POST /v1/tools/{tool}/credentials` | Saves keys: `{"TAVILY_API_KEY": "..."}`. Every key must be one of the tool's and a non-empty string, or nothing is saved (`400`). | Yes |
| `DELETE /v1/tools/{tool}/credentials/{key}` | Removes one key. | Yes |

### `/v1/teams` — teams of managed agents

A team is a lead agent that hands tasks to member agents. Changes are planned and applied
like an agent's (`dry_run`, `expected_revision`, `409 revision_conflict`), and like an
agent's they need an operator session besides the API key: creating, importing, editing,
pausing, resuming and archiving answer `401` without one, `403` on a server that offers no
operator sessions. Reads, dry runs (an import is a dry run unless it sends
`"dry_run": false`) and runs need only the API key. See
[Teams](../user-guide/teams.md#http-api) for every route and the stream events.

| Request | What it does | Needs an operator session |
|---|---|---|
| `GET /v1/teams` | List teams. | No |
| `POST /v1/teams` | Create a team. | Yes, except a `dry_run` |
| `GET /v1/teams/{id}` | Read a team. | No |
| `PATCH`, `DELETE /v1/teams/{id}` | Change or archive a team. | Yes, except a `dry_run` |
| `POST /v1/teams/{id}/status` | Set `active`, `paused` or `archived`. | Yes, except a `dry_run` |
| `GET /v1/teams/{id}/export`, `GET /v1/teams/templates` | Templates. | No |
| `POST /v1/teams/import` | Preview or import a template. | Yes, with `"dry_run": false` |
| `POST /v1/teams/{id}/runs` | Start a run; `"stream": true` streams it, `idempotency_key` (or the `Idempotency-Key` header) starts it at most once. | No (approvals in a streamed run need one) |
| `GET /v1/teams/{id}/runs`, `GET /v1/teams/runs/{run_id}` | Runs, and one run with its delegation tree. | No |
| `POST /v1/teams/runs/{run_id}/cancel` | Cancels a running run. | No |

With `[teams] enabled = false` every route answers `404`.

### `/v1/operator/session` and `/v1/approvals`

An API key doesn't let a client approve guarded tool calls, or change skills, managed agents
or teams; an operator session does. See
[Approvals](../user-guide/approvals.md#the-operator-session) for the whole flow.

| Request | What it does |
|---|---|
| `GET /v1/operator/session` | `available`, `local`, `control_tools`, and whether this request carries a session (`active`). |
| `POST /v1/operator/session` | Exchanges the operator credential (`{"token": "..."}`) for a session, sent afterwards in the `X-ALP-Operator` header. `401` for a wrong credential, `403` when the server offers no sessions. |
| `DELETE /v1/operator/session` | Ends the request's session. |
| `GET /v1/approvals/pending` | Pending requests: queued proactive actions, and the run requests of the session's operator. |
| `GET /v1/approvals/{id}` | One request. |
| `GET /v1/approvals/runs/{run_id}` | Every request of a run and the runs it started. Needs an operator session. |
| `POST /v1/approvals/{id}/approve` | Approves a pending request. A run's request needs the session of the operator who started the run (`401` without one, `403` for another). |
| `POST /v1/approvals/{id}/deny` | Denies a pending request, with the same rule. |

Deciding a request that is no longer pending answers `409`.

### `GET /v1/channels`

List registered channel backends and their connection status.

#### Response

```json
{
  "channels": ["slack", "discord", "telegram"]
}
```

### `POST /v1/channels/send`

Send a message to a specific channel.

#### Request Body

```json
{
  "channel": "C012AB3CD",
  "content": "Hello from ALP!",
  "conversation_id": ""
}
```

`channel` is the destination on the connected platform, such as a Slack channel ID or a Telegram
chat ID. When several channels are connected, put the channel's name before it:
`telegram:123456789`. `conversation_id` is optional: the message or thread to answer.
`400` names what is missing, a malformed body gets `422`, and `502` means that the platform
did not take the message.

#### Response

```json
{
  "status": "sent",
  "channel": "C012AB3CD"
}
```

### `GET /v1/channels/status`

Show connection status for all configured channels.

#### Response

```json
{
  "channels": {
    "slack": "connected",
    "discord": "connected",
    "telegram": "disconnected"
  }
}
```

!!! note "Channel endpoints"
    Channel endpoints require `[channel] enabled = true` in your config and platform-specific credentials configured in `[channel.<platform>]` sub-sections. When not configured, `GET /v1/channels` returns an empty list and other channel endpoints return 503.

### WebSocket endpoints

- `WS /v1/chat/stream` streams interactive chat messages. Send
  `{"message": "...", "model"?: "..."}` as JSON text; the server answers with `chunk` frames,
  then a `done` frame with the whole text. A request it can't use gets an `error` frame and
  the socket stays open.
- `WS /v1/agents/events` streams agent lifecycle events and accepts an optional
  `agent_id` query parameter as a filter. A client that reads too slowly loses the oldest
  events; `{"type": "events_dropped", "timestamp": …, "data": {"count": n}}` then comes
  before the next one.

When `ALP_API_KEY` or `[server.auth].api_key` is configured,
programmatic WebSocket clients should send the same
`Authorization: Bearer <key>` header used by HTTP requests. Browsers cannot set
that header on a WebSocket handshake, so browser clients must offer exactly
these two subprotocol values:

1. `alp.auth.v1`
2. `alp.key.b64url.<encoded-key>`, where `<encoded-key>` is the unpadded
   base64url encoding of the API key's UTF-8 bytes

The server selects `alp.auth.v1` in its handshake response. The built-in
frontend handles this encoding automatically. Base64url is only a transport
encoding, not encryption; use `wss://` for remote connections and treat the
`Sec-WebSocket-Protocol` request header as credential-bearing.

The server does not accept the key as a URL query parameter, because request
URLs commonly appear in access logs and browser history.

### Keyless local mode

Without an API key the server binds to loopback only; `alp serve` refuses
any other host, including an empty one, which binds every interface. In
this mode the server also refuses browser requests that could come from
another website:

- a `Host` header that is not `localhost`, a `*.localhost` name or a loopback
  IP answers `400 Invalid Host header`. This blocks DNS rebinding. Routes
  under `/webhooks/` are exempt, because tunnels forward the public host name
  and each channel verifies its own signature. A valid signature proves only
  that the platform delivered the message, so each webhook then answers only
  the senders in that channel's `allowed_senders`
  ([configuration](../getting-started/configuration.md#who-a-channel-answers-allowed_senders)).
- an `Origin` header that is neither local (`localhost`, `*.localhost`,
  loopback IPs, `tauri://localhost`) nor one of `[server].cors_origins` /
  `ALP_CORS_ORIGINS` answers `403 Origin not allowed`, and a WebSocket
  handshake from such an origin is closed with code 1008.

Clients that send no `Origin` header, such as `curl` and the SDKs, are not
affected. To reach the server under any other name, configure an API key.

### OAuth connector sign-in

`POST /v1/connectors/{id}/oauth/start` returns `{"auth_url": ...}`, the
provider's consent URL. The URL carries a single-use `state` that expires
after 10 minutes and records which connector started the sign-in. The provider
then redirects the browser to its callback,
`GET /v1/connectors/oauth/{provider}/callback`, where `{provider}` is `google`,
`microsoft`, `spotify` or `strava`. Every Google connector shares the `google`
callback, so one redirect URI serves them all, and `GET /v1/connectors/{id}`
reports it as `oauth_setup.redirect_uri`. Because a browser redirect cannot
send the API key, this is the only `/v1` route open without one; it accepts
only a `state` that the server issued for that provider and has not used.

## Streaming via SSE

When `"stream": true` is set in the request, the server returns a `text/event-stream` response using Server-Sent Events (SSE). The response follows the same format as the OpenAI streaming API.

Each event is a `data:` line containing a JSON chunk, followed by a blank line:

```
data: {"id":"chatcmpl-abc123","object":"chat.completion.chunk","created":1740100800,"model":"qwen3.5:9b","choices":[{"index":0,"delta":{"role":"assistant"},"finish_reason":null}]}

data: {"id":"chatcmpl-abc123","object":"chat.completion.chunk","created":1740100800,"model":"qwen3.5:9b","choices":[{"index":0,"delta":{"content":"The"},"finish_reason":null}]}

data: {"id":"chatcmpl-abc123","object":"chat.completion.chunk","created":1740100800,"model":"qwen3.5:9b","choices":[{"index":0,"delta":{"content":" capital"},"finish_reason":null}]}

...

data: {"id":"chatcmpl-abc123","object":"chat.completion.chunk","created":1740100800,"model":"qwen3.5:9b","choices":[{"index":0,"delta":{},"finish_reason":"stop"}]}

data: [DONE]
```

The stream follows this sequence:

1. **Role chunk** -- first chunk contains `"delta": {"role": "assistant"}` with no content.
2. **Content chunks** -- subsequent chunks each contain a `"delta": {"content": "..."}` with one or more tokens.
3. **Finish chunk** -- a chunk with an empty `delta` and the `finish_reason`, such as `"stop"` or `"length"`.
4. **Done signal** -- the literal string `data: [DONE]` indicates the stream is complete.

Response headers include `Cache-Control: no-cache` and `Connection: keep-alive` for proper SSE behavior.

## Client Examples

=== "curl"

    **Non-streaming request:**

    ```bash
    curl http://localhost:8000/v1/chat/completions \
      -H "Content-Type: application/json" \
      -d '{
        "model": "qwen3.5:9b",
        "messages": [
          {"role": "user", "content": "Explain quantum computing in one paragraph."}
        ],
        "temperature": 0.7,
        "max_tokens": 256
      }'
    ```

    **Streaming request:**

    ```bash
    curl http://localhost:8000/v1/chat/completions \
      -H "Content-Type: application/json" \
      -N \
      -d '{
        "model": "qwen3.5:9b",
        "messages": [
          {"role": "user", "content": "Write a haiku about programming."}
        ],
        "stream": true
      }'
    ```

    **List models:**

    ```bash
    curl http://localhost:8000/v1/models
    ```

    **Health check:**

    ```bash
    curl http://localhost:8000/health
    ```

=== "Python (openai)"

    The OpenAI Python library works as a drop-in client by pointing `base_url` at the local server:

    ```python
    from openai import OpenAI

    client = OpenAI(
        base_url="http://localhost:8000/v1",
        api_key="not-needed",  # Required by the library but not validated
    )

    # Non-streaming
    response = client.chat.completions.create(
        model="qwen3.5:9b",
        messages=[
            {"role": "user", "content": "What is the capital of France?"}
        ],
        temperature=0.7,
        max_tokens=256,
    )
    print(response.choices[0].message.content)

    # Streaming
    stream = client.chat.completions.create(
        model="qwen3.5:9b",
        messages=[
            {"role": "user", "content": "Write a short poem about AI."}
        ],
        stream=True,
    )
    for chunk in stream:
        if chunk.choices[0].delta.content:
            print(chunk.choices[0].delta.content, end="", flush=True)
    print()

    # List models
    models = client.models.list()
    for model in models.data:
        print(model.id)
    ```

=== "Python (httpx)"

    Using `httpx` for direct HTTP requests:

    ```python
    import httpx
    import json

    BASE_URL = "http://localhost:8000"

    # Non-streaming request
    response = httpx.post(
        f"{BASE_URL}/v1/chat/completions",
        json={
            "model": "qwen3.5:9b",
            "messages": [
                {"role": "user", "content": "What is the capital of France?"}
            ],
            "temperature": 0.7,
            "max_tokens": 256,
        },
    )
    data = response.json()
    print(data["choices"][0]["message"]["content"])

    # Streaming request
    with httpx.stream(
        "POST",
        f"{BASE_URL}/v1/chat/completions",
        json={
            "model": "qwen3.5:9b",
            "messages": [
                {"role": "user", "content": "Write a haiku about code."}
            ],
            "stream": True,
        },
    ) as response:
        for line in response.iter_lines():
            if line.startswith("data: ") and line != "data: [DONE]":
                chunk = json.loads(line[6:])
                content = chunk["choices"][0]["delta"].get("content", "")
                if content:
                    print(content, end="", flush=True)
    print()

    # List models
    response = httpx.get(f"{BASE_URL}/v1/models")
    for model in response.json()["data"]:
        print(model["id"])

    # Health check
    response = httpx.get(f"{BASE_URL}/health")
    print(response.json())
    ```

## Configuration via `config.toml`

The `[server]` section of `~/.alp/config.toml` controls default server behavior:

```toml
[server]
host = "0.0.0.0"
port = 8000
agent = "orchestrator"
model = ""
```

| Key       | Type      | Default         | Description                                                                |
|-----------|-----------|-----------------|----------------------------------------------------------------------------|
| `host`    | `string`  | `"0.0.0.0"`    | Network address to bind to. Use `"127.0.0.1"` for localhost-only access.   |
| `port`    | `integer` | `8000`          | Port number.                                                               |
| `agent`   | `string`  | `"orchestrator"`| Default agent for non-streaming requests. Set to `""` for direct engine mode. |
| `model`   | `string`  | `""`            | Default model name. When empty, falls back to `[intelligence] default_model` or the first model discovered on the engine. |

CLI flags override config file values. For example, `alp serve --port 9000` overrides the `port` setting in the config file.

The server also reads from other config sections at startup:

- **`[engine]`** -- determines which inference backend to connect to and its host URL.
- **`[intelligence]`** -- provides the fallback `default_model` when no model is specified.
- **`[agent]`** -- supplies `max_turns` for multi-turn agents like `orchestrator`.

## Running Behind a Reverse Proxy

For production deployments, run ALP behind a reverse proxy like Nginx or Caddy for TLS termination, rate limiting, and authentication.

### Nginx

```nginx
map $http_upgrade $connection_upgrade {
    default upgrade;
    '' close;
}

server {
    listen 443 ssl;
    server_name alp.example.com;

    ssl_certificate /etc/ssl/certs/alp.pem;
    ssl_certificate_key /etc/ssl/private/alp.key;

    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;

        # WebSocket upgrade support
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection $connection_upgrade;

        # SSE streaming support
        proxy_buffering off;
        proxy_cache off;
        proxy_read_timeout 300s;
    }
}
```

!!! important "Disable buffering for SSE"
    The `proxy_buffering off` directive is critical for streaming responses. Without it, Nginx buffers the SSE chunks and delivers them in batches, defeating the purpose of streaming.

### Caddy

```
alp.example.com {
    reverse_proxy 127.0.0.1:8000 {
        flush_interval -1
    }
}
```

The `flush_interval -1` setting disables response buffering, which is required for SSE streaming.

### Bind to Localhost

When running behind a reverse proxy, bind the server to `127.0.0.1` so it only accepts connections from the proxy:

```bash
alp serve --host 127.0.0.1 --port 8000
```

Or in `config.toml`:

```toml
[server]
host = "127.0.0.1"
port = 8000
```

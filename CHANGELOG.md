# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- **Claude Opus 5.6 and Claude Sonnet 5.6** are in the model list, the cloud setup and the
  OpenRouter picks. Anthropic keeps Opus 5.6 requests for 30 days, unless your organization
  is approved for zero retention.
- **Agents have a `stop` setting**: up to 16 texts that end an answer, next to the other
  sampler settings.
- **`alp mcp serve` runs ALP as an MCP server** for other MCP clients (Claude Code, Codex
  CLI and others), over stdio (the default) or loopback-only Streamable HTTP
  (`--transport streamable-http`, `http://127.0.0.1:8765/mcp`). It serves `calculator`
  and `think` by default; `--tool NAME` adds other built-in read-only tools that need no
  approval, and over HTTP no capability either. Every call goes through ALP's rate limit,
  capability policy, taint and approval checks. See
  [Use ALP from another MCP client](docs/user-guide/mcp-server.md).
- **`server.json`**, an MCP registry descriptor for ALP (`io.github.devsolux/alp`), with
  the same identity ALP reports in every MCP message. `make versions` checks its version.
  It is not published to a registry.
- **The app speaks Spanish (Spain).** The languages are now English, German, Turkish, Spanish,
  French and Arabic. See
  [Using the app](docs/user-guide/app.md#language-appearance-and-accessibility).
- **More of ALP follows the app language:** the desktop app's menus, tray and quick chat window,
  the built-in agent templates and skill descriptions, and status and error messages. The
  microphone request follows the languages of macOS. The usage dashboard at `/dashboard` and the
  page at the end of a connector sign-in are translated too. `GET /dashboard` takes `language` and
  `Accept-Language`.

### Changed

- **The app has a new look**, in the browser and on the desktop. Every page has the same toolbar
  with its title and actions, the sidebar and the system panel float as rounded panels, buttons
  are capsules, menus look like macOS pop-up buttons, and connectors and skills are compact
  lists. See [Using the app](docs/user-guide/app.md).
  - The model is now in the composer instead of the top of the sidebar. ⌘K still opens the picker.
  - A new chat has the composer in the middle, with suggestions that start a request for you.
  - The sidebar scrolls as one, and its **Workspace** sections fold away, so a small window shows
    more than one chat. It marks only the page or the chat you are looking at.
  - The system panel starts closed. ALP remembers whether you open it.
  - Page names match the sidebar: **Dashboard** (was System Overview), **Connectors** and **MCP
    Servers**.
  - Notes about signing in as the operator no longer look like warnings.
- **Automatic follows a language change right away**, without a restart, and Settings names the
  language in use. A language you chose yourself still wins.
- **French addresses you with `vous`.**
- **Breaking: the desktop app has new files.** Each system and processor has its own native build,
  named `ALP-<version>-<system>-<processor>`: `.dmg` and `.app.tar.gz` for macOS, `.exe` for
  Windows, `.AppImage` for Linux, now also for aarch64. The universal Mac app, the `.msi`, `.deb`
  and `.rpm` packages and the downloads without a version in their name are gone. **Upgrade:** take
  the file for your system from the
  [latest release](https://github.com/devsolux/alp/releases/latest). Remove a `.deb` or `.rpm`
  package with your package manager first, and uninstall the Windows app first if it was installed
  with the `.msi` or for all users.
- **Breaking: SoluxHub installs and updates the desktop app on macOS, Linux and Windows.** The app
  has no updater of its own. Without SoluxHub, download the new version and install it over the
  old one.
- **Breaking: a `vX.Y.Z` tag publishes everything in one release**, or nothing. `desktop-v*` tags
  start nothing any more, and there are no more pre-releases such as `desktop-edge`. **Upgrade:** in
  a script that verifies downloads with cosign, expect the identity
  `https://github.com/devsolux/alp/.github/workflows/release.yml@refs/tags/vX.Y.Z`.
- **Every file of a release has a Sigstore bundle**, also one that Apple or Microsoft signed, and
  so has the new `SHA256SUMS`.
- **The Windows installer needs no administrator rights.** It installs for your user account, into
  `%LOCALAPPDATA%\ALP`.
- **The AppImage needs no `libfuse2`** and contains the libraries it used to expect from the
  system. It still needs glibc 2.39 or newer.
- **Breaking for contributors: checks no longer run for a push.** The pre-commit hook formats, lints
  and looks for secrets in seconds; the full set runs once, with `make release-check`, before a
  release. `make ci` now includes the desktop crate, Python 3.14, the installer matrix and all
  container images. `make check`, `make ci-full`, `make dev-tag`, `make docker-validate`,
  `make github-secrets-check`, `make github-release` and `./dev.sh all` are gone. **Upgrade:** remove
  the old hook with `uv run --extra dev pre-commit uninstall --hook-type pre-push`. See
  [Local Workflow](docs/development/workflow.md) and [Releases](docs/development/release.md).
- **New setups with an Anthropic or OpenRouter key start with Claude Sonnet 5.6** instead of
  5.5, at the same price. Configurations that name a model keep it.
- **A prompt blocked by `[security] mode = "block"` answers 400** with the reason, also for
  streamed chats, instead of a 500. **Upgrade:** handle 400 in API clients.
- **`finish_reason` in API answers is the engine's own.** `length` and `content_filter` now
  reach the client, also when streaming. **Upgrade:** clients that wait for `stop` must
  accept the other values too.
- **`/v1/chat/completions` accepts `top_p`, `top_k`, `min_p`, `repetition_penalty`,
  `frequency_penalty`, `presence_penalty` and `stop`.** Options the request leaves out come
  from `[intelligence]`, where they are set. Streamed answers use them too.
- **`top_p`, `top_k`, `repetition_penalty` and `stop_sequences` in `[intelligence]` take
  effect** in `alp ask`, `alp chat`, `alp serve` and the Python SDK. They were documented
  but never sent. Each provider gets the ones it supports. A managed agent has its own
  settings. **Upgrade:** check these keys in your `config.toml`, because values that did
  nothing before now change the answers.
- **Managed-agent settings now apply to every run.** **Upgrade:** check `max_tokens`,
  `temperature`, `max_turns` and the strategies of existing agents, which scheduled runs
  ignored until now.
- **Up to four scheduled agents run at the same time**, so a slow one no longer holds up the
  others. One agent still runs once at a time. **Upgrade:** Python code can pass
  `AgentScheduler(max_concurrent_ticks=1)` for the old behaviour.
- **A delegated task cannot raise the agent's `max_tokens`.** The lower of the two limits
  applies.
- **Tool steps in managed-agent traces use `arguments` instead of `args`**, and their output
  has `success`. **Upgrade:** adjust scripts that read `args`.
- **An interrupted agent run is reported with `error_type` `interrupted`.**
- **Breaking: `DeepResearchAgent` has no `system_prompt` argument.** It was ignored.
  **Upgrade:** pass the prompt as a system message in the context.
- **Breaking: `ResearchAgent` has no `num_ctx` argument.** **Upgrade:** set `ALP_NUM_CTX`
  for Ollama; the default is still 16384.
- **A `TypeError` in an agent's constructor is raised** instead of being hidden by a second
  attempt with fewer settings. **Upgrade:** fix the constructor of a custom agent that
  relied on it.
- **`top_p`, `top_k` and `repetition_penalty` in `[intelligence]` are unset by default**
  instead of 0.9, 40 and 1.0. ALP sends them only when you set them; otherwise the model's
  own defaults apply. Python code that reads them gets `None`.
- **`[sandbox] enabled = true` logs a warning at start.** The setting never isolated tools.
  **Upgrade:** use `code_interpreter_docker` or `docker_shell_exec` for isolated code.
- **`log` in the calculator is base 10**, also in the Python fallback. **Upgrade:** use `ln`
  for the natural logarithm.
- **A port in the host of `alp_rust.Engine("llamacpp_native", host=...)` is now used.** It
  was always replaced by 8080, which is now only the default. **Upgrade:** correct the port
  in the host if your server really listens on 8080.
- **Breaking: `A2AClient` raises `A2AError`** when the remote agent answers with an error or
  without a task, and a task's `state` is a `TaskState`. `A2AAgentTool` succeeds only for a
  completed task; for any other it names the state and the task ID. **Upgrade:** catch
  `A2AError` around `send_task`, `get_task` and `cancel_task`.
- **Breaking: a skill step fails instead of running with missing input.** This applies to a
  placeholder outside quotes that has no value, to a sub-skill whose arguments are not a
  JSON object, and to a sub-skill that has only instructions. **Upgrade:** give the
  placeholder a value, and give a sub-skill steps of its own.
- **Breaking: the `unit_convert` tool template converts for real.** It handles length, mass
  and temperature, and needs `value`, `from_unit` and `to_unit`. **Upgrade:** pass all
  three; units of different kinds fail.
- **Breaking: an interrupted scheduled run is not repeated.** If the scheduler stops or
  crashes during a run, a recurring task goes on with its next run and a `once` task ends as
  `failed`. A `once` task whose run fails also ends as `failed` instead of `completed`.
  **Upgrade:** find these with `alp scheduler list --status failed` and run one again with
  `alp scheduler resume ID`.
- **Breaking: `TaskScheduler.start()` needs a system.** Without one it raises `RuntimeError`
  instead of doing a dry run. **Upgrade:** use
  `SystemBuilder().scheduler(True).build().scheduler`, or call `set_system()` first.
- **Breaking: `WorkflowEngine` applies edge conditions and the node timeout.** A node runs
  only if an edge to it is taken, and skipped nodes are listed in `metadata["skipped"]`. A
  node that takes longer than `default_node_timeout` (300 seconds) fails the workflow.
  Condition nodes output only true or false. **Upgrade:** check the `condition` of your
  edges, and pass a larger `default_node_timeout` for slow nodes.
- **`alp scheduler start` uses `[scheduler] poll_interval`.** `--poll-interval` overrides
  it.
- **`alp agents start` and `alp agents stop` now control the agent's schedule.** A running
  `alp serve` or `alp agents daemon` follows them at once, and `stop` lasts until you start
  the agent again. `start` fails for an agent without a cron or interval schedule. `alp
  agents learning --run`, which never ran anything, now fails and names `alp optimize
  skills`.
- **Commands that fail now exit with a non-zero status.** This covers unknown agents in `alp
  agents`, unknown names in `alp tool inspect`, `alp registry show` and `alp vault get`,
  `alp workflow run`, `alp channel` without a channel type, a failed `alp channel send`,
  `alp config show` with a missing or malformed file, `alp scheduler pause`, `resume`,
  `cancel` and `run-task`, all `alp operators` commands, `alp compose status`, and
  evaluation suites where every run failed. **Upgrade:** check scripts that relied on these
  commands returning 0.
- **`memory_manage` and `user_profile_manage` match whole entries.** Part of an entry
  changes nothing and lists the entries that contain it. **Upgrade:** pass the whole entry
  as `read` shows it.
- **`apply_patch` is stricter and deletes files.** A patch to `/dev/null` removes the file
  and keeps a `.bak` (it left an empty file). Hunks whose `@@` counts are wrong, and renames
  or mode changes, are refused. **Upgrade:** leave out `path` for a patch with several
  files; the result then lists them under `files` in the metadata.
- **`http_request` results start with the status line**, such as `HTTP 404 Not Found`,
  followed by the body, or by the headers for HEAD. `timeout` covers the whole request and
  is at most 300 seconds. **Upgrade:** code that reads the result text must skip the status
  line and the blank line after it.
- **`image_generate` saves a PNG file and returns its path instead of a URL.** Without
  `output_path`, the file goes to the first allowed directory or a temporary one. Sizes are
  `1024x1024`, `1536x1024` and `1024x1536`. **Upgrade:** replace `256x256` and `512x512`,
  and read `path` instead of `url` from the metadata.
- **`memory_index` reports an error when a path has no indexable text** instead of "Indexed
  0 chunks".
- **`alp_rust.SchedulerStore.create_task` rejects a schedule that can never run.** An
  invalid cron expression, an interval that is not a positive number, or a `once` value that
  is not a Unix timestamp raises `ValueError`. **Upgrade:** catch `ValueError`, then delete
  and re-create stored tasks that have no `next_run`.
- **`alp_rust.FlopsEstimator` matches the Python functions.** `compute_mfu` returns a
  percentage instead of a ratio, the Apple `afm-3` models are known, and `claude-opus` is
  not. **Upgrade:** remove your own `* 100`.
- **Cloud models are recognised by the start of their name.** Names with `:` or `/` belong
  to a cloud provider's own API only with a routing prefix (`openrouter/`, `atlascloud/`,
  `codex/`). **Upgrade:** use the provider's own model ID, for example `deepseek-v4-pro`
  instead of `deepseek-ai/…`, or add the prefix.
- **`finish_reason` has the same values for every engine:** `stop`, `length`, `tool_calls`,
  `content_filter` or `error`. **Upgrade:** code that checks for Anthropic's `end_turn`,
  `max_tokens` or `tool_use` must check for `stop`, `length` or `tool_calls`.
- **The project is now licensed under the MIT License.** `LICENSE`, the Python, Rust, npm
  and Tauri package metadata, and the documentation now identify MIT, and the desktop
  bundle includes the root license file. **Upgrade:** replace any copy of the previous
  Apache-2.0 license notice with the MIT text; no code changes are required.
- **Breaking: ALP speaks only MCP 2026-07-28, as a client and as a server.** ALP no longer
  negotiates 2025-11-25, 2025-06-18, 2025-03-26 or 2024-11-05: there is no `initialize`
  handshake, no `ping`, no MCP session and no list-changed notice. Every request carries
  the revision and ALP's identity in `_meta`, and ALP calls `server/discover` first.
  **Upgrade:** update every external MCP server you use (MCP Server page, `alp add`,
  `[tools.mcp] servers`) to a release that supports 2026-07-28, then choose **Test
  connection** or run `alp add NAME --test`. A server that does not support it shows
  *unsupported_protocol*; ALP does not fall back. The Google connectors use Google's
  hosted MCP servers and need them to support 2026-07-28 too.
- **External servers' tool lists refresh from their `ttlMs` hint** (between 5 seconds and
  5 minutes) instead of `notifications/tools/list_changed`. ALP no longer opens an HTTP
  `GET` listening stream or sends `DELETE` to end a session.
- **External servers' tools are checked more strictly.** A tool whose input or output
  schema names an unknown dialect, points to an external `$ref` or declares an invalid
  `x-mcp-header` is skipped; a result that does not match a declared output schema, an
  `input_required` result or a malformed result fails the call. Arguments declared with
  `x-mcp-header` are sent as `Mcp-Param-*` headers over HTTP.
- **Breaking (Python API):** `MCPClient.initialize()` is now `MCPClient.discover()`, and
  `alp.mcp.client.HANDSHAKE_TIMEOUT` is `DISCOVERY_TIMEOUT`. `MCPServer` takes its tools
  explicitly (`MCPServer(tools, binding=..., ...)`); pick them with
  `alp.mcp.server.select_tools` and build the catalog with
  `alp.tools.catalog.builtin_tools()`. The unused `ALPSystem.mcp_server` field is gone.
  **Upgrade:** rename the calls; replace `MCPServer().get_tools()` with
  `alp.tools.catalog.builtin_tools()`.
- **A tool that raises now reports `status: "error"`** in its `ToolResult` metadata, so
  callers can tell an internal failure from ALP's own refusals.
- **Breaking (`alp_rust`): `alp_rust.McpServer` speaks only MCP 2026-07-28**, like the
  Python server. It used to answer `initialize` with 2025-11-25. It now serves
  `server/discover`, `tools/list` and `tools/call`, and only for requests whose `_meta`
  carries revision 2026-07-28 and the client's capabilities. `initialize` and every other
  revision get an UnsupportedProtocolVersion error (`-32022`) that names 2026-07-28, and
  `ping` gets `Method not found`; there is no fallback. Results carry `resultType`, `ttlMs`,
  `cacheScope` and ALP's identity in `_meta`. `tools/list` returns MCP tool entries (`name`,
  `description`, `inputSchema`) instead of OpenAI function specs. Tool calls go through the
  executor's capability policy as agent `mcp`, and an internal tool failure returns a fixed
  message instead of its error text. `handle_json()` releases the GIL and returns `None` for
  a notification or a response. **Upgrade:** send 2026-07-28 requests with `_meta` (see
  `alp.mcp.protocol`), call `server/discover` instead of `initialize`, and handle a `None`
  reply.
- **Breaking for contributors: building ALP needs Rust 1.101.** The pin in `rust-toolchain.toml` and
  the `rust-version` of every crate move from 1.100 to 1.101. **Upgrade:** run
  `rustup toolchain install` in the checkout.
- **Dependencies refreshed to their current releases.** All three lockfiles (`uv.lock`, the
  Cargo lockfiles and `frontend/package-lock.json`) were regenerated. Python floors follow the
  new lock, including croniter 8, openai 3.76, anthropic 2.25, google-genai 3.12, uvicorn
  0.58 and python-multipart 0.0.37. The Rust workspace moves to rusqlite 0.44 (bundled SQLite
  3.55) and tokio 1.55. The web UI moves to motion 15, TypeScript 7.1, vite 8.4.6, Base UI 1.10
  and lucide-react 1.96. The WhatsApp bridge moves to Baileys 7.3.0, the Claude Code runner to
  `@anthropic-ai/claude-agent-sdk` 0.3.358, and the Docker images to Node 24.24.0, uv 0.14.0,
  ROCm 7.2.4 and, in Compose, Ollama 0.40.26, all on current base-image digests.
  python-telegram-bot holds httpx below 0.29, which holds openhands-sdk at 1.63, litellm at
  1.109.5 and vllm at 0.33. vllm 0.33 in turn holds fastapi below 0.137, torch at 2.14, numpy
  below 2.5 and transformers below 5.21.
  **Upgrade:** croniter 8 reads a few unusual cron expressions the way they are written:
  `*/N` day-of-month with a day-of-week range, wrapping stepped ranges such as `23-3/2`,
  `W`/`#` with another day field, and `31-L`. A reversed range of years such as
  `2026-2025` and a day-of-month or month range with a zero such as `6-0` are now
  rejected; `6-0` still works as a day of the week. Check schedules that use these forms
  (`alp scheduler list`, Teams and digest schedules) after upgrading.
- **Breaking: inbound channels answer only the senders you list.** Every inbound channel has
  `allowed_senders`, and an empty list answers nobody. Accepted entries are E.164 phone
  numbers, email addresses, or Telegram, Discord, Slack or X user IDs. `["*"]` answers anyone.
  `[channel.telegram] allowed_chat_ids` is replaced by `allowed_senders`, which takes user
  IDs: a group's chat ID let every member of that group drive the agent.
  **Upgrade:** add `allowed_senders` to each channel you use, for example
  `[channel.telegram] allowed_senders = ["123456789"]` or
  `[channel.email] allowed_senders = ["you@example.com"]`. Each refused message logs
  `Ignored a <channel> message from '<id>'` with the ID to add. SendBlue also needs
  `[channel.sendblue] webhook_secret` (or `SENDBLUE_WEBHOOK_SECRET`), and the webhook must be
  registered again with that secret.
- **The docs site loads nothing from a third party.** It no longer requests Google Fonts
  (the typefaces come from the stylesheet and the reader's system), and it loads DocSearch's
  files from jsDelivr only once `extra.algolia` in `mkdocs.yml` is filled in.
- **Every docs page is in the site navigation.** Channels, Skills and the ACE optimizer under
  Architecture; the interactive model picker and channels in Python & CLI under User Guide; the
  agent QA runbook and NVIDIA mining validation under Development.
- **`make docs` and the Pages deploy build in strict mode,** with MkDocs link validation: a
  warning, a broken link or anchor, an absolute link or a page left out of the nav fails the
  build instead of going live.
- **`make versions` checks the docs site's version badge** (`extra.version.default` in
  `mkdocs.yml`) with the other manifests.
- **The project skills for AI coding agents live in `.agents/skills/`.** Codex and other
  Agent Skills clients read them there, and each `.claude/skills/<name>` is a relative symlink
  to the same directory, so Claude Code loads the same files. Edit skills in `.agents/skills/`.
  A checkout needs git symlinks (`core.symlinks`, the default on macOS and Linux). The Claude
  Code subagents no longer read their preloaded skill a second time.
- **Docker Compose keeps ALP's state in a volume.** The `alp` service had none, so
  recreating the container lost its settings, memory and chats, and the documentation
  mounted `/root/.alp`, which the unprivileged image user never reads. State now lives in
  the `alp-data` volume at `/home/alp/.alp`. **Upgrade:** move your own mounts from
  `/root/.alp` to `/home/alp/.alp` and make them writable by uid 10001.

### Removed

- **Breaking: Italian, Dutch and Russian as app languages.** **Upgrade:** if you had chosen one of
  them, ALP follows your device again. Choose another language in Settings → Appearance.
- **Breaking: the desktop app no longer updates itself.** On the Mac, SoluxHub installs the app
  and its updates. The update banner, Settings → Updates and the check every 30 minutes are gone,
  and the server the app starts no longer asks GitHub for new versions. **Upgrade:** an installed
  1.0.0 finds no further update. Install the next version once by hand, or with SoluxHub on the
  Mac. A fork can delete the secrets `TAURI_SIGNING_PRIVATE_KEY`,
  `TAURI_SIGNING_PRIVATE_KEY_PASSWORD` and `APPLE_SIGNING_IDENTITY`.
- **Breaking: the tool templates `base64_encode`, `hash_compute`, `regex_extract` and
  `date_info`.** The first three returned their input as the result, and `date_info` always
  failed. **Upgrade:** use `code_interpreter` or a tool of your own for these.
- **Earlier MCP revisions and their transport features:** the `initialize` /
  `notifications/initialized` handshake, `ping`, `Mcp-Session-Id` sessions, the HTTP
  `GET` listening stream and session `DELETE`, list-changed handling, and
  `MCPNotification`, `LATEST_PROTOCOL_VERSION`, `SUPPORTED_PROTOCOL_VERSIONS`,
  `MCPClient.notify()`, `on_tools_changed`, `consume_tools_changed()` and the transports'
  `send_notification()` / `set_protocol_version()`. The `session_expired` error code is
  gone from the API and the UI.
- **`alp_rust.OrchestratorAgent` and the Rust `alp_agents::OrchestratorAgent`.** The Rust
  version answered in a single turn and ignored its tools and `max_turns`, and nothing in
  ALP used it. The `orchestrator` agent, `alp.agents.orchestrator.OrchestratorAgent`, is
  unchanged. **Upgrade:** use `alp.agents.orchestrator.OrchestratorAgent`.

### Fixed

- **A chat opens at its latest message.** Before, code blocks and notes that grew after opening
  could leave the end of the last answer out of view.
- **The controls of a narrow window no longer cover its messages**, such as the one that ALP can't
  reach its server.
- **The server closes the databases it opens for a request.** Looking at an agent's traces and
  running Deep Research each left one open, so a server that ran for a long time could run out of
  open files. Deep Research also ends with an error instead of waiting forever when it can't start
  measuring the GPU.
- **`alp --version` names the current commit in a source checkout.** uv kept the version of an
  earlier build after `git pull` or a new tag.
- **Settings that can't be saved are no longer lost silently.** When the browser or the app refuses
  to store them, a message says so, and the change stays in effect until you close ALP.
- **Arabic reads correctly next to other text.** Names, paths and numbers keep their own direction
  inside Arabic sentences, URL and path fields read left to right, and Arabic is no longer drawn in
  a monospaced font.
- **Settings and connectors fit a narrow window.** Labels are no longer squeezed beside their
  controls.
- **The sandbox image answers requests.** Its entry point named a module that did not exist, so
  every `SandboxedAgent` run ended with an error. The container still has no network: a model answers
  only when the image has an engine that runs inside it. Without one, the result says so.
  **Upgrade:** rebuild `alp-sandbox`. See
  [SandboxedAgent](docs/user-guide/agents.md#sandboxedagent).
- **The `toolorchestra` and `minions` agents can search the web with Claude 5.5 and later.**
  They forced a tool call, which these models refuse.
- **`WS /v1/chat/stream` works with real engines.** Every message failed before. A JSON
  value that is not an object now gets an error frame instead of closing the socket.
- **A second `alp serve` no longer harms the running one.** It used to delete the operator
  token and reset running agents before it noticed the port was taken. It now stops at once.
  **Upgrade:** set another `ALP_HOME` to run two servers.
- **Archived agents stay archived and paused agents stay paused.** A message to an archived
  agent answers 409 `agent_archived`; a paused agent answers and is paused again.
- **A removed cloud key is no longer used.** Removing the last key closes the cloud engine.
- **Pulling, loading and deleting models use the configured Ollama host**, also when the
  server runs several engines. A malformed request body answers 422 instead of 500.
- **`/v1/sessions` works.** It lists the active sessions, and `/v1/sessions/{id}` returns
  one with its messages. Both always failed before.
- **The API reads the configured databases** for telemetry, traces and sessions instead of
  the default ones.
- **Deep Research records telemetry only when it is on**, in the configured database.
- **`content: null` is accepted in assistant messages**, as OpenAI clients send it with tool
  calls.
- **A slow engine no longer stalls the server.** `/health` and memory lookups run beside
  other requests, and a health result is reused for two seconds.
- **The digest schedule shows what you saved**, and a digest without audio answers 404.
- **Indexing a path again through `/v1/memory/index` replaces its content** instead of
  storing it twice. **Upgrade:** what this route stored before the upgrade stays, so
  indexing the same path once more adds one more copy. To start clean, stop ALP, move
  `~/.alp/memory.db` away and index again; that also removes what agents stored there.
- **Streamed chats with Claude no longer send a `temperature`**, which Claude 4.7 and later
  refuse. Streamed OpenAI chats send `max_completion_tokens` and try again without an option
  the model rejects.
- **A message to a managed agent is no longer lost when a run fails.** It stays pending
  until a run succeeds, so the retry or the next run sees it.
- **`operative` and `monitor_operative` agents remember between runs.** Session history,
  state and findings were never saved. Failures to save now appear in the log as warnings.
- **One unsupported option no longer costs an agent its other settings.** `ALPSystem.ask`
  dropped the system prompt, temperature, token limit, tools and event bus when an agent
  rejected one keyword.
- **`[agent] system_prompt` and `system_prompt_path` work** for the agents that `alp ask`
  and the Python SDK run.
- **Scheduled and manual runs use the managed agent's own settings:** `temperature`,
  `max_tokens`, `max_turns`, the sampler settings and the strategies. Only web chat used
  them before. The agent wizard in the web UI offers only strategies that exist; its default
  for retrieval, `sqlite`, did not.
- **A running agent is no longer taken for a stalled one** because its last activity was in
  an earlier run. Model calls now count as activity.
- **`native_react` runs the tool when the model also writes a made-up result.** The text
  after the action is dropped.
- **Token usage is reported for agent runs** in `ALPSystem.ask` and the SDK.
- **Context compression keeps your question** and no longer leaves a tool result without its
  call.
- **Research no longer stops on malformed search arguments** from the model, and
  `ResearchAgent` works with OpenAI models. It sent an Ollama-only option that the OpenAI
  client rejects.
- **Traces of managed agents include tool arguments and durations**, and parallel calls keep
  their own results.
- **`ALPSystem.ask` with agent `none` sends `system_prompt` and `prior_messages`.**
- **An interrupted agent run is no longer counted as a success**, and closing ALP stops
  scheduled agents before the stores they use.
- **The `learned` router policy works in `alp ask`.** It learns from the newest 100 traces
  and honours `[learning.routing] min_samples`. It always fell back to the default model
  before. A new index keeps reading traces fast; the trace database is upgraded when it is
  first opened.
- **`Memory.index` in the Python SDK replaces what it indexed from a file before** with the
  `sqlite` backend, instead of adding a second copy.
- **`alp chat` without an agent uses `temperature` and `max_tokens` from `[intelligence]`.**
  Long answers ended after 1024 tokens.
- **An answer such as "Recommended action: restart the router." is no longer taken for a
  tool call.** The ReAct, OpenHands and monitor agents, in Python and in Rust, now need
  `Action:` at the start of a line or an `Action Input:` on the next one. The OpenHands
  agent also cut such an answer off.
- **The Rust OpenHands agent passes on tool arguments that span several lines, and reports
  invalid ones to the model.** In both cases the tool used to run with empty arguments.
- **Email and Gmail channels no longer mark all your mail as read.** Only a message the
  agent replied to is marked; mail from other senders stays unread.
- **Removing a SendBlue channel stops it.** The agent kept answering texts until the server
  restarted.
- **Connecting iMessage in the web UI works, and removing it no longer stops the server.**
  The listener crashed at the start, and removing the channel ended the server process.
- **`alp channels imessage-start` starts the listener.** It reported success without
  starting anything. It now waits until the listener runs, or fails and names the log file.
- **A failed iMessage is reported as failed.** The proactive agent said "Sent" regardless.
- **Slack messages are answered once.** Slack sent a message again when the agent took more
  than three seconds, and the agent ran twice.
- **One failed WhatsApp message no longer silences the channel.** The failure is logged and
  the channel stays connected.
- **The WhatsApp bridge reconnects with growing pauses, and updates reach existing
  installs.** It retried in a tight loop, and its npm packages were installed only once. It
  stops when the device is logged out or another client takes over the session.
- **The X channel no longer answers old mentions after a restart.** Its position is saved in
  `~/.alp/twitter_since_id.json`. **Upgrade:** the first start saves the newest mention and
  answers none of the older ones.
- **Discord replies over 2,000 characters arrive in parts.** They were refused and lost.
- **Text messages keep prices and names such as `MAX_RETRY_COUNT`.** Removing Markdown
  deleted the text between two dollar amounts, and underscores.
- **`/more` sends the next part of a long answer.** Over Twilio it sent the first part
  again.
- **Chat notices name the agent, and `/agent` always answers.** "Finished" notices were
  never sent, errors said "Agent 'unknown'", and an unknown agent got no reply.
- **Channel and task requests check the agent.** An unknown binding or task, or one of
  another agent, answers `404`. Malformed SendBlue requests answer `422` instead of `500`.
- **Local `gpt-oss` models can be the recommended model.** They were taken for OpenAI's
  cloud models.
- **Agents can schedule tasks.** `schedule_task` and the four tools that list, pause, resume
  and cancel tasks always answered that the scheduler is unavailable. They now use the same
  task database as `alp scheduler`.
- **Importing a skill leaves ordinary sentences alone.** "Read the file" became "file_read
  the file". `Read`, `Write` and `Edit` are now translated only where the text names the
  tool. **Upgrade:** reinstall an imported skill with `alp skill install <source>:<name>
  --replace` to correct its text.
- **An A100 is no longer taken for an A10** when ALP looks up a GPU by name, and the
  optimizer no longer proposes the routing policies `grpo` and `bandit`, which do not exist.
- **The Rust vLLM, SGLang and native llama.cpp engines accept IP addresses.**
  `http://127.0.0.1` became `http://127.0.0.`, so the server could not be reached.
- **The Rust ReAct and monitor agents read tool arguments that span several lines.** Only
  the first line was used, so the tool ran without its arguments.
- **The Rust ReAct and monitor agents report invalid tool arguments to the model.** The tool
  used to run with empty arguments instead.
- **The Rust ReAct and monitor agents forget results the model makes up.** Text written
  after a tool call stayed in the conversation, next to the real result.
- **MFU is correct for NVIDIA L40 and L40S cards.** Their full device names were taken for
  an L4, which made MFU about 6 and 12 times too high.
- **Skill pipelines work with any text.** A value with a line break, a quote or a backslash
  no longer fails a step, and it cannot change the step's other arguments. **Upgrade:** pass
  plain text to a placeholder inside quotes; if you escaped values yourself, stop. Put a
  placeholder that stands for a JSON value outside the quotes.
- **Built-in skills call their tools correctly.** `translate-doc` and `pdf-summarize` named
  a tool or argument that does not exist. `knowledge-extract` and `topic-research` now
  record the source of what they store. `backup-files` builds a valid archive name,
  `code-test-gen` no longer runs text from your source file as code, and `dependency-audit`
  searches for package names instead of sending the whole project file.
- **A skill that calls another skill gets its real result.** The step returns the result of
  the other skill's last step, or the error of the step that failed.
- **A skill is no longer cut off after 30 seconds.** Its limit is the sum of its tools' time
  limits, from 30 seconds to 15 minutes.
- **Optimized skills with terminal output in their examples load again.** **Upgrade:** an
  overlay that could not be read stays unreadable; run `alp optimize skills` again.
- **A YAML mistake in `SKILL.md` is reported with its line** instead of as "Missing required
  field: name".
- **Opening an imported skill's folder in Finder no longer disables the skill.** `.DS_Store`
  files are not part of a package and are never installed. **Upgrade:** if a skill's source
  shipped such a file, reinstall it with `alp skill install <source>:<name> --replace`.
- **Refreshing a skill source cannot hang forever.** `git clone` and `git pull` stop after
  10 minutes, and a pull that times out falls back to the cached catalog.
- **MCP timeouts cover the whole request.** A server that keeps its HTTP stream alive
  without answering, or a local server that does not read its input, no longer blocks the
  client past the timeout, and closing such a server no longer hangs. HTTP answers that
  contain the character U+2028 are no longer lost.
- **The A2A client reports remote errors.** The remote agent's message is no longer lost,
  and `to_dict()` works on every task.
- **`temperature = 0` in an operator recipe stays 0** instead of becoming 0.3.
- **`alp scheduler start` runs your tasks.** It logged each due task as a successful
  "[dry-run]" and used up `once` tasks. It now runs them with the configured engine and
  exits with code 1 when there is none. A scheduler made with `SystemBuilder` runs tasks
  too. Nobody can approve anything in a scheduled run, so tool calls that need approval are
  refused. **Upgrade:** `once` tasks that came due earlier are marked `completed` but never
  ran. Run `alp scheduler resume ID` for the ones you still want.
- **An operator runs once per tick and stops when you stop it.** Activating one created two
  tasks, and `deactivate` or `pause` stopped only one. **Upgrade:** run `alp operators
  activate NAME` once for each active operator, or `deactivate` for one you stopped, to
  cancel the leftover task.
- **One broken task no longer blocks the others.** A task whose next run could not be
  computed ran on every poll and kept later tasks from running. It now ends as `failed`, and
  its log says why.
- **Several schedulers can share one database.** Each ran the same due task. Now one of them
  takes it.
- **Failed scheduled runs are logged as failed.** A run that returned an error, such as an
  unknown agent, counted as a success. `alp scheduler run-task` had the same problem and
  also ignored the task's tools.
- **Team intervals survive restarts and edits.** The interval started again with every start
  of ALP and every edit of the team, so a daily team might never run. It now counts from the
  last scheduled run. A run missed while ALP was off starts once.
- **Daily cron jobs run once when the clocks go back.** A job in the repeated hour ran
  twice, and a job in the host's time zone could also run an hour early that day. This
  covers scheduled tasks, agents and teams. Hourly jobs still run in both hours.
- **Workflow conditions and node timeouts work.** Every branch ran whatever its edge's
  `condition` said, and node timeouts had no effect.
- **`alp operators logs` and `alp compose status` show real data.** The first always failed;
  the second showed every operator as "unknown" without a schedule.
- **`alp digest --schedule` no longer damages `config.toml`.** It keeps comments and
  existing `[digest]` settings, and rejects an invalid cron expression without changing
  anything.
- **`alp config set` stores list settings as lists.** `security.allowed_dirs`,
  `digest.sections`, `tools.mcp.allowed_hosts` and other lists take comma-separated values
  or a TOML array; a value that doesn't fit is an error. **Upgrade:** set any list you
  changed with `alp config set` again, because it was saved as one string.
- **`alp telemetry stats`, `export` and `clear` work before anything is recorded.** They
  report an empty result and no longer create an empty database that broke the usage
  endpoint.
- **`alp agents search` finds an agent's traces.** It used to look them up by name, but they
  are stored under the agent's ID.
- **Rolling back an evolved agent config restores the version you asked for.** Version 10 no
  longer sorts before version 2, and prompts with line breaks are saved as valid TOML.
- **A rejected learning run puts the agent configs back.** It used to report `rejected` and
  leave the new configs in place.
- **Evaluations in episode mode run only the selected `record_ids`.** A backend error in an
  interactive task now counts as an error, not as a wrong answer.
- **`apply_patch` applies patches for several files correctly.** Each file gets its own
  hunks (they all went into the last file, reported as a success), and every hunk is checked
  before anything is written. Lines starting with `-- ` or `++ `, files without a final
  newline, `\ No newline at end of file`, CRLF files, form feeds and trailing blank lines
  are handled.
- **`memory_manage` and `user_profile_manage` no longer lose entries.** `remove` or `update`
  without an entry is refused (it emptied or corrupted the file), removing "Rome" leaves
  "Romeo is a cat" alone, and parallel calls keep every entry.
- **`db_query` commits PostgreSQL writes.** With `read_only` off, a write was reported as
  done and then rolled back.
- **`repl` calls that overlap keep their own output.** They could swap output and leave the
  output of the ALP process redirected. Text printed before an error or timeout is now
  shown.
- **`shell_exec` and `http_request` honour their `timeout` parameter.** A command with
  `timeout=120` was reported as timed out after 60 seconds while it kept running.
- **`http_request` can send HEAD for large files.** The size of the file no longer counts as
  a response over 1 MB.
- **The git tools read files that are not UTF-8, and `git_status`, `git_diff` and `git_log`
  always stop at 50 KB.** A Latin-1 file made `git_diff` fail, and a large diff could reach
  the model whole.
- **`file_read` accepts `max_lines` as text, and opens files that are not valid UTF-8.**
  `"20"` failed with a `TypeError`, and a Latin-1 file with a read error; each invalid byte
  sequence now shows as `�`.
- **The digest shows the newest iMessage messages, with correct ages.** It showed the 15
  oldest, and ages were off by the local UTC offset. Apple Notes and Apple Contacts also
  show the newest items.
- **`memory_index` replaces what it indexed from a path before.** Indexing a path twice
  stored its content twice. A binary file is no longer indexed as text, and `chunk_size` is
  documented as what it counts: words.
- **`image_generate` works again.** It asked for `dall-e-3`, which OpenAI retired; it now
  uses `gpt-image-2.6-flare`.
- **The calculator supports the functions it advertises.** `log` (base 10), `log10` and
  `log2` failed with "Unknown function", and `2**10` was rejected. `**` now works like `^`.
- **The `bm25` and `hybrid` memory backends can delete and clear documents.** Both calls
  raised `AttributeError`.
- **The Rust ReAct and monitor agents return the whole final answer.** Only its first line
  came back. An answer the model writes before its tool has run no longer counts as final.
- **Streamed replies from the Rust engines are complete.** Text was lost when several events
  arrived together, or when an event or character was split between network chunks. An error
  during a stream is now reported after the text received so far.
- **An API key with a line break no longer crashes the Rust engines.** They report an error
  that does not show the key.
- **`alp_rust.SessionStore` cleans up and consolidates correctly.** One expired session with
  a checkpoint made `decay()` fail for all of them. `consolidate()` now puts a summary of
  the removed messages before the kept ones.
- **`alp_rust.SchedulerStore` understands standard cron expressions.** Ranges, lists, steps,
  month and weekday names, and Sunday as 7 used to leave a task that never ran. When both
  day fields are set, a day matching either one counts.
- **`repr()` of `alp_rust.Message` and `alp_rust.AgentResult` no longer panics** on long
  text with accents or emoji.
- **Thompson sampling in the Rust router explores as intended.** Its random draws varied too
  little, so it favoured early winners.
- **The Rust hybrid memory deletes a document from all of its backends.** The others kept
  returning it.
- **Failed tool runs reach Rig agents as errors.** They were recorded as successes.
- **Cloud answers no longer freeze the server.** Other requests keep running while a cloud
  model streams, and stopping an answer also ends it at the provider.
- **Answers that were cut off say so.** Ollama, Anthropic, Gemini and Codex now report
  `length` when they hit the token limit, so agents continue the answer instead of treating
  it as complete.
- **DeepSeek, MiniMax and Codex models can use tools.** Tools were left out of non-streaming
  DeepSeek and MiniMax requests, and Codex lost tools, tool results and earlier replies.
- **Every system message reaches Anthropic, Gemini and Codex.** Only the last one was sent,
  so retrieved memory could replace the agent's instructions.
- **Gemini replies without text no longer crash.** Blocked or cut-off replies return their
  reason, and two calls to the same function in one reply no longer overwrite each other.
- **Streamed answers report their token usage.** ALP now asks OpenAI-compatible servers, NIM
  and cloud providers for it, and retries without the option if a server refuses it.
- **OpenAI-compatible servers fail with clear errors.** `"usage": null` is accepted, a web
  page instead of an answer names the address to check, and streaming retries without tools
  when a server does not support them.
- **LiteLLM streams keep tool calls,** the finish reason and token usage.
- **`o3`, `atlascloud/…` and `codex/…` models reach their provider** even when no engine
  lists them. The server used to send `codex/…` to OpenRouter.
- **An interrupted sync no longer skips items for good.** Something that arrived between a
  failed sync and its retry, such as a new file in Google Drive or a new email, was never
  fetched. The next sync now picks it up. **Upgrade:** to recover items that were already
  skipped, disconnect the source and connect it again.
- **WhatsApp chats exported later are indexed, however old they are.** An export added after
  the first sync was ignored when its messages were older than that sync. Each new or
  changed export is now read, and unchanged ones are skipped without being opened. The first
  sync after the upgrade reads every export once.
- **Connecting another folder or mailbox replaces the old one.** After you pointed Obsidian,
  WhatsApp, IMAP or Gmail (app password) at another folder or mailbox, the old content
  stayed searchable and older content in the new one was never indexed. ALP now deletes what
  it indexed from the old source and syncs the new one in full. Saving the same folder, or a
  new password for the same mailbox, deletes nothing. **Upgrade:** if you changed a folder
  or mailbox before this version, disconnect the source and connect it again.
- **News items with similar titles no longer overwrite each other.** Items in an RSS feed
  whose titles began with the same 40 characters were stored as one. **Upgrade:** some older
  items can appear twice; disconnect News/RSS and connect it again to clear them.
- **A failed or repeated install can be rerun.** After a first run that stopped halfway,
  `install.sh` failed with "uv: command not found" in the same shell. `--force` failed on
  every existing install; it now updates the checkout and rebuilds the virtual environment.
  The documented `ALP_HOME=… curl … | bash` set the variable for `curl` only: write
  `curl … | ALP_HOME=… bash`.
- **The Windows service script runs in Windows PowerShell 5.1.** `alp-service.ps1` contained
  dashes that 5.1 misreads as quotes, so it did not parse. When the starter model cannot be
  downloaded, `install.ps1` now names the command to run instead of promising a background
  retry that does not exist.
- **The deployment docs name settings that work.** `ALP_OLLAMA_HOST` and
  `ALP_ENGINE_DEFAULT` were documented for Docker, systemd and launchd, but nothing reads
  them. Use `OLLAMA_HOST`, and `--engine` or `[engine] default`.
- **The quick-chat panel no longer loses or brings back messages.** Its chat is merged into
  the main window by message, so messages that you add there stay, and a chat that you delete
  stays deleted until you continue it in the panel. **New conversation** also stops the
  answer that is still running, a failed answer is shown but not saved, and the panel finds
  its models when it opens before the server is ready.
- **Dictation can use the microphone in the Mac app.** The app did not declare it, so the
  microphone button only said "Microphone not supported in this browser". macOS now asks before
  the first recording.
- **Recordings keep their real format.** The Mac app and Safari record MP4 and Firefox records
  Ogg, but every recording was sent to the speech engine as WebM.
- **Opening ALP again shows a minimized or hidden window** of the running desktop app.
- **A click next to a skill or MCP server dialog no longer discards what you typed.**
- **A setting changed just before you leave its page is saved,** two quick clicks on the
  microphone start one recording, and a desktop update that is already installing is not
  replaced by the result of an earlier check.
- **Ctrl+C cancels `alp team run` as the run starts.** A Ctrl+C that arrived while the run's
  worker thread was starting skipped the cancel step, so the run kept going until the process
  exited.
- **The docs site no longer publishes its build inputs.** `gen_ref_pages.py`,
  `gen_install_script.py`, the abbreviations snippet and the theme overrides were copied into
  the site as files and pages.
- **The API reference leaves out private packages.** Modules inside a private package such as
  `alp.evals.backends.external._runners` got a page and broke the strict build; the wiki export
  now refuses a link to one, too.
- **Three docstrings render their return value** in the API reference instead of a parameter
  named `Returns`.
- **Quitting the Windows app also ends what its server started.** Only the first process ended, so
  the Python server stayed, kept its port and blocked an update of its files.
- **The Python server starts from the Linux AppImage.** It inherited a `PYTHONHOME` that points
  into the AppImage, and Python ended because it found no standard library there.
- **The desktop window belongs to its menu entry on Linux.** It reports the application ID
  `com.devsolux.alp`, on Wayland and on X11. The program inside the AppImage has this name.
- **The AppImage starts on a system without a MIME database or `libGLESv2`.** GTK could not
  recognise its own icons there, WebKit missed the library, and the app ended. The AppImage now
  contains both for this case.
- **Webhook chat under `alp serve` reaches the channel agent.** The bridge had no agent, so
  every text got "Sorry, I couldn't process that right now." It now goes through the same
  handler as `wire_channel`, with one session per sender. The BlueBubbles and WhatsApp
  webhooks send their replies, and no longer fail with 500 when no `[channel]` is configured.
  BlueBubbles replies go to the chat and skip the Mac's own messages, and Slack skips bot
  messages, so replies don't loop.
- **SendBlue webhooks work.** The secret never reached the channel, and the route read the
  wrong header, so every webhook was refused. `/webhooks/sendblue` now checks SendBlue's
  `sb-signing-secret` header against `[channel.sendblue] webhook_secret`. The web UI also
  registered `/v1/channels/sendblue/webhook`, a path the server does not serve; it now
  registers `/webhooks/sendblue` and shows why a registration failed. ALP calls SendBlue at
  `api.sendblue.com`, the host SendBlue documents.
- **The Rust loop guard follows the same rules as the Python one.** `alp_rust.LoopGuard`
  counted every call against one shared poll budget, so 8 calls over 4 different tools were
  stopped from call 6 on, and it blocked the 2nd identical call when 3 were allowed. It now
  counts identical calls per tool and arguments and the budget per tool, and returns the
  Python fallback's verdicts and reasons. Its defaults, which the Rust agents use too, are
  now those of `LoopGuardConfig()`: 3 identical calls, a ping-pong window of 6 and 5 calls
  per tool.
- **Skill manifest signatures verify the same way on every load.** Metadata keys were
  serialised in random order, so one signed manifest could verify or fail at random.
- **`alp_rust.SessionStore`, `SchedulerStore` and `TelemetrySessionCore` raise Python
  exceptions** instead of crashing the process on an unopenable database, a SQLite failure,
  a channel link to a missing session or a capacity of 0. `SessionStore.link_channel` raises
  `KeyError` for an unknown session.
- **`alp_rust`'s database-backed classes no longer stall other Python threads.**
  `SessionStore`, `SchedulerStore`, `OptimizationStore`, `AuditLogger`, `TelemetryStore`,
  `TraceStore`, `TraceAnalyzer` and the file-backed `FAISSMemory`, `ColBERTMemory` and
  `KnowledgeGraphMemory` held the GIL while they waited on SQLite, so one slow or locked
  database blocked every other Python thread, such as the API server's workers. They now
  release it, as `SQLiteMemory` already did, and so do `detect_hardware()` and
  `load_config()`. `SessionStore` and `SchedulerStore` can also be shared between threads:
  a call from any thread but the one that created the store raised `PanicException`.
- **`alp_rust.WorkflowGraph.validate()` and `WorkflowBuilder.build()` no longer overflow the
  stack** on long chains, and large graphs sort in linear time.
- **`alp_rust.GuardrailsEngine` and `alp_rust.InstrumentedEngine` use their `host`
  argument**, which they ignored. `host` defaults to the engine's usual local address, and an
  unknown `engine_key` raises `ValueError`.
- **The Rust audit logger's `query` returns each event's stored type** instead of labelling
  every event `SecretDetected`.
- **`make semgrep` scans the whole Python source, uncommitted and untracked files included.** It
  compared commits with `origin/main`, so a run after a push scanned nothing and passed.
  `SEMGREP_BASELINE=<commit>` limits it to what is new. The scanner also no longer gets the
  checkout: it resets a clean one to the baseline while it scans.

### Security

- **The Mac app has one entitlement, `com.apple.security.device.audio-input`,** because macOS
  refuses the microphone to an app with the hardened runtime without it. Only the main program has
  it, not the bundled Ollama. ALP records only while you dictate, and macOS asks you first.
- **The CPU container image no longer contains `pip`.** The server never uses it, and the libraries
  inside it (`urllib3`, `msgpack`, `setuptools`) had known vulnerabilities. **Upgrade:** an image
  that installs packages on top of this one needs `python -m ensurepip` first, or `uv`.
- **Nothing goes to NVIDIA without a `NIM_API_KEY`.** NVIDIA lists its hosted models without
  a key, so ALP took its cloud for a ready engine: it asked it on every engine search, and
  sent it your prompts when the local engine was down. **Upgrade:** set `NIM_API_KEY` if you
  use the hosted NIM; your own NIM at `NIM_HOST` needs no key.
- **Secrets and personal data are redacted for every engine.** Prompts of managed agents and
  teams skipped the scan. With several engines, so did prompts to cloud and secondary
  engines, streamed cloud prompts and a cloud engine added at runtime.
- **`alp init --full` writes `mode = "redact"`**, the default. It wrote `"warn"`, which only
  logs what it finds and sends the text unchanged. **Upgrade:** if you created your
  `config.toml` with `--full`, change `[security] mode` to `"redact"`.
- **A prompt for a local model stays on the machine while its engine is down.** An ID such
  as `qwen/qwen3-4b` could go to OpenRouter. **Upgrade:** use the `openrouter/` prefix for
  models you want from OpenRouter.
- **Connecting a private local source needs the operator session.** This covers iMessage,
  the Apple apps and iCloud Drive; Hacker News and news feeds stay open. **Upgrade:** sign
  in under Settings → Operator, or use `alp connect`.
- **ALP's data directory cannot be indexed under another spelling**, such as `~/.ALP` on a
  case-insensitive disk.
- **The email channel verifies the mail server's certificate.** IMAP and SMTP accepted any
  certificate, so someone on the network could read the password. Connections also time out
  after 30 seconds. **Upgrade:** for a server with a self-signed certificate, make the
  certificate trusted, for example with `SSL_CERT_FILE`.
- **An iMessage recipient can no longer run AppleScript.** Recipient and text were pasted
  into the script. **Upgrade:** use a phone number or an email address as the recipient;
  names and group chats are refused.
- **The API and `alp agents` no longer show messaging channel secrets.** Bot tokens and
  secret keys are left out of an agent's channels and state; `secrets_set` names the saved
  ones. **Upgrade:** API clients that read a secret back must keep their own copy. To
  reconnect SendBlue, leave out `api_secret_key`.
- **`approved: "false"` no longer approves an action.** The proactive agent's decision tool
  read any text as yes and could save an "always approve" permission. Anything except true
  or false is now refused. **Upgrade:** check your saved permissions for ones you did not
  give.
- **The Gmail channel's token file is readable only by you.** It was created with default
  permissions.
- **WhatsApp and Twilio webhooks refuse bodies over 3 MiB.** An unsigned request could fill
  the server's memory.
- **Prompts for local models stay on the machine when the local engine is down.** Prompts
  for `gpt-oss:*` could go to OpenAI while Ollama or another local server restarted. A model
  now keeps its engine during an outage and the request fails instead. Local models with a
  vendor's name in theirs, such as `qwen3.5-claude-distill`, are no longer taken for cloud
  models.
- **Connecting a folder needs the operator.** Any client with the API key could point the
  Obsidian or WhatsApp connector at any folder on the server and read its files back through
  search and chat. Choosing that folder now needs an operator session, unless
  `ALP_WORKSPACE` names the folders clients may use and the path is inside one of them.
  ALP's own data directory is always refused. The Connectors page shows the link to sign in.
  **Upgrade:** API clients that call `POST /v1/connectors/{id}/connect` with a `path` must
  send an operator session, or the server must set `ALP_WORKSPACE`. In a browser, sign in
  under **Settings → Operator** first. `alp connect` is unchanged.
- **Answers and agent output no longer load remote images.** A model, or a web page it had
  read, could put a remote image into its answer, and showing it sent whatever the address
  contained to that server. Such images now show as their description, with the address as a
  tooltip. Links in agent results open the same way as links in chat.
- **Compose publishes Ollama on `127.0.0.1` only.** Ollama has no authentication, and port
  11434 was open to the whole network. **Upgrade:** if other machines use that Ollama,
  publish the port yourself in `docker-compose.override.yml`.
- **Docker images no longer contain the build checkout's private files.** The sandbox image
  copied the whole checkout, including `.git` and any `.env`. It now copies only what it
  needs, and a `.dockerignore` keeps secrets and local state out of every build.
  **Upgrade:** rebuild `alp-sandbox`, and rotate any key that was in a `.env` when you
  pushed or shared an older image.
- **The sandbox image runs as an unprivileged user.** **Upgrade:** rebuild `alp-sandbox`; a mounted
  folder must be readable for other users.
- **The desktop build pins its bundled Ollama** to 0.40.26 and checks the SHA-256 of the
  download. It used to take the latest release unchecked.
- **`make audit` and `make trivy` pass again with reviewed exceptions.** Every exception had
  expired on 2026-12-16. Obsolete ones are gone, and the rest name the affected version, the
  reason and a new end date in `.github/security/advisory-exceptions.json`.
- **Inbound channels check who sent a message** (see the breaking change above). A webhook
  signature or bot token proves only that the platform delivered a message, so anyone who
  could text, mail or DM a channel got the agent's answers. Those answers drew on the
  knowledge base and `SOUL.md`/`MEMORY.md`/`USER.md`. The same senders could also run
  `/agents`, `/agent <id> pause|resume|<message>` and `/notify`. One check now runs on
  every inbound path before any agent, tool or command does.
- **The email channel replies to the sender.** It used `In-Reply-To` as both the session key
  and the reply address, so first-contact mail shared one session with other senders'
  history, and replies went to an address the sender chose. It now keeps one session per
  `From` address and threads replies with `In-Reply-To` and `References`. The Gmail channel
  also replies to `From` and skips mail the account sent.
- **`alp connect` checks the OAuth `state`.** Its loopback callback accepted a `?code=` on
  any path from any web page while the CLI waited, and it never timed out. It now sends a
  fresh `state` and accepts only `GET /callback` with that state. The wait ends after five
  minutes. The unused `run_oauth_flow` and `exchange_google_token` are removed.
- **Channel and runner secrets stay out of process listings and child environments.** The
  Slack daemon receives its tokens on stdin instead of its command line. The Claude Code
  runner starts with an allow-listed environment instead of the server's whole environment.
  The iMessage daemon no longer logs message text.
- **Outbound URL checks agree with the HTTP client.** The SSRF guard parsed
  `http://8.8.8.8\@127.0.0.1:8000/` as a public host while httpx connected to loopback, so a
  prompt-injected `http_request` could reach the local API without approval. `http_request`,
  `web_search` and the MCP URL policy now normalise each URL and every redirect target with
  httpx, check that string and fetch exactly it. Both the Rust and Python guards reject user
  info, a backslash, `@` or whitespace in the host part and control characters. They also
  block a host that does not resolve, unless `ALP_SSRF_FAIL_OPEN=1` is set.
  **Upgrade:** send credentials as headers instead of in the URL.
- **Outbound requests connect to the address the guard checked.** The URL check and the
  HTTP client each resolved the host, so a DNS server could answer the check with a public
  address and the connection with `127.0.0.1` or a cloud-metadata address (DNS rebinding).
  `http_request` (Python and Rust), the page fetch in `web_search` and remote MCP servers in
  `restricted` mode now check the addresses they connect to and connect only to those. They
  also ignore `HTTP_PROXY`, `HTTPS_PROXY` and `ALL_PROXY`, because a proxy would resolve and
  connect where no check can see. Response bodies are read up to a limit: over 1 MB is an
  error for `http_request` (it used to be cut at 1 MB), and a result page over 5 MB is not
  read by `web_search`. **Upgrade:** on a network that reaches the internet only through a
  proxy, these requests no longer get out. Add a host you trust to `[tools.mcp]
  allowed_hosts` for MCP servers; `http_request` and page fetches have no proxy option.
- **Git tools no longer run programs from a repository's config.** `git_status`, `git_diff`
  and `git_log` now need approval. Every git call turns off fsmonitor, hooks (`git_commit`
  runs none), external diff and textconv drivers, the pager, signature display,
  auto-maintenance, submodule recursion and the system config. It also refuses a repository
  whose own config defines filter, diff-command or gpg programs, and a bare repository that
  is not named explicitly. `file_write` and `apply_patch` refuse any path inside a `.git`
  directory. **Upgrade:** approve git tool calls, or run git yourself in a repository that
  configures such programs (a local `filter.lfs.*`, for example).
- **`image_generate` applies the file-write policy to `output_path`** (sensitive files,
  `allowed_dirs`, `.git`), so it can no longer overwrite a key file with image bytes.
- **The file tools no longer read ALP's own secrets or common credential stores.** The
  sensitive-file policy now covers the operator token, the vault key, MCP and connector
  secrets and `config.toml` in ALP's data directory. It also covers `/proc/*/environ` and
  the GitHub CLI, Docker, Kubernetes, gcloud and Azure credential files.
- **Redaction catches more secrets.** It removes whole PEM private keys (it used to remove
  only the header, and missed OpenSSH and EC keys) and ALP, Google and Hugging Face keys. It
  also catches `postgresql://`, `mongodb+srv://`, `rediss://` and `amqps://` URLs, and
  upper-case `PASSWORD=` assignments.
- **A draft MCP connection test needs the operator session** when it starts a stdio command
  or names a saved server. A client holding only the API key could run any command, or send
  a saved server's token to another host. Saved secrets are now reused only for that
  server's own command or URL.
- **Whitespace-only calculator input no longer aborts the run.** The Rust expression parser
  panicked, and the panic escaped the tool executor.
- **Desktop (macOS): the quick-chat overlay no longer turns model output into HTML.** A
  crafted answer could run script in the local API server's origin. The overlay:
  - builds messages from DOM nodes;
  - makes only `https:` links clickable, and opens them in the default browser;
  - runs under a strict content security policy: `default-src 'none'`, a per-launch nonce
    for its script and style, and `connect-src` only to the local ALP server;
  - cancels every navigation after its page loads;
  - accepts messages only from its own top-level page;
  - validates and size-limits the conversation it saves.

  An answer containing `<!--<script>` no longer stops the overlay from loading.
- **Desktop: `uv sync` and `alp serve` run only from a checkout you own.** Its
  `pyproject.toml` must declare ALP, and on macOS and Linux it must belong to you with no
  other user able to change it. The search up from the app stops at world-writable or sticky
  folders. A Linux AppImage could run a `pyproject.toml` that another local user planted in
  `/tmp`. `ALP_ROOT` is used as given.
- **Desktop and server: the app proves the server on port 8000 is its own child** before it
  reports the server ready, gives the window the operator credential or sends cloud keys. The
  server must answer a fresh challenge at `GET /health/operator-proof` with an HMAC keyed by
  that run's credential, so a program that took the port first no longer receives the
  credential. The app's `alp serve` always listens on `127.0.0.1`, its requests bypass system
  proxies, and cloud-key reloads sign in with one operator session per server run.
  **Upgrade:** the desktop app needs an ALP checkout that serves `/health/operator-proof`;
  run `git pull` in an older checkout.
- **Wrong operator credentials no longer lock the operator out.** After 10 wrong credentials
  in a minute from any client, the server refused every exchange, the right one included, so
  anything that could reach `POST /v1/operator/session` could keep the operator from signing
  in. A wrong credential is still refused, and a burst of them is logged as a warning. The
  credential is 256 random bits from the server or the desktop app. A self-set
  `ALP_OPERATOR_TOKEN` should be random too.
- **`/v1/memory/index` no longer reads any file for any API client.** Indexed text comes back
  through `/v1/memory/search`, and without `ALP_WORKSPACE` the route checked no folder at all,
  so a client holding only the API key could index `~/.alp/connectors/*.json` and read back
  OAuth refresh tokens. Without `ALP_WORKSPACE` the route now needs the operator session, and
  ALP's own data directory is never indexed. **Upgrade:** a script that indexes paths with the
  API key alone must set `ALP_WORKSPACE` on the server or use an operator session.
- **`/v1/cloud/reload` needs the operator session.** A client holding only the API key could
  replace or delete the server's cloud API keys and so swap the accounts behind the
  operator's chats. The desktop app signs in before it reloads keys.
- **Skill manifest signatures could verify a different manifest.** The signed bytes joined
  fields with `|` and `:` without escaping, so moving text between `description` and
  `author`, or turning a capability string into a step, kept a valid signature. They now
  cover compact JSON with sorted keys, and a signature with non-hex or non-ASCII text no
  longer panics. **Upgrade:** re-sign every skill manifest signed with an earlier release.

## [1.0.0] - 2026-12-09

First release of ALP, a local-first AI agent framework: the Python package `alp`, a Rust core
exposed to Python as `alp_rust` (PyO3), a FastAPI server, a React web UI and a Tauri 2 desktop
app. The Python package, the `alp-rust` wheel, every Rust crate and the desktop app are 1.0.0.

### Added

- **Runtimes:**
  - Python 3.13 and 3.14 (`requires-python = ">=3.13,<3.15"`), managed with uv.
  - Rust 1.100.1, edition 2024, pinned for every crate by one `rust-toolchain.toml` at the
    repository root. The Cargo workspace uses resolver 3.
  - Node.js 24 or newer with npm 11.21.3, for the web UI, the desktop build, the Claude Code
    runner and the WhatsApp bridge.
- **Token counts.** ALP counts input, output and total tokens and shows them shortened in the
  interface language (`950`, `12.3K`, `4.6M`): in the System panel, the Dashboard,
  `alp telemetry stats`, managed agents, evaluations, optimization, spec search and the hybrid
  agents. ALP does not estimate prices.
  - `GET /v1/usage` and the Usage Dashboard (`/dashboard`) report the session's local
    inference from local telemetry: token counts, plus the estimated energy and FLOPs the same
    tokens would take on GPT-6.2 Sol, Claude Fable 5.2 and Gemini 3.1 Pro.
  - Managed agents budget in tokens with `config.max_total_tokens`, a whole number (`0` for
    none; the API answers `422` to anything else). An agent over budget enters
    `budget_exceeded`, and `AGENT_BUDGET_EXCEEDED` carries
    `{agent_id, total_tokens, max_total_tokens}`.
  - Evaluations report `total_tokens` per result and `total_tokens_per_query` in the summary,
    and the optimizer can minimize `total_tokens`. Spec search caps the teacher's tokens with
    `max_tokens_per_session` (default 1,000,000) and `max_total_tokens` (default 10,000,000).
  - The hybrid agents report `cloud_prompt_tokens` and `cloud_completion_tokens`.
    ToolOrchestra and SkillOrchestra route on a unitless cost tier (`local`, `cheap`,
    `medium`, `premium`).
- **App languages:** English, Turkish, German, French, Italian, Dutch, Russian and Arabic in
  the web and desktop interface. ALP uses the first supported language in your device or browser
  preferences and falls back to English. Choose a language during desktop setup or in Settings →
  Appearance; ALP saves the choice locally and follows your device again when you select
  Automatic. German and Turkish use informal singular address, and Arabic uses right-to-left
  layout and navigation. Counts, numbers, download sizes and dates follow the chosen language,
  and keyboard shortcuts work on layouts that type non-Latin letters, such as Russian and
  Arabic. See [Using the app](docs/user-guide/app.md#language-appearance-and-accessibility).
- **Dictation language:** the speech API uses the server's `[speech].language` setting when a
  request names no language. An empty setting uses detection.
- **App interface**, reviewed against Apple's Human Interface Guidelines and WCAG 2.2 AA. See
  [Using the app](docs/user-guide/app.md) and the
  [design system](docs/development/design-system.md).
  - **Look:** quiet system neutrals, with the icon's cyan kept for primary actions, selection
    and live activity.
  - **Sidebar:** main sections at the top; the current model shows where it runs, Local or
    Cloud, as the server reports it; chats are grouped by date (Today, Yesterday, Previous 7
    Days…); Settings and Get Started sit at the bottom.
  - **Chat:** a toolbar with the chat's title; a composer with Deep Research, dictation and send
    in one place, where you can keep typing while an answer streams; each answer's actions and
    how it was made on one line; **Jump to Latest** after you scroll up.
  - **Model picker:** tabs; each model shows where it runs; cloud models say that messages go
    to their provider; downloaded models can be deleted from here, after a confirmation.
  - **Settings** is grouped like macOS System Settings: Appearance, Connection, Models, Model
    Defaults, API Keys, Memory, Voice, Keyboard Shortcuts, Data, Updates and About. Every field
    has a label, and the theme picker works with the arrow keys. Updates and the inference
    source appear only in the desktop app. Memory shows the values the server uses and where
    to change them in `config.toml` ([Memory](docs/user-guide/memory.md#settings-in-the-app)).
  - **Settings → About:** a card with the app icon, the version, a short description and links
    to the repository and the changelog. In the desktop app the links open in the system
    browser.
  - **Agents, Data Sources and first-run setup** use the same controls and colours as the rest
    of the app. Tabs, menus and the New Agent dialog work from the keyboard.
  - **Undo** after deleting a chat. Notifications appear at the top of the window, clear of
    the message field.
  - **Confirmations** before irreversible actions: deleting an agent; removing a messaging
    channel's saved credentials; disconnecting a data source, which deletes what ALP indexed
    from it (when Gmail is connected both with an app password and with Google OAuth,
    disconnecting one keeps the mail, and the confirmation says so); deleting all
    conversations, or importing conversations over existing ones; removing a cloud API key.
  - **Keyboard shortcuts:** ⌘, opens Settings; ⇧⌘O starts a new chat (⌘N too in the desktop
    app); ⌘. or Esc stops an answer. Shortcuts show ⌘ on macOS and Ctrl elsewhere.
  - **Accessibility:** a visible focus ring on every control; labels on icon-only buttons;
    screen readers hear when an answer starts and ends, and hear errors and progress; a hidden
    sidebar leaves the tab order; status is never shown by colour alone; the energy chart has a
    caption and a text summary; the app follows Reduce Motion, Increase Contrast and
    forced-colours modes.
- **App icon:** a cyan "A" with an agent node on a dark tile, used for the desktop bundles
  (macOS, Windows, Linux), the PWA icons (with a maskable icon for Android home screens), the
  favicon and Apple touch icon, the docs site, Settings → About and the first-run setup screen.
  On macOS the menu bar shows a template glyph that follows light and dark mode.
- **Desktop first-run setup** offers three sources, each with its own step. See
  [Using the app](docs/user-guide/app.md#first-run-setup-in-the-desktop-app).
  - **Local Ollama:** the app looks for Ollama before anything starts, including the
    `Ollama.app` bundle on macOS. When Ollama is missing, the card and the consent step say so
    and link to [ollama.com/download](https://ollama.com/download), and **Check Again** looks
    once more after you install it. You choose the model: the one recommended for this
    computer's memory, a chat model Ollama has already downloaded, another Qwen model with its
    download size, or any name from ollama.com. Setup preselects a downloaded model when there
    is one, so nothing new downloads unless you pick it.
  - **OpenAI-compatible server:** LM Studio, vLLM, SGLang, llama.cpp or MLX. Each type shows
    what it is, the command that starts it and a link to get it, and fills in its usual
    address. With the model left blank, **Find Models** lists the server's models. **Check and
    Connect** asks the server for `/v1/models` and saves nothing until it answers; it reports a
    server that is down, a rejected API key, an address that isn't an OpenAI-compatible server,
    and a model the server doesn't list. The vLLM default is port 8001, because ALP uses 8000.
  - **Cloud provider:** Anthropic, OpenAI, Google Gemini, OpenRouter, DeepSeek, MiniMax and
    Atlas Cloud, each with a link to its API key page. **Verify Key** checks the key with the
    provider and loads its current chat models, ALP's suggestions first; a saved key can be
    kept. You pick a model or type any ID, and **Continue** saves the key to the keychain. ALP
    then starts with `--engine cloud` and no Ollama.
- **Settings → Models → Inference source** switches the desktop app between local and cloud
  providers and models.
- **Model lists:** wherever you choose a model, ALP asks the source for its models and falls
  back to its built-in list, and **Other model…** (or a model ID field) takes any ID. See
  [Using the app](docs/user-guide/app.md) and [Privacy](docs/telemetry.md) for when each list
  is fetched.
  - Desktop setup and Settings list Ollama's downloaded chat models, an OpenAI-compatible
    server's `/v1/models` (**Find Models**, **Load Models**) and a cloud provider's model list,
    fetched with the key once it checks out. Lists leave out embedding, image, audio, speech
    and moderation models, keep at most 1,000 entries and read at most 4 MiB. The key goes only
    to the provider's fixed HTTPS host, with no redirects; OpenRouter's list is public and gets
    no key.
  - `GET /v1/cloud/models` returns each cloud provider's models: `live` from the provider when
    the server has its key, `builtin` otherwise. Answers are cached for 10 minutes per key;
    `?refresh=true` asks again after 30 seconds. The model picker's Cloud tab uses it for all
    seven providers, shows the first eight models with a search for the rest, and has a field
    for any cloud model ID.
  - The desktop overlay lists your local models and each configured provider's models from
    the server.
- **`GET /v1/models` says where each model runs:** every entry has a `location` field,
  `"local"` or `"cloud"`, taken from the engine that serves it. Ollama and ALP's other local
  engines are `local`; LiteLLM is `cloud`; NVIDIA NIM is `local` when `NIM_HOST` is a loopback
  or private-network address and `cloud` otherwise, including the default
  `integrate.api.nvidia.com`. The app labels models from this field. See the
  [API server reference](docs/deployment/api-server.md#get-v1models).
- **`POST /v1/models/load`** loads a model on the Ollama host the server uses, and skips every
  other engine. The model picker calls it when you choose a model. See the
  [API server reference](docs/deployment/api-server.md#post-v1modelsload).
- **Cloud providers:** the `cloud` engine and the cloud router reach Anthropic, OpenAI (and
  Codex), Google Gemini, OpenRouter (including `openrouter/auto`), DeepSeek
  (`DEEPSEEK_API_KEY`), MiniMax and Atlas Cloud; any one of their keys enables cloud models in
  `alp serve`. First-run defaults are `claude-sonnet-5-5`, `gpt-6.2-sol`, `gemini-4-hydrogen`,
  `deepseek-flash`, `MiniMax-M4` and `openrouter/anthropic/claude-sonnet-5.5`; the eval,
  optimize and recipe judge is `gpt-6.1-terra`. Model names with a `:` are Ollama tags and stay
  local, and MiniMax names match case-insensitively. The full list is in
  [Intelligence](docs/architecture/intelligence.md).
- **Local models:** eight Qwen 3.5, 3.6, 3.8 and Qwen 4 Ollama models, the same in the desktop
  app, `alp init`, the installer, the model catalog (Python and Rust) and the Download tab.
  `alp init` picks by usable memory, from `qwen3.5:0.8b` (1.3 GB) to `qwen3.5:122b` (81 GB),
  and steps down to a model the chosen engine can load, so MLX, llama.cpp and vLLM never get an
  Ollama-only tag. The desktop app picks the second-largest model that fits. See
  [Installation](docs/getting-started/installation.md).
- **Privacy:**
  - No usage analytics. No event, installation ID or usage figure about how ALP is used is
    sent anywhere, by the installer, the CLI, the server, the web UI or the desktop app.
  - Local telemetry (`[telemetry]`) is off by default. When on, it writes to
    `~/.alp/telemetry.db` and nothing leaves the machine.
  - [Privacy](docs/telemetry.md) lists every outgoing connection and how to turn it off.
- **Configuration and data:**
  - Configuration is the `ALPConfig` dataclass tree, read from `~/.alp/config.toml`.
    `load_config` logs every unknown section and key; `alp init --full` writes a complete
    reference config.
  - The SQLite stores (knowledge, traces, audit, telemetry, optimization, digest, agents,
    scheduler, sessions and spec-search sessions) version their schema in `PRAGMA user_version`
    and apply the steps a file is missing in one transaction. A store refuses a database
    written by a newer release with a `SchemaVersionError` that names the file.
- **Desktop app:** bundle identifier `com.devsolux.alp`. The Linux `.deb`, `.rpm` and
  AppImage are built on Ubuntu 24.04 and need glibc 2.39 (Ubuntu 24.04, Debian 13, Fedora 40,
  RHEL 10 or later).
- **Deployment:** the launchd plists in `deploy/launchd/` are `com.devsolux.alp` (the server)
  and `com.devsolux.alp.ci-audit` (the weekly audit). On macOS, `alp gateway start --install`
  installs `com.devsolux.alp.gateway`, which logs to
  `~/Library/Logs/com.devsolux.alp.gateway.log`, the file `alp gateway logs` names.
- **Command line:** `alp` shows a one-line notice when the repository has a newer stable
  release tag, never a pre-release. `ALP_NO_UPDATE_CHECK=1`, `CI=true` or `[updates] auto_update = false` turn it
  off.
- **Development:**
  - `./dev.sh` wraps setup, the dev servers, builds, checks and docs; `./dev.sh doctor` checks
    the tools and the checkout without changing anything.
  - The Makefile is the CI. `make ci` (lint, tests, Rust, frontend, installer bats, docs) runs
    as the pre-push hook, `make lint` and gitleaks as the pre-commit hook. `make security`
    (gitleaks, trivy, bandit, semgrep) and `make audit` run on demand; `make check` runs
    `make ci`, then `make security`. `make versions` fails unless every manifest names the same
    release.
  - Git and GitHub targets for `devsolux/alp`, with `main` as the only branch:
    `make github-bootstrap` (a public repository by default), `make github-public`,
    `make github-push` (a Conventional Commits subject, `make check`, never a forced push),
    `make github-pull`, `make github-release` (`v<version>`) and `make github-release-desktop`
    (`desktop-v<version>`). Release targets tag only a clean, pushed `main` and never move a
    tag.
  - GitHub Actions runs release workflows only (`v*` and `desktop-v*` tags, or a manual
    dispatch), with read-only default permissions, job-level write scopes, full-SHA action pins
    and concurrency groups.
  - `AGENTS.md` holds the rules for AI coding agents and contributors; `CLAUDE.md` imports it.
    `.claude/skills/` and `.claude/agents/` hold the Claude Code project skills and subagents,
    adapted from the MIT-licensed Agents Skills collection.
- `make docs-wiki` exports the documentation, sidebar and screenshots as a GitHub Wiki archive.
- **Several model sources at once in Settings → Models.** ALP already runs every engine it
  discovers and the cloud engine side by side; Settings now shows them that way:
  - **Local Models** groups Ollama and each OpenAI-compatible server type (LM Studio, vLLM,
    SGLang, llama.cpp, MLX) with the models the server found on it. In the desktop app each
    server type has its own address and optional key, so several servers can run at once.
  - **Cloud Providers** keeps each provider's key next to the models it unlocks. Saving a key
    turns on the provider's first model.
  - **Active models**: every model has an on/off switch, and chat, agents, the model picker
    and setup offer only the models that are on. Until you choose, the models the ALP server
    lists itself are on; **Use Defaults** goes back to that.
- `GET /v1/models` names the engine that serves each model in a new `engine` field.
- Desktop commands `get_server_hosts` and `set_server_host` read and write
  `[engine.<server>] host` in `~/.alp/config.toml` for the five OpenAI-compatible server types.
- **The desktop app is the operator of the server it starts.** Each start of `alp serve`
  gets a new operator credential (32 bytes of OS randomness) in `ALP_OPERATOR_TOKEN`, so the
  server writes no `~/.alp/operator-token`. The desktop command `operator_bootstrap` returns
  it to the main window, which exchanges it for an operator session. The credential is kept
  in memory only. See [Using the app](docs/user-guide/app.md#the-operator-session-in-the-desktop-app).
- **Settings → Embeddings.** Pick the Ollama embedding model (`[tools.storage] embedding_model`,
  default `nomic-embed-text`) from recommended and downloaded models, download it, and see how
  much of the knowledge index it has embedded. **Re-embed** brings passages embedded by another
  model up to date in the background, with progress and **Stop**.
- **Settings → Memory** edits memory context (on/off, results added, minimum relevance, max
  tokens) instead of only showing it. Changes apply from the next message.
- **Settings → Dictation and Spoken Replies** choose the speech-to-text engine, Whisper model
  and spoken language, and the voice engine, voice (grouped by language, with a preview in the
  voice's language) and speaking rate. Each engine shows what it still needs. Deepgram,
  Cartesia and ElevenLabs keys are entered next to their engine.
- `/v1/settings` reads and changes these settings: validated, written to `config.toml` and
  applied without a restart. `/v1/settings/embeddings` (with `/reindex`) and
  `/v1/settings/speech` (with `/voices` and `/reload`) report and manage the models and voices.
  See [API server](docs/deployment/api-server.md).
- Kokoro voices `ff_siwis`, `if_sara`, `im_nicola`, `ef_dora`, `em_alex`, `pf_dora`, `pm_alex`,
  `hf_alpha` and `hm_omega`, and the OpenAI voices `ash`, `coral` and `sage`.
- **Agents use the connectors you grant them.** A managed agent granted a connected connector
  gets its live tools, to read and change data in the service itself (create a reminder,
  draft an email, update a spreadsheet, append to a note), and `connectors_search` over what
  that connector synced unless the grant turns search off. Each tool says whether it only
  reads or changes data, and requires the `tool:invoke` capability. No connector tool sends
  a message to other people: agents create drafts. An agent's **Connectors** tab grants and
  revokes connectors and picks their tools; **Let this agent use connectors** turns them all
  off for that agent (agent config `connector_tools = false`) and keeps the grants.
- **Google agent tools.** A connected Google source gives the agents granted it the live
  tools of its Google Workspace MCP server, read from the server at most every 5 minutes
  and named `gmail_*`, `gdrive_*`, `gcalendar_*`, `gtasks_*`, `gpeople_*`, `gchat_*`, `gdocs_*`,
  `gsheets_*` and `gslides_*`. Tools that send, reply to, forward or share are never offered,
  nor Gmail's `create_filter`.
- **Google Chat connector.** Indexes the messages of your Chat spaces, group chats and direct
  messages through Google's Chat MCP server, all history on the first sync and new messages
  after that.
- **Google Docs, Google Sheets and Google Slides connectors.** They give agents those
  products' tools and sync nothing; Google Drive already indexes their text. The Connectors
  page shows such tools-only connectors without **Sync**, and
  `POST /v1/connectors/{id}/sync` answers `400` for them.
- **Apple Reminders connector.** Indexes every reminder, open and completed, of every list.
  Agents can list lists, search, create and update reminders, and complete or reopen them.
- **Apple Mail connector.** Indexes the Inbox and Sent mailboxes of every account in Mail
  (the first sync covers 90 days). Agents can search and read mail, save drafts and mark
  messages read or flagged; ALP never sends mail.
- **iCloud Drive connector.** Indexes the text, Markdown, CSV, PDF and Word files that are
  downloaded to this Mac and skips the ones only in iCloud. Agents can list, search and read
  files and write text files inside iCloud Drive, replacing a file only when they ask to.
- **Apple agent tools:** Notes (search, read, create), Calendar (upcoming, search,
  calendars, create an event), Contacts (search, read), iMessage (search, read a
  conversation; no sending), Music (search, now playing, play, pause) and Health (a daily
  summary). Each Apple card says which macOS permissions it needs: Full Disk Access to read
  an app's database, Automation to control Reminders, Mail, Music, or Calendar and Notes when
  an agent adds to them.
- **Agent tools for the other connectors**, all named after the connector:
  - Slack, Hacker News, Oura, Strava, Spotify, Granola and WhatsApp: read tools (channels,
    threads, users; stories; daily summaries; activities; recently played; notes; chats).
  - Notion: search, read pages, query databases, create a page and append text.
  - Obsidian: search, list and read notes, create a note and append to one. Paths stay inside
    the vault and only `.md` files are written; a note is overwritten only on request.
  - Outlook: search, list and read mail and folders; save a new, reply or reply-all draft;
    mark read or unread, move and flag a message.
  - Dropbox: search, list and read files; save a text file of up to 1 MB and create a folder.
  - Gmail (app password) and Email (IMAP): list mailboxes, search and read (leaving mail
    unread), mark read or unread, flag, move and archive, in any mailbox.
  - GitHub notifications: list, and mark a notification read.
  - Weather (current and forecast) and News / RSS (feeds, latest items, search).

  No tool sends or forwards a message, deletes mail or files permanently, or shares a file.
  Each connector's section in the [guide](docs/user-guide/channels-and-connectors.md) lists
  its tools.
- **Grouped Connectors page.** The page (formerly Data Sources) shows Google, Apple and
  External connectors in their own sections, each with how many are connected; connected
  cards come first. A connected card's **Agent tools** disclosure lists its tools and marks
  each one **Reads** or **Changes data**. Connectors that only give tools say so and offer
  no sync. Every card says what it reads, the digest sources included: GitHub Notifications,
  Oura Ring and Weather show where to create the token or key and ask for it on the card, and
  Hacker News connects with one click. On an agent's **Connectors** tab, Spotify, Strava and
  News / RSS point to the Connectors page, where they are set up.
- **`find_tools` and `call_tool`.** When an agent's connector and MCP tools are more than
  `[tools] max_advertised_tools` (new, default 40), the model sees these two tools instead of
  each one: `find_tools` returns the best matches for keywords with their input schemas, and
  `call_tool` runs one by name. `call_tool` requires `tool:invoke`; the tool it runs passes
  the same capability, grant and approval checks as a direct call.
- **MCP Server page.** A new sidebar item above Connectors manages external MCP servers:
  stdio programs (command and arguments, working directory, environment variables) and
  Streamable HTTP endpoints (URL, optional bearer token). Each server shows Active/Inactive,
  its health and tool count, and has Edit, Remove, Activate/Deactivate, **Test connection**
  (handshake and tool list, no tool call, nothing saved) and **Refresh tools**. Servers from
  `config.toml` are listed read-only.
- **MCP Servers tab on each managed agent**, before Connectors. An agent uses only the
  servers granted to it. The tab grants and revokes managed servers and the servers from
  `config.toml`, picks all of a granted server's permitted tools or a selection (an empty
  selection grants none), turns a grant off for this agent, creates a server granted to this
  agent only, and edits a shared server with the affected agents shown. The grant and the
  server's state are checked again before every call. Managed servers' tools are named
  `mcp_<server id>_<tool>`, so two servers can offer the same tool name. An archived agent
  uses no server and keeps its grants.
- `/v1/mcp/servers` (list, create, edit, rename/activate, delete, test, refresh, draft test),
  `/v1/mcp/policy` and `/v1/managed-agents/{id}/mcp-servers` (with `PUT` and `DELETE
  /config/{server_name}` for `config.toml` servers) behind the usual API
  authentication. Secrets are write-only (`keep` / `replace` / `clear`) and never returned.
- `[tools.mcp] management` (`auto`, `local`, `restricted`, `off`) and `allowed_hosts`. On a
  server reachable from the network (`auto` with a non-loopback bind), the UI can't start
  programs and can reach only public HTTPS hosts or the hosts you allow.
- `alp add` templates `memory`, `sequential-thinking`, `everything`, `fetch`, `git`, `time`
  and `playwright`, custom servers (`--command`, `--url`), `--list`, `--remove`, `--replace`,
  `--as`, `--test`, `--cwd`, `--include-tool` and `--exclude-tool`.
- MCP client: protocol revisions 2025-11-25, 2025-06-18, 2025-03-26 and 2024-11-05, paginated
  tool lists, `notifications/tools/list_changed`, server `ping`, SSE replies with
  notifications, ending the HTTP session on close, and text, image, audio, resource and
  structured tool results.
- **MCP tool lists update on their own.** A `notifications/tools/list_changed` triggers a
  background re-list right away, also while no agent is running (stdio servers' notices and
  `ping`s are handled as they arrive, not at the next request), and the MCP Server page shows
  the new tools. Streamable HTTP servers that announce changes get a listening `GET` event
  stream; servers that answer 405 are not asked again. A list older than 5 minutes is
  re-listed in the background instead of delaying the agent, for config servers too. A
  re-list that fails on a running server keeps the previous tools and retries after 30
  seconds instead of disconnecting it.
- **MCP package updates.** ALP reads the npm or PyPI package an `npx`/`uvx` server runs and
  offers the newest eligible release: final, not deprecated or yanked, at least
  `[tools.mcp] update_min_age_days` (default 3) days old, and a major update only when you
  confirm it (date-based versions and releases within `0.0` never count as major; PyPI
  post-releases count as final). Servers that run a git, file or URL source, a local
  archive, an npm alias, or another registry or index (a launcher option, or
  `NPM_CONFIG_REGISTRY`, `UV_INDEX_URL` and similar in the server's environment) are left
  alone. An update restarts the server, so a tool call running at that moment fails.
  - **Check for Updates** on the MCP Server page, and **Update to …** per UI-managed server
    (`POST /v1/mcp/updates/check`, `POST /v1/mcp/servers/{id}/update`).
  - `alp add --update [NAME]` with `--check`, `--major` and `--yes` for config servers; the
    MCP Server page shows the command, with `--major` for a major update.
  - `[tools.mcp] auto_update` (off by default): `alp serve` applies same-major updates to
    pinned packages once a day and logs major ones.
  - These lookups contact `registry.npmjs.org` and `pypi.org` with the package name only
    (see `docs/telemetry.md`).
- **MCP directory search** (`[tools.mcp] directory_search`, off by default). The operator can
  look up servers to add on mcpservers.org: `GET /v1/mcp/directory/search?query=` with an
  operator session, or the `mcp_directory_search` tool in the operator's chats, where every
  suggested search waits for approval and shows the destination and the exact term. ALP sends
  only the term to `https://mcpservers.org/search` (5 second timeout, two requests at a time,
  no redirect to another site) and reads at most five candidates from the page: name, listing,
  publisher or GitHub repository, transport, authentication and access scope when stated, and
  a short description, all marked unverified. Sponsored entries and off-site links are dropped,
  and nothing is installed. Answers are cached for 15 minutes; a failed search names its
  outcome (`no_match`, `unreadable`, `throttled`, `offline`, `disabled`, `invalid_query`) with
  a link to the same search in the browser. The audit log records the outcome and result count,
  never the term. See [Directory search](docs/user-guide/mcp-external-servers.md#directory-search).

- **Google Tasks card** on the Connectors page. The connector existed but had no card.
- MCP HTTP transport errors carry the code `rate_limited` for HTTP 429, so a caller can wait
  and retry instead of treating it as a generic failure.
- `alp.connectors.oauth.SetupRequiredError`: a provider refused a request until the user
  changes their setup (an API to enable). Like `ReconnectRequiredError`, its message is shown
  unchanged.
- **Skill packages.** Every skill has a package ID: `builtin:<name>`, `workspace:<name>`
  (`./skills/<name>/` of the current project), `local:<name>` (`<skills_dir>/local/<name>/`)
  or `imported:<source>/<name>` (`<skills_dir>/<source>/<name>/`). Kinds never shadow each
  other. One service, `alp.skills.packages.SkillPackageService`, lists, installs, writes,
  syncs, validates and removes packages for `alp skill`, `/v1/skills` and the `skill_manage`
  chat tool. See [Skills](docs/user-guide/skills.md).
  - Installs and edits are staged next to the package and renamed into place, so nothing
    ever reads half a package; an interrupted write is cleaned up or rolled back the next
    time ALP opens `skills_dir`.
  - Each install writes its own record, `.source`: source, commit, digests of the upstream
    and installed files, trust tier and translated tools. A `.source` or
    `metadata.alp.source` shipped inside a package is ignored, and an imported package whose
    files changed since the install is listed with a problem and not used.
  - A package holds at most 256 files and 5 MiB, no file over 1 MiB, no symbolic links.
  - Removing a package that a managed agent is assigned is refused. Built-in and workspace
    packages cannot be removed, and only local packages can be edited.
- `alp skill new <name> --description ... --body-file <file>` writes a local package, and
  `alp skill validate <id, name or path>` checks one without using it.
- `alp skill refresh [<source>]` downloads source catalogs and is the only skill command that
  touches the network; `search`, `install` and `sync` read the cached catalog, and `install`
  and `sync` take `--refresh`. A failed refresh keeps a usable cache and says it may be
  stale.
- `alp skill install <source>:<category>/<name>` picks a category when names repeat; the
  install shows what it will copy and installs exactly that. `--replace` updates an
  installed package. `--with-scripts` prints a warning before it copies `scripts/`; only the
  CLI can import scripts.
- `alp skill sync` shows its plan (new, updated, unchanged, invalid), asks, then applies that
  plan package by package; `--dry-run` and `--yes` skip the question either way. A package
  that changed since the plan fails on its own, and nothing is applied if the source's commit
  moved.
- `/v1/skills` routes over the package service: `GET /v1/skills`, `GET /v1/skills/{id}`,
  `GET /v1/skills/sources`, `GET /v1/skills/catalog`, `POST /v1/skills/validate`,
  `POST /v1/skills/install/preview` and `POST /v1/skills/sync/preview` read; `POST
  /v1/skills/catalog/refresh`, `POST /v1/skills/install`, `POST /v1/skills/sync/apply`,
  `POST /v1/skills/local`, `PUT /v1/skills/{id}` and `DELETE /v1/skills/{id}` need an
  operator session. An edit carries the digest it read and is refused (`409`) if the package
  changed. Errors answer `{"detail": {"code", "message", "details"}}`.
- **Skills page** (`/skills`, in the sidebar after Connectors). It lists the installed skills
  by source with their problems and the agents that use each, searches the catalogs saved on
  this computer (only **Refresh Catalogs** downloads them), and installs a skill after showing
  exactly what it copies (never its scripts). **New Skill** writes a local skill; local
  skills can be edited, any skill checked for an update, and a skill no agent uses removed.
  Browsing and searching work for everyone; installing, writing, editing and removing need
  the operator session.

- **Teams.** A team is a lead managed agent and the members it hands tasks to with a
  `delegate` tool. Each membership names the member's tools (intersected with what the agent
  is granted at the time; admin and control tools are never offered), a description, whether
  it receives the lead's context, and optionally a team it leads, which it can delegate on to.
  Runs share one deadline, delegation count, set of active slots and token budget across
  every level; each delegation reserves tokens before it starts, and a run whose usage
  can't be measured dispatches nothing more. A busy member answers `busy` at once. Members on
  a cloud model need the team's `allow_remote_models`. In an interactive run members ask you
  to approve guarded actions; in a background, API or scheduled run those actions are not
  done and the run ends `review_needed`. Teams can run on a `cron` or `interval` schedule.
  Runs of a stopped process are marked `interrupted` at the next start. Each finished run is
  written to the audit log (IDs, status and counts, never the task). See
  [Teams](docs/user-guide/teams.md).
  - `alp team` creates, edits, runs, exports and imports teams: `list`, `show`, `create`,
    `edit`, `member add|update|remove`, `pause`, `resume`, `archive`, `run`, `runs`,
    `run-show`, `export`, `import` and `templates`. Every change shows its plan first.
  - `/v1/teams`: lifecycle with `dry_run` plans and `expected_revision`, templates, import and
    export, and runs (`stream: true` for server-sent events with approval cards, or a `202`
    background run; `Idempotency-Key` makes retries return the same run). Each change is
    logged with who made it. `delegation_start` and `delegation_end` carry the member's run
    as `member_run_id`, which the member's own events, approval requests included, carry as
    their `run_id`.
  - The `team_manage` control tool in operator chats lists, plans and changes teams and starts
    runs; the approval card shows each agent's model and provider, tools and the data it
    receives, and a run happens inside the chat.
  - Team templates (`format = "alp-team"`, `version = 1`) carry names and portable references
    (`local:<skill>`, `mcp:<server>`, `connector:<id>`), never IDs or credentials. Importing
    lists the agents, skills and services this install lacks and grants nothing. ALP ships a
    **Marketing** template (lead, video producer, Instagram editor, n8n automation).
  - `[teams]` sets the instance limits: `max_members`, `max_depth`, `max_delegations`,
    `max_active_delegations`, `max_root_runs`, `run_timeout_seconds`, `run_token_budget`,
    `delegation_token_reservation` and `schedule_poll_seconds`. A team's settings can only
    lower them.
  - **Teams page** in the web UI and the desktop app, next to Agents in the sidebar. It lists
    teams with their status, lead, member count and schedule (archived ones on request),
    creates and edits teams (members' tools picked from what each agent holds, remote models,
    instructions, the six run limits, schedule), and pauses, resumes, exports and archives
    them. Every change shows its plan first and offers **Review Again** after a conflict;
    archiving says it is permanent. A team's page shows who takes part in a run, its
    problems, its change log and removed members. **Run** streams the delegation tree, with
    each approval card in the task of the member that asked, and **Stop**; **Run in Background** starts a `202` run and checks on it
    while the page is open. Each start sends a new `Idempotency-Key`. Past runs show their
    task, result, reason, budget, tree and trace IDs. **Import Template** maps each member to
    an agent, links missing skills and services to the agent's tab and shows the plan. See
    [Teams](docs/user-guide/teams.md).
- Desktop command `save_text_file` saves a file the web UI made, such as an exported team,
  where you choose in the system's Save dialog. The desktop webview ignores download links.

- **Approvals for guarded tool calls.** Every tool call, made directly, through `call_tool`,
  by a skill pipeline, a managed agent or a team member, passes one guarded path: rate limit,
  the run's cancellation and deadline, its arguments, the outbound data check, the capability
  policy, the agent's live grant, the taint check, then the call's effect. ALP decides the
  effect (`read`, `write`, `send`, `admin` or `privileged`) from what the tool is; an MCP
  server's annotations are shown but never trusted. A model's call waits for your approval
  when it sends, changes ALP, runs code or commands, changes data through a connector or an
  MCP server, or is marked as requiring confirmation. A run nobody can answer doesn't wait:
  the call changes nothing and returns `approval_required`. See
  [Approvals](docs/user-guide/approvals.md).
  - Who can answer: the operator's chat in the web UI or the desktop app, a streamed
    `/v1/chat/completions` or managed-agent message sent with an operator session, and
    `alp ask`, `alp chat`, `alp agents ask` and `alp team run` on a terminal (`y`/`N`).
    Schedules, non-streamed requests, the **Run** button and the Python SDK without an
    approver can't.
  - An approval covers exactly the arguments (by digest) and the tool as it was when the
    card appeared. If the tool, the policy, the effect or the agent's grant changed in
    between, the call ends `conflict` and doesn't run. A change to an agent or a team is
    planned first, shown on the card, and applied only if planning it again gives the same
    digest.
  - A call waits up to `[security] approval_timeout_seconds` (300) and never past the run's
    deadline; at most `[security] max_approval_waiters` (8) wait at once, and others answer
    `busy`. Requests left open by a stopped server are cancelled at the next start, and one
    that was running is marked `unknown`.
  - `[security] trusted_read_tools` lists MCP tools (`mcp:<server>/<tool>`) that may run as
    reads without asking.
  - Every step of a request is written to the audit log with the request, tool, run and
    actor, never the arguments. Decisions are kept in `~/.alp/approvals.db`.
- **Approval cards.** The chat shows each request with the tool, its effect and service, the
  reason, the redacted arguments, a countdown, **Approve** and **Deny**, then how the call
  ended. A change to an agent or a team also shows the plan: a summary, what changes and the
  warnings. The **Approval Bell** lists the same requests, plans included. Streams carry
  `approval_required` and `approval_decision` events for their own run and the runs it
  started.
- **The operator session.** An API key no longer lets a client approve anything; the
  operator session does. `POST /v1/operator/session` exchanges the operator credential for a
  session (8 hours, sent in `X-ALP-Operator`), `GET` reports whether sessions and control
  tools are available, and `DELETE` ends one. `alp serve` on a loopback address without
  `ALP_OPERATOR_TOKEN` writes a new credential to `~/.alp/operator-token` (owner-only) at
  each start, prints its path and deletes it on shutdown. **Settings → Operator** signs in
  with it and shows the session, local mode and control tools.
- `/v1/approvals`: `GET /pending`, `GET /{id}`, `GET /runs/{run_id}`, `POST /{id}/approve`
  and `POST /{id}/deny`. A run's request is seen and decided only with the session of the
  operator who started the run; deciding a request that isn't pending answers `409`.
- **Control tools** (`[server] control_tools`, off by default). The operator's chat can
  manage agents (`agent_manage`), their skills, MCP servers and connectors
  (`agent_skill_manage`, `agent_mcp_manage`, `agent_connector_manage`), skills
  (`skill_manage`) and teams (`team_manage`). They are offered only on a server bound to a
  loopback address, and only to runs an operator session started, never to agents, team
  members or runs another run started. Reads run directly; every change shows its plan and
  asks.
- **Explicit grants for managed agents.** An agent uses a connector, a managed MCP server, a
  `[tools.mcp]` server (by name) or a skill only through a grant. A grant has an on/off
  state and, for connectors and MCP servers, all permitted tools or a selection; a connector
  grant also says whether `connectors_search` covers its data. Every change to an agent's
  settings or grants gives it a new revision and a history entry (`agents.db` schema version
  3), and a change prepared against an older revision is refused with `revision_conflict`.
  See [Agents](docs/user-guide/agents.md#grants-what-a-managed-agent-may-use).
  - `/v1/managed-agents`: `POST` takes `grants` and `dry_run`; `PATCH` takes `grants`,
    `expected_revision` and `dry_run`; `POST /{id}/grants` changes grants alone;
    `GET /{id}/access` shows the grants, revisions and skill readiness;
    `GET /access/ungranted` lists live agents with no grant; `DELETE /{id}` archives with
    `expected_revision` and `dry_run`. Every change returns its `plan` (diff, warnings and
    the revision it applies to).
  - `alp agents create` (with `--connector`, `--mcp`, `--config-mcp`, `--skill`), `access`,
    `grant` (with `--tools`, `--slot`, `--search/--no-search`), `revoke`, `ungranted` and
    `delete`. Changes show their plan; `--dry-run` stops there and `--yes` skips the
    question.
- **Reviewed agent edits in the web UI.** Editing an agent's instruction or model, the
  connectors switch, grant changes and archiving show ALP's plan (what changes, warnings)
  before anything changes; on the grant tabs that is **Review Changes**, then **Apply
  Changes**. An edit sends only the setting that changed, with the revision you saw; if the
  agent changed elsewhere, the dialog reloads it and offers **Review Again**.
- **Skills tab on each managed agent.** It assigns and unassigns installed skills, turns one
  on or off for the agent, shows whether the agent has what each skill needs, and binds a
  skill's MCP slots to servers, warning when the chosen server isn't granted to the agent.
- **Agents without access.** The Agents page lists, in a notice you can dismiss, the agents
  that have no skill, MCP server or connector (`GET /v1/managed-agents/access/ungranted`).
- `alp ask --yes` and `alp agents ask --yes` approve every guarded call of that command up
  front and record each one.
- **Stable desktop releases check update signatures against the app's key.** Before a
  `desktop-v*` release is published, `desktop.yml` verifies every update signature against
  `plugins.updater.pubkey` (`frontend/src-tauri/scripts/verify-updater-signature.mjs`), so
  a `TAURI_SIGNING_PRIVATE_KEY` from another key pair fails the build instead of publishing
  updates no installed app accepts. The run also warns when `APPLE_ID`, `APPLE_PASSWORD`
  or `APPLE_TEAM_ID` is set without `APPLE_CERTIFICATE`: Apple notarizes only apps signed
  with a Developer ID certificate. See [Desktop auto-update](https://github.com/devsolux/alp/blob/v1.0.0/docs/desktop-auto-update.md).
- **`make github-secrets-check` checks the release secrets on GitHub.** It starts the manual
  `release-secrets.yml` workflow on the pushed `main`, which builds and publishes nothing:
  it signs a sample with `TAURI_SIGNING_PRIVATE_KEY` and verifies it against the app's
  public key, and logs in to Apple's notary service with `APPLE_ID`, `APPLE_PASSWORD` and
  `APPLE_TEAM_ID`. The Apple check is now `scripts/ci/apple-notary-preflight.sh`, shared
  with the preflight `desktop.yml` runs before a notarized build. See
  [Checking the secrets](docs/development/release.md#signatures).

### Changed

- **Updates come from GitHub, never PyPI.** The `alp` name on PyPI belongs to another project.
  The CLI's update notice now reads the repository's `v*` release tags
  (`api.github.com/repos/devsolux/alp/git/matching-refs/tags/v`, no identifier sent).
  `alp self-update` updates the installer's git checkout and uv tools; for any other install
  it prints the installer command and exits instead of running `pip install --upgrade alp`.
  Hints for optional extras say `uv sync --extra <name>`.
- The chat box suggests creating a team ("Create a team to plan our next campaign") when
  chat can do it: you are signed in to the operator session and `[server] control_tools` is
  on. Otherwise it keeps the plain "Message ALP".
- **The web UI and the desktop app start faster.** Chat and the app shell load first; every
  other page (Agents, Teams, MCP Servers, Connectors, Skills, Dashboard, Logs, Settings, Get
  Started) loads the first time you open it. The first screen now downloads about a third
  less JavaScript, and the charts library loads only with the Dashboard. The service worker
  still caches every page, so the web UI keeps working offline.

- **New Agent shows its plan before it creates the agent.** The wizard's last button is now
  **Review Agent…**: ALP checks the new agent and shows its settings and warnings, and
  nothing is created until you choose **Create Agent**. Cancelling the review keeps what you
  typed.
- **Breaking:** managed agents use only what they are granted. Until now every tool-using
  agent got the tools of every connected connector, every active managed MCP server and
  every `[tools.mcp]` server, with `connectors_search` over everything synced. After the
  upgrade an agent has none of these until you grant them. Upgrade: list the agents to
  re-grant with `alp agents ungranted` (or `GET /v1/managed-agents/access/ungranted`; it
  lists only agents with no grant at all, so check the others with `alp agents access
  AGENT`), then grant what each one used: `alp agents grant AGENT --connector <id> --mcp
  <server id> --config-mcp <name> --skill <id>`, or `POST /v1/managed-agents/{id}/grants`
  with an operator session and `{"grants": {"connectors": [{"id": "<id>"}], "mcp": [{"id": "<server id>"}],
  "config_mcp": [{"id": "<name>"}], "skills": [{"id": "<id>"}]}}`, or the agent's
  Connectors, MCP Servers and Skills tabs. A connector must be connected before it can be
  granted.
- **Breaking:** guarded calls are no longer approved for you. The server, the desktop app and
  managed-agent streams approved every tool marked as requiring confirmation, and `alp ask`
  and `alp agents ask` did too (`alp agents ask --no-yes` turned prompts on). Now a call that
  needs approval asks the operator or doesn't run ([Approvals](docs/user-guide/approvals.md)).
  Upgrade: sign in under **Settings → Operator** to approve from chat; on the CLI answer the
  prompt, or pass `--yes` to `alp ask` or `alp agents ask` to approve a command's calls up
  front. `--no-yes` is gone.
- `[security] enforce_tool_confirmation` now has an effect: while it is on (the default), a
  model's call to a tool marked as requiring confirmation, such as `git_commit`, asks first.
  The loader used to accept it and nothing read it.
- **Breaking (HTTP API):** `PATCH /v1/managed-agents/{id}` merges `config` instead of
  replacing it: named fields change, `null` clears a field that can be cleared, and the
  others stay. Creating or editing an agent with an unknown `config` field answers `422
  unknown_config_field`, and a change with a stale `expected_revision` answers `409
  revision_conflict`; errors are `{"detail": {"code", "message", ...}}`. Upgrade: send only
  the fields you change, and `null` for one you want removed.
- **Breaking (HTTP API):** creating and changing managed agents and teams needs the operator
  session, as approvals and `/v1/skills` changes already do. An API key alone could grant an
  agent MCP servers and connectors. These requests now answer `401` without an
  `X-ALP-Operator` session (`403` on a server that offers no operator sessions) and change
  nothing:
  - `POST /v1/managed-agents`, `POST /v1/templates/{id}/instantiate`,
    `PATCH /v1/managed-agents/{id}`, `POST /v1/managed-agents/{id}/grants` and
    `DELETE /v1/managed-agents/{id}`;
  - `POST /v1/managed-agents/{id}/mcp-servers`, and `PUT` and `DELETE` on
    `/v1/managed-agents/{id}/mcp-servers/{server_id}` and `.../mcp-servers/config/{name}`;
  - `POST /v1/teams`, `POST /v1/teams/import` with `"dry_run": false`,
    `PATCH /v1/teams/{id}`, `POST /v1/teams/{id}/status` and `DELETE /v1/teams/{id}`.

  A `dry_run` of any of them, every read, runs, messages, tasks, pause and resume still need
  only the API key. The agent's and team's revision log now names the operator
  (`operator:<id>`) instead of `api`. The **Agents** and **Teams** pages say when you aren't
  signed in, and a refused **Apply** links to **Settings → Operator**. Upgrade: sign in under
  **Settings → Operator** (the desktop app does it for you). A script exchanges the operator
  credential at `POST /v1/operator/session` and sends the returned session in the
  `X-ALP-Operator` header; on the server, `alp agents` and `alp team` need no session. See
  [Approvals](docs/user-guide/approvals.md#what-needs-the-operator-session).
- **Breaking (HTTP API):** changing the MCP server catalog, an agent's messaging channels or a
  tool's keys needs the operator session too. With the API key alone, `PUT
  /v1/mcp/servers/{id}` could rewrite the command or URL of a server already granted to an
  agent, and a channel binding or a saved key changes who reaches an agent and on whose
  account its tools run. These requests now answer `401` without an `X-ALP-Operator` session
  (`403` on a server that offers no operator sessions) and change nothing:
  - `POST /v1/mcp/servers`, `PUT`, `PATCH` and `DELETE /v1/mcp/servers/{id}` and
    `POST /v1/mcp/servers/{id}/update`;
  - `POST /v1/managed-agents/{id}/channels` and
    `DELETE /v1/managed-agents/{id}/channels/{binding_id}`;
  - `POST /v1/tools/{tool}/credentials` and `DELETE /v1/tools/{tool}/credentials/{key}`.

  Reads, `POST /v1/mcp/servers/test`, `POST /v1/mcp/servers/{id}/test`, `.../refresh` and
  `POST /v1/mcp/updates/check` still need only the API key: they save no settings. The **MCP
  Server** page says when you aren't signed in and turns its changes off on a server without
  operator sessions; a refused save, channel connection or tool key links to **Settings →
  Operator**. Upgrade: sign in under **Settings → Operator**; a script sends the session from
  `POST /v1/operator/session` in the `X-ALP-Operator` header with these requests. See
  [Approvals](docs/user-guide/approvals.md#what-needs-the-operator-session).
- **Breaking (Python API):** agents and `ToolExecutor` no longer take `interactive` or
  `confirm_callback`. Approvals come from the active run's approver. Upgrade: run the agent
  inside `use_run(RunContext(..., approver=...))`, for example with a `PromptApprover` (see
  [Approvals](docs/user-guide/approvals.md#in-python)). `AgentManager.update_agent` changes
  only runtime state and raises `TypeError` for `name`, `agent_type` or `config`; change
  those through `alp.agents.service.AgentService` (`plan_update`, then `apply`).
- **Breaking (Python API):** `CallToolTool.execute()` refuses to run anything; the tool
  executor resolves `call_tool` to the tool it names and checks that tool. Upgrade: run
  `call_tool` through a `ToolExecutor`.
- **Breaking (web UI):** **Delete** on a managed agent is now **Archive Agent…**, and it shows
  what stops before it archives. It did the same (archive) before. Upgrade: nothing to do.
- **Breaking:** `[skills] active` selects the skills chat (`alp ask` and chats on `alp serve`)
  uses by package ID, and defaults to `""`, which selects none. `"*"` selects every installed
  package without problems. Chat also skips a selected package whose required tools or
  connectors it lacks, one that requires an MCP slot, and packages that share a name.
  Managed agents keep using their own assignments. Upgrade: run `alp skill list` and set
  `active` to the IDs you want, for example
  `alp config set skills.active "builtin:email-draft,local:my-skill"`, or to `"*"`.
- **Breaking:** skills placed directly in `skills_dir` (`<skills_dir>/<name>.toml`,
  `<skills_dir>/<name>/`) and the old `<skills_dir>/discovered/` folder are no longer
  loaded, and packages imported by an earlier version have no valid install record, so they
  are listed with a problem. Upgrade: move each skill you wrote to
  `<skills_dir>/local/<name>/` (a flat `<name>.toml` becomes
  `<skills_dir>/local/<name>/skill.toml`); for each imported skill, run
  `alp skill remove imported:<source>/<name>` and install it again with
  `alp skill refresh` and `alp skill install <source>:<name>`.
- **Breaking:** the `skill_manage` chat tool has the actions `list`, `info`, `search`,
  `validate`, `refresh`, `install`, `sync_preview`, `sync_apply`, `create`, `update` and
  `remove`, and takes package IDs. `load` is now `info` and `delete` is `remove`; `create`
  writes a local `SKILL.md` package and takes no steps. It is offered only in chats started
  with an operator session; its reads are `read` effects and every change an `admin` effect
  that waits for approval. It never imports scripts or confirms dangerous capabilities.
  Upgrade: nothing to do unless you call the tool directly; use the new action names.
- **Breaking:** `alp skill` commands take a package ID, or a name that only one package
  has. `alp skill update` is replaced by `alp skill refresh`; `install --url` is replaced by a
  `[[skills.sources]]` entry with `source = "github"` and `url` (its source ID is
  `github-<repository name>`); `install --force` is replaced by `--replace`; `sync`
  updates changed packages itself, so its `--force` and `--tag` are gone.
  `alp skill discover` saves each pattern as a local
  package instead of writing `~/.alp/skills/discovered/`. Upgrade: run `alp skill refresh`
  before the first `search`, `install` or `sync`, and update scripts that call the removed
  options.
- **Breaking (HTTP API):** `GET /v1/skills` answers `{skills, active, skipped,
  active_setting, enabled}` with full package records instead of names, and the placeholder
  `POST /v1/skills` and `DELETE /v1/skills/{name}` (which changed nothing) are replaced by
  the routes listed under Added. Upgrade: send package IDs and an operator session.
- The default `timezone` of `[digest]` and `[proactive]`, and the one `alp init` writes, is
  `Europe/Berlin` (was `America/Los_Angeles`). Set it to your own zone if you rely on the
  default.
- **Breaking:** Apple connectors (Notes, Calendar, Contacts, Health, Music, Reminders, Mail,
  iCloud Drive), iMessage and Hacker News connect only when you connect them. They used to
  count as connected as soon as their data was on the Mac, so their tools, writing ones
  included, could be granted to agents, and they were added to the morning digest.
  **Connect** on the card, or `alp connect <id>`, turns one on and says what to fix when ALP can't read it
  (Full Disk Access, an app that isn't installed, no data found); **Disconnect** turns it off
  and deletes what ALP indexed. `alp deep-research-setup` turns on the Mac apps you agree to
  ingest. Upgrade: click **Connect** (or run `alp connect <id>`) on each of these you want to
  keep using; what ALP already indexed stays and needs no re-indexing.
- **Breaking (web UI):** "Data Sources" is now **Connectors** everywhere: the sidebar item,
  the page, the agent's tab and the setup texts. The page moved from `/data-sources` to
  `/connectors`, with no redirect. Upgrade: update bookmarks to `/connectors`.
- Settings → API Keys is gone. Cloud keys live under Settings → Models → Cloud Providers, and
  the Tavily key under Settings → Tools. Saved keys stay where they are; nothing to migrate.
- Settings → About moved to the top of Get Started, as one centred header with the version, a
  short description and the repository and changelog links. The desktop Get Started no longer
  claims Ollama is running; it checks the server and shows how many models are on.
- The model picker (⌘K) has two tabs, **Models** and **Download**. The Cloud tab and its key
  fields are gone; **Manage Models…** opens Settings → Models.
- Settings → Models → Inference source is now **Startup source**: the source and model ALP
  starts with. **Restart Now** applies a change. A custom server source no longer has its own
  address and key fields: it uses the ones its server type has under Local Models.
- One embedder for memory, knowledge and research: every part of ALP embeds with
  `[tools.storage] embedding_model` through Ollama at `[engine.ollama] host`, which a remote
  Ollama now also serves. Vector search compares only passages the current model embedded;
  the others are found by keyword until re-embedded.
- **Breaking (Python API):** `alp.connectors.embeddings` keeps only `embed_text` and
  `decode_embedding`; `OllamaEmbedder` and `default_embedder` are gone. Upgrade: import
  `OllamaEmbedder`, `embedder_from_config` or `available_embedder` from
  `alp.tools.storage.embeddings`, and pass `host=` where you passed `base_url=`.
- **Breaking (Python API):** `alp.speech.tts.available_voices()` returns `VoiceInfo` objects
  (`id`, `name`, `language`, `gender`) instead of strings. Upgrade: read `.id`.
- **Breaking (`alp add`):** servers are saved to the file `[tools.mcp] servers` names
  (`mcp-servers.json` in the ALP home directory, owner-only), which ALP reads; before, they
  went to `~/.alp/mcp/<name>.json`, which nothing loaded. `--key` and `--args` are gone:
  secrets come from `--env NAME` / `--token-env NAME` or a hidden prompt, and arguments follow
  the name (`alp add filesystem ~/Documents`). The archived `slack`, `postgres`,
  `puppeteer` and `google-maps` templates are gone, `brave-search` uses
  `@brave/brave-search-mcp-server`, and `github` uses GitHub's hosted server. Templates pin
  an exact version: the newest release in the major line the template was tested with that
  is at least `update_min_age_days` old, or the tested release with `--offline` or when the
  registry can't be reached. Upgrade: add each server again with `alp add`, then delete
  `~/.alp/mcp/`.
- ALP's own MCP server (`MCPServer`) advertises `tools.listChanged: false`: its tool set is
  fixed, and it never sent the notification it promised.
- **Breaking:** stdio MCP servers start with a minimal environment (`PATH`, `HOME`, locale,
  temp directory, proxy and CA bundle variables) plus their configured `env`, instead of
  ALP's whole environment. Upgrade: list the variables a server needs under its `env` (or
  `alp add --env NAME`).
- MCP HTTP connections no longer follow redirects, refuse responses over 8 MB, and report
  missing, rejected or OAuth-only authentication with a clear error instead of a generic
  failure. Tool calls are never retried automatically.
- **Breaking (Python API):** `alp.mcp.loader.load_mcp_tools_from_config` is replaced by
  `create_config_runtime` / `create_mcp_runtime`, which return an `McpRuntime` that owns the
  connections (`config_tools()`, `agent_tools(agent)`, `close()`). `create_app` takes
  `mcp_runtime=` and `bind_host=` instead of `mcp_tools=` and `mcp_clients=`;
  `resolve_agent_tools` and `ResolvedAgentTools` lose `mcp_clients`; `ALPSystem` has
  `mcp_runtime` instead of `_mcp_clients`; `StreamableHTTPTransport` and `StdioTransport`
  take new keyword arguments. Upgrade: create a runtime with
  `create_mcp_runtime(config, bind_host=...)` and close it when done.

- **Breaking (`alp connect`):** it connects every connector the Connectors page can,
  with options instead of credential files: `--email`, `--password-env`, `--host`, `--port`
  and `--security` for mail, `--token-env` for tokens and API keys, `--location` for Weather
  and `--path` for Obsidian and WhatsApp. Secrets come only from a hidden prompt or the named
  environment variable. It checks credentials before saving them and exits with `1` when the
  service refuses them and `2` when an option is missing or doesn't apply, instead of
  printing the error and exiting `0`. GitHub notifications and Weather are now saved where
  those connectors read them (`github.json`, and `weather.json` with `api_key` and
  `location`). Upgrade: scripts that call `alp connect` should check its exit status.
- Email (IMAP) now counts, syncs and deletes its own indexed mail instead of Gmail's:
  disconnecting it used to delete Gmail's mail and leave its own. Upgrade: if you
  disconnected Email (IMAP) before, call `POST /v1/connectors/imap/disconnect` once, or
  connect and disconnect it on the Connectors page, to delete the mail it left behind.
- **Breaking (Outlook / Microsoft 365):** the Outlook connector signs in with Microsoft
  (OAuth 2.0, the delegated Microsoft Graph permission `Mail.ReadWrite` plus `offline_access`,
  which lets agents draft, flag and move mail; ALP never sends mail) and
  reads the inbox with Microsoft Graph delta queries, instead of IMAP with an app password,
  which Microsoft has turned off for most work, school and Outlook.com accounts. After the
  first sync, each sync fetches only new and changed mail. The Connectors card asks for the
  Application (client) ID and client secret of an app you register in Azure and shows the
  redirect URI to add to it; `alp connect outlook` opens the Microsoft sign-in (client
  credentials from a prompt or `ALP_MICROSOFT_CLIENT_ID` / `ALP_MICROSOFT_CLIENT_SECRET`),
  and `alp deep-research-setup` points to it instead of asking for an app password. Each
  sign-in uses PKCE (RFC 7636, `S256`): the consent link carries a one-time code challenge,
  and only the sign-in that opened it holds the verifier Microsoft needs to redeem the code,
  so a pasted authorization code is refused. ALP refreshes the access token; when Microsoft
  refuses the refresh token, the sync fails with "Outlook / Microsoft 365 refused the stored
  refresh token: it has expired or was revoked. Disconnect Outlook / Microsoft 365 and
  connect it again." Outlook's mail count and **Disconnect** now cover Outlook's own mail;
  the IMAP version counted and deleted Gmail's and left its own.
  The Outlook source connects to `graph.microsoft.com` and `login.microsoftonline.com`
  instead of `outlook.office365.com`, and Email (IMAP) no longer picks
  `outlook.office365.com` for Outlook.com, Hotmail and Live addresses: without a host you
  enter, it refuses them and points to the Outlook source. In Python, `OutlookConnector` no
  longer extends `GmailIMAPConnector` and takes only `credentials_path=`, and its
  `auth_url()` and `handle_callback()` refuse with a pointer to those two sign-ins.
  Upgrade: disconnect Outlook on the Connectors page (or
  `POST /v1/connectors/outlook/disconnect`), which deletes the saved app password and the
  mail indexed over IMAP, including mail an earlier Outlook disconnect left behind; register
  an app as described in
  [Outlook / Microsoft 365](docs/user-guide/channels-and-connectors.md#outlook-microsoft-365);
  then connect Outlook again. If you connected an Outlook.com, Hotmail or Live address as
  Email (IMAP), disconnect it there and connect it as Outlook.

- **Breaking (Google sources):** Gmail (with Google OAuth), Google Drive, Google Calendar and
  Google Tasks read through Google's Workspace MCP servers (`gmailmcp.googleapis.com`,
  `drivemcp.googleapis.com`, `calendarmcp.googleapis.com`, `tasksmcp.googleapis.com`, the
  `/mcp/v1self` endpoint, which never stops a sync to ask a question) instead of the Gmail,
  Drive, Calendar and Tasks REST APIs. Google Contacts stays on the People API, because the
  People MCP server can only search contacts. The Gmail messaging channel stays on the Gmail
  REST API, because the Gmail MCP server sends mail only after the user approves each
  message.
  - The Google sign-in asks for the scopes of the agent tools and no longer for full
    Calendar access: `gmail.readonly`, `gmail.compose`, `gmail.modify`; `drive.readonly`,
    `drive.file`; `documents`, `spreadsheets`, `presentations` and their `.readonly` scopes;
    `calendar.calendarlist.readonly`, `calendar.events.freebusy`,
    `calendar.events.readonly`, `calendar.events`; `chat.spaces.readonly`,
    `chat.memberships.readonly`, `chat.messages.readonly`, `chat.users.readstate`,
    `chat.users.spacesettings`; `tasks.readonly`, `tasks`; `contacts.readonly`,
    `directory.readonly`. One sign-in connects nine sources.
  - Gmail reads whole threads and skips Spam and Trash; Trash and Archive (the proactive
    agent) use `trash_message` and `unlabel_message`.
  - Google Drive indexes the text of PDFs and Office files too, not only Docs, Sheets and
    Slides, and indexes a file it can't read by its title, type and owner. After the first
    sync it asks only for files modified since the last one. A file Google fails to read is
    skipped and keeps its earlier text.
  - Google Calendar lists events with recurring events expanded and answers invitations with
    `respond_to_event`.
  - Google Tasks indexes open and completed tasks with their list, schedule and deadline.
  - A 401 renews the access token once. A 401 after that, a 403 and a 429 the retries can't
    outlast end the sync with a message that says what to change: select **Use this client
    for an AI-powered agent** on the OAuth client, or enable the product's API and MCP API.
  - The Google cards and `alp connect` describe the new setup: a **Web application** OAuth
    client with that option selected, and the MCP APIs enabled. See
    [Google sign-in](docs/user-guide/channels-and-connectors.md#google-sign-in).

  Upgrade:
  1. In the Google Cloud project of your OAuth client, enable the Gmail MCP API, Drive MCP
     API, Calendar MCP API and Tasks MCP API next to the product APIs, and for the new
     sources the Google Chat, Docs, Sheets and Slides APIs with their MCP APIs
     (`chatmcp`, `docsmcp`, `sheetsmcp`, `slidesmcp`).
  2. Open the OAuth client, select **Use this client for an AI-powered agent** and save. If
     Google doesn't let you change it on that client, or the client is of type Desktop app,
     create a Web application client with it selected and add the redirect URIs from the
     guide.
  3. Disconnect every Google source on the Connectors page and connect it again, so the
     sign-in grants the new scopes; until then, agent tools that need them answer 403. This
     re-indexes Drive with the new file types and deletes Google Tasks rows indexed as
     `gtasks-<id>`; tasks are now `google_tasks:<id>`, with the MCP server's task ids. The
     same sign-in connects Google Chat, Docs, Sheets and Slides.
- **Breaking (OAuth redirect URIs):** sign-in from the Connectors page returns to one
  callback per provider, `<server>/v1/connectors/oauth/<provider>/callback` (`google`,
  `microsoft`, `spotify`, `strava`), instead of one per card
  (`<server>/v1/connectors/<id>/oauth/callback`, now gone). All nine Google cards show and
  send the same redirect URI, so an OAuth client registered from one Google card also works
  when you connect from another; before, that ended in `redirect_uri_mismatch`. The sign-in's
  single-use `state` still authenticates the callback and records which card started it.
  `GET /v1/connectors/{id}` reports the new address as `oauth_setup.redirect_uri`.
  Upgrade: replace the old `…/v1/connectors/<id>/oauth/callback` redirect URIs with the one
  the card now shows: in your Google OAuth client
  (`http://127.0.0.1:8000/v1/connectors/oauth/google/callback`, for example), the Azure app
  registration for Outlook (`…/oauth/microsoft/callback`) and the Spotify app
  (`…/oauth/spotify/callback`). Strava checks only the callback domain. Connected sources keep
  working; the new address is needed the next time you connect.
- **Breaking (Python API):** `GmailConnector.sync()` takes `unread_only=True` instead of
  `query_extra="is:unread"`. `alp.connectors.google_auth` keeps `exchange_google_code`
  and adds `google_connected`, `google_auth_url` and `refresh_google_token`;
  `GoogleAuthError`, `current_access_token`, `refresh_access_token` and `call_with_refresh`
  are gone. Upgrade: call Google APIs through `alp.connectors.oauth.call_with_token_refresh`
  with `refresh_fn=refresh_google_token`, or through
  `alp.connectors.google_mcp.GoogleMcpSession`. The HTML-to-text helper of Gmail and Outlook
  moved to `alp.connectors.html_text.html_to_text`.

### Removed

- **PyPI publishing.** Releases ship from GitHub only: a `v*` tag deploys the docs site with
  `install.sh` and builds the desktop edge release. `pypi-publish.yml` and
  `make github-release-dry-run` are gone, and `autotag.yml` no longer starts a PyPI upload.
- **Breaking (HTTP API):** `GET /v1/agents`, `POST /v1/agents`, `DELETE /v1/agents/{id}` and
  `POST /v1/agents/{id}/message`, which spawned and messaged short-lived agents. Upgrade: use
  managed agents (`/v1/managed-agents`) or teams.
- **Breaking:** the `agent_spawn`, `agent_send`, `agent_list` and `agent_kill` tools
  (`alp.tools.agent_tools`). Upgrade: remove them from agents' tool lists and `[tools]
  enabled`; manage agents with `alp agents`, the Agents page or the operator's control tools.
- `alp.server.stream_bridge`. Streams carry run events through `alp.server.runs`.
- **Breaking:** the `[skills]` keys `index_repo`, `index_dir` and `sandbox_dangerous`. Nothing
  read them: skills come from `[[skills.sources]]`, and the check for dangerous capabilities
  always runs. The skill index module (`alp.skills.index`) and the `indexed` trust tier, which
  only that index could grant, are gone too. Upgrade: delete the three keys from
  `config.toml` (ALP warns about keys it doesn't know).
- **Breaking:** the `[skills]` keys `auto_discover`, `auto_sync`, `nudge_interval` and
  `max_depth`, the `[[skills.sources]]` key `auto_update`, and the data-boundary scan's
  `skills-auto-sync-enabled` finding. Nothing read them: skills change only when you install,
  sync, write or remove them. Upgrade: delete the keys from `config.toml`.
- **Breaking (Python API):** skill APIs that nothing in ALP called, or whose options did
  nothing:
  - `alp.skills.discover_skills`, `to_skill_manifests`, and `SkillManager.discover()`,
    `find_installed_paths()`, `remove()` and `discover_from_traces()`
  - the `verify_signature`, `public_key` and `scan_for_injection` options of `load_skill`,
    `SkillManifest.signature` and `SkillManifest.manifest_bytes()`
  - `compute_capability_union`, `validate_capabilities` and
    `SkillExecutor(allowed_capabilities=...)`
  - the `capability_policy` argument of `SkillManager`

  `SkillOptimizer.optimize()` takes the installed skill names instead of a `SkillManager`.
  Upgrade: build a manager with `skill_manager_for(packages, bus, overlay_dir=...)` or
  `SkillManager(bus, manifests, overlay_dir=...)`; list and remove packages with
  `SkillPackageService.list()` and `.remove()`; find skills in traces with `alp skill
  discover` or `SkillDiscovery`; pass `installed_skill_names(config)` to the optimizer; and
  give the capability policy to the `ToolExecutor` that runs the skill tools, which checks a
  skill's declared capabilities and every tool it calls.
- `GET /v1/memory/config`. Upgrade: read the memory context settings from `GET /v1/settings`
  and the backend from `GET /v1/memory/stats`, which answers `503` with the cause when memory
  can't start.
- The executor's fallback that offered every MCP tool to an agent whose toolkit came up empty.
  An agent now gets exactly the MCP tools it is granted.
- The tool specs the Google connectors listed but nothing implemented: `gmail_search_emails`,
  `gmail_get_thread`, `gmail_list_unread`, `gdrive_search_files`, `gdrive_get_document`,
  `gdrive_list_recent`, `calendar_get_events_today`, `calendar_search_events`,
  `calendar_next_meeting`, `contacts_find` and `contacts_get_info`. The Google agent tools
  replace them.
- `alp.connectors.oauth.resolve_google_credentials`: each Google connector reads only its own
  token file.
- **Breaking:** the `calendar_upcoming` and `calendar_search` tools
  (`alp.tools.apple_calendar`). Agents get `apple_calendar_upcoming` and
  `apple_calendar_search` while Apple Calendar is connected. Upgrade: remove
  `calendar_upcoming` and `calendar_search` from any agent's tool list in your config.
- **Breaking (Python API and HTTP API):** `BaseConnector.mcp_tools()` and the `mcp_tools`
  field of `GET /v1/connectors/{id}`. The specs listed tools nothing ran
  (`slack_search_messages`, `notion_get_page`, `dropbox_get_file`, `outlook_list_unread`,
  `granola_get_note`, `imessage_search_messages`, `whatsapp_get_chat` and others). Upgrade:
  implement `agent_tools()`, which returns runnable `ConnectorTool`s, and read the `tools`
  list (`name`, `description`, `writes`) and `syncs` from the detail endpoint.

### Fixed

- The desktop installation guide now reflects first-run setup and how the app starts ALP.
- The empty chat's greeting follows the time of day: "Good morning" from 5:00, "Good
  afternoon" from 12:00 and "Good evening" from 18:00 until 5:00. It said "Good morning"
  after midnight, and it changed only when the chat redrew; now it changes at the boundary
  and when the window comes back into view.
- Importing a skill translates Claude Code tool names only into tools ALP has: `Edit` and
  `MultiEdit` become `apply_patch`, `Glob` and `Grep` become `shell_exec`, and `WebFetch`
  becomes `http_request` (it was `web_search`). `Task` and `NotebookEdit` stay as written and
  show up in the skill's `missing_tools`. They used to become `file_edit`, `file_glob`,
  `file_grep`, `delegate_agent` and `notebook_edit`, which don't exist.
- A skill whose folder holds more than its definition (`references/`, `scripts/`, `assets/`)
  names that folder when it runs, so the agent can open the files its instructions link to.
- `alp skill sync` says why it skipped a skill, not only when the skill needs
  `--yes-dangerous`.
- `alp skill bench` runs its skill conditions with every installed skill package (or the
  `active_skills` you set), not with whatever `[skills] active` selects, which could be
  nothing. A run no longer changes the configuration other code in the same process reads.
- `alp skill optimize` and `[learning.skills] auto_optimize` optimize only installed skills.
  A skill name found in traces but not installed is reported as `not_installed`, and never
  names an overlay file.
- `alp skill discover` saves each skill it finds as a `local:` package, which `alp skill
  list` shows and agents can be assigned.
- `alp skill show-overlay` reads the overlay folder `[learning.skills] overlay_dir` names,
  the one the optimizer writes to.
- A Google source whose refresh token Google refuses now asks you to disconnect it and
  connect it again, like the other OAuth sources, instead of failing with "Google token
  refresh failed". Google Contacts no longer finishes an empty sync without a stored token.
- The Google Drive, Calendar and Contacts cards asked for a "Desktop app" OAuth client, and
  the Drive card showed a sample callback address; all Google cards now give the same setup.
- Connector syncs no longer break when the last sync time and a source's dates are in
  different time zones. News / RSS raised `TypeError` on every incremental sync, GitHub
  notifications sent an invalid `since`, and Obsidian, WhatsApp and Apple Music failed when the
  morning digest asked for recent items. Google Calendar, Granola, Notion and Apple Health no
  longer shift their sync window by your UTC offset.
- Connector syncs now save the position a connector reports. An interrupted sync resumes from
  the last stored page instead of starting over, and Dropbox fetches only what changed since
  its last sync. A saved position the service no longer accepts is dropped after one failed
  sync, so the next sync starts over. Google Calendar no longer reuses one calendar's page
  token for the others.
- An agent's **Connectors** tab stopped after you entered an OAuth app's client ID and
  secret: Google Drive, Google Calendar, Google Contacts and Outlook never opened the
  provider's sign-in page and stayed unconnected. The tab now opens the sign-in page, as the
  **Connectors** page does, says so while it waits, and shows the source as connected once
  you approve access.
- The Slack connector guide asked for a bot token (`xoxb-`), which the connector rejects; it
  now explains the user token (`xoxp-`) and its scopes. The connector guides point to the
  **Connectors** page instead of the old Channels tab, and Email (IMAP), Apple Calendar and
  Apple Contacts have setup sections.
- A mail sync (Gmail with an app password, Email (IMAP)) whose sign-in the server rejected
  finished as if nothing were new. It now fails with "The … server rejected the
  sign-in. Disconnect … and connect it again." A server that won't list the Inbox, or a
  reconnect that fails mid-sync, also fails the sync instead of reporting it complete, and a
  network or DNS error no longer marks the mailbox disconnected.
- A Dropbox download that hit a rate limit, a server error or a network error replaced the
  file's indexed text with its name. The sync now fails and keeps the text; only a file
  Dropbox can't serve is indexed by name. An expired pasted Dropbox token asks you to
  reconnect instead of indexing every file as a placeholder.
- Strava and Spotify refresh expired access tokens (Strava never called its refresh and
  Spotify had none), and a refused refresh asks you to reconnect. Strava read only the first
  50 activities since the last sync and shifted activity times by the athlete's UTC offset;
  it now reads every page and uses the UTC start time.
- The Connectors page could stall the whole server: listing sources, their details and sync
  status, connecting, disconnecting and the OAuth callback ran blocking work (Apple Music's
  status check, keychain reads, credential checks over the network) on the event loop. A
  "reconnect" message is now shown as written instead of a generic "Authentication failed".
- The Obsidian vault and the WhatsApp export folder are saved
  (`~/.alp/connectors/obsidian.json` and `whatsapp.json`, owner-only) and survive a restart.
  The WhatsApp card asked for Meta Cloud API credentials, so WhatsApp could not be connected
  from the app; it now asks for the folder of chat exports. WhatsApp message times are read
  in this computer's time zone instead of as UTC.
- WhatsApp read only the 12-hour Android export layout (`1/15/24, 10:30 AM - Alice: Hi`), so
  iPhone exports (`[15/01/2024, 10:30:00] Alice: Hi`), 24-hour exports and dotted dates
  (`15.01.24, 10:30`) came out empty. It now reads all of them, including the invisible marks
  iPhone adds and the narrow space before AM/PM, and skips WhatsApp's own notices instead of
  gluing them to the message above. The day/month order is chosen once per chat instead of
  per line, which had mixed the two within one chat. To index the chats that came out empty,
  disconnect WhatsApp and connect it again with the same folder: a plain sync skips chats
  with no message since the last sync.
- An Obsidian note's frontmatter could replace the `source` and `url` of its search results.
  Connector metadata now never overwrites those fields. The Obsidian card says which files are
  indexed (`.md`, `.markdown`, `.txt`, hidden folders skipped) and how to copy a path in
  Finder.
- OAuth setup on the Connectors page shows the redirect URI to register for this server; the
  Spotify hint named the CLI's `127.0.0.1:8888` callback. Apple Calendar has its own card, and
  the agent's Connectors tab uses the same icons as the Connectors page.
- `alp deep-research-setup` showed tokens and app passwords as you typed them, asked Slack for
  a bot token the connector refuses, and stopped with a traceback when a credential was
  refused. It now hides secrets, asks for the email address separately and for a Slack user
  token (`xoxp-`), and offers the list again after a refusal.
- Depending on import order, the weather, digest and knowledge tools (`get_weather`,
  `digest_collect`, `knowledge_search`, `knowledge_sql`, `scan_chunks`) could silently fail to
  register.
- `handle_callback` of Gmail, Google Drive, Google Calendar and Google Contacts saved the
  authorization code as the access token, so the source showed connected with a token Google
  refuses; it now exchanges the code for tokens. Google Tasks had no `handle_callback` and
  refused a pasted code with "does not use OAuth"; it now exchanges it the same way. Drive,
  Calendar and Contacts no longer take a `client_id:client_secret` pair there; the
  Connectors page and `POST /v1/connectors/{id}/connect` still do. Their `auth_url()` and the
  code exchange now both use `http://127.0.0.1:8789/callback`; before, the consent URL named
  `http://localhost:8789/callback` and Google refused the exchange with
  `redirect_uri_mismatch`. Upgrade: if you registered the `localhost` address as the docs
  said, add `http://127.0.0.1:8789/callback` to your Google OAuth client.
- `alp connect --disconnect` deleted only the credentials: the indexed content stayed
  searchable and the sync position made a later connect resume where the old one stopped. It
  now runs the same purge as **Disconnect** on the Connectors page, keeps a source another
  connected connection shares (Gmail's two), and exits with `1` when the source is unknown or
  a step fails instead of printing the error and exiting `0`. Upgrade: to delete what an
  earlier CLI disconnect left behind, run `alp connect --disconnect <source>` again or connect
  and disconnect the source on the Connectors page.
- Notion and Dropbox saved a pasted secret or token without checking it, so a mistyped or
  expired one showed as connected until the first sync failed. Connecting now checks it with
  one request (Notion `GET /v1/users/me`, Dropbox `users/get_current_account`), shows why it
  was refused without repeating it, and keeps the saved one.
- `POST /v1/connectors/notion/connect` with the secret in `token` (instead of `code`) kept it
  in memory only: unchecked, and gone after a restart. The endpoint no longer sets a
  connector's private fields; every pasted credential goes through the connector's own check
  and is saved, and a connector without a connect route answers `400`.
- The `dense`, `faiss` and `hybrid` memory backends failed to start from `alp serve` and other
  entry points, which passed them arguments they don't take. One factory
  (`alp.tools.storage.factory.create_memory_backend`) now builds memory backends everywhere,
  with the configured embedder.
- Changing the voice engine while ALP was still starting the previous one could keep the old
  engine; an empty `voice_id` now uses the engine's default voice.
- Discovery, `alp doctor` and `alp serve` ignored `host` under `[engine.lmstudio]`,
  `[engine.vllm]` and the other hosted engines and always used the default address.
- `alp gui` opened the web UI before the API server answered, so the Vite dev server logged
  `http proxy error` until it did. It now waits for the server, reports a server that stopped,
  and the dev proxy answers `503` with a short JSON reason and logs one line per outage
  instead of a stack trace per request. The proxy targets `127.0.0.1`, so `localhost`
  resolving to `::1` no longer breaks it.
- `[tools.mcp] servers` entries ignored `env` for stdio servers; it now applies, and `cwd` sets
  the working directory.
- `alp ask` never closed its MCP connections, and `alp chat` leaked them when tool discovery
  failed. Closing a stdio MCP server now also closes its output pipes.
- An agent archived by setting its status (not only through delete) could still use its MCP
  servers. An archived agent now uses no MCP server or connector, and keeps its grants.
- Slack syncs failed silently. A failed `auth.test` let a sync go on with an empty workspace
  name, which re-keyed and duplicated every message; a refused token or channel list ended as
  a successful sync of 0 messages; and an HTTP error skipped a channel. Each now fails the
  sync with the reason. A channel the token lacks a scope for is skipped and the sync then
  fails naming the scope. Member names are read past the first page, and each sync after the
  first reads only messages posted since the last one (the digest too).
- Notion indexed only the first 100 blocks of a long page; it now reads them all and waits
  out rate limits (HTTP 429). A missing or refused secret fails the sync and asks you to
  reconnect instead of syncing nothing.
- GitHub notifications synced only the first 50 notifications and linked to `api.github.com`;
  it now reads every page and links to the page on github.com. Requests name GitHub API
  version `2022-11-28`. The docs asked for a fine-grained token, which GitHub's notifications
  API refuses; they now ask for a classic token with the `notifications` scope.
- Dropbox downloaded text files of any size whole; files over 2 MB are now indexed by name.
  A token without a permission the sync needs names that permission instead of saying the
  token expired.
- Granola listed its first page forever when the API reported more notes without a new
  cursor; the sync now fails instead.
- An Obsidian note deleted during a sync failed the whole sync; it is now skipped.
- Apple Calendar, Contacts, Notes and iMessage synced nothing, without saying why, when macOS
  refused access (no Full Disk Access); they now fail with the reason. A sync time without a
  time zone is read as local time. Apple Calendar's search treated `%` and `_` as wildcards.
- iMessage lost the text of messages macOS stores only in their formatted form
  (`attributedBody`). Upgrade (optional): disconnect and connect iMessage to index them.
- Apple Music ran a script for up to 10 seconds whenever its connection state was shown,
  found the library only on English Macs, and a sync while Music was closed reported success
  with nothing; it now checks a file, finds the library by kind and fails with a message.
- Apple Health opened the Health database read-write; it now opens it read-only, groups days
  in this Mac's time zone and stores times with a time zone. Upgrade (optional): disconnect
  and connect Apple Health to re-index its days.
- Apple Contacts failed to report whether it was connected when macOS refused access to its
  accounts folder (no Full Disk Access).
- In processes that imported ALP's MCP client first, as the CLI does, no Google connector
  was registered: `alp connect` and `alp connect --list` did not know Gmail, Drive or the
  other Google sources. They now register in every process.
- The morning digest never showed a Slack message's channel, and showed the current weather
  as "?°F".
- Gmail (app password) and Email (IMAP) ignored the last sync time, so every sync and the
  morning digest read the whole Inbox and the digest showed old mail. Each sync after the
  first now reads only mail that arrived since the last one. Bodies in other character sets
  than UTF-8 came out garbled, HTML-only mail kept its markup, and a text attachment could be
  taken for the body. A mailbox replaced during a sync (new UIDVALIDITY) ended the sync as a
  success; it now fails. Participants are the sender's and recipients' addresses, and the
  thread is the thread's first message. Email (IMAP) also detects MSN and country
  Outlook.com, Hotmail and Live domains (`hotmail.co.uk`, `outlook.de` and so on) and refuses
  `outlook.office365.com` and `imap-mail.outlook.com` as the host. Upgrade (optional): to
  re-index mail synced before, disconnect and connect Gmail (app password) or Email (IMAP).
- News / RSS skipped a failing feed without a word, reported success when every feed failed,
  stopped the whole sync on a feed that wasn't XML, kept HTML in summaries and took an Atom
  feed's first link, often its `self` link. A failing feed is now named in the status, and
  the sync fails only when every feed does.
- Oura read only the first page of each kind of data, kept one sleep period per day (a nap
  replaced the night), could miss today's data, and a revoked token did not ask you to
  reconnect.
- Spotify stopped on a removed track or an artist without a name. Hacker News, Weather,
  Spotify and Oura stored times without a time zone. Strava results link to the activity.
- A Google source you disconnected showed as connected again in a new session (after a
  restart, in `alp connect --list`), because it fell back to the token in the shared
  `google.json`. Each Google source now reads only its own token, so disconnecting one leaves
  the others connected and the disconnected one stays disconnected.

### Security

- Server:
  - Without an API key, the server answers only requests addressed to `localhost`, a
    `*.localhost` name or a loopback IP (`400 Invalid Host header`), and refuses requests and
    WebSocket handshakes whose `Origin` is neither local nor listed in `[server].cors_origins`
    or `ALP_CORS_ORIGINS` (`403`, or close code 1008). This blocks cross-site requests, DNS
    rebinding and cross-site WebSocket hijacking. Routes under `/webhooks/` skip the Host
    check; set `ALP_API_KEY` to reach the server under another name.
  - Binding any non-loopback address, including `alp serve --host ""`, requires an API key.
  - OAuth connector sign-in starts with `POST /v1/connectors/{id}/oauth/start`, which returns
    `{"auth_url": ...}`. The URL carries a single-use `state` that expires after 10 minutes,
    and the callback rejects any other value. The callback is the only `/v1` route open
    without the API key, and it escapes the provider's `error` value and exception text. The
    desktop app opens the consent page in the system browser.
  - The Gemini API key is sent in the `x-goog-api-key` header, not in the URL, so HTTP error
    messages do not contain it.
  - `POST /api/digest/schedule` accepts only a valid cron expression.
  - Approve and deny return `409` unless the action is still pending.
  - Webhooks check the channel secret before parsing the body, compare secrets as bytes and
    answer `400` to malformed payloads.
- Tools:
  - `http_request` sends header values as written, with no `$VAR` expansion from the process
    environment. It checks every redirect hop for SSRF, including on the Rust side, and drops
    `Authorization` and `Cookie` headers when a redirect changes origin.
  - The browser tools refuse a redirect that lands on a private host.
  - `code_interpreter` and `repl` share the same code checks and block escapes through module
    members and frame or generator attributes. `repl` does not import `operator`, `string`,
    `typing`, `functools`, `enum`, `dataclasses` or dotted modules, and has no `getattr`,
    `setattr`, `vars` or `globals` builtins.
  - `skill_manage` rejects names with path separators.
  - `git_log` accepts only a positive integer `count`.
  - `memory_index` refuses sensitive files named directly or through a symlink.
  - Read-only `db_query` rejects a query that has more than one statement.
  - Template and workflow expressions cap `**` and repetition and refuse `%` formatting.
  - The SSRF blocklist matches metadata host names that end in a dot.
  - The scheduler validates its input: a `once` value with a UTC offset is converted to UTC,
    one without an offset is read as UTC, and an invalid value, or an `interval` that is not a
    positive finite number, is rejected.
- Command line:
  - `alp connect` writes tokens owner-only (0600).
  - `alp vault` stops with an error if the vault cannot be decrypted.
  - `alp auth create-key` and `revoke-key` change only `[server.auth] api_key` and write the
    config owner-only.
- Config: an explicit `[server]` field, such as `host`, overrides the security profile.
- Desktop app. The webview is treated as untrusted: script injected through rendered model
  output cannot start processes or reach remote hosts.
  - The `default` capability (window `main`) has no `shell` execute, spawn, stdin or kill
    permission, no `updater:`, `global-shortcut:` or `autostart:` permission, and only
    `process:allow-restart`. `shell` open accepts `https:` URLs only. The app starts Ollama and
    `alp serve` from Rust.
  - The content security policy allows `connect-src` to `'self'`, Tauri IPC, and `localhost`
    and `127.0.0.1` over `http:` and `ws:`, and to no remote host. `script-src` has no
    `'unsafe-inline'`; `object-src 'none'`, `base-uri 'self'` and `form-action 'self'` are set.
  - Commands that call the ALP server accept only an `http://` URL on `localhost` or
    `127.0.0.1`, with no credentials, query or fragment, and follow redirects only while the
    target stays local. `transcribe_audio` limits recording size, file names, hotwords and
    language codes; `fetch_traces` caps `limit` at 500. `set_inference_source`,
    `save_cloud_key` and the Ollama model commands validate their arguments.
  - The setup checks `detect_ollama`, `check_inference_endpoint` and `check_cloud_key` run in
    Rust, validate their arguments, follow no redirects, cap what they read and never return or
    log a key. The cloud-key reload does not follow redirects.
  - Cloud API keys are kept in the platform's credential store (`keyring` 4); commands report
    whether a key is present, never its value.
  - Stopping, resetting or quitting the app stops the whole backend process group.
  - **Updates are stable releases only.** The app installs a `desktop-vX.Y.Z` release newer
    than itself, never an edge or dev build, an older version or the same one. The rule is
    enforced in Rust whatever the update manifest says. The webview calls `check_for_update`
    and `install_update`, which take no endpoint, proxy, target or header. Only `desktop-v*`
    builds are signed for the updater. See [Desktop Auto-Update](https://github.com/devsolux/alp/blob/v1.0.0/docs/desktop-auto-update.md).
- Web UI: links in answers open in a new tab, or in the system browser in the desktop app. The
  desktop app opens only `https` links.
- Desktop releases:
  - Every download is signed. Each platform signs natively when its secrets are set (Apple
    Developer ID with notarization, Windows Authenticode from `WINDOWS_CERTIFICATE`). Every
    other download, and the Linux packages always, gets a keyless Sigstore cosign bundle
    (`<file>.sigstore.json`); a macOS build without the Apple secrets is ad-hoc signed and gets
    a bundle. See Downloads → Verify a download.
  - The workflow verifies each native signature after the build (`codesign`, `stapler`,
    `spctl`, `Get-AuthenticodeSignature`) and each bundle before upload.
  - A stable release without `TAURI_SIGNING_PRIVATE_KEY` stops before the build.
  - The release jobs have time limits, and the Rust toolchain comes from `rust-toolchain.toml`
    through the runner's rustup.
- The desktop webview gets one new permission, `allow-save-text-file`, for the
  `save_text_file` command. The webview passes only a file name and the text: the person
  picks the folder in the native Save dialog, which also asks before replacing a file, and
  cancelling writes nothing. The command refuses a name with a path, a leading dot, control,
  reserved or bidirectional characters, more than 120 characters or an extension other than
  `.toml`, and text over 1 MiB. The webview still has no file system permission and no Save
  dialog of its own.
- **An API key can't approve.** Approving a guarded call takes an operator session, and a
  run's request can be decided only by the operator who started the run. The launcher's
  `ALP_OPERATOR_TOKEN` must be at least 24 characters and is removed from the server's
  environment once read, so no shell tool or MCP server inherits it. After 10 wrong
  credentials in a minute, exchanges are refused until the minute has passed.
- Approvals are bound to the call's argument digest and the tool's revision (its name,
  description, parameters, capabilities and server), and the capability policy, effect and
  grant are checked again after the decision. An approved request is claimed once,
  atomically, before it runs. ALP stores a redacted preview of the arguments and their
  digest, never the arguments, and the audit log holds neither.
- MCP tool calls count as writes and ask first whatever the server's `readOnlyHint` says.
- Control tools are offered only on a loopback-bound server, to runs an operator session
  started, and never to a run another run started. Called anywhere else, they refuse with
  `control_disabled`.
- The desktop app sends its operator credential only to its own server: when the web UI's
  API base has the same scheme, host and port as the server the app started. Pointed at
  another server, even another port on this computer, the app doesn't sign in on its own.
- **Breaking:** the install check for dangerous skill capabilities looked for
  `shell:execute`, `network:listen` and `filesystem:write`, labels no ALP tool uses, so a
  skill asking for `code:execute` or `file:write` installed without confirmation. Installing
  an unreviewed skill that asks for `code:execute`, `file:write` or `system:admin` now needs
  `--yes-dangerous`, and a skill that names a capability ALP doesn't define is refused.
  Upgrade: change `required_capabilities` in your own skills to ALP's labels (see
  [Skills](docs/user-guide/skills.md#capability-enforcement)).
- The desktop webview may now save five more fixed keychain entries, the optional keys of the
  OpenAI-compatible servers: `LMSTUDIO_API_KEY`, `VLLM_API_KEY`, `SGLANG_API_KEY`,
  `LLAMACPP_API_KEY` and `MLX_API_KEY`. `set_server_host` accepts only those five engines and
  an `http`/`https` address without credentials, query or fragment. No capability or CSP
  changed.
- The desktop webview may also save three speech keys in the keychain: `DEEPGRAM_API_KEY`,
  `CARTESIA_API_KEY` and `ELEVENLABS_API_KEY`. Like the others, they are fixed names the shell
  checks, and the webview can't read them back. No capability or CSP changed.
- MCP server tokens, environment values and URL query strings (which often carry API keys)
  set in the UI are stored owner-only in `~/.alp/mcp-secrets.json`, referenced from
  `agents.db`, and never returned by the API, logged, traced or shown to a model. Server URLs
  are listed with query values masked (`?api_key=***`), and config-file servers with origin
  and program name only.
- On a network-reachable `alp serve` the MCP Server page can't start programs or reach
  private, loopback, link-local or metadata addresses (`[tools.mcp] management`).
- Desktop app commands are deny-by-default. `build.rs` declares every command to Tauri's ACL,
  and the `default` capability (window `main`) grants each one by name (`allow-<command>`),
  so a window or webview without that capability can call none of them. Before, any local
  webview could call every command. The new `operator_bootstrap` command is granted to `main`
  only and checks the caller's label in Rust too. It returns the operator credential only
  while the server the app started is running and ready, and `null` when the app is attached
  to a server it didn't start. No CSP changed.

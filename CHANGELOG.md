# Changelog

All notable changes to ALP are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

---

## [Unreleased]

### Added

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

### Changed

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

### Removed

- `GET /v1/memory/config`. Upgrade: read the memory context settings from `GET /v1/settings`
  and the backend from `GET /v1/memory/stats`, which answers `503` with the cause when memory
  can't start.

### Fixed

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

### Security

- The desktop webview may now save five more fixed keychain entries, the optional keys of the
  OpenAI-compatible servers: `LMSTUDIO_API_KEY`, `VLLM_API_KEY`, `SGLANG_API_KEY`,
  `LLAMACPP_API_KEY` and `MLX_API_KEY`. `set_server_host` accepts only those five engines and
  an `http`/`https` address without credentials, query or fragment. No capability or CSP
  changed.
- The desktop webview may also save three speech keys in the keychain: `DEEPGRAM_API_KEY`,
  `CARTESIA_API_KEY` and `ELEVENLABS_API_KEY`. Like the others, they are fixed names the shell
  checks, and the webview can't read them back. No capability or CSP changed.

## [1.0.0] - 2026-12-04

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
- **Command line:** `alp` shows a one-line notice when PyPI has a newer stable release, never
  a pre-release. `ALP_NO_UPDATE_CHECK=1`, `CI=true` or `[updates] auto_update = false` turn it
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
    builds are signed for the updater. See [Desktop Auto-Update](docs/desktop-auto-update.md).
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

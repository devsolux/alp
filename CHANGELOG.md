# Changelog

All notable changes to ALP are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

---

## [Unreleased]

### Added

- **App languages.** The web and desktop interface supports English, Turkish, German, French,
  Italian, Dutch, Russian and Arabic. By default, ALP uses the first supported language in your
  device or browser preferences and falls back to English. Choose a language during desktop setup
  or in Settings → Appearance. ALP saves your choice locally and follows your device again when
  you select Automatic.
  German and Turkish use informal singular address, and Arabic uses right-to-left layout and navigation.
  Counts, numbers, prices and dates follow the chosen language, and keyboard shortcuts keep
  working on layouts that type non-Latin letters, such as Russian and Arabic.
  See [Using the app](docs/user-guide/app.md#language-appearance-and-accessibility).
- **Dictation language.** The speech API now honors the server's `[speech].language` setting
  when the request does not specify a language. An empty setting continues to use detection.
- **Settings → About** is a centered card with the app icon, the version, a short description
  and links to the repository and the changelog. In the desktop app the links open in the
  system browser.
- **App icon.** A new icon, a cyan "A" with an agent node on a dark tile, replaces the old
  artwork everywhere:
  - the desktop bundles for macOS, Windows and Linux
  - the PWA icons, now with a maskable icon for Android home screens
  - the favicon and the Apple touch icon
  - the docs site's logo and favicon
  - Settings → About and the first-run setup screen

  On macOS the menu bar shows a template glyph that follows light and dark mode. The README
  and the docs' link previews show a matching banner.
- **Redesigned app interface**, reviewed against Apple's Human Interface Guidelines and WCAG
  2.2 AA. See [Using the app](docs/user-guide/app.md) and the
  [design system](docs/development/design-system.md).
  - **Look:** quiet system neutrals, with the icon's cyan kept for primary actions, selection
    and live activity. The animated grid, glows and blinking HUD decoration are gone.
  - **Sidebar:**
    - Main sections at the top.
    - The current model shows where it runs, Local or Cloud, as the server reports it.
    - Chats are grouped by date (Today, Yesterday, Previous 7 Days…).
    - Settings and Get Started sit at the bottom.
  - **Chat:**
    - A toolbar with the chat's title.
    - A composer with Deep Research, dictation and send in one place. You can keep typing
      while an answer streams.
    - Each answer shows its actions and how it was made on one line.
    - **Jump to Latest** appears after you scroll up.
  - **Model picker:**
    - Proper tabs.
    - Each model shows where it runs. Downloaded models can be deleted from here.
    - Cloud models say that messages go to their provider.
    - Deleting a downloaded model asks first.
  - **Settings** is grouped like macOS System Settings: Appearance, Connection, Models, Model
    Defaults, API Keys, Memory, Voice, Keyboard Shortcuts, Data, Updates and About. Every field
    has a label, and the theme picker works with the arrow keys. Updates and the inference
    source appear only in the desktop app, where they work.
  - **Agents, Data Sources and first-run setup** use the same controls and colours as the
    rest of the app. Tabs, menus and the New Agent dialog work from the keyboard.
  - **Undo** after deleting a chat. Notifications appear at the top of the window, clear of
    the message field.
  - **Confirmations** before irreversible actions, in place of the browser's `confirm()`
    popup:
    - deleting an agent, including from its card menu, which used to delete at once
    - removing a messaging channel's saved credentials
    - disconnecting a data source, which deletes what ALP indexed from it. When Gmail is
      connected both with an app password and with Google OAuth, disconnecting one keeps the
      mail, and the confirmation says so.
    - deleting all conversations, and importing conversations over existing ones
    - removing a cloud API key
  - **Keyboard shortcuts:**
    - ⌘, opens Settings.
    - ⇧⌘O starts a new chat (⌘N too in the desktop app).
    - ⌘. or Esc stops an answer.
    - Shortcuts show ⌘ on macOS and Ctrl elsewhere.
  - **Accessibility:**
    - A visible focus ring on every control.
    - Labels on icon-only buttons.
    - Screen readers hear when an answer starts and ends, and hear errors and progress.
    - A hidden sidebar leaves the tab order.
    - Status is never shown by colour alone.
    - The energy chart has a caption and a text summary.
    - The app follows Reduce Motion, Increase Contrast and forced-colours modes.
- **`GET /v1/models` says where each model runs.** Every entry has a `location` field,
  `"local"` or `"cloud"`, taken from the engine that serves the model:
  - Ollama and ALP's other local engines are `local`; LiteLLM is `cloud`.
  - NVIDIA NIM is `local` when its base URL (`NIM_HOST`) is a loopback or private-network
    address and `cloud` otherwise, including NVIDIA's hosted `integrate.api.nvidia.com`, the
    default.

  The app labels models from this field, so a hosted NIM now shows as Cloud instead of
  "NVIDIA NIM". See [Using the app](docs/user-guide/app.md#choosing-a-model) and the
  [API server reference](docs/deployment/api-server.md#get-v1models).

### Changed

These changes break existing setups. Each entry gives the upgrade step.

- **Keyless server: local hosts and origins only.** Without an API key, the server answers only
  requests addressed to `localhost`, a `*.localhost` name or a loopback IP (`400 Invalid Host
  header`). Requests and WebSocket handshakes whose `Origin` is neither local nor listed in
  `[server].cors_origins` or `ALP_CORS_ORIGINS` are refused (`403`, or close code 1008). This
  blocks cross-site requests, DNS rebinding and cross-site WebSocket hijacking.
  - Routes under `/webhooks/` skip the Host check.
  - Upgrade: to reach the server under another name, set `ALP_API_KEY`.
- **OAuth connector sign-in: start with a POST.** `GET /v1/connectors/{id}/oauth/start` is now
  `POST` and returns `{"auth_url": ...}` instead of a redirect. The URL carries a single-use
  `state` that expires after 10 minutes, and the callback rejects any other value.
  - The callback is the only `/v1` route open without the API key, so OAuth now works on
    servers that have one.
  - The desktop app opens the consent page in the system browser.
  - Upgrade: custom clients POST to the start route, then open `auth_url`.
- **`http_request` sends header values as written.** It no longer replaces `$VAR` from the
  process environment, which let model-written headers send any secret to any host.
  - Upgrade: pass credentials from your own code rather than through a prompt. The Twitter bot
    example now files GitHub issues itself.
- **`repl` is stricter.** It uses the same code checks as `code_interpreter`.
  - It no longer imports `operator`, `string`, `typing`, `functools`, `enum`, `dataclasses` or
    dotted modules.
  - `getattr`, `setattr`, `vars` and `globals` are no longer builtins.
  - Upgrade: use `code_interpreter` for code that needs those modules.
- **Scheduler input is validated.** A `once` value with a UTC offset is converted to UTC. One
  without an offset is read as UTC. An invalid value, or an `interval` that is not a positive
  finite number, is rejected.
  - Upgrade: recreate tasks that `alp scheduler list` shows with such values.
- **Desktop webview permissions.** The webview can no longer register global shortcuts or
  change launch at login (`global-shortcut:*`, `autostart:*`). `process:default` is narrowed to
  `process:allow-restart`.
- **Linux desktop packages need glibc 2.39.** The `.deb`, `.rpm` and AppImage are built on
  Ubuntu 24.04, because GitHub is retiring its Ubuntu 22.04 runners. They run on Ubuntu 24.04,
  Debian 13, Fedora 40, RHEL 10 and later.
  - Upgrade: on an older distribution, use the browser app or build the desktop app from source.
- **`desktop.yml` takes no `tag` input.** The input was never read: a dispatch builds the ref it
  runs on.
  - Upgrade: `gh workflow run desktop.yml --ref <tag>` instead of `-f tag=<tag>`.
- **Desktop bundle identifier is `com.devsolux.alp`.** It was `com.alp.desktop`. The app keeps
  its webview data, caches and window state in folders named after the identifier, so a build
  with the new identifier starts with fresh settings. Cloud keys stay in the keychain under
  `ALP Cloud Keys`.
  - Upgrade: on macOS, quit the app and delete the old folders:
    `~/Library/Application Support/com.alp.desktop`, `~/Library/Caches/com.alp.desktop`,
    `~/Library/WebKit/com.alp.desktop` and `~/Library/Preferences/com.alp.desktop.plist`. On
    Linux they are `~/.local/share/com.alp.desktop`, `~/.config/com.alp.desktop` and
    `~/.cache/com.alp.desktop`; on Windows, `%APPDATA%\com.alp.desktop` and
    `%LOCALAPPDATA%\com.alp.desktop`.
- **launchd labels use `com.devsolux.alp`.** The server agent is `com.devsolux.alp` (was
  `com.alp`), the gateway `com.devsolux.alp.gateway` (was `com.alp.gateway`) and the weekly
  audit `com.devsolux.alp.ci-audit` (was `com.alp.ci-audit`). The plists in `deploy/launchd/`
  carry the new names.
  - Upgrade: unload and delete each old agent you installed, then install the new one:
    - Server: `launchctl unload ~/Library/LaunchAgents/com.alp.plist`, delete that file, and
      follow [launchd](docs/deployment/launchd.md) with `com.devsolux.alp.plist`.
    - Gateway: `launchctl remove com.alp.gateway`, delete
      `~/Library/LaunchAgents/com.alp.gateway.plist`, then `alp gateway start --install`.
    - Weekly audit: `launchctl bootout gui/$(id -u)/com.alp.ci-audit`, delete
      `~/Library/LaunchAgents/com.alp.ci-audit.plist`, then `make launchd-install`.

### Security

- Server:
  - `alp serve --host ""` binds every interface, but it was treated as loopback. It now needs
    an API key like `0.0.0.0` does.
  - The OAuth callback escapes the provider's `error` value and exception text (reflected XSS).
  - The Gemini API key is sent in a header. Before, an HTTP error message could show it, and
    from there it reached chat output and logs.
  - `POST /api/digest/schedule` accepts only a valid cron expression. Before, a crafted value
    could add tables to `config.toml`.
  - Approve and deny return `409` unless the action is still pending. Before, approving again
    re-ran an executed action, and an expired or denied action could be approved.
  - Webhooks check the channel secret before parsing the body, compare secrets as bytes and
    answer `400` to malformed payloads. Before, all four channels could be made to return
    `500` without authentication.
- Tools:
  - `http_request` checks every redirect hop for SSRF, including on the Rust side, and drops
    `Authorization` and `Cookie` headers when a redirect changes origin.
  - The browser tools refuse a redirect that lands on a private host.
  - `code_interpreter` and `repl` block escapes through module members and frame or generator
    attributes. Two of them ran shell commands.
  - `skill_manage` rejects names with path separators (`../config` reached `config.toml`).
  - `git_log` accepts only a positive integer `count`. A string count could write an
    arbitrary file through git's `--output`.
  - `memory_index` refuses sensitive files named directly or through a symlink.
  - Read-only `db_query` rejects a query that has more than one statement.
  - Template and workflow expressions cap `**` and repetition and refuse `%` formatting,
    which could hang the process or exhaust memory.
  - The SSRF blocklist matches metadata host names that end in a dot.
- Command line:
  - `alp connect` writes tokens owner-only (0600) and no longer leaves a copy in the working
    directory.
  - `alp vault` stops with an error if the vault cannot be decrypted. Before, it acted as if the
    vault were empty and the next `set` erased every secret.
  - `alp auth create-key` and `revoke-key` change only `[server.auth] api_key` and write the
    config owner-only. Before, they rewrote every `api_key` in the file, and they reported a key
    as stored when it was not.
- Config: an explicit `[server]` field, such as `host`, overrides the security profile.
- Desktop app:
  - Stopping, resetting or quitting the app stops the whole backend process group.
  - `set_inference_source`, `save_cloud_key` and the Ollama model commands validate their
    arguments.
  - The cloud-key reload does not follow redirects.
- Web UI: links in answers open in a new tab, or in the system browser in the desktop app,
  instead of replacing the app window. The desktop app opens only `https` links.
- Desktop releases:
  - Every download is signed. Each platform signs natively when its secrets are set (Apple
    Developer ID with notarization, and now Windows Authenticode from `WINDOWS_CERTIFICATE`).
    Every other download, and the Linux packages always, gets a keyless Sigstore cosign bundle
    (`<file>.sigstore.json`). A release without the Apple secrets no longer fails; it is
    ad-hoc signed and gets a bundle. See Downloads → Verify a download.
  - The workflow verifies each native signature after the build (`codesign`, `stapler`,
    `spctl`, `Get-AuthenticodeSignature`) and each bundle before upload.
  - A stable release without `TAURI_SIGNING_PRIVATE_KEY` stops before the build instead of
    failing inside it.
  - The release jobs have time limits, and the Rust toolchain comes from `rust-toolchain.toml`
    through the runner's rustup instead of a third-party action.

### Fixed

- **Connecting an email account from an agent's Data Sources tab.** The form there required
  the optional IMAP host and port, showed connection security as a text field and never sent
  the host, port or security to the server. It now uses the same form as the Data Sources
  page: those settings are optional and sent when set, security is a menu, and every field
  has a visible label. Empty optional settings are no longer sent as connector configuration.
- **Choosing a model no longer calls Ollama from the browser.** The model picker used to
  post to `http://127.0.0.1:11434` itself, guessing from the model's name and owner which
  models were Ollama's. That loaded models on the viewer's machine rather than the server's,
  ignored a configured Ollama host, and logged "Failed to load" for every NVIDIA NIM model.
  The picker now calls the new `POST /v1/models/load`. The server loads the model only when
  Ollama serves it, on that engine's host, and skips every other engine. See the
  [API server reference](docs/deployment/api-server.md#post-v1modelsload).
- **Dark mode with the theme on System.** Dialogs, menus and toasts rendered light when macOS
  was dark and the theme was "System". The app now always resolves the theme, and it follows
  appearance changes while it is open.
- **Settings → Appearance → Text size** had no effect. It now scales all interface text.
- **Settings → Memory** had five controls that changed nothing: memory context on or off,
  the backend, results added, minimum relevance and max context tokens. They saved only in
  the browser, and the server never read them. The section now shows the values the server
  uses, and says where in `config.toml` to change them. See
  [Memory](docs/user-guide/memory.md#settings-in-the-app).
- **Text contrast.** Secondary text (2.4:1), the accent on white (3.7:1) and white text on the
  send button (3.7:1) were below WCAG AA. They now measure at least 4.5:1 in both themes.
- Text was as small as 9 px in places. The smallest size is now 11 px.
- Pressing Return to confirm a Japanese or Chinese input-method candidate no longer sends the
  message.
- Copying an answer or a code block shows an error when the clipboard is unavailable, instead
  of claiming it was copied.
- Approving or denying an agent action that fails now says so, instead of failing silently.
- The desktop crate (`frontend/src-tauri/Cargo.toml`) declares the project's license,
  Apache-2.0. It said MIT.
- The CLI startup banner shows the ALP wordmark and the tagline "Local-first AI agents". Its
  ASCII art spelled "OpenJarvis".
- Gateway on macOS: the launchd job writes its output and errors to
  `~/Library/Logs/com.devsolux.alp.gateway.log`, the file `alp gateway logs` names. Before, the
  job had no log file. Run `alp gateway start --install` again to pick up the change.
- Server:
  - `.docx` uploads work without `python-docx`, a batch with an unreadable file stores
    nothing, and parsing runs off the event loop.
  - Invalid tool-credential bodies and unknown keys return `400` instead of `500`.
- Scheduler:
  - A task with a system attached no longer runs again on every poll.
  - The scheduler and session stores version their schema with `MIGRATIONS`.
- The memory fact store skips lines that are not facts instead of failing to open.
- Rust core:
  - UTF-8 truncation, inverted telemetry windows and huge cron or session arguments no longer
    panic.
  - Blocking tools no longer panic inside the async runtime.
  - `GitLogTool` honours `count`.
  - `SQLiteMemory.retrieve` finds queries that contain `AND`, `OR`, `NOT` or `NEAR`, and raises
    on query errors instead of returning `[]`.
  - The `alp_rust` tool classes raise `RuntimeError` (`ValueError` for `CalculatorTool`) when a
    tool fails, instead of returning the error text.
  - Blocking calls release the GIL.
- Web UI:
  - Numbered and bulleted lists in answers show their numbers and bullets again.
  - The chat's "Set Up Messaging Channels" link opens the Messaging tab. It used to land on
    Data Sources.
  - The Messaging tab no longer creates a second assistant when it opens before the agent
    list loads, and no longer retries a failed setup in a loop.
  - Slack setup, channel removal and agent deletion errors are shown instead of being
    dropped.
  - Status colours on the Agents page rendered as nothing, because their tints were invalid
    CSS.
  - Get Started listed the wrong desktop shortcuts.
  - Tool-call cards no longer stay "running" when an SSE event is split across reads.
  - Stop works after you navigate away and back.
  - A malformed conversation import is rejected instead of stopping the app from starting.
  - The chat updates after you clear or import history.
  - The app warns when browser storage is full instead of losing messages.
  - The microphone turns off when you leave a chat while recording.
  - The Agents page shows an error when saving an instruction, changing the model,
    connecting a data source, setting up or removing Slack, running learning or reconnecting
    SendBlue fails. A failed instruction save keeps the editor open. The launch wizard's tool
    list shows an error with Try Again instead of loading forever.
  - Settings lists local models from the ALP server's `/v1/models` instead of calling Ollama
    on port 11434 from the page, and shows an error when the list can't load.
  - The Data Sources file picker clears after a successful upload.
- Release workflows:
  - A base64 Apple certificate wrapped over several lines no longer corrupts the build
    environment; the signing variables are written with a delimiter.
  - The `desktop-edge` release notes name the commit of the current build, not the first one.
  - The desktop build runs on `macos-26` and `ubuntu-24.04`, and Linux installs
    `libayatana-appindicator3-dev` for the tray, which 24.04 ships instead of
    `libappindicator3-dev`.
  - The docs site builds from `uv.lock` (`--locked`) with uv's own Python, and the PyPI build
    uses Python 3.13 and `uv build --no-sources`.
  - `setup-uv` is at v10.4.2; the other actions were already at their latest releases.

## [1.0.0] - 2026-12-04

First release of ALP, a local-first AI agent framework: the Python package `alp`, a Rust core
exposed to Python as `alp_rust` (PyO3), a FastAPI server, a React web UI and a Tauri 2 desktop
app. The Python package, the `alp-rust` wheel, every Rust crate and the desktop app are 1.0.0.

### Runtimes

- Python 3.13 and 3.14 (`requires-python = ">=3.13,<3.15"`), managed with uv.
- Rust 1.100.1, edition 2024, pinned for every crate by one `rust-toolchain.toml` at the
  repository root. The Cargo workspace uses resolver 3.
- Node.js 24 or newer with npm 11.21.3, for the web UI, the desktop build, the Claude Code
  runner and the WhatsApp bridge.

### Privacy

- No usage analytics. No event, installation ID or savings figure about how ALP is used is sent
  anywhere, by the installer, the CLI, the server, the web UI or the desktop app.
- Local telemetry (`[telemetry]`) is off by default. When on, it writes to
  `~/.alp/telemetry.db` and nothing leaves the machine.
- [Privacy](docs/telemetry.md) lists every outgoing connection and how to turn it off.

### Configuration and data

- Configuration is the `ALPConfig` dataclass tree, read from `~/.alp/config.toml`.
  `load_config` logs every unknown section and key; `alp init --full` writes a complete
  reference config.
- The SQLite stores (knowledge, traces, audit, telemetry, optimization, digest, agents and
  spec-search sessions) version their schema in `PRAGMA user_version` and apply the steps a
  file is missing in one transaction. A store refuses a database written by a newer release
  with a `SchemaVersionError` that names the file.

### Desktop app

The webview is treated as untrusted: script injected through rendered model output cannot start
processes or reach remote hosts.

- The `default` capability (window `main`) has no `shell` execute, spawn, stdin or kill
  permission and no `updater:` permission. `shell` open accepts `https:` URLs only. The app
  starts Ollama and `alp serve` from Rust.
- The content security policy allows `connect-src` to `'self'`, Tauri IPC, and `localhost` and
  `127.0.0.1` over `http:` and `ws:`, and to no remote host. `script-src` has no
  `'unsafe-inline'`; `object-src 'none'`, `base-uri 'self'` and `form-action 'self'` are set.
- Commands that call the ALP server accept only an `http://` URL on `localhost` or
  `127.0.0.1`, with no credentials, query or fragment, and follow redirects only while the
  target stays local. `transcribe_audio` limits recording size, file names, hotwords and
  language codes; `fetch_traces` caps `limit` at 500.
- Cloud API keys are kept in the platform's credential store (`keyring` 4); commands report
  whether a key is present, never its value.
- **Updates are stable releases only.** The app installs a `desktop-vX.Y.Z` release newer than
  itself, never an edge or dev build, an older version or the same one. The rule is enforced
  in Rust whatever the update manifest says. The webview calls `check_for_update` and
  `install_update`, which take no endpoint, proxy, target or header. Only `desktop-v*` builds
  are signed for the updater. See [Desktop Auto-Update](docs/desktop-auto-update.md).

### Command line

- `alp` shows a one-line notice when PyPI has a newer stable release, never a pre-release.
  `ALP_NO_UPDATE_CHECK=1`, `CI=true` or `[updates] auto_update = false` turn it off.

### Development

- `./dev.sh` wraps setup, the dev servers, builds, checks and docs; `./dev.sh doctor` checks
  the tools and the checkout without changing anything.
- The Makefile is the CI. `make ci` (lint, tests, Rust, frontend, installer bats, docs) runs as
  the pre-push hook, `make lint` and gitleaks as the pre-commit hook. `make security`
  (gitleaks, trivy, bandit, semgrep) and `make audit` run on demand; `make check` runs
  `make ci`, then `make security`. `make versions` fails unless every manifest names the same
  release.
- Git and GitHub targets for `devsolux/alp`, with `main` as the only branch:
  `make github-bootstrap` (a public repository by default), `make github-public`,
  `make github-push` (a Conventional Commits subject, `make check`, never a forced push),
  `make github-pull`, `make github-release` (`v<version>`) and `make github-release-desktop`
  (`desktop-v<version>`). Release targets tag only a clean, pushed `main` and never move a tag.
- GitHub Actions runs release workflows only (`v*` and `desktop-v*` tags, or a manual
  dispatch), with read-only default permissions, job-level write scopes, full-SHA action pins
  and concurrency groups.
- `AGENTS.md` holds the rules for AI coding agents and contributors; `CLAUDE.md` imports it.
  `.claude/skills/` and `.claude/agents/` hold the Claude Code project skills and subagents,
  adapted from the MIT-licensed Agents Skills collection.

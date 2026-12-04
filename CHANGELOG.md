# Changelog

All notable changes to ALP are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

---

## [Unreleased]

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

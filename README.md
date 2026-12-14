# ALP

![ALP: local-first AI agents](docs/assets/banner.png)

**Local-first AI agents.** ALP runs agents on your own hardware by default and calls a cloud
model only when you configure one. It bundles the pieces an on-device agent needs: inference
engines, agents, tools, memory, skills, messaging channels, evaluations that measure energy,
latency and tokens next to accuracy, and a learning loop that improves from your own traces.

[Documentation](https://devsolux.github.io/alp/) ·
[Installation](https://devsolux.github.io/alp/getting-started/installation/) ·
[Changelog](CHANGELOG.md) ·
[Contributing](CONTRIBUTING.md)

![Version 1.0.0](https://img.shields.io/badge/version-1.0.0-blue)
![Python 3.13 | 3.14](https://img.shields.io/badge/python-3.13%20%7C%203.14-blue)
![Rust 1.100](https://img.shields.io/badge/rust-1.100-orange)
![Node.js 24+](https://img.shields.io/badge/node.js-24%2B-green)
![License Apache 2.0](https://img.shields.io/badge/license-Apache%202.0-green)

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/screenshots/chat-dark.png">
  <img src="docs/assets/screenshots/chat-light.png" alt="The ALP app: the sidebar with the model in use and the main sections, a new chat that greets you, and the System panel with session tokens and device power">
</picture>

**The app speaks your language:** 🇬🇧 English · 🇹🇷 Türkçe · 🇩🇪 Deutsch · 🇫🇷 Français ·
🇮🇹 Italiano · 🇳🇱 Nederlands · 🇷🇺 Русский · 🇸🇦 العربية

## What you get

- **Local inference first.** Ollama, vLLM, SGLang, llama.cpp, MLX, LM Studio, Exo, Nexa,
  Lemonade and Apple Foundation Models, with optional OpenAI, Anthropic and Google engines.
- **Agents** for single-turn chat, ReAct, CodeAct, orchestration, deep research, scheduled
  briefings and long-running monitoring. Guarded tools ask for your approval before they act.
- **Teams.** A lead agent plans the work, hands parts of it to member agents and combines
  their results into one answer. Members use only the tools you granted them, teams run on a
  schedule if you want, and they import and export as TOML. See [Teams](docs/user-guide/teams.md).
- **Skills** that follow the [agentskills.io](https://agentskills.io/specification) standard:
  instructions (`SKILL.md`), tool pipelines (`skill.toml`) or both. Install them from the
  Hermes Agent, OpenClaw or GitHub catalogs, write your own, choose the ones chat uses and
  optimize them from your own traces. See [Skills](docs/user-guide/skills.md).
- **MCP, both ways, MCP 2026-07-28 only.**
  - *ALP uses MCP servers:* add any [Model Context Protocol](https://modelcontextprotocol.io/)
    server that supports 2026-07-28, a local program (stdio) or a URL (Streamable HTTP), on
    the MCP Server page or with `alp add`, from tested templates or a directory search. Grant
    each server to the agents that may use it, and keep its pinned package up to date. See
    [External MCP Servers](docs/user-guide/mcp-external-servers.md).
  - *Other clients use ALP:* `alp mcp serve` serves ALP's read-only tools to Claude Code,
    Codex CLI and other MCP clients over stdio or loopback Streamable HTTP. See
    [Use ALP from another MCP client](#use-alp-from-another-mcp-client).
- **Connectors** that let agents read your own data, synced into a local index or read live.
  See [Connectors](docs/user-guide/channels-and-connectors.md#connectors).
  - **Google:** Gmail (OAuth or IMAP), Google Calendar, Drive, Docs, Sheets, Slides,
    Contacts, Tasks and Chat.
  - **Apple** (on a Mac, no account needed): Mail, Calendar, Contacts, Notes, Reminders,
    Music, Health, iMessage and iCloud Drive.
  - **Other services:** Outlook / Microsoft 365, Slack, Notion, Dropbox, GitHub
    notifications, Obsidian / Markdown, Granola, WhatsApp, any IMAP mailbox, Spotify, Strava,
    Oura Ring, Hacker News, RSS news and weather.
- **Tools and memory.** Built-in tools for the web, files, code and more, with
  SQLite/BM25/vector memory.
- **Channels** for Slack, Discord, Telegram, WhatsApp, Signal, Matrix, email and more.
- **Evaluations and benchmarks** that report energy, FLOPs, latency and tokens.
- **Three ways in:** the `alp` CLI, a Python SDK, and a web UI that also ships as a desktop app
  for macOS, Windows and Linux (Tauri 2).
- **A Rust core** (`alp_rust`, built with PyO3) for the hot paths.

## Privacy by default

ALP is local-first. It has no usage analytics: nothing about how you use it is sent anywhere.

| What | Default | Turn it on | Where the data goes |
|---|---|---|---|
| Local telemetry: latency, tokens, energy per inference | **Off** | `alp config set telemetry.enabled true` | `~/.alp/telemetry.db`, on this machine only |
| Cloud models, connectors, channels | **Off** | Configure a key, connector or channel | The service you configured |
| Update checks (CLI notice, desktop app) | On | `ALP_NO_UPDATE_CHECK=1`; Settings → Updates in the app | GitHub release tags and the desktop update channel, with no identifier |

Restart `alp serve` (or the app) after you change a setting. The details are in
[Telemetry & Traces](https://devsolux.github.io/alp/user-guide/telemetry/) and
[Privacy](https://devsolux.github.io/alp/telemetry/).

## Install

Each installer sets up [uv](https://docs.astral.sh/uv/), a Python virtualenv, Ollama and a
starter model, in about three minutes on broadband.

| Platform | Command |
|---|---|
| macOS, Linux, WSL2 | `curl -fsSL https://devsolux.github.io/alp/install.sh \| bash` |
| Windows | `irm https://devsolux.github.io/alp/install.ps1 \| iex` |
| Desktop app | `.dmg`, `.exe`, `.deb`, `.rpm` or `.AppImage` from the [latest release](https://github.com/devsolux/alp/releases/latest) |

`alp` starts a chat. The Rust extension and larger models keep downloading in the background;
`alp doctor` shows their progress. Platform notes and a manual install are in the
[installation guide](https://devsolux.github.io/alp/getting-started/installation/).

## Quick start

```bash
alp                                   # chat in the terminal (preset: chat-simple)
alp gui                               # API server + web UI, opened in your browser
alp ask "Summarize this repository"   # one question, one answer
alp init --preset deep-research --force
alp doctor                            # check engines, models and background setup
```

`alp gui` needs Node.js 24 or newer and a source checkout. The desktop app needs neither.

| Preset | What it sets up |
|---|---|
| `chat-simple` | Lightweight conversation, no tools |
| `deep-research` | Multi-hop research across your indexed documents, with citations |
| `code-assistant` | An agent with code execution, file I/O and shell access |
| `scheduled-monitor` | A stateful agent on a schedule, with memory |
| `morning-digest-mac`, `morning-digest-linux`, `morning-digest-minimal` | A spoken daily briefing from email, calendar, health and news |

A morning digest, end to end:

```bash
alp init --preset morning-digest-mac --force
alp connect gdrive     # one OAuth covers Gmail, Calendar and Tasks
alp digest --fresh     # generate and play the first briefing
```

### Built-in agents

| Agent | Mode | What it does |
|---|---|---|
| `simple` | On demand | Single-turn chat, no tools |
| `orchestrator` | On demand | Multi-turn reasoning with automatic tool selection |
| `native_react` | On demand | ReAct loop: thought, action, observation |
| `native_openhands` | On demand | CodeAct: writes and runs Python |
| `deep_research` | On demand | Multi-hop research with citations across the web and local documents |
| `morning_digest` | Scheduled | Daily briefing with text-to-speech audio |
| `operative` | Continuous | A persistent autonomous agent with managed state |
| `monitor_operative` | Continuous | Long-horizon monitoring with memory, compression and retrieval |

### Skills

Skills teach agents to use tools well. Every skill is itself a tool that agents discover from a
catalog.

```bash
alp skill install hermes:arxiv                  # install from a public source
alp skill sync hermes --category research
alp optimize skills --policy dspy               # improve skills from your traces
alp bench skills --max-samples 5 --seeds 42     # measure the effect
```

See the [skills guide](https://devsolux.github.io/alp/user-guide/skills/) and the
[skills tutorial](https://devsolux.github.io/alp/tutorials/skills-workflow/).

### Use ALP from another MCP client

`alp mcp serve` makes ALP an MCP 2026-07-28 server. By default it serves `calculator` and
`think`; `--tool NAME` adds other read-only tools that need no approval. Use the full path
of your `alp` (`command -v alp`), since another program named `alp` may come first on the
host's `PATH`.

```bash
/path/to/alp mcp serve                                   # stdio
/path/to/alp mcp serve --transport streamable-http       # http://127.0.0.1:8765/mcp
```

Hosts, in order. "2026-07-28" says whether the host's own documentation or source says it
speaks that revision (as of 2026-12-14); ALP's tests do not run these hosts.

| Host | 2026-07-28 | Add ALP |
|---|---|---|
| Claude Code | Yes (stdio since 2.1.292, HTTP since 2.1.274) | `claude mcp add --transport stdio alp -- /path/to/alp mcp serve` |
| Codex CLI | stdio yes; HTTP behind the `mcp_2026_07_28` feature flag | `codex mcp add alp -- /path/to/alp mcp serve` |
| Antigravity CLI | Not established | `agy mcp add alp -- /path/to/alp mcp serve` |
| DeepSeek Harness Desktop | Expected, not verified (pre-release only) | Settings → MCP: stdio, command `/path/to/alp`, arguments `mcp serve` |
| Claude Desktop, Cursor, Windsurf / Devin | Not established | |
| ChatGPT | Not usable (needs a public HTTPS endpoint) | |
| VS Code (built-in), Gemini CLI | No (earlier revisions only) | |

The HTTP endpoint is loopback-only and unauthenticated, so over HTTP ALP serves only tools
that need no capability. Details, HTTP variants and troubleshooting:
[Use ALP from another MCP client](docs/user-guide/mcp-server.md).

## Develop

### Prerequisites

| Tool | Version | Why |
|---|---|---|
| [uv](https://docs.astral.sh/uv/) | current | Python 3.13 (default) or 3.14 and the virtualenv |
| [rustup](https://rustup.rs) | current | Installs Rust 1.100.1, pinned by `rust-toolchain.toml` |
| Node.js and npm | 24+ and npm 11.21.3 | Web UI and desktop app |
| Docker | running | Installer tests and Semgrep in `make ci` and `make security` |
| gitleaks, trivy, actionlint, zizmor | current | The git hooks and `make ci` |
| [gh](https://cli.github.com) | current | The `make github-*` targets |

Use rustup's `cargo`: Homebrew's standalone `cargo` ignores the toolchain pin. `make` and
`./dev.sh` put rustup's proxies first on `PATH` for you.

### First run

```bash
git clone https://github.com/devsolux/alp.git
cd alp
./dev.sh doctor     # what is installed, what is missing; changes nothing
./dev.sh setup      # Python deps, alp_rust, web UI packages, git hooks
./dev.sh dev        # API server and web UI with hot reload
```

### Everyday commands

`./dev.sh` wraps uv, npm, cargo and make for work on your machine. `./dev.sh help` lists them all.

| Command | What it does |
|---|---|
| `./dev.sh dev` | API server and web UI with hot reload, opened in the browser |
| `./dev.sh server` / `./dev.sh web` | The API server alone (port 8000) / the web UI alone (port 5173) |
| `./dev.sh desktop` | The desktop app in development mode |
| `./dev.sh build` | Rebuild `alp_rust` after a Rust change |
| `./dev.sh test tests/core/test_config.py -q` | One Python test file (no arguments: the full suite) |
| `./dev.sh test-rust` / `./dev.sh test-web` | Rust workspace tests / web UI tests |
| `./dev.sh check` | What a commit needs: lint, format check, workflow policy, versions, staged secrets |
| `./dev.sh docs` | Live documentation preview on port 8001 |
| `./dev.sh clean` / `./dev.sh clean-all` | Remove build output / also remove everything installed |

### Local CI

GitHub Actions only builds and publishes releases. Every other check runs on your machine:

| Command | What it runs |
|---|---|
| `make ci` | Ruff, the Python suite with a 60% coverage gate, Clippy and Rust tests, the web UI tests and build, the installer tests, the docs build |
| `make security` | gitleaks, trivy, Bandit, Semgrep |
| `make audit` | Advisories for `uv.lock`, both `Cargo.lock` files and `package-lock.json` |
| `make check` | `make ci`, then `make security` |
| `make ci-full` | `make ci` plus the desktop crate, Python 3.14, the Docker image and the installer matrix |

The pre-commit hook runs Ruff, a staged-secret scan and the workflow policy. The pre-push hook
runs `make ci` and trivy, and skips `make ci` when the pushed tree has just passed it. `make ci`
takes several minutes.

### Git and GitHub

The repository is [devsolux/alp](https://github.com/devsolux/alp), and `main` is its only
branch. The Makefile targets never force-push, never rewrite history and never skip a hook.

```bash
make github-auth                                         # once per machine
make github-bootstrap                                    # git init, hooks, first commit, create devsolux/alp (public), push
make github-push GITHUB_COMMIT_MSG='feat: add X'         # make check, commit everything, push main
make github-pull                                         # bring origin/main in (fast-forward, else a merge)
make github-verify                                       # remotes and branches; fails if a branch besides main exists
```

`make github-push` wants a [Conventional Commits](https://www.conventionalcommits.org/) subject
of at most 72 characters. It refuses to commit `.env` files and keys, and integrates a rejected
push with a fast-forward or a merge before it checks and pushes again.

The repository is public: GitHub Pages (the docs and `install.sh`), the release downloads and
the desktop app's update channel only work in a public one. `make github-bootstrap` refuses when
`devsolux/alp` already exists on GitHub, and `make github-public` makes an existing repository
public only when it holds nothing but this checkout's history.

### Releases

The version is **1.0.0**. It comes from git tags (hatch-vcs). The Rust workspace, the desktop
crate, `frontend/package.json` and `tauri.conf.json` carry the same number, and `make versions`
(part of `make lint`) fails when they drift apart.

```bash
make github-release           # tag the pushed main as v1.0.0 and push the tag
```

ALP ships from GitHub, not PyPI: the installer clones a release, and the `alp` name on PyPI
belongs to another project. The `v1.0.0` tag starts the release workflows: the docs site with
`install.sh`, and an edge build of the desktop app. `make github-release-desktop` tags `desktop-v1.0.0`, the stable desktop release;
installed apps update only to these, never to an edge build. A tag is never moved; a new release
raises the version in every manifest first.

## Repository layout

| Path | Contents |
|---|---|
| `src/alp/` | The Python package: core, agents, engines, intelligence, learning, tools, memory, the FastAPI server, the CLI, MCP, skills, channels, connectors, evals |
| `rust/` | The Cargo workspace (`crates/alp-*`); `alp-python` builds `alp_rust` |
| `frontend/` | The React 19 + TypeScript web UI, shared by the browser and the desktop app |
| `frontend/src-tauri/` | The Tauri 2 desktop shell |
| `tests/` | The pytest suite, mirroring `src/alp/` |
| `docs/`, `mkdocs.yml` | The documentation site |
| `configs/`, `deploy/` | Presets, Docker, systemd, launchd and Windows service files |
| `scripts/` | Installers and the scripts behind the local CI |

`AGENTS.md` holds the engineering rules for people and AI coding agents. `CLAUDE.md` adds what is
specific to Claude Code.

## Contributing

Read [CONTRIBUTING.md](CONTRIBUTING.md) and [AGENTS.md](AGENTS.md). In short: open an issue for
anything beyond a small fix, add tests, run `make ci` and `make security`, and record
user-visible changes in [CHANGELOG.md](CHANGELOG.md).

Report security problems privately through
[GitHub security advisories](https://github.com/devsolux/alp/security/advisories/new), not in a
public issue.

## License

[Apache 2.0](LICENSE)

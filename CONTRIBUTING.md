# Contributing to ALP

Thank you for your interest in contributing to ALP! This guide covers everything you need to know — from why to contribute, to how to submit your first pull request.

---

## Why Contribute?

Contributing to ALP isn't just about code — it's about building on-device AI together.

### Path to Maintainership

Consistent contributors can grow into project maintainers:

- **Contributor** — anyone with a merged PR
- **Reviewer** — invited after 3+ merged PRs in a domain area, can review PRs
- **Maintainer** — reviewers who demonstrate sustained engagement and good judgment

### Recognition

Contributors are recognized in release notes and on our GitHub repository.

---

## Ways to Contribute

### Good First Contributions

These are great starting points for new contributors:

- Documentation improvements and typo fixes
- Bug reports with reproducible steps
- New eval datasets and scorers
- Test coverage improvements

Look for issues labeled [`good-first-issue`](https://github.com/devsolux/alp/labels/good-first-issue).

### Ideal Contributions

- Bug fixes with tests
- Performance improvements
- New tools, engines, or agents following the [registry pattern](docs/development/contributing.md#registry-pattern)
- New channel integrations (Telegram, Discord, Slack, etc.)

### Harder to Review

These require more context and review time. **Please open an issue for discussion before starting a PR:**

- New primitives or major extensions to existing ones
- Large refactors
- Changes to core abstractions (`BaseAgent`, `InferenceEngine`, etc.)

### May Not Be Accepted

To avoid wasted effort, note that PRs in these categories are unlikely to be merged:

- Breaking changes to the public API that were not discussed in an issue first
- Changes that add significant new dependencies without justification
- Changes that add friction to the user experience

---

## Getting Started

### Prerequisites

| Requirement | Version | Notes |
|---|---|---|
| [uv](https://docs.astral.sh/uv/) | Latest | Manages Python 3.13 (default) or 3.14 |
| [rustup](https://rustup.rs) | Latest | Installs Rust 1.100.1, pinned by `rust-toolchain.toml` |
| Node.js | 24+ with npm 11.21.3 | Web UI, desktop app, ClaudeCodeAgent and the WhatsApp channel |
| Docker | Running | Installer tests in `make ci`, Semgrep in `make security` |

### Setup

```bash
git clone https://github.com/devsolux/alp.git
cd alp
./dev.sh doctor   # what is installed and what is missing; changes nothing
./dev.sh setup    # Python deps, the alp_rust extension, web UI packages, git hooks
./dev.sh dev      # API server and web UI with hot reload
```

`./dev.sh help` lists the everyday commands. [Local Workflow & Releases](docs/development/workflow.md)
covers them, the local CI, the git workflow and releases.

Use `git worktree move` to move a linked worktree. If you moved it manually,
run `git worktree repair <destination>` from the main checkout.

At the destination, set the old `.venv` aside. Console scripts and editable
installs contain absolute paths. Run `uv sync --locked` with the same extras
and groups you used before the move, then repeat that command with `--check`.
Run `uv run --no-sync alp --version` to check the installed CLI without
changing those extras. If you use the `desktop-native` dependency group,
also run `uv run --no-sync python -c "import alp_rust"`.

### Local CI and Git Hooks

CI runs on your machine, not on GitHub. GitHub Actions only publishes
releases (version tags and manual dispatch), so pull requests get no hosted
checks. Run the checks yourself before you push:

```bash
make setup      # uv sync + install the pre-commit and pre-push hooks
make ci         # lint, Python tests (coverage gate), Rust, frontend, installer bats, docs
make security   # gitleaks, trivy fs, bandit, semgrep
make audit      # advisories for uv.lock, both Cargo.lock files, and package-lock.json
make check      # make ci, then make security
make help       # every target, including ci-full (Docker image, installer matrix, Python 3.14)
```

The hooks run [Ruff](https://docs.astral.sh/ruff/), a staged-secret scan and
the workflow policy on every commit, and `make ci` plus `trivy` on every push.
The pre-push hook skips `make ci` when the pushed tree has just passed it.
Maintainers commit and push `main` with `make github-push GITHUB_COMMIT_MSG='<type>: <what>'`,
which runs `make check` first.
Tools: `uv`, `cargo`, `node`/`npm`, Docker, `gitleaks`, `trivy`, `actionlint`,
`zizmor` and `pre-commit` (all available through Homebrew).

For detailed development setup, code conventions, and project structure, see the [Development Guide](docs/development/contributing.md).

Using an AI coding agent? [`AGENTS.md`](AGENTS.md) holds the repository rules and
commands for agents. The project skills are in `.agents/skills/`. Claude Code also loads
`CLAUDE.md`, the same skills through the symlinks in `.claude/skills/`, and the subagents in
`.claude/agents/`.

---

## Claiming Issues

1. Browse the [Roadmap](https://devsolux.github.io/alp/development/roadmap/) for an item that interests you
2. Check if a [GitHub issue](https://github.com/devsolux/alp/issues) already exists for it — if not, [open one](https://github.com/devsolux/alp/issues/new/choose) describing what you'd like to work on
3. Comment **"take"** on the issue so maintainers can assign it to you
4. Fork, branch, and start working

If you've claimed an issue but can't finish it, please leave a comment so someone else can pick it up.

---

## Proposing Changes

### Trivial Changes

For small fixes (typos, doc improvements, simple bug fixes), go ahead and open a PR directly.

### Non-trivial Changes

For larger changes — new features, refactors, new dependencies — **open an issue first** to discuss the approach. This saves everyone time by catching design issues early.

Use the appropriate [issue template](https://github.com/devsolux/alp/issues/new/choose):
- **Bug Report** — for bugs with reproduction steps
- **Feature Request** — for new functionality
- **New Eval Dataset** — for contributing benchmarks

---

## Pull Request Process

### Before Submitting

1. Run the local CI (lint, format check, tests, Rust, frontend, docs):
   ```bash
   make ci
   ```
2. Run the security checks:
   ```bash
   make security
   ```
3. If you changed dependencies, run the advisory audit:
   ```bash
   make audit
   ```
4. Add tests for new functionality
5. Follow the [registry pattern](docs/development/contributing.md#registry-pattern) for new components

### Commit Messages

We use [Conventional Commits](https://www.conventionalcommits.org/):

```
feat: add FAISS memory backend
fix: handle empty tool responses in orchestrator
docs: update engine discovery documentation
test: add coverage for BM25 backend
refactor: simplify agent base class helpers
```

Keep the first line to 72 characters or fewer. Reference relevant issues (e.g., `fixes #42`).
Allowed types: `feat`, `fix`, `docs`, `style`, `refactor`, `perf`, `test`, `build`, `ci`,
`chore`, `revert`, with an optional scope: `fix(cli): ...`.

### What Makes a Good PR

- **Focused** — one feature, fix, or refactor per PR
- **Tested** — includes unit tests covering new code paths
- **Documented** — updates docstrings and docs if adding public API
- **No compatibility shims** — a breaking change is discussed first, renames the interface
  everywhere instead of keeping an alias, and records the upgrade step in `CHANGELOG.md`

---

## Contribution Areas

ALP is built on five composable primitives. Here's where you can contribute:

| Area | What to Build | Guide |
|---|---|---|
| **Intelligence** | Model catalog entries, routing strategies | [Dev Guide](docs/development/contributing.md) |
| **Engines** | New inference backends (e.g., TensorRT, ONNX) | [Dev Guide](docs/development/contributing.md) |
| **Agents** | New agent types, agent improvements | [Dev Guide](docs/development/contributing.md) |
| **Tools** | New tools (browser, API clients, etc.) | [Dev Guide](docs/development/contributing.md) |
| **Learning** | Router policies, reward functions, training | [Dev Guide](docs/development/contributing.md) |
| **Evals** | New datasets, scorers, benchmark configs | [Dev Guide](docs/development/contributing.md) |
| **Channels** | Chat platform integrations | [Dev Guide](docs/development/contributing.md) |
| **Rust Port** | PyO3 bindings, crate parity with Python | See `rust/` directory |

---

## Code of Conduct

This project follows the [Contributor Covenant Code of Conduct](CODE_OF_CONDUCT.md). By participating, you agree to uphold this code.

---

## Questions?

- Open an [issue](https://github.com/devsolux/alp/issues) for questions and help
- Check the [documentation](https://devsolux.github.io/alp/) for guides and API reference

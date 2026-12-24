# Installer reference

## Platform-specific guides

| Platform | One-liner | Detailed guide |
|---|---|---|
| **macOS** | `curl -fsSL https://devsolux.github.io/alp/install.sh \| bash` | [macOS install](macos.md) |
| **Linux** | `curl -fsSL https://devsolux.github.io/alp/install.sh \| bash` | [Linux install](linux.md) |
| **WSL2 on Windows** | `curl -fsSL https://devsolux.github.io/alp/install.sh \| bash` (run inside Ubuntu) | [WSL2 install](wsl2.md) |
| **Native Windows** | `irm https://devsolux.github.io/alp/install.ps1 \| iex` | [Native Windows install](windows-native.md) |
| **Desktop GUI** | Download from the [latest release](https://github.com/devsolux/alp/releases) | — |

The bash and PowerShell installers do the same thing on their respective hosts. The rest of this page documents the bash installer in detail; the [native Windows guide](windows-native.md) is the equivalent reference for PowerShell.

## Bash installer

```bash
curl -fsSL https://devsolux.github.io/alp/install.sh | bash
```

The installer downloads everything for you — including [uv](https://docs.astral.sh/uv/)
(the Python package manager), the Python venv, Ollama, and a small starter
model. **You don't need to install uv or any other prerequisite first.**

!!! info "Install URL"
    The script is served from the project's GitHub Pages site,
    `https://devsolux.github.io/alp/`. That is the only official install URL.

About 3 minutes on a typical broadband connection. Type `alp` to start chatting.

The installer sends nothing about you or your machine: it only downloads what it installs.
Local telemetry is off. See [Privacy](../telemetry.md).

## What the installer does

| Phase | Step | Where |
|---|---|---|
| Foreground | Install `uv` (Python package manager) | `~/.cargo/bin/` or `~/.local/bin/` |
| Foreground | Clone ALP repo | `~/.alp/src/` |
| Foreground | Create Python venv (newest in `requires-python`, currently 3.14) | `~/.alp/.venv/` |
| Foreground | `uv pip install -e .` (editable install) | venv |
| Foreground | Install Ollama | system default |
| Foreground | Start `ollama serve` | systemd-user / launchd / nohup |
| Foreground | Pull `qwen3.5:2b` (~2.7 GB) | Ollama's model store |
| Foreground | Write `config.toml` (auto-detected hardware + engine + model) | `~/.alp/config.toml` |
| Foreground | Symlink `alp` and `alp-uninstall` | `~/.local/bin/` |
| Foreground | Add `~/.local/bin` to PATH if missing (with on-screen notice) | `~/.bashrc` or `~/.zshrc` |
| Background | Install Rust toolchain via rustup | `~/.cargo/` |
| Background | Build the maturin extension (memory + security features) | venv |
| Background | Pull the model for your hardware, and the next size up when it fits in RAM | Ollama's model store |

## What the installer does NOT touch

- Your existing Python installations
- Your `~/.bashrc` / `~/.zshrc` other than appending one PATH line (with on-screen notice)
- Your existing Ollama models
- Any other tool or dotfile

## Idempotent re-runs

Re-running the curl line is safe. The installer reads `~/.alp/.state/install-state.json` and skips completed steps. If your venv got nuked, re-running heals it.

## Cloud quick-path

If any of these env vars are set when you install or run `alp init`, the installer/init proposes cloud as the default and writes the matching provider into `config.toml`:

- `OPENROUTER_API_KEY`
- `ANTHROPIC_API_KEY`
- `OPENAI_API_KEY`
- `GOOGLE_API_KEY` (or `GEMINI_API_KEY`)

Local-first remains the default when no key is in env. Precedence is OpenRouter > Anthropic > OpenAI > Google.

## Flags

| Flag | Effect |
|---|---|
| `--minimal` | Skip the foreground model pull. First chat will need to wait for the bg pull to finish. |
| `--no-bg-orchestrator` | Don't detach the background work pipeline. (Mostly for testing.) |
| `--force` | Re-run all steps even if `install-state.json` says they're done. |

## Environment overrides

| Variable | Default | Purpose |
|---|---|---|
| `ALP_HOME` | `$HOME/.alp` | Install location. |
| `ALP_REPO_URL` | `https://github.com/devsolux/alp.git` | Source repo for the clone step. |

## Uninstall

```bash
alp-uninstall
```

Removes `~/.alp/`, `~/.local/bin/alp`, and `~/.local/bin/alp-uninstall`. Leaves Ollama, uv, and the Rust toolchain in place (they may be used by other tools); the script prints removal hints.

## Updating

```bash
alp self-update
```

Fetches release-tag history, pulls the latest source with a fast-forward-only
update, and rebuilds ALP in the Python environment that launched ALP.
It keeps the extras you installed, and it fetches the full history of a shallow
checkout so `alp --version` reports a version derived from release tags.

Use `alp self-update --check` to preview the update plan, or `--yes` to skip
the confirmation prompt. If Git reports a conflict or diverged branch, resolve
it before retrying; self-update does not reset local changes.

ALP is not published to PyPI: the `alp` package there is a different project, so never
install or upgrade ALP with `pip install alp`. An install that is neither the installer's
checkout nor a uv tool is updated by running the installer again; `alp self-update` prints
that command.

After some commands, `alp` shows a one-line notice when the repository has a newer **stable**
release tag (`vX.Y.Z`). It asks GitHub at most once a day and never offers a pre-release.
`ALP_NO_UPDATE_CHECK=1`, `CI=true` or `[updates] auto_update = false` in `config.toml` turns the
check off. `alp self-update` does not touch the [desktop app](../downloads.md#install-and-update).

## Troubleshooting

### "command not found: alp"

`~/.local/bin` isn't on your PATH. Run `source ~/.bashrc` (or `~/.zshrc`) or open a new terminal.

### "memory features unavailable"

Rust extension hasn't finished building yet (or failed). Check status:

```bash
alp doctor
```

Manually retry:

```bash
~/.alp/.scripts/install-rust.sh && ~/.alp/.scripts/build-extension.sh
```

### A bigger model failed to download

Check status and retry:

```bash
alp doctor
~/.alp/.scripts/pull-model.sh qwen3.5:9b
```

### Behind a corporate proxy

Set `HTTPS_PROXY` and `CURL_CA_BUNDLE` in your environment before running the installer.

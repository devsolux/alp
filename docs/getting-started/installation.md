---
title: Installation
description: Get ALP running — browser app, desktop app, CLI, or Python SDK
search:
  boost: 3
---

# Installation

ALP runs locally by default. Choose the interface that fits your workflow.

---

## Browser App

Run the full chat UI in your browser. Everything stays local — the backend runs on
your machine and the frontend connects via `localhost`.

### One-command setup

```bash
git clone https://github.com/devsolux/alp.git
cd alp
./scripts/quickstart.sh
```

The script handles everything:

1. Checks for Python 3.13–3.14 and compatible Node/npm versions
2. Installs Ollama if not present and pulls a starter model
3. Installs Python and frontend dependencies
4. Starts the backend API server and frontend dev server
5. Opens `http://localhost:5173` in your browser

### Manual setup

If you prefer to run each step yourself:

=== "Step 1: Clone and install"

    ```bash
    git clone https://github.com/devsolux/alp.git
    cd alp
    uv sync --extra desktop
    uv run maturin develop -m rust/crates/alp-python/Cargo.toml
    cd frontend && npm install && cd ..
    ```

    !!! note "Prerequisites"
        Requires [Rust](https://rustup.rs/) (`curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh`).
        Use a supported Python 3.13–3.14 interpreter for the native extension.

=== "Step 2: Start Ollama"

    ```bash
    # Install from https://ollama.com if not already installed
    ollama serve &
    ollama pull qwen3.5:0.8b
    ```

=== "Step 3: Start backend"

    ```bash
    uv run alp serve --port 8000
    ```

=== "Step 4: Start frontend"

    ```bash
    cd frontend
    npm run dev
    ```

Then open [http://localhost:5173](http://localhost:5173).

---

## Desktop App

The desktop app runs the ALP chat UI in a native window and can start the local ALP server.

### Setup

Download the app for your platform:

| Platform | Download |
|----------|----------|
| macOS (Universal) | [:material-download: **ALP.dmg**](https://github.com/devsolux/alp/releases/latest/download/alp_universal.dmg) |
| Windows (x64) | [:material-download: **ALP-setup.exe**](https://github.com/devsolux/alp/releases/latest/download/alp_x64-setup.exe) |
| Windows (ARM64) | [:material-download: **ALP-arm64-setup.exe**](https://github.com/devsolux/alp/releases/latest/download/alp_arm64-setup.exe) |
| Linux (DEB) | [:material-download: **ALP.deb**](https://github.com/devsolux/alp/releases/latest/download/alp_amd64.deb) |
| Linux (RPM) | [:material-download: **ALP.rpm**](https://github.com/devsolux/alp/releases/latest/download/alp_x86_64.rpm) |
| Linux (AppImage) | [:material-download: **ALP.AppImage**](https://github.com/devsolux/alp/releases/latest/download/alp_amd64.AppImage) |

Open the app and follow [first-run setup](../user-guide/app.md#first-run-setup-in-the-desktop-app)
to choose local Ollama, an OpenAI-compatible server, or a cloud provider.
The app starts ALP after you confirm your choice. If a healthy ALP server is already
running on its configured address, the app can connect to it.

!!! warning "macOS: \"app is damaged\""
    If macOS says the app is damaged, clear the Gatekeeper quarantine flag:
    ```bash
    xattr -cr /Applications/alp.app
    ```
    This is normal for open-source apps distributed outside the App Store.

!!! tip "All releases"
    Browse all versions on the [GitHub Releases](https://github.com/devsolux/alp/releases) page.

### Build from source

```bash
git clone https://github.com/devsolux/alp.git
cd alp/frontend
npm install
npm run tauri build
```

The built installer will be in `frontend/src-tauri/target/release/bundle/`.

---

## CLI

The command-line interface is the fastest way to interact with ALP
programmatically. Every feature is accessible from the terminal.

### Install

```bash
git clone https://github.com/devsolux/alp.git
cd alp
uv sync
uv run maturin develop -m rust/crates/alp-python/Cargo.toml
```

Requires [Rust](https://rustup.rs/). Use a supported Python 3.13–3.14 interpreter for the native extension.

### Verify

```bash
alp --version
# alp, version 1.0.0   (1.0.1.devN+g<commit> on a commit after the v1.0.0 tag)
```

### First commands

```bash
alp ask "What is the capital of France?"

alp ask --agent orchestrator --tools calculator "What is 137 * 42?"

alp serve --port 8000

alp doctor

alp model list

alp chat
```

!!! info "Inference backend required"
    The CLI requires a running inference backend (e.g., Ollama). See
    [Setting up an inference backend](#setting-up-an-inference-backend) below.

---

## Python SDK

For programmatic access, the `ALP` class provides a high-level sync API.

### Install

```bash
git clone https://github.com/devsolux/alp.git
cd alp
uv sync
uv run maturin develop -m rust/crates/alp-python/Cargo.toml
```

Requires [Rust](https://rustup.rs/). Use a supported Python 3.13–3.14 interpreter for the native extension.

### Quick example

```python
from alp import ALP

j = ALP()
print(j.ask("Explain quicksort in two sentences."))
j.close()
```

### With agents and tools

```python
result = j.ask_full(
    "What is the square root of 144?",
    agent="orchestrator",
    tools=["calculator", "think"],
)
print(result["content"])       # "12"
print(result["tool_results"])  # tool invocations
print(result["turns"])         # number of agent turns
```

### Composition layer

For full control, use the `SystemBuilder`:

```python
from alp import SystemBuilder

system = (
    SystemBuilder()
    .engine("ollama")
    .model("qwen3.5:9b")
    .agent("orchestrator")
    .tools(["calculator", "web_search", "file_read"])
    .telemetry(True)   # opt-in local metrics
    .traces(True)
    .build()
)

result = system.ask("Summarize the latest AI news.")
system.close()
```

See the [Python SDK guide](../user-guide/python-sdk.md) for the full API reference.

---

## Hardware

ALP has no special hardware requirements of its own — the CLI, server, and
SDK run anywhere the software [Requirements](#requirements) below are met.
`alp init` detects your CPU, RAM, and GPU, then recommends an inference engine
and local model for the generated config. You can choose a different engine during
setup.

```bash
alp init          # detect hardware, write a matching config
```

### Recommended configurations

These are the Qwen recommendations for `ollama`. `alp init` can offer an
already-running engine first, and your engine choice can change the model (see
below). The bands use whole-number GB values and assume one GPU; the formulas
below determine the exact result.

| System RAM (no reported VRAM) | GPU VRAM (one GPU) | Recommended model | Download |
|-------------------------------|--------------------|-------------------|----------|
| 5–11 GB | 1–6 GB | `qwen3.5:0.8b` | ~1.3 GB |
| 12–13 GB | 7–8 GB | `qwen3.5:2b` | ~2.7 GB |
| 14–18 GB | 9–13 GB | `qwen3.5:4b` | ~3.4 GB |
| 19–33 GB | 14–26 GB | `qwen3.5:9b` | ~6.6 GB |
| 34–43 GB | 27–35 GB | `qwen3.8:27b` | ~18 GB |
| 44–63 GB | 36–53 GB | `qwen3.6:35b` | ~23 GB |
| 64–123 GB | 54–106 GB | `qwen4:35b-a3b` | ~36 GB |
| 124 GB or more | 107 GB or more | `qwen3.5:122b` | ~81 GB |

The two memory columns are alternatives: when a GPU reports VRAM, the recommendation
uses VRAM across all detected GPUs; otherwise it uses system RAM. On Apple Silicon,
detection reports unified system memory as GPU memory.

### How the model is chosen

`alp init` first computes usable memory:

| Detected | Usable memory |
|----------|---------------|
| GPU reporting VRAM | `VRAM × max(GPU count, 1) × 0.9` |
| No GPU, or VRAM unavailable | `(total RAM − 4 GB) × 0.8` |

A positive usable-memory value then selects a tier. Each bound is the next model's
q4 download plus about 4 GB of headroom, the same ladder the desktop app uses:

| Usable memory | Model |
|---------------|-------|
| Below 6 GB | `qwen3.5:0.8b` |
| 6 to below 8 GB | `qwen3.5:2b` |
| 8 to below 12 GB | `qwen3.5:4b` |
| 12 to below 24 GB | `qwen3.5:9b` |
| 24 to below 32 GB | `qwen3.8:27b` |
| 32 to below 48 GB | `qwen3.6:35b` |
| 48 to below 96 GB | `qwen4:35b-a3b` |
| 96 GB or more | `qwen3.5:122b` |

`qwen3.8:27b`, `qwen3.6:35b` and `qwen4:35b-a3b` are Ollama tags. On `llamacpp`,
`mlx`, `vllm` and `sglang`, `alp init` steps down to the largest smaller model that
engine runs: `qwen3.5:9b` for those tiers, while `qwen3.5:122b` stays on vLLM and
SGLang. The table describes the current selection rule, not a guarantee that a
model will fit or run well on every device in a band.

### Inference engine

The detected GPU vendor and reported name select the engine:

| Detected GPU | Engine |
|--------------|--------|
| None or unrecognized GPU vendor | `llamacpp` |
| Apple GPU | `mlx` |
| NVIDIA name containing A100, H100, H200, L40, A10, or A30 | `vllm` |
| Other NVIDIA | `ollama` |
| AMD name containing MI300, MI325, MI350, or MI355 | `vllm` |
| Other AMD (including Radeon) | `lemonade` |

When `lemonade` is selected and usable memory is positive, `alp init` instead
recommends `Qwen3.6-35B-A3B-GGUF`. The Qwen tier and download tables above do
not apply to that default.

See [Setting Up an Inference Backend](#setting-up-an-inference-backend) for
installing the engine `alp init` picks.

### Minimum

The recommendation code imposes no CPU minimum. CPU-only inference speed depends
on your processor and core count.

Memory is the real floor. With 4 GB of RAM or less and no GPU, usable memory
is zero or less and no local model is recommended.

!!! tip "Low-memory and headless machines"
    You do not need a local model at all. Point ALP at a hosted API with the
    [cloud quick-path](install.md#cloud-quick-path) and the hardware tiers above
    stop applying.

### Storage

Model weights dominate disk usage — the downloads above range from ~1.3 GB to
~81 GB for the Qwen defaults. Budget additional space for the Python
environment and whichever inference engine you install.

!!! note "Overriding the detected defaults"
    These are defaults, not limits. The generated config records what was detected
    in a comment at the top of the file, and `default_model` under `[intelligence]`
    in `~/.alp/config.toml` can be set to anything larger or smaller — see
    the [Configuration guide](configuration.md). Re-run `alp init --force` to
    re-detect and overwrite an existing config.

---

## Requirements

| Requirement | Version | Install | Notes |
|-------------|---------|---------|-------|
| Python | 3.13–3.14 | [python.org](https://www.python.org/downloads/) | Required. |
| uv | latest | `curl -LsSf https://astral.sh/uv/install.sh \| sh` or `brew install uv` (macOS) | Python package & project manager |
| Git | any | [git-scm.com](https://git-scm.com/) or `brew install git` (macOS) | Required |
| Rust | stable | `curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs \| sh` | Required for the Rust extension |
| Inference backend | any | See [below](#setting-up-an-inference-backend) | At least one of Ollama, vLLM, llama.cpp, SGLang, or a cloud API |
| Node.js | 24+ (LTS) | [nodejs.org](https://nodejs.org/) or `brew install node` (macOS) | Required for the browser UI and the WhatsApp Baileys channel bridge |

!!! tip "macOS users"
    See the [macOS Installation Guide](macos.md) for a complete step-by-step walkthrough
    covering Homebrew, uv, Rust, llama.cpp, and common pitfalls.

## Optional Extras

ALP uses optional extras to keep the base installation lightweight.

### Inference Backends

| Extra | Install Command | Description |
|-------|----------------|-------------|
| `inference-cloud` | `uv sync --extra inference-cloud` | OpenAI and Anthropic APIs |
| `inference-google` | `uv sync --extra inference-google` | Google Gemini API |

!!! note "Ollama, vLLM, and llama.cpp are HTTP-based"
    These engines have no additional Python dependencies — ALP communicates over HTTP. You still need the engine software running on your machine.

### Memory Backends

| Extra | Install Command | Description |
|-------|----------------|-------------|
| `memory-faiss` | `uv sync --extra memory-faiss` | FAISS vector store |
| `memory-colbert` | `uv sync --extra memory-colbert` | ColBERTv2 late-interaction retrieval |
| `memory-bm25` | `uv sync --extra memory-bm25` | BM25 sparse retrieval |

!!! tip "SQLite memory is always available"
    The default SQLite/FTS5 memory backend requires no additional dependencies.

### Server & Other

| Extra | Install Command | Description |
|-------|----------------|-------------|
| `desktop` | `uv sync --extra desktop` | Desktop/API server plus local speech input |
| `server` | `uv sync --extra server` | OpenAI-compatible API server (`alp serve`) |
| `dev` | `uv sync --extra dev` | Development and testing tools |
| `docs` | `uv sync --extra docs` | Documentation build tools |

Combine extras:

```bash
uv sync --extra desktop --extra memory-faiss --extra inference-cloud
```

## Setting Up an Inference Backend

ALP requires at least one inference backend. Choose the one that matches your hardware.

### Ollama (Recommended)

The easiest way to get started. Handles model downloading and serving automatically.

1. Install from [ollama.com](https://ollama.com)
2. Start the server and pull a model:

    ```bash
    ollama serve
    ollama pull qwen3.5:0.8b
    ```

3. Verify: `alp model list`

!!! tip "Best for: Apple Silicon Macs, consumer NVIDIA GPUs, CPU-only systems"

### vLLM

High-throughput serving optimized for datacenter GPUs.

1. Install following the [official guide](https://docs.vllm.ai)
2. Start: `vllm serve Qwen/Qwen3.5-9B`
3. Auto-detected at `http://localhost:8000`

!!! tip "Best for: NVIDIA datacenter GPUs (A100, H100), AMD GPUs"

### llama.cpp

Efficient CPU and GPU inference with GGUF quantized models.

1. Build from [github.com/ggerganov/llama.cpp](https://github.com/ggerganov/llama.cpp)
2. Start: `llama-server -m /path/to/model.gguf --port 8080`
3. Auto-detected at `http://localhost:8080`

### Cloud APIs

```bash
uv sync --extra inference-cloud --extra inference-google
export OPENAI_API_KEY="sk-..."
export ANTHROPIC_API_KEY="sk-ant-..."
```

## Next Steps

- [Quick Start](quickstart.md) — Run your first query
- [Configuration](configuration.md) — Customize engine hosts, model routing, memory, and more

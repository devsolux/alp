---
title: Downloads
description: Download the ALP desktop app, browser app, CLI, or Python SDK
---

# Downloads

ALP runs entirely on your hardware. Choose the interface that fits your workflow.

---

## Desktop App

The desktop app is a native window for the ALP chat UI. All inference and backend
processing happens on your local machine — the app connects to the backend you start locally.

!!! info "Backend required"
    Start the backend before opening the desktop app. The quickstart script handles everything:
    ```bash
    git clone https://github.com/devsolux/alp.git && cd alp
    ./scripts/quickstart.sh
    ```

### Download

| Platform | Download | Notes |
|----------|----------|-------|
| macOS (Universal) | [:material-download: **ALP.dmg**](https://github.com/devsolux/alp/releases/latest/download/alp_universal.dmg) | Apple Silicon + Intel |
| Windows (x64) | [:material-download: **ALP-setup.exe**](https://github.com/devsolux/alp/releases/latest/download/alp_x64-setup.exe) | Windows 10+ |
| Windows (ARM64) | [:material-download: **ALP-arm64-setup.exe**](https://github.com/devsolux/alp/releases/latest/download/alp_arm64-setup.exe) | Windows 11 on ARM |
| Linux (DEB) | [:material-download: **ALP.deb**](https://github.com/devsolux/alp/releases/latest/download/alp_amd64.deb) | Ubuntu 24.04+, Debian 13+ |
| Linux (RPM) | [:material-download: **ALP.rpm**](https://github.com/devsolux/alp/releases/latest/download/alp_x86_64.rpm) | Fedora 40+, RHEL 10+ |
| Linux (AppImage) | [:material-download: **ALP.AppImage**](https://github.com/devsolux/alp/releases/latest/download/alp_amd64.AppImage) | Any distro with glibc 2.39+ |

!!! tip "All releases"
    Browse all versions on the [GitHub Releases](https://github.com/devsolux/alp/releases) page.

The Linux packages are built on Ubuntu 24.04, so they need glibc 2.39 or newer.

### Verify a download

Every download is signed. Where the release has the signing secrets, macOS builds are signed
with a Developer ID and notarized by Apple, and Windows installers carry an Authenticode
signature; the operating system checks those itself. Every other download (the Linux packages
always, and macOS or Windows builds made without those secrets) comes with a
[Sigstore](https://www.sigstore.dev) bundle next to it in the release: `<file>.sigstore.json`.

Check a file against its bundle with [cosign](https://docs.sigstore.dev/cosign/system_config/installation/):

```bash
cosign verify-blob ALP_amd64.deb \
  --bundle ALP_amd64.deb.sigstore.json \
  --certificate-identity-regexp '^https://github\.com/devsolux/alp/\.github/workflows/desktop\.yml@refs/tags/desktop-v' \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com
```

`Verified OK` means the file is the one the `desktop.yml` release workflow built for a stable
`desktop-v*` tag of `devsolux/alp`. Edge builds are signed from their `v*` tags; match
`@refs/tags/v` instead to check one.

### macOS: "app is damaged" fix

macOS Gatekeeper quarantines apps downloaded from the internet that aren't notarized
by Apple. A release built without the Apple signing secrets is not notarized. If you see
**"ALP is damaged and can't be opened"**, verify the download (above), then run this in
Terminal to clear the quarantine flag:

```bash
xattr -cr /Applications/alp.app
```

Then open the app normally. If you installed from the DMG but haven't moved it to
`/Applications` yet, point the command at wherever the `.app` bundle is:

```bash
xattr -cr ~/Downloads/alp.app
```

!!! note
    This is standard for open-source macOS apps distributed outside the App Store.
    The command removes the quarantine extended attribute — it does not modify the app.

### What's included

The desktop app provides:

- **Full chat UI** — same interface as the browser app, in a native window
- **Energy monitoring** — real-time power consumption tracking
- **Telemetry dashboard** — token throughput, latency, and cost comparison vs. cloud models
- **System tray** — quick access without keeping a terminal open

The backend (Ollama, Python API server, inference) runs separately on your machine.

### Build from source

```bash
git clone https://github.com/devsolux/alp.git
cd alp/frontend
npm install
npm run tauri build
```

The built installer will be in `frontend/src-tauri/target/release/bundle/`.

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

1. Checks for Python 3.13–3.14 and Node.js 24+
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
    cd frontend && npm install && cd ..
    ```

=== "Step 2: Start Ollama"

    ```bash
    # Install from https://ollama.com if not already installed
    ollama serve &
    ollama pull qwen3:0.6b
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

### What you get

- **Chat interface** — markdown rendering, streaming responses, conversation history
- **Tool use** — calculator, web search, code interpreter, file I/O
- **System panel** — live telemetry, energy monitoring, cost comparison vs. cloud models
- **Dashboard** — energy graphs, trace debugging, cost breakdown
- **Settings** — model selection, agent configuration, theme toggle

---

## CLI

The command-line interface is the fastest way to interact with ALP
programmatically. Every feature is accessible from the terminal.

### Install

```bash
git clone https://github.com/devsolux/alp.git
cd alp
uv sync
```

### Verify

```bash
alp --version
# alp, version 1.0.0   (1.0.1.devN+g<commit> on a commit after the v1.0.0 tag)
```

### First commands

```bash
# Ask a question
alp ask "What is the capital of France?"

# Use an agent with tools
alp ask --agent orchestrator --tools calculator "What is 137 * 42?"

# Start the API server
alp serve --port 8000

# Run diagnostics
alp doctor

# List available models
alp model list

# Interactive chat
alp chat
```

!!! info "Inference backend required"
    The CLI requires a running inference backend (e.g., Ollama). See the
    [Installation guide](getting-started/installation.md#setting-up-an-inference-backend)
    for setup instructions.

---

## Python SDK

For programmatic access, the `ALP` class provides a high-level sync API.

### Install

```bash
git clone https://github.com/devsolux/alp.git
cd alp
uv sync
```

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
    .model("qwen3:8b")
    .agent("orchestrator")
    .tools(["calculator", "web_search", "file_read"])
    .telemetry(True)   # opt-in local metrics
    .traces(True)
    .build()
)

result = system.ask("Summarize the latest AI news.")
system.close()
```

See the [Python SDK guide](user-guide/python-sdk.md) for the full API reference.

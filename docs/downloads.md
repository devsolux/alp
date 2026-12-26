---
title: Downloads
description: Download the ALP desktop app, browser app, CLI, or Python SDK
---

# Downloads

ALP runs locally by default. Choose the interface that fits your workflow.

---

## Desktop App

The desktop app runs the ALP chat UI in a native window and can start the local ALP server.
After installing it, open the app and follow
[first-run setup](user-guide/app.md#first-run-setup-in-the-desktop-app) to choose a model source.

### Install and update

Download the file for your system from the
[latest release](https://github.com/devsolux/alp/releases/latest). To update, download the new
version and install it over the old one. The app itself does not look for updates.

**SoluxHub** also installs ALP on macOS, Linux and Windows and keeps it up to date. It checks the
Sigstore bundle of a release before it installs it. SoluxHub is not available to everyone yet.

| System | File |
|----------|-------|
| macOS, Apple Silicon | `ALP-<version>-macos-aarch64.dmg` |
| macOS, Intel | `ALP-<version>-macos-x86_64.dmg` |
| Windows 10 and newer, x64 | `ALP-<version>-windows-x64.exe` |
| Windows 11 on Arm | `ALP-<version>-windows-arm64.exe` |
| Linux, x86_64 | `ALP-<version>-linux-x86_64.AppImage` |
| Linux, aarch64 | `ALP-<version>-linux-aarch64.AppImage` |

- **macOS:** the app opens on macOS 10.15 and newer. The Ollama inside it needs macOS 14; on an
  older system choose another model source. The `.app.tar.gz` files are for SoluxHub.
- **Windows:** the installer needs no administrator rights and installs for your user account. If
  you installed ALP with an `.msi` file or for all users, uninstall it first.
- **Linux:** the AppImage needs **glibc 2.39 or newer**: Ubuntu 24.04, Debian 13, Fedora 40,
  RHEL 10 and everything after them. It contains its other libraries and needs no `libfuse2`.
  Make it executable, then start it:

    ```bash
    chmod +x ALP-*-linux-*.AppImage
    ```

If you installed ALP before release 1.0.0, remove that app once before you install this one. The
[changelog](https://github.com/devsolux/alp/blob/main/CHANGELOG.md) says how for each system.

Your settings, chats and models stay. The server the app starts runs from
[an ALP checkout](user-guide/app.md#which-alp-checkout-the-desktop-app-runs) on your computer. To
update that one, run `uv run alp self-update` in its folder.

### Verify a download

Every file of a release comes with a [Sigstore](https://www.sigstore.dev) bundle next to it,
`<file>.sigstore.json`, and so does `SHA256SUMS`, the list of all checksums. Check a file with
[cosign](https://docs.sigstore.dev/cosign/system_config/installation/), here for version 1.2.3:

```bash
cosign verify-blob ALP-1.2.3-linux-x86_64.AppImage \
  --bundle ALP-1.2.3-linux-x86_64.AppImage.sigstore.json \
  --certificate-identity https://github.com/devsolux/alp/.github/workflows/release.yml@refs/tags/v1.2.3 \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com
```

`Verified OK` means that the release workflow of `devsolux/alp` made the file in its run for
exactly this tag. The notes of each release contain the command for its version, and say how the
Mac and Windows files are signed in addition.

### Open a downloaded copy for the first time

This concerns releases whose notes say that Apple did not notarize the app, or that the Windows
files have no Authenticode signature. Verify the download first.

- **macOS** says that it could not check the app. Open it once, then choose **Open Anyway** in
  System Settings > Privacy & Security.
- **Windows** may say that it protected your PC. Choose **More info**, then **Run anyway**.

### What's included

The desktop app provides:

- **Full chat UI** — same interface as the browser app, in a native window
- **Energy monitoring** — real-time power consumption tracking
- **Telemetry dashboard** — token throughput, latency, and token counts
- **System tray** — quick access without keeping a terminal open

The ALP API server runs on your machine. Inference runs on the model source you chose during setup.

### Build from source

```bash
git clone https://github.com/devsolux/alp.git
cd alp/frontend
npm install
npm run tauri build
```

The result is in `frontend/src-tauri/target/release/bundle/`: the app on macOS, the installer on
Windows, the AppImage on Linux. It contains no Ollama; the app then uses the one on your computer.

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

### What you get

- **Chat interface** — markdown rendering, streaming responses, conversation history
- **Tool use** — calculator, web search, code interpreter, file I/O
- **System panel** — live telemetry, energy monitoring, token counts for the session
- **Dashboard** — energy graphs, trace debugging, token usage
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

See the [Python SDK guide](user-guide/python-sdk.md) for the full API reference.

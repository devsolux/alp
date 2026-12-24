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

### Updates

The app does not look for updates itself.

- **macOS:** SoluxHub installs the app and its updates. It offers stable releases only and
  checks the Sigstore bundle of each one before it installs it.
- **Windows and Linux:** download the new version from the
  [latest release](https://github.com/devsolux/alp/releases/latest) and install it over the old one.

Your settings, chats and models stay. The server the app starts runs from
[an ALP checkout](user-guide/app.md#which-alp-checkout-the-desktop-app-runs) on your computer. To
update that one, run `uv run alp self-update` in its folder.

The pre-release [`desktop-edge`](https://github.com/devsolux/alp/releases/tag/desktop-edge) holds
the newest development build, for trying changes early. Its files carry a version such as
`1.0.1-45`, and SoluxHub never offers it.

### Verify a download

Every file of a release comes with a [Sigstore](https://www.sigstore.dev) bundle next to it,
`<file>.sigstore.json`, and so does `SHA256SUMS`, the list of all checksums. Check a file with
[cosign](https://docs.sigstore.dev/cosign/system_config/installation/):

```bash
cosign verify-blob ALP_amd64.deb \
  --bundle ALP_amd64.deb.sigstore.json \
  --certificate-identity-regexp '^https://github\.com/devsolux/alp/\.github/workflows/desktop\.yml@refs/tags/v[0-9]+\.[0-9]+\.[0-9]+$' \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com
```

`Verified OK` means the file is the one the `desktop.yml` release workflow built for a stable
`vX.Y.Z` tag of `devsolux/alp`. An edge build fails this check on purpose: its bundle names the
branch or the `vX.Y.Z.devN` tag it was built from.

Where the release has the signing certificates, the operating system checks the origin as well:
macOS builds are signed with an Apple Developer ID and notarized, and Windows installers carry an
Authenticode signature.

### macOS: "app is damaged" fix

macOS Gatekeeper quarantines apps downloaded from the internet that aren't notarized
by Apple. A release built without an Apple certificate is not notarized. If you see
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

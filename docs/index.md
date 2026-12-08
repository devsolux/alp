---
title: ALP
description: Local-first framework for building and running AI agents on your own hardware.
search:
  boost: 2
hide:
  - navigation
---

# ALP

<p class="hero-tagline">
Local-first AI agents. ALP runs agents on your own hardware and calls a cloud model only when you configure one.
</p>

![The ALP app: the sidebar, a new chat and the System panel](assets/screenshots/chat-light.png#only-light)
![The ALP app: the sidebar, a new chat and the System panel](assets/screenshots/chat-dark.png#only-dark)

<div class="grid cards" markdown>

-   :material-image-multiple:{ .lg .middle } **See what people use it for**

    ---

    A gallery of real setups — morning briefs that summarize your overnight Slack and email, a Discord companion that knows your calendar, a code reviewer that works at 30,000 feet. Outcome-first, with links to the docs that explain how to build each one.

    [:octicons-arrow-right-24: Browse the Showcase](showcase/index.md)

</div>

---

## Why ALP?

AI agents are everywhere, but nearly all of them still route intelligence through cloud APIs, so a "personal" assistant depends on someone else's server. Local models and hardware are now good enough for much of that work. What has been missing is the software stack to make local-first agents practical.

ALP is that stack: a framework for local-first AI agents, built around three ideas. Shared primitives for building on-device agents; evaluations that treat energy, FLOPs, latency and tokens as constraints alongside accuracy; and a learning loop that improves models from local trace data. Agents built with ALP run locally by default and call the cloud only when you allow it.

---

## Get Started

=== "Browser App"

    Run the full chat UI locally with one script:

    ```bash
    git clone https://github.com/devsolux/alp.git
    cd alp
    ./scripts/quickstart.sh
    ```

    This installs dependencies, starts Ollama + a local model, launches the backend
    and frontend, and opens `http://localhost:5173` in your browser.

=== "Desktop App"

    The desktop app is a native window for the ALP UI.
    The backend (Ollama + inference) runs on your machine — start it first, then open the app.

    **Step 1.** Start the backend:

    ```bash
    git clone https://github.com/devsolux/alp.git
    cd alp
    ./scripts/quickstart.sh
    ```

    **Step 2.** Download and open the desktop app:

    [Download for macOS](https://github.com/devsolux/alp/releases/latest/download/alp_universal.dmg){ .md-button .md-button--primary }

    Also available for [Windows](https://github.com/devsolux/alp/releases/latest/download/alp_x64-setup.exe), [Linux (DEB)](https://github.com/devsolux/alp/releases/latest/download/alp_amd64.deb), and [Linux (RPM)](https://github.com/devsolux/alp/releases/latest/download/alp_x86_64.rpm). See the [Downloads](downloads.md) page for details.

    The app connects to `http://localhost:8000` automatically.

    !!! warning "macOS first launch"

        Run `xattr -cr /Applications/alp.app` if the app shows as "damaged".

=== "Python SDK"

    ```python
    from alp import ALP

    j = ALP()                              # auto-detect engine
    response = j.ask("Explain quicksort.")
    print(response)
    ```

    For more control, use `ask_full()` to get usage stats, model info, and tool results:

    ```python
    result = j.ask_full(
        "What is 2 + 2?",
        agent="orchestrator",
        tools=["calculator"],
    )
    print(result["content"])       # "4"
    print(result["tool_results"])  # [{tool_name: "calculator", ...}]
    ```

=== "CLI"

    ```bash
    alp ask "What is the capital of France?"

    alp ask --agent orchestrator --tools calculator "What is 137 * 42?"

    alp serve --port 8000

    alp memory index ./docs/
    alp memory search "configuration options"
    ```

---

## Five Primitives

ALP is built around five composable layers. Each has a clean interface and can be swapped independently.

1. **Intelligence** — Pick a model, or let ALP pick one for your hardware. Manages the full catalog of local models across providers.
2. **Engine** — The inference runtime: [Ollama](https://ollama.com), [vLLM](https://github.com/vllm-project/vllm), [SGLang](https://github.com/sgl-project/sglang), [llama.cpp](https://github.com/ggerganov/llama.cpp), cloud APIs, and more. Auto-detects your hardware and recommends the best fit.
3. **Agents** — Multi-step reasoning with tool use. Eight built-in agent types from simple chat to orchestrated workflows.
4. **Tools & Memory** — Web search, calculator, file I/O, code interpreter, retrieval, persistent local state, and any external MCP server.
5. **Learning** — Your AI gets better over time. Every interaction generates traces that drive automatic improvements to model weights, prompts, and agent behavior.

---

## Key Features

<div class="grid cards" markdown>

-   **10+ Engine Backends**

    ---

    [Ollama](https://ollama.com), [vLLM](https://github.com/vllm-project/vllm), [SGLang](https://github.com/sgl-project/sglang), [llama.cpp](https://github.com/ggerganov/llama.cpp), [MLX](https://github.com/ml-explore/mlx), [Exo](https://github.com/exo-explore/exo), [LiteLLM](https://github.com/BerriAI/litellm), cloud (OpenAI/Anthropic/Google), and more. Same `InferenceEngine` interface, swap freely.

-   **Automated Workflows**

    ---

    Cron-based agents that monitor, summarize, and act. Code review, email triage, research digests — running 24/7 on your hardware.

-   **Hardware-Aware**

    ---

    Auto-detects GPU vendor, model, and VRAM. Recommends the optimal engine for your hardware.

-   **Offline-First**

    ---

    All core functionality works without a network connection. Cloud APIs are optional extras.

-   **OpenAI-Compatible API**

    ---

    `alp serve` starts a FastAPI server with SSE streaming. Drop-in replacement for OpenAI clients.

-   **Energy & Token Tracking**

    ---

    Opt-in local telemetry for GPU power draw, token counts, and latency. See what each query uses in watts and tokens.

-   **Private by Default**

    ---

    No usage analytics, ever. Local telemetry is off until you turn it on, and it never leaves your machine. See [Privacy](telemetry.md).

</div>

---

## Documentation

<div class="grid cards" markdown>

-   **[Getting Started](getting-started/installation.md)**

    ---

    Install ALP, configure your first engine, and run your first query.

-   **[User Guide](user-guide/cli.md)**

    ---

    CLI, Python SDK, and guides for [Morning Digest](user-guide/morning-digest.md), [Deep Research](user-guide/deep-research.md), [Code Assistant](user-guide/code-assistant.md), [Scheduled Monitor](user-guide/scheduled-monitor.md), [Simple Chat](user-guide/chat-simple.md), [Evaluations](user-guide/evaluations.md), agents, memory, tools, and telemetry.

-   **[Architecture](architecture/overview.md)**

    ---

    Five-primitive design, registry pattern, query flow, and cross-cutting learning.

-   **[API Reference](api-reference/alp/index.md)**

    ---

    Auto-generated reference for every module.

-   **[Deployment](deployment/docker.md)**

    ---

    Docker, systemd, launchd. GPU-accelerated container images.

-   **[Development](development/contributing.md)**

    ---

    Local workflow (`./dev.sh`, `make`), contributing guide, extension patterns, and roadmap.

</div>

## Project

ALP is developed in the open at [github.com/devsolux/alp](https://github.com/devsolux/alp)
under the Apache 2.0 license. The current release is **1.0.0**.

- [Changelog](https://github.com/devsolux/alp/blob/main/CHANGELOG.md)
- [Issues](https://github.com/devsolux/alp/issues)
- [Report a vulnerability](https://github.com/devsolux/alp/security/advisories/new) privately

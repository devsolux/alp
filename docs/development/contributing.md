# Contributing Guide

How to set up a development checkout, run the checks, and contribute code to ALP. The short
version of the rules is in [`AGENTS.md`](https://github.com/devsolux/alp/blob/main/AGENTS.md);
the day-to-day commands, the git workflow and releases are in
[Local Workflow & Releases](workflow.md).

---

## Development Setup

### Prerequisites

| Tool | Version | Notes |
|---|---|---|
| [uv](https://docs.astral.sh/uv/) | current | Manages Python 3.13 (default) or 3.14 and the virtualenv |
| [rustup](https://rustup.rs) | current | Installs Rust 1.101.0, pinned by `rust-toolchain.toml`, with rustfmt and clippy |
| Node.js | 24 or newer | With npm 11.21.3 (`frontend/package.json` `packageManager`) |
| gitleaks, ShellCheck, actionlint, zizmor | current | The commit hook and `make lint` (`brew install gitleaks shellcheck actionlint zizmor`) |
| [gh](https://cli.github.com) | current | Only for the `make github-*` targets |

Use rustup's `cargo`. Homebrew's standalone `cargo` ignores the toolchain pin; `make` and
`./dev.sh` put rustup's proxies first on `PATH`.

### Clone and Install

```bash
git clone https://github.com/devsolux/alp.git
cd alp
./dev.sh doctor   # lists what is installed and what is missing; changes nothing
./dev.sh setup    # uv sync, alp_rust, npm ci in frontend/, git hooks
```

`./dev.sh setup` runs `make setup` (the Python 3.13 venv with the `dev`, `server`,
`inference-cloud` and `framework-comparison` extras, plus the pre-commit hook), `make build` (the
`alp_rust` extension) and `npm ci` for the web UI.

!!! tip "Optional extras"
    Add extras for the backends you work on:

    ```bash
    uv sync --extra dev --extra memory-faiss --extra memory-colbert
    uv sync --extra dev --extra inference-google
    uv sync --extra dev --extra docs
    ```

### Verify Installation

```bash
uv run alp --version   # 1.0.0 at the v1.0.0 tag, 1.0.1.devN+g<commit> after it
uv run alp --help      # every subcommand
```

The version comes from git tags through hatch-vcs. A copy without git history reports
`1.0.0`, the `fallback_version` in `pyproject.toml`.

### Run It

```bash
./dev.sh dev       # API server and web UI with hot reload, opened in the browser
./dev.sh desktop   # the desktop app (Tauri) in development mode
```

---

## Running Tests

ALP uses [pytest](https://docs.pytest.org/) for Python, `cargo test` for Rust and
[Vitest](https://vitest.dev/) for the web UI.

```bash
./dev.sh test                                   # full Python suite with the coverage gate (make test)
./dev.sh test tests/core/test_config.py -q      # one file
./dev.sh test tests/core/test_config.py::TestDefaults -q
./dev.sh test-rust -p alp-core                  # one crate
./dev.sh test-web src/lib/sse.test.ts           # one web UI test
```

`./dev.sh` sets `LANGUAGE=en`, which some tests need because they assert on git's English
messages. Set it yourself when you call `uv run pytest` directly.

### Test Markers

Tests that need specific hardware or services carry pytest markers. `make test` skips `live`,
`cloud` and `hub`; the others skip themselves when the requirement is missing.

| Marker | Requires |
|---|---|
| `live` | A running inference engine (Ollama, vLLM, ...) |
| `cloud` | Cloud API keys (`OPENAI_API_KEY`, ...) |
| `nvidia` | An NVIDIA GPU |
| `amd` | An AMD GPU with ROCm |
| `apple` | Apple Silicon |
| `slow` | Nothing, but takes long |

```bash
./dev.sh test tests/ -m live -q          # only the live engine tests
./dev.sh test tests/ -m "not slow" -q
```

!!! info "Registry isolation in tests"
    The test `conftest.py` has an `autouse` fixture that clears every registry and resets the
    event bus before each test. Modules whose registrations must survive that use the
    `ensure_registered()` pattern described below.

---

## Linting and Formatting

[Ruff](https://docs.astral.sh/ruff/) lints and formats the Python code, configured in
`pyproject.toml`: rules `E`, `F`, `I`, `W` and `UP` (`UP042` ignored), targeting Python 3.13.

```bash
./dev.sh check    # ruff lint + format check, workflow policy, manifest versions, staged secrets
./dev.sh format   # ruff format
```

Rust code must pass `cargo clippy --all-targets -- -D warnings` (`make rust`). The web UI must
pass `tsc --noEmit` (`make frontend`).

---

## Building Documentation

The site uses [Material for MkDocs](https://squidfunnel.com/mkdocs-material/) and reads
its navigation from `mkdocs.yml`. [mkdocstrings](https://mkdocstrings.github.io/) generates
the API reference from NumPy-style docstrings.

```bash
./dev.sh docs     # live preview on http://127.0.0.1:8001 (port 8000 is the API server's)
make docs         # build the static site into site/
```

### GitHub Wiki

Edit `docs/`, `README.md` or `CHANGELOG.md` and run `make docs-wiki` from the ALP checkout.
The command creates `dist/alp-wiki.zip` with:

- `Home.md`, made from `README.md`
- `Overview.md`, made from `docs/index.md`
- `Changelog.md`, made from `CHANGELOG.md`
- `_Sidebar.md`, the guide pages and their images

Links between these files become wiki links, and the wiki links to the API reference on the
documentation site. A broken link stops the export.

A maintainer can publish the archive through the wiki's [separate Git repository](https://docs.github.com/en/communities/documenting-your-project-with-wikis/adding-or-editing-wiki-pages#adding-or-editing-wiki-pages-locally).
For a new wiki, create its Home page in the GitHub Wiki tab first. From the ALP checkout,
clone the wiki to a separate directory and extract the archive there:

```bash
git clone https://github.com/devsolux/alp.wiki.git ../alp-wiki
unzip -o dist/alp-wiki.zip -d ../alp-wiki
git -C ../alp-wiki status --short
git -C ../alp-wiki diff
```

Review the changed and new pages, then commit and push them on the wiki's default branch.
If a source page was renamed or removed, remove its old wiki page as part of the same review.

---

## Project Structure

The source code is organized under `src/alp/`:

```
src/alp/
    __init__.py                 # Package root, __version__
    sdk.py                      # ALP class — high-level Python SDK

    core/                       # Shared infrastructure
        config.py               # ALPConfig, hardware detection, TOML loader
        events.py               # EventBus pub/sub system
        registry.py             # RegistryBase[T] and all typed registries
        types.py                # Message, ModelSpec, ToolResult, Trace, etc.

    intelligence/               # Model management and query routing
        model_catalog.py        # BUILTIN_MODELS, register/merge helpers
        router.py               # HeuristicRouter, build_routing_context

    engine/                     # Inference engine backends
        _stubs.py               # InferenceEngine ABC
        _base.py                # EngineConnectionError, messages_to_dicts
        _discovery.py           # discover_engines, discover_models, get_engine
        _openai_compat.py       # OpenAI-compatible wrapper
        ollama.py               # OllamaEngine
        openai_compat_engines.py   # Data-driven registration (vLLM, SGLang, llama.cpp, MLX, LM Studio)
        cloud.py                # CloudEngine (OpenAI/Anthropic/Google)

    agents/                     # Agent implementations
        _stubs.py               # BaseAgent ABC, ToolUsingAgent, AgentContext, AgentResult
        simple.py               # SimpleAgent — single-turn, no tools
        orchestrator.py         # OrchestratorAgent — multi-turn tool calling (function_calling + structured)
        native_react.py         # NativeReActAgent — Thought-Action-Observation loop
        native_openhands.py     # NativeOpenHandsAgent — CodeAct-style code execution
        rlm.py                  # RLMAgent — recursive LM with persistent REPL
        openhands.py            # OpenHandsAgent — wraps real openhands-sdk
        claude_code.py          # ClaudeCodeAgent — Claude Agent SDK via Node.js subprocess
        claude_code_runner/     # Bundled Node.js runner for the Claude Agent SDK

    memory/                     # Memory / retrieval backends
        _stubs.py               # MemoryBackend ABC, RetrievalResult
        sqlite.py               # SQLiteMemory — FTS5 default backend
        faiss_backend.py        # FAISS vector backend
        colbert_backend.py      # ColBERTv2 backend
        bm25.py                 # BM25 backend
        hybrid.py               # Hybrid (RRF fusion) backend
        chunking.py             # ChunkConfig, chunk_text
        context.py              # ContextConfig, inject_context
        ingest.py               # ingest_path, read_document

    tools/                      # Tool system
        _stubs.py               # BaseTool ABC, ToolSpec, ToolExecutor
        calculator.py           # CalculatorTool — safe AST math
        think.py                # ThinkTool — reasoning scratchpad
        retrieval.py            # RetrievalTool — memory search
        llm_tool.py             # LLMTool — sub-model calls
        file_read.py            # FileReadTool — safe file reading
        web_search.py           # WebSearchTool
        code_interpreter.py     # CodeInterpreterTool

    learning/                   # Router policies and reward functions
        _stubs.py               # RouterPolicy ABC, RewardFunction ABC
        routing/                # Model selection
            heuristic_policy.py # Wire HeuristicRouter to registry
            learned_router.py   # LearnedRouterPolicy — learns from traces
            heuristic_reward.py # HeuristicRewardFunction

    traces/                     # Full interaction recording
        store.py                # TraceStore — SQLite persistence
        collector.py            # TraceCollector — wraps agents
        analyzer.py             # TraceAnalyzer — aggregated queries

    telemetry/                  # Inference telemetry
        store.py                # TelemetryStore — SQLite persistence
        aggregator.py           # TelemetryAggregator — per-model/engine stats
        wrapper.py              # instrumented_generate() wrapper

    bench/                      # Benchmarking framework
        _stubs.py               # BaseBenchmark ABC, BenchmarkSuite
        latency.py              # LatencyBenchmark
        throughput.py           # ThroughputBenchmark

    server/                     # OpenAI-compatible API server
        app.py                  # FastAPI application factory
        routes.py               # /v1/chat/completions, /v1/models, /health

    mcp/                        # MCP (Model Context Protocol) layer

    cli/                        # Click CLI commands
        __init__.py             # main group
        ask.py                  # alp ask
        init_cmd.py             # alp init
        model.py                # alp model list/info
        memory_cmd.py           # alp memory index/search/stats
        telemetry_cmd.py        # alp telemetry stats/export/clear
        bench_cmd.py            # alp bench run
        serve.py                # alp serve
```

---

## Code Conventions

### File Naming

| Pattern | Purpose | Examples |
|---|---|---|
| `_stubs.py` | ABC definitions and dataclasses | `engine/_stubs.py`, `agents/_stubs.py`, `tools/_stubs.py` |
| `_discovery.py` | Auto-detection and probing logic | `engine/_discovery.py` |
| `_base.py` | Shared utilities and re-exports | `engine/_base.py` |
| `*_cmd.py` | CLI command modules | `init_cmd.py`, `memory_cmd.py`, `bench_cmd.py` |

### Registry Pattern

All extensible components use the decorator-based registry pattern. New
implementations are added by decorating a class -- no factory modifications
needed:

```python
from alp.core.registry import EngineRegistry

@EngineRegistry.register("my_engine")
class MyEngine(InferenceEngine):
    ...
```

Available registries:

| Registry | Stores | Key examples |
|---|---|---|
| `ModelRegistry` | `ModelSpec` objects | `"qwen3.5:9b"`, `"llama3.1:70b"` |
| `EngineRegistry` | `InferenceEngine` classes | `"ollama"`, `"vllm"`, `"llamacpp"` |
| `MemoryRegistry` | `MemoryBackend` classes | `"sqlite"`, `"faiss"`, `"bm25"` |
| `AgentRegistry` | `BaseAgent` classes | `"simple"`, `"orchestrator"` |
| `ToolRegistry` | `BaseTool` classes | `"calculator"`, `"think"`, `"retrieval"` |
| `RouterPolicyRegistry` | `RouterPolicy` classes | `"heuristic"`, `"learned"` |
| `BenchmarkRegistry` | `BaseBenchmark` classes | `"latency"`, `"throughput"` |

### Optional Dependencies

Backends that depend on optional packages use the `try/except ImportError`
pattern to fail gracefully when deps are not installed:

```python
# In __init__.py — import to trigger registration
try:
    import alp.memory.faiss_backend  # noqa: F401
except ImportError:
    pass
```

This ensures the package always loads, even if `faiss-cpu` or other optional
dependencies are not installed.

### The `ensure_registered()` Pattern

Benchmark and learning modules use lazy registration so that their entries
survive registry clearing in tests:

```python
def ensure_registered() -> None:
    """Register the latency benchmark if not already present."""
    if not BenchmarkRegistry.contains("latency"):
        BenchmarkRegistry.register_value("latency", LatencyBenchmark)
```

This pattern checks `contains()` before registering, making it safe to call
multiple times without raising a duplicate-key error.

### Dataclass Conventions

- Use `slots=True` on all dataclasses for memory efficiency:

```python
@dataclass(slots=True)
class BenchmarkResult:
    benchmark_name: str
    model: str
    ...
```

### Type Hints

- All function signatures must have type annotations
- Use `from __future__ import annotations` at the top of every module
- Use `Optional[X]` for nullable types
- Use `Sequence` for read-only collections, `List` for mutable ones

### Import Style

- Absolute imports only (`from alp.core.registry import ...`)
- Sort imports with `ruff` (isort rules enabled)
- Place `from __future__ import annotations` as the first import

---

## PR Guidelines

### Before Submitting

1. **Run the checks of the part you changed**, and list them in the pull request. GitHub runs none:
    ```bash
    make lint                                              # Ruff, rustfmt, ShellCheck, versions
    LANGUAGE=en uv run pytest tests/engine -q              # the tests of the changed package
    cd frontend && npx vitest run src/lib/sse.test.ts      # one web UI test
    ```
   The full checks (`make release-check`) run once before a release. See
   [Local Workflow](workflow.md#when-checks-run).
2. **Add tests** for new behaviour, and a regression test for a fixed bug, in the matching
   `tests/` subdirectory (new engine tests go in `tests/engine/`).
3. **Follow the registry pattern** for any new extensible component.
4. **Record user-visible changes** under `## [Unreleased]` in `CHANGELOG.md` and in the affected
   page under `docs/`.

### Commit Messages

Use [Conventional Commits](https://www.conventionalcommits.org/): `<type>(<optional scope>):
<what changed>`, at most 72 characters, where the type is one of `feat`, `fix`, `docs`,
`style`, `refactor`, `perf`, `test`, `build`, `ci`, `chore` or `revert`. `make github-push`
enforces this.

### What Makes a Good PR

- **Focused:** one feature, fix, or refactor per PR
- **Tested:** unit tests cover the new code paths
- **Documented:** docstrings and documentation pages are updated for new public API
- **No compatibility shims:** a breaking change removes the old name instead of keeping an
  alias, and documents the upgrade step in `CHANGELOG.md`
- **New network calls are opt-in:** a new outgoing connection, telemetry or analytics needs an
  explicit opt-in path and a note in [Privacy](../telemetry.md)

### Adding a New Primitive Component

When adding a new engine, memory backend, agent, tool, benchmark, or router
policy:

1. Implement the corresponding ABC
2. Register with the appropriate `@XRegistry.register("key")` decorator
3. Add an import in the module's `__init__.py` (with `try/except ImportError`
   if the component has optional deps)
4. Add tests in the matching `tests/` subdirectory
5. Add an entry in `pyproject.toml` under `[project.optional-dependencies]`
   if the component requires new packages

See the [registry pattern](#registry-pattern) section above for complete examples.

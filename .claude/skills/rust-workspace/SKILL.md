---
name: rust-workspace
description: >-
  Rust engineering for the ALP Cargo workspace in rust/ (crates/alp-*) and the PyO3 extension
  alp_rust built from crates/alp-python. Covers feature work, repository-scale refactors and
  safe renames, Clippy and compiler fixes, panic hardening, ownership and async lock-scope
  issues, and PyO3 boundary changes under the pinned 1.100.1 toolchain. Use whenever a change
  touches .rs files or Cargo manifests under rust/, or when the Python side calls into
  alp_rust.
---

# Rust workspace engineering for ALP

Make the complete, coherent change the objective requires, prove it, and leave no
half-migration behind. Semantic coherence sets the boundary, not diff size, and no unrelated
churn goes in.

## Workspace facts

- **Workspace:** `rust/Cargo.toml` with `resolver = "3"`, edition 2024 and
  `rust-version = "1.100"`. The version is 1.0.0, shared through `[workspace.package]`.
- **Toolchain:**
  - The repo-root `rust-toolchain.toml` pins 1.100.1 with rustfmt and clippy.
  - Use rustup's proxies: `export PATH="/opt/homebrew/opt/rustup/bin:$PATH"` on macOS with
    Homebrew. Homebrew's own `cargo` ignores the pin and resolves newer crates.
  - Resolver 3 only picks dependency versions whose `rust-version` fits 1.100.
- **Crates** (`rust/crates/`):
  - `alp-core`, `alp-engine`, `alp-agents`, `alp-tools`, `alp-learning`
  - `alp-telemetry`, `alp-traces`, `alp-security`, `alp-mcp`, `alp-sessions`
  - `alp-workflow`, `alp-skills`, `alp-recipes`, `alp-templates`, `alp-a2a`, `alp-scheduler`
  - `alp-python`: the PyO3 cdylib, imported in Python as `alp_rust`
- **Shared dependencies** come from `[workspace.dependencies]`: `serde`, `serde_json`,
  `toml`, `thiserror` 2, `tracing`, `tokio`, `reqwest` (rustls, no native-tls), `rusqlite`
  (bundled), `regex` and `pyo3` 0.30.
- **Python side:**
  - `src/alp/_rust_bridge.py` and its callers in `src/alp/` use `alp_rust`.
  - `make build` (`maturin develop`) rebuilds the extension into the venv. Python tests use
    the last built copy.
- **Separate projects:**
  - `examples/cross_device_travel` (checked by `make rust`).
  - `frontend/src-tauri` (see the `tauri-desktop` skill).
- **No legacy API.** Engines are built with `Engine("<name>", host)` (`"vllm"` and `"sglang"`
  use the dedicated engines). Do not add per-engine aliases, renamed-from types or
  compatibility variants.

## Rules

1. **No half-migrations.** Update everything a change touches, in Rust and in Python:
   definitions, callers, `use` paths, re-exports, `mod` declarations, tests, doctests,
   examples, docs, string-based names (serde renames, registry keys, Python-visible names),
   and `src/alp` callers with their tests.
2. **Changes to public contracts are deliberate.** These are observable behavior:
   - the Python-visible API of `alp_rust`
   - `pub` items reachable across crates
   - serde formats and SQLite schemas
   - error variants, ordering, panic conditions, drop timing, lock scope, `.await`
     boundaries and cancellation

   Change them only when asked. Record breaking changes in `CHANGELOG.md` with an upgrade
   step. Never add compatibility aliases.
3. **Approval required** before you change:
   - dependencies, the MSRV or toolchain, or lint policy
   - existing `unsafe` or FFI
   - cryptography, auth or `alp-security`
4. **No new `unsafe`** to get around ownership, lifetimes or performance.
5. **Never hide errors.**
   - Don't turn an error into a default, empty value or ignored `Result` (`let _ =`,
     `unwrap_or_default()` on fallible I/O).
   - Use `thiserror` enums and `?`.
   - `unwrap` and `expect` are for tests and documented invariants only.
6. **No lint suppression as a shortcut.** Fix the Clippy finding. An `#[allow]` needs a
   comment explaining why the lint is wrong in that place.
7. **No test manipulation.** Never weaken, skip or rewrite a test just to accept new
   behavior.
8. **No speculative abstraction.** Add traits, generics, macros or crates only for several
   real uses or a clear domain boundary.
9. **Claims need evidence.** Claim a speedup only from a comparable benchmark. Claim a check
   passed only after running it.

## Async, SQLite and PyO3

- **Async:**
  - Never hold a `std::sync::Mutex` guard across `.await`. Use `tokio::sync` locks or
    restructure.
  - Keep lock scopes short.
  - Consider cancellation: what happens if this future is dropped mid-way?
- **SQLite:**
  - `rusqlite` is blocking. Call it through `tokio::task::spawn_blocking` from async code,
    or keep it on a dedicated thread.
  - Schema changes are additive migrations. Existing `ALTER TABLE` steps stay, because
    removing them loses user data.
- **PyO3:**
  - Release the GIL around blocking or long work with `py.detach(|| ...)` (the PyO3 0.26+
    name for `allow_threads`).
  - Never hold the GIL while calling `block_on`.
  - Convert errors at the boundary to specific Python exceptions (`PyValueError`,
    `PyRuntimeError`, or `create_exception!` types), never panics.
  - Validate inputs from Python as untrusted.
  - Keep `#[pyclass]` and `#[pyfunction]` names stable.
- **Tokio runtime:** reuse the extension's shared runtime. Do not create a runtime per call.

## Workflow

1. **Classify the request.** Is it an audit, an implementation, an explanation or a plan?
   Settle the scope and which behavior changes are allowed.
2. **Read the constraints:**
   - this file and `AGENTS.md`
   - `rust/Cargo.toml` and the crate manifests, `rust-toolchain.toml`
   - the `cfg` and feature gates in play
3. **Map the affected surface:**
   - definitions, callers, trait impls, re-exports, macros and features
   - Python callers (search `src/alp` and `tests` for the symbol and its Python name)
4. **Establish a baseline:** run the narrowest existing tests before you edit, and note any
   failures that were already there.
5. **Implement in coherent batches**, each complete end to end.
6. **Verify, narrowest first:**
   - Format and test the crate:

     ```bash
     cd rust && cargo fmt --all -- --check
     cd rust && cargo clippy -p alp-core --all-targets -- -D warnings
     cd rust && cargo test -p alp-core
     ```

   - Run the full Rust gate: `make rust`.
   - If `alp-python` or anything it exposes changed, rebuild and run the affected Python
     tests:

     ```bash
     make build && LANGUAGE=en uv run pytest tests/<area> -q
     ```

7. **Review the diff.** Every changed file belongs to the objective. No lockfile churn, no
   generated files, no stray formatting.

## Reporting

For an audit, give one entry per finding:

```markdown
### RUST-NNN: <category>: <title>
- **Location**: `rust/crates/<crate>/src/<file>.rs`, `fn_name`
- **Evidence**: what the code does today, with the line
- **End state**: the change, and every coupled file
- **API/behavior impact**: internal only / Python-visible / breaking (needs a CHANGELOG entry)
- **Risk/value** and **Verification**: the commands that will prove it
```

For an implementation, report:

- the scope you implemented
- files and symbols changed
- behavior and API impact, including CHANGELOG lines
- the verification commands with their real results
- remaining risk: unverified targets, failures that were already there, deferred ideas

---
Adapted for ALP from the `engineering-rust-refactoring-specialist` skill in the Agents Skills
collection (BYOKG room `Skills`, MIT license).

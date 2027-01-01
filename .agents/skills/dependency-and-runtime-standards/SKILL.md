---
name: dependency-and-runtime-standards
description: Runtime baselines, dependency version formatting, and the upgrade/cleanup workflow for this repo's Rust, Node.js and Python code. Use whenever you add, upgrade or remove a dependency; edit Cargo.toml, package.json, pyproject.toml, rust-toolchain.toml, Dockerfiles, CI workflows or the Makefile; or touch toolchain/runtime version checks in installers, doctor or docs.
---

# Dependency & runtime standards

The project is a greenfield `1.0.0` codebase. Keep it on current runtimes and
current dependency releases with **no legacy shims, polyfills or
backward-compatibility branches**. Never bump the project's own version as part of an
upgrade; only `make set-version` changes it, for a release.

## Runtime baselines

| Runtime | Baseline | Where it is pinned (update together) |
|---|---|---|
| Rust | **1.101.0**, `edition = "2024"`, `rust-version = "1.101"` | `rust/Cargo.toml` (`[workspace.package]`), `frontend/src-tauri/Cargo.toml`, `examples/cross_device_travel/Cargo.toml`, the root `rust-toolchain.toml` (one file; rustup finds it from every subdirectory, including `maturin develop` run at the root), `deploy/docker/Dockerfile*` (`rustup toolchain install`), `scripts/ci/desktop-linux.Dockerfile`. `.github/workflows/release.yml` reads the toolchain file (`rustup toolchain install`), so it holds no copy of the pin |
| Node.js | **>= 24.0.0**, npm `11.21.3` | `engines.node` in every `package.json`, `frontend/package.json` `packageManager` + `engines.npm`, `Makefile` `NPM_VERSION`, `NODE_VERSION` in `.github/workflows/release.yml` (a Node.js release that ships this npm), `node:` stages in `deploy/docker/Dockerfile*`, Node checks in `src/alp/cli/doctor_cmd.py`, `src/alp/agents/claude_code.py`, `src/alp/cli/gui_cmd.py`, `src/alp/channels/whatsapp_baileys.py` |
| Python | **3.13–3.14**: `requires-python = ">=3.13,<3.15"` | `pyproject.toml` (+ classifiers, `[tool.ruff] target-version`), `rust/crates/alp-python/pyproject.toml`, `Makefile` (`UV_PYTHON`, `PY_TOOL`, bandit, `test-py314` lane), `dev.sh` (`UV_PYTHON` default), `scripts/quickstart.sh`, `deploy/windows/install.ps1`, `src/alp/cli/doctor_cmd.py`, `frontend/src-tauri/src/lib.rs` (Windows ARM64 `cpython-3.13-windows-x86_64-none` / `PYO3_CROSS_PYTHON_VERSION`), Docker `python:` images / `uv python install`, `PYTHON_VERSION` in `.github/workflows/release.yml` (the newest version that GitHub offers for Linux, macOS and Windows; `make outdated` checks it), `python-version` in `.github/workflows/docs.yml`, docs |

Keep an **upper bound** on `requires-python`: `scripts/install/install.sh`
provisions the newest minor below it. `scripts/quickstart.sh` reads
`engines.node` (must stay `>=X.Y.Z`) and `packageManager` (`npm@X.Y.Z`).

Docker base images are pinned as `tag@sha256:digest`. Look the digest up in the
registry (Docker Hub API) for the exact tag — never invent or reuse a digest.

## Version formatting

**Cargo.toml** (`[dependencies]`, `[dev-dependencies]`, `[build-dependencies]`,
`[workspace.dependencies]`, `[target.'cfg(…)'.dependencies]`):

- major >= 1 → `"X"` (e.g. `serde = "1"`, `url = "2"`)
- `0.Y.Z` with Y >= 1 → `"0.Y"` (e.g. `reqwest = "0.13"`)
- `0.0.Z` → keep exact `"0.0.Z"` (every patch is breaking)
- leave pre-releases, build metadata, explicit operators (`^ ~ >= <= > < = *`),
  `workspace = true`, `path` and `git` as they are unless crossing a major
- preserve inline-table keys (`features`, `optional`, `default-features`,
  `package`, `registry`) and comments
- shared crates live in `[workspace.dependencies]`; members use
  `{ workspace = true }` and `[lints] workspace = true`

**package.json** (`dependencies`, `devDependencies`, `peerDependencies`,
`optionalDependencies`, object-form bundled deps): plain SemVer becomes
`"^X.Y.Z"` on the latest release. Do not touch other range operators
(`~ > < = * x || -`), protocols (`workspace: catalog: file: link: portal:
patch: git: git+ github: http: https: npm: jsr:`) or dist-tags. Change
`overrides`/`resolutions` only when they hold an outdated version.

One deliberate exception: `src/alp/agents/claude_code_runner/package.json`
pins `@anthropic-ai/claude-agent-sdk` to an **exact** version. The runner ships
without a lockfile, and `ClaudeCodeAgent._ensure_runner()` compares the
installed SDK version with that string to decide whether to reinstall. Bump it
to the latest exact version (and the literal in
`tests/agents/test_claude_code.py`), never to a range.

**pyproject.toml**: floors (`>=X.Y.Z`) track the version the fresh `uv.lock`
resolves. Replace bare `==` pins with ranges unless a comment says the pin is
deliberate (e.g. `litellm==…` "Exact security pin"). Keep commented upper caps
(`av<19`, `onnxruntime<1.24` for Intel macOS) until their reason is gone.
Markers inside TOML strings use single quotes (`sys_platform == 'darwin'`).

Any dependency with an inline `# pinned` / `# exact` / "held at" comment keeps
its constraint until the comment's reason is resolved.

## Code standards that go with the baselines

- **Rust**: edition 2024 idioms — let-chains (clippy collapses nested `if`),
  `unsafe {}` blocks inside `unsafe fn`, `std::sync::LazyLock`/`OnceLock`
  instead of `once_cell`, plain `$x:expr` macro fragments (no `expr_2021`).
  Prefer stabilized std APIs over hand-rolled helpers: `str::trim_prefix` /
  `trim_suffix` (not `strip_prefix(..).unwrap_or(..)`), `Vec::from_fn`,
  `core::mem::DropGuard` (not ad-hoc `impl Drop` guard structs),
  `bool::toggle()`, `!` instead of `std::convert::Infallible`.
- `[workspace.lints.cargo] unused_dependencies = "warn"` (and `[lints.cargo]`
  in the standalone crates): remove what it reports; trust it over
  `cargo machete`, which misreads renamed lib targets.
- Never hardcode Cargo's internal `target/` layout (`build/`, `deps/`,
  `.fingerprint/`) in scripts, tests or CI; use `cargo metadata` or
  `--message-format=json`. Final artifact paths (`target/<triple>/release/<bin>`)
  are fine.
- **Node**: use built-ins instead of `node-fetch`, `rimraf`, `glob`, `cross-env`
  (`fetch`, `fs.rm`, `fs.glob`, `--env-file`, `node:test`). The WhatsApp bridge
  runs `src/bridge.ts` directly via Node's type stripping — only erasable
  TypeScript syntax there (`erasableSyntaxOnly`, `verbatimModuleSyntax`,
  `import { type X }`), checked with `npm run typecheck`.
- **Python**: ruff selects `E F I W UP` (UP042 ignored: `StrEnum` changes
  `str()` output). Use builtin generics, `X | None`, `datetime.UTC`,
  `collections.abc`, PEP 695 generics (`def f[T](…)`, `class C[T]:`),
  `tomllib` directly — no `tomli`/`sys.version_info` fallbacks for versions
  below the floor.

## Upgrade & cleanup workflow

1. **Discover** manifests (ignore `.git/`, `node_modules/`, `target/`, `.venv/`).
2. **Purge** stale state before resolving: `target/`, `Cargo.lock`;
   `node_modules/`, `dist/`, `*.tsbuildinfo`, npm/pnpm/yarn/bun lockfiles;
   `.venv/`, `__pycache__/`, `.pytest_cache/`, `.ruff_cache/`, `.mypy_cache/`,
   `*.egg-info/`, `uv.lock`. There is no VCS safety net in some checkouts —
   snapshot first.
3. **Look up real versions**: crates.io API / `cargo info`, `npm view <pkg>
   version`, PyPI JSON API, Docker Hub tags API. Never guess a version.
4. **Read changelogs** for every major (or pre-1.0 minor) bump and migrate the
   calling code properly — no compatibility wrappers. If a migration is a
   redesign, hold the crate with a comment explaining why and raise it with the
   user instead of half-migrating.
5. **Rust edition/toolchain moves**: run `cargo fix --edition` while still on
   the old edition, review the drop-order (`tail_expr_drop_order`) warnings,
   revert `expr_2021` fragments, then switch the edition, `cargo fmt`, and
   `cargo clippy --fix`.
6. **Regenerate lockfiles**: `cargo generate-lockfile` (each of `rust/`,
   `frontend/src-tauri/`, `examples/cross_device_travel/`), `npm install` in
   `frontend/`, `uv lock`; then set Python floors from the lock.
7. **Verify** (all must pass):
   - `cd rust && cargo clippy --workspace --all-targets -- -D warnings && cargo test --workspace`
   - `cd frontend/src-tauri && cargo clippy --all-targets && cargo test` (needs `frontend/dist/index.html`)
   - `cargo clippy/test --locked --manifest-path examples/cross_device_travel/Cargo.toml`
   - `cd frontend && npm test && npx tsc --noEmit && npm run build`
   - `make lint`
   - `uv run maturin develop --manifest-path rust/crates/alp-python/Cargo.toml` then the pytest command from `make test`
   - `make workflows` after touching `.github/workflows/`
   Use rustup's proxies (`/opt/homebrew/opt/rustup/bin` first on `PATH`, as the
   Makefile does) so the root `rust-toolchain.toml` is honored; Homebrew's
   `cargo` ignores it. Do not add nested toolchain files: one pin cannot drift.

## Known holds and follow-ups

- `meval 0.2` (2018, pulls `nom 1.2.4`, a future-incompat warning) backs the
  calculator tool; replacing it changes the expression grammar.
- `deploy/docker/Dockerfile.gpu` stays on the CUDA 12.4 image. It accepts NVIDIA drivers from
  470 on; the CUDA 12.9 image accepts only 535 and newer.

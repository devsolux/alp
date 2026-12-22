---
name: tauri-desktop
description: >-
  Builds, reviews and hardens the ALP Tauri 2 desktop app in frontend/src-tauri.
  It covers #[tauri::command] design and validation, capabilities and permissions, CSP, the
  shell sidecar (Ollama), keychain storage, tray, global shortcut, overlay window, single
  instance, updater, bundling, code signing and notarization. Use for any change to
  src-tauri/src/lib.rs, tauri.conf.json, capabilities/*.json, Entitlements.plist or the
  desktop release workflow, and for desktop security reviews.
---

# Tauri 2 desktop engineering for ALP

The web is the UI and the OS is the API. Keep the privileged surface small, validate every
crossing, and never ship an update path you have not tested.

## The app as it is

| Item | Where / value |
|---|---|
| Crate | `frontend/src-tauri` (`alp-desktop`), its own Cargo project and lockfile. Not part of `rust/`, so `make rust` does not check it; `make desktop-check` does |
| Commands | About 30 `#[tauri::command]` functions in `src/lib.rs`, registered in `invoke_handler`. They manage the backend lifecycle, inference source, Ollama models, cloud keys, speech, overlay, and data fetches from the ALP server |
| Frontend calls | `invoke()` wrappers in `frontend/src/lib/api.ts`. Desktop-only code is gated by `isTauri()` |
| Permissions | `capabilities/default.json` for window `main`. Generated schemas in `gen/` |
| Plugins | notification, shell (sidecar `binaries/ollama`, fetched by `scripts/download-ollama.sh`), global-shortcut, autostart, updater, single-instance, process, dialog |
| Secrets | Cloud API keys in the OS credential store through `keyring` (`keyring = "4"`: the native store of each platform, Secret Service over zbus on Linux) |
| CSP | `app.security.csp` in `tauri.conf.json` |
| Updater | `plugins.updater`: minisign public key and the GitHub `desktop-latest/latest.json` endpoint. `src/updater.rs` sets a stable-only comparator and exposes `check_for_update` / `install_update`; the webview has no `updater:` permission. Only `desktop-v*` builds are signed for update (`docs/desktop-auto-update.md`) |
| Bundle | All targets, `Entitlements.plist`, macOS minimum 10.15. Windows uses a SHA-256 digest with a timestamp URL |
| Release | `.github/workflows/desktop.yml` on `v*` (edge) and `desktop-v*` (stable) tags. `make act` dry-runs it. Each platform signs natively when its secrets are set (Apple Developer ID + notarization, Windows Authenticode by `.pfx` thumbprint); the `cosign-fallback` job gives every other download, and Linux always, a keyless `.sigstore.json` bundle (`docs/development/workflow.md#desktop-signing`) |

### Hotspots to check whenever you are nearby

Confirm each one before acting on it.

- **Shell permissions:** the `default` capability keeps only `shell:allow-open`, scoped by
  `plugins.shell.open` to `https:` URLs. Ollama and `alp serve` start from Rust. Never give the
  webview execute, spawn, stdin or kill permissions.
- **CSP:** `connect-src` is `'self'`, Tauri IPC, and `localhost` / `127.0.0.1` over `http:` and
  `ws:`; no remote host. `script-src` has no `'unsafe-inline'`; `style-src` keeps it for React
  and KaTeX inline styles. Never widen it; `tests/deployment/test_desktop_network_policy.py`
  and the `ipc_boundary_tests` in `lib.rs` pin it.
- **Server-calling commands** accept only a local `http://` API URL (`localhost` or
  `127.0.0.1`) and follow redirects only while the target stays local. Keep new ones the same.
- **Updater and signing:**
  - The updater is active but `bundle.createUpdaterArtifacts` is `false`. The release
    workflow turns it on for `desktop-v*` builds only; edge builds get no updater signature.
  - macOS `signingIdentity` is `"-"` (ad hoc).
  - Check how the release workflow overrides both before you change either.
  - Never give the webview an `updater:` permission: the manifest is unsigned, so a check it
    could proxy could offer an older signed build. `tests/deployment/` guards this.
- **Size:** `lib.rs` is over 4,000 lines. When you touch an area, consider extracting it into
  a module, such as `commands/keys.rs` or `commands/ollama.rs`. Extract in a separate,
  behavior-preserving change.
- **License:** MIT, matching the workspace root, `frontend/package.json` and the bundled
  `LICENSE` file. Keep all of them in step.

## Rules

1. **The webview is untrusted.** XSS in a rendered model answer or markdown document makes
   "our own frontend" an attacker. Every privileged decision happens in Rust.
2. **Commands are a public API.**
   - Expose narrow verbs (`save_cloud_key`, `pull_ollama_model`), never generic passthroughs
     such as `write_file(path, data)` or `exec(cmd)`.
   - Validate every argument in Rust: enums over free strings, length limits, allowlisted
     names.
   - Model names must match a strict pattern.
   - Paths are chosen through the dialog plugin or resolved under app directories, never
     taken raw from the webview.
3. **Capabilities are deny-by-default.**
   - Add the narrowest permission with a scope.
   - Tie it to the windows that need it. The overlay should not inherit `main`'s
     permissions.
   - Explain each new permission in the change and in the CHANGELOG.
4. **Secrets stay in the keychain.**
   - Commands may report that a key is present (`get_cloud_key_status`) but never return
     key values to the webview.
   - Never log key values, or persist them outside `keyring`.
5. **Remote content never gets IPC.** Do not load remote URLs into a window that has
   capabilities. Open external links in the system browser (`shell` open, `https:` only).
6. **The updater is the most critical code.**
   - Update manifests are signed with the minisign key. Never rotate or replace `pubkey`
     without a migration plan.
   - Test update-from-previous-version before release.
   - Know how to roll back: republish the previous `latest.json`.
7. **Signing is release-blocking.**
   - macOS distribution needs a Developer ID with hardened runtime and notarization.
   - Windows needs Authenticode with a timestamp.
   - Credentials live in the release environment, never in the repo.
8. **Don't block the main thread.**
   - Use `async` commands.
   - Use `tauri::async_runtime::spawn_blocking` for blocking or keychain work.
   - Never `block_on` inside a command.
   - Shared state goes through `tauri::State<'_, T>` with `Mutex` or `RwLock`. Never hold a
     `std` lock across `.await`.
9. **Errors cross the boundary as data.**
   - Return `Result<T, E>` where `E: serde::Serialize`. A typed error enum is better than
     `String`.
   - Messages are safe to show: no paths with usernames, no tokens.
10. **Platform conventions per OS:**
    - Cmd on macOS, Ctrl elsewhere.
    - Template tray icons on macOS.
    - Login items through autostart only after an explicit user choice.
    - Linux builds need `libdbus-1-dev` for the Secret Service backend.
11. **Footprint is a feature.**
    - Keep cold start, idle memory and installer size in check.
    - The Ollama sidecar is large, so do not add more bundled binaries casually.
12. **Offline works.** The app opens and explains its state without network or a running
    backend.

## Adding or changing a command

1. **Write the function in `src/lib.rs`** (or in a new module).
   - Give it typed parameters and validate them at the top.
   - Return a serializable result and error.
   - Tauri 2 maps the JavaScript argument `modelName` to the Rust parameter `model_name`.
2. **Register it in `invoke_handler`.**
3. **Add permissions if a plugin API is needed.** Add the narrowest scoped permission to
   `capabilities/default.json`, or to a new capability file per window.
4. **Add the TypeScript wrapper in `frontend/src/lib/api.ts`.**
   - Give it typed input and output.
   - Gate it behind `isTauri()`.
   - Map failures to user-facing errors.
5. **Write tests:**
   - Rust unit tests for the validation and pure logic (`cargo test` in `src-tauri`).
   - A vitest test for the wrapper, mocking `@tauri-apps/api/core`.
6. **Verify:**
   - `make desktop-check`
   - `cd frontend/src-tauri && cargo clippy --all-targets -- -D warnings`
   - `make frontend`
   - `cd frontend && npm run tauri dev`, to watch the real flow on macOS.

## Review checklist

- [ ] Each new or changed command: are its arguments validated in Rust, with the narrowest
      verb? Can it be abused from XSS?
- [ ] Is each capability change scoped, tied to a window and justified? Did any CSP source
      get added?
- [ ] Does any secret, path or token leak into return values, logs or errors?
- [ ] Is anything blocking on the main thread, or holding a lock across `.await`?
- [ ] Do the macOS, Windows and Linux behaviours each make sense: shortcuts, tray,
      autostart, keychain backend?
- [ ] Updater and signing settings: unchanged, or changed with a tested plan?
- [ ] Are the versions in `tauri.conf.json`, `src-tauri/Cargo.toml` and
      `frontend/package.json` still aligned?

Report findings with `path:line`, a severity (Critical / High / Medium / Low), the abuse or
failure scenario, and the concrete fix. List what you ran (`make desktop-check`,
`npm run tauri dev`) and what you could not run, such as signed builds or Windows and Linux.

---
Adapted for ALP from the `engineering-desktop-app-engineer` skill in the Agents Skills
collection (BYOKG room `Skills`, MIT license), narrowed to Tauri 2.

---
name: tauri-desktop
description: >-
  Builds, reviews and hardens the ALP Tauri 2 desktop app in frontend/src-tauri.
  It covers #[tauri::command] design and validation, capabilities and permissions, CSP, the
  shell sidecar (Ollama), keychain storage, tray, global shortcut, overlay window, single
  instance, bundling, code signing and notarization. Use for any change to
  src-tauri/src/lib.rs, tauri.conf.json, capabilities/*.json, Entitlements.plist or the
  desktop release workflow, and for desktop security reviews.
---

# Tauri 2 desktop engineering for ALP

The web is the UI and the OS is the API. Keep the privileged surface small, validate every
crossing, and never ship a package you have not tested.

## The app as it is

| Item | Where / value |
|---|---|
| Crate | `frontend/src-tauri` (`alp-desktop`), its own Cargo project and lockfile. Not part of `rust/`, so `make rust` does not check it; `make desktop-check` does |
| Commands | About 30 `#[tauri::command]` functions in `src/lib.rs`, registered in `invoke_handler`. They manage the backend lifecycle, inference source, Ollama models, cloud keys, speech, overlay, and data fetches from the ALP server |
| Frontend calls | `invoke()` wrappers in `frontend/src/lib/api.ts`. Desktop-only code is gated by `isTauri()` |
| Permissions | `capabilities/default.json` for window `main`. Generated schemas in `gen/` |
| Plugins | notification, shell (sidecar `binaries/ollama`, fetched by `scripts/download-ollama.sh`), global-shortcut, autostart, single-instance, process, dialog |
| Secrets | Cloud API keys in the OS credential store through `keyring` (`keyring = "4"`: the native store of each platform, Secret Service over zbus on Linux) |
| CSP | `app.security.csp` in `tauri.conf.json` |
| About | `build.rs` cuts the section of the shipped version out of `CHANGELOG.md` (`src/release_notes.rs`) and `src/about.rs` embeds it. The dialog is `frontend/src/components/AboutDialog.tsx`. No request, no file read at runtime |
| Updates | None in the app. SoluxHub installs and updates it on macOS, Linux and Windows. It gets versions and downloads from DevSolux Studio; the files are in the GitHub release of a `vX.Y.Z` tag |
| Bundle | `app`, `appimage` and `nsis`, nothing else. macOS minimum 10.15, one entitlement: the microphone, for dictation. The Windows installer needs no administrator rights and writes the registry key for SoluxHub (`windows/hooks.nsh`) |
| Release | `.github/workflows/release.yml` with the scripts in `scripts/release/`: a pushed `vX.Y.Z` tag publishes, a manual start is a dry run. `docs/development/release.md` describes the jobs, the files and the signatures |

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
- **Signing:** macOS `signingIdentity` is `"-"` (ad hoc) for local builds. In a release
  `scripts/release/macos.sh` signs, not Tauri, and `tauri_config.py` removes that value. Every
  program inside the app gets its own identifier. `Entitlements.plist` holds only
  `com.apple.security.device.audio-input`, and only the main program gets it: under the hardened
  runtime macOS refuses the microphone without it. Add another only when a program is proven to
  need it.
- **AppImage:** `scripts/release/linux.sh` adds the libraries linuxdeploy leaves out and a MIME
  database, both only for systems without them.
  `start-linux.sh` proves the file in containers of three distributions.
- **No updater:** SoluxHub replaces the app from outside. Do not add `tauri-plugin-updater`, an
  update check or a key; `tests/deployment/` guards this. The app must never write into its own
  bundle.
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
6. **The release is the update path.**
   - SoluxHub finds the app by its ID `com.devsolux.alp`, the file names in
     `scripts/release/files.py`, the name `ALP.app` and, on Windows, the registry key. None of them
     ever changes.
   - The app does not move, copy or install itself and writes nothing into its own folder.
   - A published release never changes. Fix a bad one with a higher version.
7. **Signing is release-blocking.**
   - Every file needs a Sigstore bundle made by the release workflow in a run for its tag.
   - With an Apple certificate the Mac app gets the Developer ID, the hardened runtime and a
     timestamp; with the Azure values the Windows files get Authenticode. A signature never gets
     weaker than in the release before.
   - Credentials live in the repository secrets, never in the repo.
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
- [ ] Signing settings and the release package: unchanged, or changed with a tested plan?
- [ ] Are the versions in `tauri.conf.json`, `src-tauri/Cargo.toml` and
      `frontend/package.json` still aligned?

Report findings with `path:line`, a severity (Critical / High / Medium / Low), the abuse or
failure scenario, and the concrete fix. List what you ran (`make desktop-check`,
`npm run tauri dev`) and what you could not run, such as signed builds or Windows and Linux.

---
Adapted for ALP from the `engineering-desktop-app-engineer` skill in the Agents Skills
collection (BYOKG room `Skills`, MIT license), narrowed to Tauri 2.

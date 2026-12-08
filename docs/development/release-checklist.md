# Release Checklist

Before tagging a release, run through this checklist on real machines (not just CI containers).

## Manual smoke tests (~30 min total)

For each platform below, start from a fresh user account / VM snapshot. Run the install one-liner and verify the steps in the table.

| Platform | One-liner | Verify |
|---|---|---|
| macOS Intel laptop | `curl -fsSL <url> \| bash` | (1)–(8) below |
| macOS ARM laptop | same | (1)–(8) |
| Ubuntu 22.04 fresh VM | same | (1)–(8) |
| Fedora 40 fresh VM | same | (1)–(8) |
| WSL2 Ubuntu on Windows | same | (1)–(8) |

### Verification steps

1. **Install completes ≤ 5 min** on typical broadband.
2. **`alp` (no args)** drops into a chat session within 2 s.
3. **First chat turn returns a response** from `qwen3.5:2b` via Ollama.
4. **The chat status line shows background work** ("Background: …") while it's still going.
5. **Completion notification fires** between turns when the bg work finishes (Rust extension or a model).
6. **`alp doctor`** exits 0 once all bg work completes; shows the Background tasks table.
7. **Re-run `curl … | bash`** on the same machine. It completes ≤ 30 s, says `[ok] step already done` for every step.
8. **`alp-uninstall`** removes `~/.alp/` and `~/.local/bin/alp*`. Verify with `ls`.

## Cloud quick-path verification

On any one platform:

```bash
export ANTHROPIC_API_KEY=test-fake-key
alp init --force
```

Verify init proposes cloud (mentions "anthropic" in the prompt), and the resulting `config.toml` has `[intelligence] provider = "anthropic"`.

## Failure-mode spot checks

Run at least one failure scenario per release; rotate which one.

- Disconnect network mid-install — verify clear error and re-run completes.
- Delete `~/.alp/config.toml` — verify bare `alp` re-runs init.
- Delete `~/.alp/.venv` — verify re-running curl heals it.
- `EUID=0 bash install.sh` — verify hard-fail with "don't run as root".

## Privacy defaults

On one fresh install per release:

- The installer asks no sharing question and makes no request beyond its downloads.
- Telemetry stays off: `~/.alp/config.toml` has no `[telemetry] enabled = true` (the
  installer writes no `[telemetry]` section, `alp init --full` writes `enabled = false`), and
  `~/.alp/telemetry.db` does not appear after a chat.
- `alp scan --data-boundaries` shows no `telemetry-enabled` finding.

## Local gates

GitHub runs no checks before a release; these run on the release machine.

- `make versions`: every manifest names the version you are about to tag.
- `make check`: `make ci` (lint, Python tests with the coverage gate, Rust, web UI, installer
  bats, docs) and `make security`.
- `make audit`: no new advisories in the lockfiles.
- `make ci-full` on a machine with Docker: the desktop crate, Python 3.14, the Docker image
  and the installer matrix.

## Tag

See [Local Workflow & Releases](workflow.md#cutting-a-release).

1. `make github-push GITHUB_COMMIT_MSG='chore: release <version>'`
2. `make github-release-dry-run`, and wait for it to pass.
3. `make github-secrets-check`, and wait for it to pass. It confirms the updater key matches the
   app's public key and that the Apple ID can log in to the notary service.
4. `make github-release`: tags `v<version>`; PyPI, the docs site and the desktop edge build.
5. `make github-release-desktop`: tags `desktop-v<version>`. The workflow publishes the release
   once every platform's signed update checks out, and points the `desktop-latest` channel at
   it. Then confirm the update on one machine with the previous release installed (see
   [Desktop auto-update](../desktop-auto-update.md#verifying-a-release)).

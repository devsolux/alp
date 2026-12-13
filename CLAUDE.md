# CLAUDE.md

@AGENTS.md

## Claude Code in this repository

The shared rules are in `AGENTS.md` (imported above). This section only covers what is
specific to Claude Code.

### Project skills

The skills live in `.agents/skills/`. Claude Code loads them through the symlinks in
`.claude/skills/` (see "AI agent configuration" in `AGENTS.md`). The skill listing drops
descriptions when many skills are installed, so this table is the routing summary. Add a row
when you add a skill.

| Skill | Use it for |
|---|---|
| `apple-design` | Reviewing or improving the desktop app and web UI against Apple's Human Interface Guidelines, accessibility and design craft |
| `tauri-desktop` | Tauri 2 work in `frontend/src-tauri`: commands, capabilities, CSP, sidecars, keychain, updater, signing |
| `rust-workspace` | Rust crates in `rust/` and the PyO3 `alp_rust` bridge: refactors, Clippy fixes, MSRV 1.100 |
| `dependency-and-runtime-standards` | Adding, upgrading or removing dependencies; editing manifests, toolchain pins, Dockerfiles, CI or installer version checks |
| `frontend-react` | React 19, TypeScript, Vite, Tailwind 4 and vitest work in `frontend/src` |
| `data-connectors` | Adding, updating or upgrading the connectors in `src/alp/connectors/` (auth, sync, API changes, tests) |

### Project subagents

The subagents in `.claude/agents/` each preload one of these skills. Subagents start without
this conversation. Give each one the goal, the files involved and what you have already ruled
out.

### Working habits

- Start `make ci`, `make test` and the other gates that take minutes as background Bash
  commands.
- Put personal notes and machine-specific paths in `CLAUDE.local.md`. It is gitignored, as is
  `.claude/settings.local.json`.

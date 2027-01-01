# System Access

How to give an agent access to the machine it runs on, and where the real
limits are.

!!! warning
    `shell_exec` runs arbitrary commands as your user. There is no command
    allowlist, no denylist, and no sandbox unless you turn one on. An agent
    holding this tool can do anything you can do from a terminal.

---

## Start here: you probably have no tools enabled

If the agent tells you it can't run commands or read files, that's usually not
a permissions problem. It means no tools were enabled in the first place.

Tools come from `tools.enabled`, falling back to `agent.tools`. Both default to
empty, and an empty value builds the agent with **zero tools**. Nothing is
enabled by default.

First check whether you have a config file at all:

```bash
cat ~/.alp/config.toml
```

If it isn't there, that's your answer. Create it:

```toml
[engine]
default = "ollama"

[intelligence]
default_model = "qwen3.5:9b"

[agent]
default_agent = "orchestrator"

[tools]
enabled = ["shell_exec", "file_read", "file_write", "think"]
```

There's a fuller version at
`configs/alp/examples/full-system-access.toml`.

Then confirm the list actually resolved:

```bash
python -c "from alp.core.config import load_config; print(load_config().tools.enabled)"
```

---

## What the tools reach

| Tool | Scope |
|------|-------|
| `shell_exec` | Any command, as your user. 30s default timeout, 300s max, output capped at 100 KB per stream. |
| `file_read` | Any readable path. 1 MB cap. |
| `file_write` | Any writable path except a `.git` directory. 10 MB cap, can create parent directories. |
| `apply_patch` | Applies unified diffs to one or more files, and creates or deletes files, at any path except a `.git` directory. If one hunk doesn't match, nothing is changed. |
| `code_interpreter` | Python in a subprocess, behind a coarse pattern blocklist. |

`file_read`, `file_write`, `apply_patch` and `image_generate` take an
`allowed_dirs` argument that limits them to a set of directories. When the argument is not passed they use
`[security] allowed_dirs` from `config.toml`:

```toml
[security]
allowed_dirs = ["/home/user/workspace"]
```

When the list is empty (the default) every path is allowed. This restricts only
these file tools; `shell_exec` and `code_interpreter` are not affected, so use
the container sandbox if you need a real filesystem jail.
Relative file names resolve inside the first allowed directory. Paths using
`..` or symlinks must still resolve within an allowed directory. Use an array
of non-empty directory paths; invalid or unreadable configuration prevents the
file tools from loading instead of removing their restrictions. Explicit
configuration supplied to the CLI, SDK, or system builder uses the same policy,
including managed-agent streaming and scheduled ticks.

### Sensitive filenames

`file_read`, `file_write`, `apply_patch` and `image_generate` (for its
`output_path`) refuse names matching a short glob list: `.env`, `*.pem`,
`id_rsa`, `credentials.*`, ALP's own `operator-token` and `.vault_key`, and a
dozen or so others. They also refuse a few credential stores by location, such
as `~/.kube/config`, `~/.docker/config.json`, `~/.config/gh/hosts.yml` and
`/proc/<pid>/environ`, and the secrets in the ALP home directory (`config.toml`,
`mcp-secrets.json`, `connectors/*.json` and others); see
[Security](security.md#file-policy) for the full list. The policy looks at the
path, not the contents. `shell_exec` and `code_interpreter` skip it entirely, so
`cat ~/.ssh/id_rsa` through `shell_exec` works fine. Treat it as protection
against fat fingers, not as a security boundary.

### Git metadata

`file_write` and `apply_patch` refuse any path with a `.git` component, in any
letter case and also through a symlink. A file such as `.git/config` or
`.git/hooks/pre-commit` decides which programs git runs, so writing one would
turn the next git command into arbitrary code execution. `image_generate` applies
the same rule and `allowed_dirs` to its `output_path`.

---

## Confirmation behaviour

A model's call to a tool that runs code or commands on this machine (`shell_exec`,
`repl`, `code_interpreter`, `docker_shell_exec`, `db_query`) always waits for your
approval. So do the git tools (`git_status`, `git_diff`, `git_log` and
`git_commit`): git runs in a repository the model picks, and that repository's
config can name programs for git to run. `git_commit` is also marked
`requires_confirmation`, which applies while `[security]
enforce_tool_confirmation` is on (the default). Enabling a tool here doesn't
approve its calls.

The git tools also harden every git command they start. They turn off
`core.fsmonitor`, hooks, external diff and textconv drivers, the pager, signature
checks, automatic maintenance and submodule recursion, ignore the system git
config, and never prompt for credentials. A repository whose own config (or a
file it includes) sets a `filter.*` driver, a `diff.<driver>.command` or a
`gpg.*program` is refused with an error that names the key: run git yourself in
that repository.

Who can approve depends on where the run started:

| Entry point | Behaviour |
|-------------|-----------|
| `alp chat`, `alp ask`, `alp agents ask` on a terminal | Prompts before each call. |
| `alp ask --yes`, `alp agents ask --yes` | Approves every call of that command up front, and records each one. |
| Web UI or desktop app chat, signed in as the operator | Shows an approval card in the chat. |
| Anything else: a schedule, a non-streamed API request, a command without a terminal, an embedded agent | Nobody can approve, so the call does nothing and returns `approval_required`. |

Local writes such as `file_write` and `apply_patch` don't ask: limit them with
`[tools] enabled` and `allowed_dirs` above. See [Approvals](approvals.md) for every
rule, the operator session and the approval routes.

---

## macOS: Full Disk Access

On macOS the operating system is the real boundary, not the config. Shell
access and ordinary file access start working as soon as you enable the tools.
TCC-protected data does not: Messages, Mail, Photos, Safari history, Contacts
and Calendar all stay locked, and no config key will change that.

Grant Full Disk Access to whichever process hosts the backend. Child processes
inherit it:

| How you run ALP | Grant access to |
|------------------------|-----------------|
| CLI (`alp ask`, `alp chat`) | Your terminal (Terminal, iTerm, Warp) |
| Desktop app | `ALP.app`, which spawns `alp serve` beneath it |
| launchd (`deploy/launchd/com.devsolux.alp.plist`) | The `alp` binary, as its own entry |

System Settings, then Privacy & Security, then Full Disk Access, then **+**.

A launchd daemon gets its own TCC context, so granting access to Terminal does
nothing for it. Add `/usr/local/bin/alp` separately.

To check whether the grant took:

```bash
head -c 16 ~/Library/Messages/chat.db >/dev/null 2>&1 \
  && echo "granted" || echo "denied"
```

Restart the host process after you change the setting.

### Driving Mac apps

AppleScript works through `shell_exec`:

```
osascript -e 'tell application "Music" to play'
```

macOS asks for Automation permission once per target app, the first time you
touch it.

---

## What you can't do

There's no computer use. ALP can't see your screen, move the pointer or
send keystrokes. No tool for it is registered and no input automation library
appears anywhere in the codebase, so granting Accessibility or Screen Recording
buys you nothing on its own.

The `click` and `type` actions you'll find are Playwright, scoped to a browser
page rather than the desktop.

Some of this is reachable through `shell_exec` if you bring the tooling
yourself. `screencapture` will take screenshots once you've granted Screen
Recording, and something like `cliclick` will move the pointer. That gets you
scripted actions. It doesn't get you an agent that looks at the screen and
works out where to click.

The browser tools share one browser, which runs one action at a time. A page that
loads slowly ends the action after 20 seconds. When a page hangs or the browser
crashes, ALP closes it and starts a new one for the next action, so sign-ins in it
are lost.

---

## Narrowing access

Access widens and narrows through `tools.enabled`. Drop entries to take
capabilities away. That list is the whole grant.

To run code in a container, enable `code_interpreter_docker` instead of
`code_interpreter`. Shell commands (`shell_exec`) always run on this machine. A capability policy is off by default:

```toml
[security.capabilities]
enabled = true          # RBAC over declared tool capabilities
policy_path = "~/.alp/capabilities.json"
```

!!! warning "`[sandbox] enabled` does not isolate tools"
    The setting creates a container runner, but no tool uses it yet: tools keep running on
    the host. Do not rely on it for isolation.

!!! note "Capabilities are open by default even once enabled"
    Without `default_deny = true` in `[security.capabilities]`, an agent with no
    explicit policy entry gets every capability. The `shared` and `server`
    [security profiles](security.md#capability-policies-and-runtime-identities) set it.

For code you don't trust, use `code_interpreter_docker` rather than the
host-side version.

---

## See also

- [Security](security.md) for scanners, the audit log and guardrails
- [Tools](tools.md) for the full registry
- [Code Assistant](code-assistant.md) for a narrower shell-enabled setup
- [External MCP Servers](mcp-external-servers.md) for capabilities ALP doesn't ship

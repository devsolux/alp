# Privacy

ALP is local-first. It has no usage analytics: no event, installation ID, savings figure or
crash report about how you use it is sent anywhere, by the installer, the CLI, the server, the
web UI or the desktop app.

## What stays on your machine

| Data | Where it lives | Default |
|---|---|---|
| Local telemetry: latency, tokens, cost and energy per inference (`[telemetry]`) | `~/.alp/telemetry.db` | **Off**. Turn it on with `alp config set telemetry.enabled true` |
| Traces, memory, sessions, schedules and the other stores | SQLite files under `~/.alp/` | Created when you use the feature |
| Configuration and secrets | `~/.alp/config.toml`; cloud keys in the environment or the OS keychain (desktop app) | |

Local telemetry is documented in [Telemetry & Traces](user-guide/telemetry.md). It feeds the
savings dashboard, and none of it leaves the machine. `alp scan --data-boundaries` reports what
a configuration could expose.

## What connects to the network, and when

ALP only opens a connection for something you set up or asked for:

| Connection | When | Turn it off |
|---|---|---|
| Installer downloads: uv, the ALP source from GitHub, Ollama, the default model | While `install.sh` runs | Install from source instead |
| Model downloads | When you pull a model, or when a configured engine serves one you do not have | Pull models yourself; `--minimal` skips the installer's pull |
| Cloud model providers | Only when you configure a cloud provider or key, and route a request to it | Remove the key or the provider |
| Tools, connectors and channels (web search, Gmail, Slack, Telegram and the rest) | Only once you enable and configure them | Disable the tool, connector or channel |
| CLI update notice: `https://pypi.org/pypi/alp/json` | After some commands, at most once a day | `ALP_NO_UPDATE_CHECK=1`, `CI=true`, or `[updates] auto_update = false` |
| Desktop update check: the `desktop-latest` manifest on GitHub | At launch and every 30 minutes | Settings → Updates → Auto-update ([Desktop Auto-Update](desktop-auto-update.md)) |

The update checks send an ordinary HTTPS request with no identifier, and they download nothing
until you choose to install.

The desktop app's webview can only reach the ALP server and Ollama on this machine: its content
security policy allows `localhost` and `127.0.0.1`, and no remote host.

## For contributors

A new outgoing connection, of any kind, needs an explicit opt-in path and a row in the table
above (`AGENTS.md`). Usage analytics, telemetry upload and identifiers that tie requests to an
installation are not part of ALP; do not add them.

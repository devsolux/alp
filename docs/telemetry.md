# Privacy

ALP is local-first. It has no usage analytics: no event, installation ID, usage figure or
crash report about how you use it is sent anywhere, by the installer, the CLI, the server, the
web UI or the desktop app.

## What stays on your machine

| Data | Where it lives | Default |
|---|---|---|
| Local telemetry: latency, tokens and energy per inference (`[telemetry]`) | `~/.alp/telemetry.db` | **Off**. Turn it on with `alp config set telemetry.enabled true` |
| Traces, memory, sessions, schedules and the other stores | SQLite files under `~/.alp/` | Created when you use the feature |
| Configuration and secrets | `~/.alp/config.toml`; cloud keys in the environment or the OS keychain (desktop app) | |

Local telemetry is documented in [Telemetry & Traces](user-guide/telemetry.md). It feeds the
usage and energy dashboards, and none of it leaves the machine. `alp scan --data-boundaries` reports what
a configuration could expose.

## What connects to the network, and when

ALP only opens a connection for something you set up or asked for:

| Connection | When | Turn it off |
|---|---|---|
| Installer downloads: uv, the ALP source from GitHub, Ollama, the default model | While `install.sh` runs | Install from source instead |
| Model downloads | When you pull a model, or when a configured engine serves one you do not have | Pull models yourself; `--minimal` skips the installer's pull |
| Cloud model providers | Only when you configure a cloud provider or key, and route a request to it | Remove the key or the provider |
| Desktop setup checks: your server's `/v1/models`, or the chosen cloud provider's model-list or key endpoint with the key you entered | Only when you choose **Find Models**, **Check and Connect** or **Verify Key** during first-run setup | Nothing runs unless you choose the button; Local Ollama asks only Ollama on this computer |
| Desktop Settings model lists: your server's `/v1/models`, or your cloud provider's model-list endpoint with the key saved for it | When you choose **Load Models** for an OpenAI-compatible server under Local Models; for a cloud provider, when you pick it as the startup source and its key is saved | Choose another source, or remove the key |
| Server cloud model list (`GET /v1/cloud/models`, used for the models the app offers and Settings → Models → Cloud Providers): each provider's model-list endpoint | Only for providers whose key the server has, when the app loads its model list (at start, after a key changes and when Settings opens); answers are cached for 10 minutes. OpenRouter's list is public, so ALP sends no key with it | Remove the key; without one the provider offers no models and ALP connects nowhere |
| Cloud speech engines: OpenAI, Deepgram, Cartesia or ElevenLabs, with the audio you dictate or the reply text read aloud | Only when you pick that engine, or **Automatic** dictation or spoken replies fall back to it, and its key is saved | Pick Whisper and Kokoro, which run on this device, or remove the key |
| Settings voice lists: Cartesia's or ElevenLabs' voice-list endpoint with the key saved for it | When you pick that engine under Settings → Spoken Replies; answers are cached for 10 minutes. Kokoro's and OpenAI's voices are built in | Pick Kokoro or OpenAI, or remove the key |
| Tools, connectors and channels (web search, Gmail, Slack, Telegram and the rest) | Only once you enable and configure them | Disable the tool, connector or channel |
| CLI update notice: `https://pypi.org/pypi/alp/json` | After some commands, at most once a day | `ALP_NO_UPDATE_CHECK=1`, `CI=true`, or `[updates] auto_update = false` |
| Desktop update check: the `desktop-latest` manifest on GitHub | At launch and every 30 minutes | Settings → Updates → Auto-update ([Desktop Auto-Update](desktop-auto-update.md)) |

The update checks send an ordinary HTTPS request with no identifier, and they download nothing
until you choose to install.

The desktop app's webview can only reach the ALP server and Ollama on this machine: its content
security policy allows `localhost` and `127.0.0.1`, and no remote host. Setup's connection
checks and the Settings model lists run in the desktop shell, not the webview. They send the API
key only to the server you entered or to the provider's own fixed HTTPS host, and they follow no
redirects.

## For contributors

A new outgoing connection, of any kind, needs an explicit opt-in path and a row in the table
above (`AGENTS.md`). Usage analytics, telemetry upload and identifiers that tie requests to an
installation are not part of ALP; do not add them.

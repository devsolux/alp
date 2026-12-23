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
| Cloud model providers | Only when you configure a cloud provider or key, and route a request to it. With `NIM_API_KEY` set, ALP also asks NVIDIA whether its hosted NIM is ready when it looks for an engine | Remove the key or the provider |
| Desktop setup checks: your server's `/v1/models`, or the chosen cloud provider's model-list or key endpoint with the key you entered | Only when you choose **Find Models**, **Check and Connect** or **Verify Key** during first-run setup | Nothing runs unless you choose the button; Local Ollama asks only Ollama on this computer |
| Desktop Settings model lists: your server's `/v1/models`, or your cloud provider's model-list endpoint with the key saved for it | When you choose **Load Models** for an OpenAI-compatible server under Local Models; for a cloud provider, when you pick it as the startup source and its key is saved | Choose another source, or remove the key |
| Server cloud model list (`GET /v1/cloud/models`, used for the models the app offers and Settings → Models → Cloud Providers): each provider's model-list endpoint | Only for providers whose key the server has, when the app loads its model list (at start, after a key changes and when Settings opens); answers are cached for 10 minutes. OpenRouter's list is public, so ALP sends no key with it | Remove the key; without one the provider offers no models and ALP connects nowhere |
| Cloud speech engines: OpenAI, Deepgram, Cartesia or ElevenLabs, with the audio you dictate or the reply text read aloud | Only when you pick that engine, or **Automatic** dictation or spoken replies fall back to it, and its key is saved | Pick Whisper and Kokoro, which run on this device, or remove the key |
| Settings voice lists: Cartesia's or ElevenLabs' voice-list endpoint with the key saved for it | When you pick that engine under Settings → Spoken Replies; answers are cached for 10 minutes. Kokoro's and OpenAI's voices are built in | Pick Kokoro or OpenAI, or remove the key |
| Tools, connectors and channels (web search, Gmail, Slack, Telegram and the rest) | Only once you enable and configure them | Disable the tool, connector or channel |
| External MCP servers: the URLs you enter on the MCP Server page or in `[tools.mcp] servers`, and the programs you configure there (which may connect anywhere, including `npx`/`uvx` package downloads on first start) | Config servers when a command or `alp serve` starts; managed servers when an attached agent runs or you choose **Test connection** or **Refresh tools** | Deactivate or remove the server, set `[tools.mcp] management = "off"`, or `[tools.mcp] enabled = false` ([External MCP Servers](user-guide/mcp-external-servers.md)) |
| MCP package registries: `registry.npmjs.org` and `pypi.org/pypi/<package>/json`, asked for the release list of the npm or PyPI package an `npx`/`uvx` MCP server runs (only the package name is sent) | When `alp add` adds a template, when you run `alp add --update` or choose **Check for Updates** on the MCP Server page, and once a day while `alp serve` runs with `[tools.mcp] auto_update = true` | `alp add --offline` pins the template's tested release; the check runs only when you ask; `auto_update` is off by default ([External MCP Servers](user-guide/mcp-external-servers.md#package-updates)) |
| ALP's own MCP server: `alp mcp serve --transport streamable-http` listens on a loopback address (`127.0.0.1:8765` by default) for MCP clients on this computer. It makes no outbound connection; the stdio transport (the default) opens no socket | Only while you run the command | Stop it with Ctrl+C ([Use ALP from another MCP client](user-guide/mcp-server.md)) |
| MCP directory search: `https://mcpservers.org/search?query=<term>`, one HTTPS request that carries only the search term (no cookie, referrer or identifier; a generic `User-Agent`) | Only when the operator searches (`GET /v1/mcp/directory/search` with an operator session) or approves a search its chat suggests (`mcp_directory_search`, offered only in the operator's chats); answers are cached for 15 minutes | Off by default: `[tools.mcp] directory_search = false` ([External MCP Servers](user-guide/mcp-external-servers.md#directory-search)) |
| CLI update notice: `https://api.github.com/repos/devsolux/alp/tags`, the repository's release tags (no token, cookie or identifier) | After some commands, at most once a day | `ALP_NO_UPDATE_CHECK=1`, `CI=true`, or `[updates] auto_update = false` |
| Desktop update check: the `desktop-latest` manifest on GitHub | At launch and every 30 minutes | Settings → Updates → Auto-update ([Desktop Auto-Update](desktop-auto-update.md)) |

The update checks send an ordinary HTTPS request with no identifier, and they download nothing
until you choose to install.

### Connectors

A connector only connects after you connect it on the **Connectors** page or with
`alp connect`, and then only when it syncs or an agent uses one of its tools. The mail
connectors that sign in with an app password, Slack, Notion, Granola, Dropbox, Oura, GitHub
notifications and Weather also make one call when you connect them, to check the credentials
before they are saved (an IMAP sign-in or a small test request: Notion `GET /v1/users/me` and
Dropbox `POST /2/users/get_current_account`, which read only the token's own account), on the
Connectors page and in `alp connect` alike. The OAuth connectors (Google, Outlook, Spotify,
Strava) instead exchange the sign-in code for tokens at their provider. ALP keeps nothing from
those answers except the tokens.

Agents use the tools of connected connectors (see
[Connectors](user-guide/channels-and-connectors.md#connectors)). A tool call talks to the same
hosts as the connector's sync. A Google connector also asks its MCP server for its tool list
(`tools/list`) when an agent turn starts, at most once every five minutes per connector, and
after a failed request waits a minute before it asks again. To keep an agent off every
connector, turn off **Let this agent use connector tools** on its **Connectors** tab.

Each connector talks only to its own service:

| Connector | Hosts |
|---|---|
| Gmail, Google Drive, Google Calendar, Google Tasks, Google Chat, Google Docs, Google Sheets, Google Slides | Google's MCP servers `gmailmcp.googleapis.com`, `drivemcp.googleapis.com`, `calendarmcp.googleapis.com`, `tasksmcp.googleapis.com`, `chatmcp.googleapis.com`, `docsmcp.googleapis.com`, `sheetsmcp.googleapis.com`, `slidesmcp.googleapis.com`; sign-in at `accounts.google.com`, sign-in code exchange and token refresh at `oauth2.googleapis.com` |
| Google Contacts | `people.googleapis.com`: the People API for sync, its MCP server (`/mcp/v1`) for agent tools; sign-in and token refresh as above |
| Gmail (app password) | `imap.gmail.com` (IMAP) |
| Outlook / Microsoft 365 | `graph.microsoft.com` (Microsoft Graph); sign-in and token refresh at `login.microsoftonline.com` |
| Email (IMAP) | The IMAP server you enter or the one detected for your provider; never a local or private address |
| Slack | `slack.com` |
| Notion | `api.notion.com` |
| Granola | `public-api.granola.ai` |
| Dropbox | `api.dropboxapi.com`, `content.dropboxapi.com` |
| GitHub notifications | `api.github.com` |
| Spotify | `api.spotify.com`; sign-in and token refresh at `accounts.spotify.com` |
| Strava | `www.strava.com` |
| Oura | `api.ouraring.com` |
| Weather | `api.openweathermap.org` |
| Hacker News | `hacker-news.firebaseio.com` |
| News / RSS | The feed URLs you add; never a local or private address |
| Apple Notes, Apple Calendar, Apple Contacts, Apple Health, Apple Music, Apple Reminders, Apple Mail, iCloud Drive, iMessage, Obsidian, WhatsApp | None: they read files on this Mac and talk to its apps through Apple Events. A Mail draft or an iCloud Drive file an agent saves is uploaded by macOS's own sync, not by ALP |

The Gmail messaging channel is separate from the Gmail connector and is off until you
configure it. It sends and polls mail at `gmail.googleapis.com` (the Gmail REST API), signs in
at `accounts.google.com`, and exchanges the sign-in code and renews its token at
`oauth2.googleapis.com`. It does not use Google's Gmail MCP server, which sends mail only
after you approve each message.

The desktop app's webview can only reach the ALP server and Ollama on this machine: its content
security policy allows `localhost` and `127.0.0.1`, and no remote host. Setup's connection
checks and the Settings model lists run in the desktop shell, not the webview. They send the API
key only to the server you entered or to the provider's own fixed HTTPS host, and they follow no
redirects.

## For contributors

A new outgoing connection, of any kind, needs an explicit opt-in path and a row in the table
above (`AGENTS.md`). Usage analytics, telemetry upload and identifiers that tie requests to an
installation are not part of ALP; do not add them.

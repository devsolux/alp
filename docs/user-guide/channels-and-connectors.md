# Channels & Connectors

ALP has two types of integrations:

- **Data connectors** — read-only access to your personal data (Gmail, iMessage, Google Drive, etc.) so your agent can search and research across them
- **Messaging channels** — ways to talk TO your agent from your phone or other platforms (iMessage/SMS, Slack)

---

# Messaging Channels

## iMessage & SMS (via SendBlue)

**What it does:** Gives your agent a phone number. Text it from any phone (iPhone via iMessage, Android via SMS) and the agent responds.

### Setup

1. **Create a SendBlue account:** [sendblue.com](https://www.sendblue.com/) — free tier available
2. **Get your API credentials:** Dashboard → API Keys → copy **API Key ID** and **API Secret Key**
3. **Note your SendBlue phone number** — this is the number people text to reach your agent
4. **Connect in ALP:**
   - Desktop/Browser: Agents → your agent → **Messaging** tab → iMessage/SMS → enter API Key ID, API Secret Key, and phone number
   - The agent will send an "ack" message and a test to verify it works
5. **Set up the webhook** so incoming texts reach your agent:
   - You need a public URL — use [ngrok](https://ngrok.com/) to tunnel to your local server: `ngrok http 9001`
   - Register the webhook URL with SendBlue:
   ```bash
   curl -X PUT https://api.sendblue.co/api/account/webhooks \
     -H "sb-api-key-id: YOUR_KEY" \
     -H "sb-api-secret-key: YOUR_SECRET" \
     -H "Content-Type: application/json" \
     -d '{"webhooks": {"receive": ["https://YOUR-NGROK-URL.ngrok-free.dev/webhooks/sendblue"]}}'
   ```

### How it works

- Someone texts your SendBlue number → SendBlue sends a webhook to your server
- Agent replies "Message received! Working on it now..." instantly
- Agent researches your data (15-60s) → sends the response as iMessage or SMS
- iMessage (blue bubbles) for Apple devices, SMS (green) for Android — automatic

### Troubleshooting

| Issue | Solution |
|-------|----------|
| No response after texting | Check ngrok is running and webhook URL is registered |
| "Disconnected" in Messaging tab | Click Reconnect — server may have restarted |
| ngrok URL changed | Re-register the webhook URL with SendBlue (see step 5) |
| Messages only work one-way | Free tier requires contacts to text the number first |

---

## Slack

**What it does:** DM your agent in Slack and get research responses in the thread.

### Setup

The fastest way is to use the App Manifest — paste this JSON to configure everything at once:

1. Go to [api.slack.com/apps](https://api.slack.com/apps) → **Create New App** → **From an app manifest**
2. Select your workspace, then paste this manifest:

```json
{
    "display_information": { "name": "ALP" },
    "features": {
        "app_home": {
            "home_tab_enabled": true,
            "messages_tab_enabled": true,
            "messages_tab_read_only_enabled": false
        },
        "bot_user": { "display_name": "ALP", "always_online": true }
    },
    "oauth_config": {
        "scopes": {
            "bot": [
                "chat:write", "im:write", "im:read", "im:history",
                "users:read", "channels:read", "channels:history",
                "app_mentions:read"
            ]
        }
    },
    "settings": {
        "event_subscriptions": { "bot_events": ["message.im"] },
        "socket_mode_enabled": true
    }
}
```

3. Click **Create** → **Install to Workspace** → **Allow**
4. Copy the **Bot User OAuth Token** (`xoxb-...`) from **OAuth & Permissions**
5. Go to **Basic Information** → **App-Level Tokens** → **Generate Token** → add `connections:write` scope → copy the token (`xapp-...`)
6. **Connect in ALP:**
   - Desktop/Browser: Agents → your agent → **Messaging** tab → Slack → paste both tokens
   - CLI: tokens are stored when you bind the channel

### How it works

- You DM @ALP in Slack → Socket Mode receives the event in real-time
- Agent replies "Message received! Working on it now..." in a **thread** under your message
- Agent researches (15-60s) → response appears in the same thread
- If processing takes >60s: "Still working! Will reply ASAP" in the thread
- All responses use Slack formatting (*bold*, _italic_, `code`, lists)

### Important Notes

- **Reinstall after changes:** Every time you add scopes or events, reinstall the app
- **App Token vs Bot Token:** Bot Token (`xoxb-`) for API calls, App Token (`xapp-`) for Socket Mode. You need both.
- **Don't use Event Subscriptions UI for Request URL:** With Socket Mode, you don't need one. Use the App Manifest method above.

### Troubleshooting

| Issue | Solution |
|-------|----------|
| "Sending messages to this app has been turned off" | App Home → enable Messages Tab → "Allow users to send messages" |
| Bot doesn't respond | Check Socket Mode is enabled + `message.im` event is subscribed + app was reinstalled |
| "missing_scope" error | Add the scope → reinstall the app |
| Bot not visible in Slack | Click "+" next to Direct Messages → search "ALP" |
| Event Subscriptions won't save | Use the App Manifest method (avoids Request URL requirement) |

---

# Data Connectors

## Gmail

**What it indexes:** Email messages and threads from your Gmail inbox.

### Setup (App Password — recommended)

1. **Enable 2-Factor Authentication** on your Google account:
   [Open Google Security Settings →](https://myaccount.google.com/signinoptions/two-step-verification)

2. **Generate an App Password** for "Mail":
   [Open App Passwords →](https://myaccount.google.com/apppasswords)
   - Select "Mail" as the app
   - Copy the 16-character password (e.g. `qpde kebj evhy zljc`)

3. **Connect in ALP:**
   - Desktop/Browser: Data Sources → Gmail → Reconnect
   - CLI: `uv run alp connect gmail_imap`
   - Enter your email address and the app password

### Troubleshooting

| Issue | Solution |
|-------|----------|
| "App Passwords" page not available | Enable 2-Factor Authentication first |
| Login failed | Make sure you're using the app password, not your regular Google password |
| Sync says "The Gmail server rejected the sign-in" | The app password was revoked or your Google password changed. Create a new app password, then disconnect Gmail and connect it again |
| No emails syncing | Check that IMAP is enabled: [Gmail Settings → Forwarding and POP/IMAP](https://mail.google.com/mail/u/0/#settings/fwdandpop) |
| Only getting recent emails | By default, the last 500 emails are synced. Increase with `max_messages` config |

### Connect with Google OAuth (advanced)

**Advanced: Connect with Google OAuth** on the Gmail card signs in with Google instead of an
app password. ALP then reads Gmail through Google's Gmail MCP server, and the same sign-in
connects the other Google sources. See [Google sign-in](#google-sign-in) for the setup.

Gmail through Google OAuth reads mail threads, newest first, and skips Spam and Trash. The
first sync reads the whole mailbox; later syncs ask only for threads with mail from the day
before the last sync on. The morning digest reads only unread mail. The proactive agent can
move a message to Trash or archive it, after you approve.

### Disconnecting

**Disconnect** on the Data Sources page removes the saved connection and deletes the emails
ALP indexed. Gmail can be connected two ways, with an app password or with Google OAuth
(**Advanced: Connect with Google OAuth** on the Gmail card), and both store mail in the same
place. If both are connected, disconnecting one keeps the emails, and the confirmation says
so. Disconnect Gmail again to remove the other connection and delete them.

---

## Google sign-in

One Google sign-in connects Gmail (with Google OAuth), Google Drive, Google Calendar, Google
Contacts and Google Tasks. You create your own OAuth client in Google Cloud once; ALP stores
its client ID and secret on your device.

ALP reads Gmail, Drive, Calendar and Tasks through Google's remote MCP servers
(`gmailmcp.googleapis.com`, `drivemcp.googleapis.com`, `calendarmcp.googleapis.com` and
`tasksmcp.googleapis.com`). Contacts uses the People API, because Google's People MCP server
can only search contacts, not list them. Google's MCP servers need two things the classic APIs
don't: the product's **MCP API** must be enabled next to its API, and the OAuth client must be
marked for use by an AI agent.

### Setup

1. **Create a Google Cloud project**, or select an existing one:
   [Create Project →](https://console.cloud.google.com/projectcreate)

2. **Enable the APIs** in that project:
   [Open API Library →](https://console.cloud.google.com/apis/library)

   | Source | Enable |
   |---|---|
   | Gmail | Gmail API (`gmail.googleapis.com`) and Gmail MCP API (`gmailmcp.googleapis.com`) |
   | Google Drive | Google Drive API (`drive.googleapis.com`) and Drive MCP API (`drivemcp.googleapis.com`) |
   | Google Calendar | Google Calendar API (`calendar-json.googleapis.com`) and Calendar MCP API (`calendarmcp.googleapis.com`) |
   | Google Tasks | Tasks MCP API (`tasksmcp.googleapis.com`) |
   | Google Contacts | People API (`people.googleapis.com`) |

   Enable only the rows of the sources you use. You can also enable them with the gcloud CLI,
   for example `gcloud services enable drive.googleapis.com drivemcp.googleapis.com`.

3. **Set up the consent screen** (Google Auth Platform → Branding and Audience). While the app
   is in testing, add your Google address under **Test users**.
   [Open Google Auth Platform →](https://console.cloud.google.com/auth/overview)

4. **Create an OAuth client:**
   [Open Credentials →](https://console.cloud.google.com/apis/credentials)
   - Click **Create credentials** → **OAuth client ID**
   - Choose **Web application** as the application type
   - Under **Authorized redirect URIs**, add the redirect URI that step 3 of the Google card in
     ALP shows. It is this server's Google callback, for example
     `http://127.0.0.1:8000/v1/connectors/oauth/google/callback`, and every Google card shows
     the same one, so one OAuth client works from any of them.
     For `alp connect` in a terminal, also add `http://127.0.0.1:8789/callback`
   - Select **Use this client for an AI-powered agent**. Google's MCP servers refuse access
     tokens from a client without it
   - Click **Create**, then copy the **Client ID** and **Client secret**

5. **Connect in ALP:**
   - Desktop/Browser: Data Sources → any Google card → paste the Client ID and Client Secret →
     **Connect**, then approve access on Google's sign-in page. Leave every permission
     checked; a source whose permission you uncheck can't sync
   - CLI: `uv run alp connect gdrive` (or `gcalendar`, `gcontacts`, `google_tasks`) asks for
     the Client ID and Client Secret, then opens the sign-in page in your browser

ALP asks for these permissions: read Drive files (`drive.readonly`), see and respond to
calendar events (`calendar`), read contacts (`contacts.readonly`), read and organize mail
(`gmail.modify`), read tasks (`tasks.readonly`), and your name and email address. The
proactive agent uses the write permissions only after you approve an action: accept or
decline an invitation, trash or archive a message.

Access tokens expire after an hour. ALP renews them with the stored refresh token when a
Google server refuses one, and asks you to reconnect only when Google refuses the refresh
token too.

### Troubleshooting

| Issue | Solution |
|-------|----------|
| "Access blocked: app has not completed verification" | Add your Google address as a test user (step 3) |
| "Error 400: redirect_uri_mismatch" | Add the exact redirect URI from step 3 of any Google card to the OAuth client (step 4); all Google cards show the same one. It must match character for character: `127.0.0.1` and `localhost` are different addresses, so open ALP at the address you registered, or add both |
| Sync says the MCP server "refused the access token (HTTP 401) even after ALP renewed it" | Open the OAuth client in Google Cloud Console, select **Use this client for an AI-powered agent** and save. Then disconnect the source and connect it again |
| Sync says "Google refused the … request (HTTP 403)" | Enable the product API and its MCP API (step 2) in the project that owns the OAuth client. If you unchecked the source on Google's sign-in page, disconnect it and connect it again |
| Sync says Google "is rate limiting ALP (HTTP 429)" | ALP already retried for about a minute. Wait a few minutes and sync again |
| Sync asks you to disconnect and connect again | Google refused the refresh token: it expired, was revoked, or the client secret changed. Disconnect the source and connect it again |

---

## Google Drive

**What it indexes:** Google Docs, Sheets and Slides, PDFs, Office files and text files in your
Drive, read through Google's Drive MCP server. Folders and trashed files are skipped. A file
Google can't turn into text (an image, an archive, a scanned PDF) is indexed by its title,
type and owner.

**Setup:** [Google sign-in](#google-sign-in), with the Google Drive API and the Drive MCP API
enabled.

The first sync lists your whole Drive, most recently modified first. Later syncs ask only for
files modified since the last sync. A file Google fails to read is skipped and keeps the text
an earlier sync indexed.

| Issue | Solution |
|-------|----------|
| Connected but 0 files | Check that you left Drive access checked on Google's sign-in page. Disconnect Drive and connect it again |
| A file shows only its title | Google returned no text for it. Scanned PDFs and images have none |

---

## Google Calendar

**What it indexes:** Events of every calendar you own or subscribe to, from one day before the
last sync (one day back on the first sync) to a year ahead, read through Google's Calendar
MCP server. Recurring events are expanded and cancelled events are skipped.

**Setup:** [Google sign-in](#google-sign-in), with the Google Calendar API and the Calendar
MCP API enabled.

| Issue | Solution |
|-------|----------|
| A shared calendar is missing | A calendar you can only see as free/busy can't list its events; ALP skips it and syncs the others |
| Past events are missing | Each sync reads from one day before the last sync. Disconnect and connect Calendar to read from one day back again |

---

## Google Contacts

**What it indexes:** Your contacts: names, email addresses, phone numbers and organizations,
read through the People API (`people.googleapis.com`).

**Setup:** [Google sign-in](#google-sign-in), with the People API enabled.

---

## Google Tasks

**What it indexes:** Open and completed tasks of all your task lists, with their list,
schedule, deadline and notes, read through Google's Tasks MCP server. The morning digest shows
them too.

**Setup:** [Google sign-in](#google-sign-in), with the Tasks MCP API enabled.

The Tasks MCP server has no "changed since" filter, so each sync lists every task and indexes
the ones modified since the last sync.

---

## Slack

Slack serves two purposes in ALP:

- **Data source** — indexes channel messages, DMs, and threads so your agent can search them.
  It uses a **User OAuth Token** (`xoxp-...`), which sees everything you can see in Slack.
- **Messaging channel** — lets you DM your agent directly in Slack. It uses a **Bot Token**
  (`xoxb-...`) and an **App-Level Token** (`xapp-...`).

We recommend creating **one Slack app** that handles both. The App Manifest below requests the
user scopes for the data source and the bot scopes for the messaging channel.

### Quick Setup (App Manifest — recommended)

1. **Go to [Slack App Settings →](https://api.slack.com/apps)**

2. **Create New App → "From an app manifest"** → select your workspace

3. **Paste this JSON manifest** (includes all scopes for data source + messaging):

   ```json
   {
       "display_information": { "name": "ALP" },
       "features": {
           "app_home": {
               "home_tab_enabled": true,
               "messages_tab_enabled": true,
               "messages_tab_read_only_enabled": false
           },
           "bot_user": { "display_name": "ALP", "always_online": true }
       },
       "oauth_config": {
           "scopes": {
               "user": [
                   "channels:read", "channels:history",
                   "groups:read", "groups:history",
                   "im:read", "im:history",
                   "mpim:read", "mpim:history",
                   "users:read"
               ],
               "bot": [
                   "channels:read", "channels:history", "channels:join",
                   "groups:read", "groups:history",
                   "im:read", "im:write", "im:history",
                   "mpim:read", "mpim:history",
                   "chat:write",
                   "users:read",
                   "app_mentions:read"
               ]
           }
       },
       "settings": {
           "event_subscriptions": { "bot_events": ["message.im"] },
           "socket_mode_enabled": true
       }
   }
   ```

4. **Review and click Create**

5. **Install the app:** Install App → Install to Workspace → Authorize

6. **Copy the tokens:** Go to OAuth & Permissions and copy
   - the **User OAuth Token** (`xoxp-...`) for the data source, and
   - the **Bot User OAuth Token** (`xoxb-...`) for the messaging channel.

7. **Create an App-Level Token (for DMs):**
   - Go to Basic Information → App-Level Tokens → Generate Token
   - Name it "socket" → add the `connections:write` scope → Generate
   - Copy the token (`xapp-...`)

8. **(Optional) Set the app icon:**
   - Go to Basic Information → Display Information
   - Upload the [ALP icon](https://github.com/devsolux/alp/blob/main/assets/alp-slack-icon.jpg)

### Required scopes (reference)

**User Token Scopes** (data source): `channels:read`, `channels:history`, `groups:read`,
`groups:history`, `im:read`, `im:history`, `mpim:read`, `mpim:history`, `users:read`.

**Bot Token Scopes** (messaging channel):

| Scope | Purpose |
|-------|---------|
| `channels:read` | List public channels |
| `channels:history` | Read public channel messages |
| `channels:join` | Auto-join public channels for indexing |
| `groups:read` | List private channels |
| `groups:history` | Read private channel messages |
| `im:read` | List DM conversations |
| `im:write` | Open DM conversations |
| `im:history` | Read DM history + receive DM events |
| `mpim:read` | List group DMs |
| `mpim:history` | Read group DM messages |
| `chat:write` | Send messages and responses |
| `users:read` | Look up user info |
| `app_mentions:read` | See @mentions of the bot |

**App-Level Token scope:** `connections:write` (required for Socket Mode / DMs)

### Connecting in ALP

**As a data source** (read channel messages):
- Desktop/Browser: Data Sources → Slack → paste the **user** token (`xoxp-...`)
- CLI: `uv run alp connect slack`
- ALP rejects a bot token (`xoxb-...`) here: a bot can't read your DMs or channels it was not
  invited to.

**As a messaging channel** (DM your agent):
- Desktop/Browser: Data Sources → Messaging Channels → Slack → Set Up
- Enter both the **Bot Token** (`xoxb-...`) and **App Token** (`xapp-...`)
- Or: Agents → select agent → Messaging Channels → Slack → Set Up

**DM your agent:**
- In Slack, find **ALP** under Apps (or Direct Messages)
- If you don't see it: click "+" next to Direct Messages → search "ALP"
- Send a message → the agent responds in a thread

### Important Notes

- **Reinstall after scope changes:** Every time you add new scopes or change event subscriptions, you MUST reinstall the app.
- **Which token where:** The User Token (`xoxp-`) is for the data source. The Bot Token
  (`xoxb-`) and the App Token (`xapp-`, Socket Mode) are for the messaging channel; you need
  both for DMs to work.
- **Channel visibility:** The data source indexes every channel, private channel, DM and group
  DM your user can see. The bot answers only in DMs and in channels it has been invited to
  (`/invite @ALP`).
- **Thread replies:** If you reply in a thread, the bot sees it. New top-level messages also work.

### Troubleshooting

| Issue | Solution |
|-------|----------|
| "Bot tokens (xoxb-) can't read DMs" (data source) | Paste the **User OAuth Token** (`xoxp-...`) from OAuth & Permissions |
| "not_allowed_token_type" (messaging channel) | Use the **Bot** token (`xoxb-...`), not a user token (`xoxp-`) or session token (`xoxe-`) |
| "Sending messages to this app has been turned off" | Go to App Home → enable "Messages Tab" → check "Allow users to send messages from the messages tab" |
| Bot doesn't respond to DMs | Make sure Socket Mode is enabled, `message.im` event is subscribed, and the app was reinstalled after changes |
| "missing_scope" error | Add the missing scope in OAuth & Permissions → Reinstall the app |
| Bot not visible in Slack | Go to Install App → Reinstall to Workspace |
| No messages found (data source) | Check that the user token has all the user scopes above, then reinstall the app and paste the new token |
| Socket Mode connects but no events received | Verify `message.im` is in the manifest's `bot_events`, reinstall the app |

---

## Notion

**What it indexes:** Pages, databases, and their content.

The connector uses the pinned Notion API version `2022-06-28`. Database sync
reads every row-results page and refreshes rows during incremental syncs.
Databases with multiple data sources require Notion's newer data-source API;
that migration is separate from this connector's current database support.
See [Notion's API upgrade guide](https://developers.notion.com/guides/get-started/upgrade-guide-2025-09-03).

### Setup

1. **Create an internal integration:**
   [Open Notion Integrations →](https://www.notion.so/profile/integrations)
   - Click "New integration"
   - Name it (e.g. "ALP")
   - Select your workspace
   - Copy the **Internal Integration Secret** (starts with `ntn_`)

2. **Share pages with your integration:**
   - Open any Notion page you want indexed
   - Click "..." (top right) → "Connections" → find your integration → click it
   - Repeat for each page or database

3. **Connect in ALP:**
   - Desktop/Browser: Data Sources → Notion → paste the token
   - CLI: `uv run alp connect notion`

   ALP checks the secret with Notion (one request for the integration's own bot user) before
   it saves it.

### Troubleshooting

| Issue | Solution |
|-------|----------|
| "Notion rejected the integration secret" | Copy the current Internal Integration Secret from the integration's page and paste all of it |
| "Notion refused the integration secret (HTTP 403)" | Turn on the integration's **Read content** capability, then connect again |
| 0 pages found | You must explicitly share pages with the integration (step 2). The integration can only see pages you've connected. |
| Missing database content | Share the database page itself, not just individual entries |
| Token expired | Notion integration tokens don't expire. If it stops working, regenerate at the integrations page. |

---

## Granola

**What it indexes:** AI meeting notes and transcripts from the Granola app.

### Setup

1. **Open the Granola desktop app** → Settings → API
2. **Copy your API key** (starts with `grn_`)
3. **Connect in ALP:**
   - Desktop/Browser: Data Sources → Granola → paste the key
   - CLI: `uv run alp connect granola`

### Troubleshooting

| Issue | Solution |
|-------|----------|
| No API key in settings | Granola API is available on Business and Enterprise plans |
| 0 meeting notes | Check that you have meetings recorded in Granola |

---

## Apple Notes

**What it indexes:** Notes from the macOS Notes app.

### Setup (automatic)

1. **Grant Full Disk Access** to your terminal app:
   - Open System Settings → Privacy & Security → Full Disk Access
   - Enable access for Terminal, iTerm, Warp, or the ALP desktop app

2. Apple Notes is detected automatically when Full Disk Access is granted

ALP searches an indexed snapshot rather than querying Notes.app live.
After creating notes, open **Data Sources** and click **Sync Now** on Apple Notes
before searching for the new content.

### Troubleshooting

| Issue | Solution |
|-------|----------|
| "Not connected" despite Full Disk Access | Restart your terminal app after granting access |
| Notes content is garbled | Some very old notes may have encoding issues. Most notes should be clean. |
| New notes are missing | In **Data Sources**, click **Sync Now** on Apple Notes to refresh the index. |
| Missing notes | Only notes stored locally or in iCloud are indexed. Notes in third-party accounts (Gmail, Exchange) may not appear. |

---

## iMessage

**What it indexes:** Text messages from the macOS Messages app.

### Setup (automatic)

Same as Apple Notes — requires Full Disk Access.

### Troubleshooting

| Issue | Solution |
|-------|----------|
| "Not connected" | Grant Full Disk Access (see Apple Notes above) |
| Very slow sync | iMessage databases can be large (50K+ messages). First sync may take 10-30 seconds. |
| Missing recent messages | Messages sync from the local database. If Messages.app hasn't synced from iCloud yet, recent messages may be missing. |

---

## Outlook / Microsoft 365

**What it indexes:** Email in your Outlook inbox, read through Microsoft Graph.

ALP signs in with Microsoft (OAuth 2.0 authorization code flow) and asks for two
permissions: the delegated Microsoft Graph permission **Mail.Read** (read your mail) and
**offline_access** (keep a refresh token, so ALP can stay signed in). It works with work
or school accounts (Microsoft 365) and personal accounts (Outlook.com, Hotmail, Live).
Microsoft has turned off app passwords and basic authentication for IMAP on most of these
accounts, so ALP no longer uses IMAP for Outlook.

Each sign-in uses PKCE (Proof Key for Code Exchange), as Microsoft recommends: the
sign-in link carries a one-time challenge, and only the ALP process that opened the link
can redeem the code Microsoft sends back. Finish a sign-in where you started it, on the
Data Sources page, an agent's **Data Sources** tab or `alp connect outlook`. ALP doesn't
accept a pasted authorization code for Outlook.

### Setup

You register your own app with Microsoft once; ALP stores its client ID and secret on
your device.

1. **Register an app:**
   [Open Azure App Registrations →](https://portal.azure.com/#view/Microsoft_AAD_RegisteredApps/ApplicationsListBlade)
   - Click **+ New registration** and name it (e.g. "ALP")
   - Under **Supported account types**, choose **Accounts in any organizational directory
     and personal Microsoft accounts**. ALP signs in through Microsoft's `common`
     endpoint, which needs this setting
   - Click **Register**

2. **Add the redirect URI:** **Authentication** → **Add a platform** → **Web**, then add
   the redirect URI ALP shows in step 2 of the Outlook card. It is this server's Microsoft
   callback, for example `http://localhost:8000/v1/connectors/oauth/microsoft/callback`,
   and must match the address ALP runs at.
   - The portal refuses `http://127.0.0.1` addresses, which the desktop app uses. Add such
     an address in **Manifest** instead, to `replyUrlsWithType`, or open ALP at
     `http://localhost:<port>` and register the `localhost` address.
   - For `alp connect outlook` in a terminal, also add `http://localhost:8789/callback`.

3. **Allow reading mail:** **API permissions** → **Add a permission** → **Microsoft
   Graph** → **Delegated permissions** → check **Mail.Read** → **Add permissions**.

4. **Create a client secret:** **Certificates & secrets** → **New client secret** →
   **Add**, then copy its **Value** at once; it is shown only once.

5. **Connect in ALP:**
   - Desktop/Browser: Data Sources → Outlook → paste the **Application (client) ID** (from
     **Overview**) and the secret → **Connect**. A Microsoft sign-in window opens; sign in
     and accept the permissions.
   - CLI: `uv run alp connect outlook` asks for the client ID and secret (or reads
     `ALP_MICROSOFT_CLIENT_ID` and `ALP_MICROSOFT_CLIENT_SECRET`) and opens the sign-in page
     in your browser.

### How it syncs

The first sync reads the whole inbox, newest first, with a Graph delta query
(`GET /me/mailFolders/inbox/messages/delta`). Each later sync asks Graph only for mail that
arrived or changed since the last one. Mail deleted or moved out of the inbox stays in
ALP's index until you disconnect Outlook. Only the inbox is synced.

Access tokens expire after a short time; ALP refreshes them with the stored refresh token.
If Microsoft refuses the refresh token (it was revoked, or the client secret expired), the
sync asks you to disconnect Outlook and connect it again.

### Troubleshooting

| Issue | Solution |
|-------|----------|
| Microsoft says the redirect URI doesn't match | Add the exact address from step 2 of the Outlook card to the app registration, under **Web** |
| Microsoft says the app isn't set up for your account type | Under **Authentication**, set **Supported account types** to include personal Microsoft accounts |
| Microsoft asks for admin approval | Your organization lets only administrators allow **Mail.Read**. Ask your IT administrator to grant consent for the app |
| Sync asks you to disconnect Outlook and connect it again | The refresh token was revoked or the client secret expired. Create a new secret if needed, then disconnect Outlook and connect it again |
| Only getting Inbox | Currently only the Inbox folder is synced |

---

## Obsidian

**What it indexes:** The `.md`, `.markdown` and `.txt` files in your Obsidian vault, or in
any folder of Markdown notes. Hidden folders such as `.obsidian`, `.trash` and `.git` are
skipped.

### Setup

1. Find your Obsidian vault folder (the folder containing the `.obsidian` directory). In
   Finder, Control-click the folder, hold down Option and choose **Copy … as Pathname**.
2. **Connect in ALP:**
   - Desktop/Browser: Data Sources → Obsidian → paste the vault path
   - CLI: `uv run alp connect obsidian --path /path/to/vault`

ALP saves the folder in `~/.alp/connectors/obsidian.json` (owner-only), so it is still
connected after a restart. **Disconnect** forgets the folder and deletes the indexed notes;
your files are never changed.

A note's frontmatter (`tags:`, `aliases:` and so on) is kept with the note. Frontmatter keys
that ALP uses itself, such as `source:` or `url:`, can't replace where a search result came
from.

### Troubleshooting

| Issue | Solution |
|-------|----------|
| "Not connected" | Double-check the path exists and contains a `.obsidian` folder |
| Missing files | Only `.md`, `.markdown`, and `.txt` files are indexed. Binary files and images are skipped. |
| Slow sync for large vaults | Vaults with 1000+ files may take a minute to sync |

---

## WhatsApp

**What it indexes:** Chats you export from WhatsApp as text files, one document per chat.
WhatsApp has no API for personal chats, so ALP reads the exports you save.

### Setup

1. **Export a chat** on your phone, without media:
   - Android: open the chat → ⋮ → More → **Export chat** → **Without media**
   - iPhone: open the chat → tap the contact or group name → **Export Chat** → **Without Media**
2. Unzip the export if your phone zipped it, and put the `.txt` files directly in one folder
   on this computer (subfolders are not read).
3. **Connect in ALP:**
   - Desktop/Browser: Data Sources → WhatsApp → paste the folder path
   - CLI: `uv run alp connect whatsapp --path ~/WhatsApp-exports`

ALP saves the folder in `~/.alp/connectors/whatsapp.json` (owner-only). Export a chat again
and sync to pick up newer messages. Message times are read in this computer's time zone.

### Troubleshooting

| Issue | Solution |
|-------|----------|
| "No WhatsApp chat exports" when connecting | The folder must contain the exported `.txt` files, not the zip |
| A chat is missing or empty | ALP reads Android and iPhone exports with a 12- or 24-hour clock and dates written with `/`, `.` or `-`, such as `1/15/24, 10:30 AM - Alice: Hi`, `15.01.24, 10:30 - Alice: Hi` and `[15/01/2024, 10:30:00] Alice: Hi`. Check that each message line in the `.txt` file starts with a date and time like these. WhatsApp's own notices ("Messages and calls are end-to-end encrypted", "Alice added Bob") are skipped |
| Dates have day and month swapped | ALP picks the order once per chat. A day above 12 settles it; otherwise ALP uses the order that keeps the messages in date order. If both orders do, dates with slashes and AM/PM (`1/5/24, 10:30 AM`, the US layout) are read month first and all others day first. A short chat from the first 12 days of a month can be read the wrong way: export more of it so a day above 12 appears |

---

## Dropbox

**What it indexes:** Files and documents from your Dropbox.

### Setup

1. **Create a Dropbox app:**
   [Open Dropbox App Console →](https://www.dropbox.com/developers/apps/create)
   - Choose "Scoped access" → "Full Dropbox"

2. **Set permissions:**
   - Under Permissions tab, enable `files.metadata.read` and `files.content.read`
     (`account_info.read`, which ALP uses to check the token, must stay on)

3. **Generate an access token:**
   - Go to Settings tab → "Generated access token" → Generate

4. **Connect in ALP:**
   - Desktop/Browser: Data Sources → Dropbox → paste the token
   - CLI: `uv run alp connect dropbox`

   ALP checks the token with Dropbox (one request for the token's own account) before it
   saves it.

### Troubleshooting

| Issue | Solution |
|-------|----------|
| "Dropbox rejected the access token" or "has expired" when connecting | Generate a new token on the Settings tab and paste all of it |
| Connecting says the app "lacks the account_info.read permission" | Turn on `account_info.read` on the Permissions tab, then generate a new token |
| Sync says the stored access token "has expired or was revoked" | Generated access tokens are short-lived (about 4 hours) and can't be refreshed. Generate a new one, then disconnect Dropbox and connect it again |
| Sync failed with "Rate limited" | Dropbox limits how fast files can be downloaded. Wait a minute and sync again; files indexed earlier keep their text |
| Missing files | Check that you enabled the correct permissions (step 2) |

---

## Email (IMAP)

**What it indexes:** Messages in the Inbox of any IMAP mailbox (Fastmail, iCloud, Yahoo, GMX,
your company's mail server and so on).

### Setup

1. Enable IMAP with your provider and create an **app password** (most providers refuse your
   normal password for IMAP when two-factor authentication is on).
2. **Connect in ALP:**
   - Desktop/Browser: Data Sources → Email (IMAP) → enter your email address and app password
   - CLI: `uv run alp connect imap`

ALP detects the server for common providers (Gmail, iCloud, Yahoo, Fastmail, AOL, Zoho, GMX).
Microsoft has turned off password sign-in for IMAP on most Outlook.com, Hotmail and Live
accounts, so ALP detects no server for these addresses: connect
[Outlook / Microsoft 365](#outlook-microsoft-365) instead, which signs in with Microsoft.
For any other provider, also enter the IMAP host, the port and the connection security:
**TLS** (usually port 993) or **STARTTLS** (usually port 143). ALP never connects without
encryption and refuses local or private addresses as the IMAP host.

### Troubleshooting

| Issue | Solution |
|-------|----------|
| Login failed | Use an app password, and check that IMAP is enabled in your provider's settings |
| "Connect the Outlook data source instead" | Outlook.com, Hotmail and Live mail signs in with Microsoft: use [Outlook / Microsoft 365](#outlook-microsoft-365) |
| Sync says "The IMAP server rejected the sign-in" | The app password was revoked or changed. Create a new one, then disconnect Email (IMAP) and connect it again |
| Can't reach the server | Enter the host, port and security from your provider's IMAP help page |
| Only getting Inbox | Currently only the Inbox folder is synced |

---

## Apple Calendar

**What it indexes:** Events from the macOS Calendar app, from one day back to seven days ahead.
It includes every account the Calendar app shows (iCloud, Google, Exchange and local
calendars).

### Setup (macOS only)

1. Open System Settings → Privacy & Security → **Full Disk Access**.
2. Add the app that runs ALP: the ALP desktop app, or your terminal (Terminal, iTerm2, Warp)
   for `alp serve` and the CLI. Turn the switch on.
3. Restart that app. Apple Calendar is then detected on the Data Sources page; no credentials
   are needed.

ALP opens the Calendar database read-only and never changes your calendars.

### Troubleshooting

| Issue | Solution |
|-------|----------|
| "Not connected" | Grant Full Disk Access to the app that runs ALP, then restart it |
| Events missing | Open the Calendar app once so it finishes syncing its accounts |

---

## Apple Contacts

**What it indexes:** Contacts from the macOS Contacts app: names, organizations and job
titles, email addresses, phone numbers, birthdays and notes.

### Setup (macOS only)

1. Open System Settings → Privacy & Security → **Full Disk Access**.
2. Add the app that runs ALP (the desktop app, or your terminal) and turn the switch on.
3. Restart that app. Apple Contacts is then detected on the Data Sources page; no credentials
   are needed.

ALP opens the Contacts database read-only.

### Troubleshooting

| Issue | Solution |
|-------|----------|
| "Not connected" | Grant Full Disk Access to the app that runs ALP, then restart it |

---

## General Troubleshooting

### All connectors

| Issue | Solution |
|-------|----------|
| "Connected — not synced yet" | The connector authenticated but hasn't synced. Click **Sync Now** in **Data Sources**, or run `uv run alp deep-research-setup --skip-chat`. |
| Data seems stale | Connectors sync on demand. Click **Sync Now** in **Data Sources**, or run the setup command. |
| Want to reset a connector | Click "Reconnect" on the Data Sources page, or delete the credential file at `~/.alp/connectors/{connector}.json` |

### Connecting from the command line

`alp connect <source>` connects a data source without the app. It asks for what the source
needs; the mail sources, Slack, Notion, Granola, Dropbox, Oura, GitHub notifications and
Weather check it with the service before it is saved. Secrets are never taken as arguments: type them at the hidden
prompt, or export them and pass the variable's name.

```bash
uv run alp connect notion                       # asks for the integration secret
uv run alp connect gmail_imap --email you@gmail.com --password-env GMAIL_APP_PASSWORD
uv run alp connect imap --email me@example.com --host imap.example.com --security starttls
uv run alp connect weather --location "Berlin,DE" --token-env OPENWEATHER_KEY
uv run alp connect obsidian --path ~/vault
uv run alp connect --list                       # what is connected
uv run alp connect --disconnect notion          # forget it and delete what ALP indexed
```

`--disconnect` does what **Disconnect** on the Data Sources page does: it deletes the saved
credentials, the indexed content and the sync position, so the next connect indexes the source
again. A source that two connections share (Gmail with an app password and with Google OAuth)
keeps its data until both are disconnected. Disconnect on the Data Sources page while
`alp serve` is syncing that source; the server stops the sync first.

Google, Outlook, Spotify and Strava open a browser sign-in. The first time, ALP asks for the
client ID and client secret of the OAuth app you created. `alp connect` exits with status `1` when
the service refuses the credentials and `2` when an option is missing or doesn't apply to
that source, so scripts can tell what went wrong.

### When a source asks you to reconnect

Google, Outlook, Spotify and Strava refresh their access tokens automatically. When a sync
can't continue with the saved sign-in (Outlook, Spotify or Strava refuses the refresh, a
pasted Dropbox token expires, or a mail server rejects the app password), the source shows a
message that ends with "Disconnect … and connect it again." Do that on the Data Sources page;
disconnecting deletes the source's indexed data, and the next sync indexes it again. A Google
source also says what to change in Google Cloud when the cause is the OAuth client or a
disabled API; see [Google sign-in](#google-sign-in).

### Where credentials are stored

All credentials are saved locally at `~/.alp/connectors/` with file permissions `0600` (owner-only read/write). No credentials are sent to any server — everything stays on your device.

```
~/.alp/connectors/
├── gmail_imap.json    # Gmail email + app password
├── imap.json          # Email (IMAP) address, app password and server
├── outlook.json       # Outlook (Microsoft) OAuth tokens and app client ID and secret
├── gdrive.json        # Google Drive OAuth tokens
├── gcalendar.json     # Google Calendar OAuth tokens
├── gcontacts.json     # Google Contacts OAuth tokens
├── google_tasks.json  # Google Tasks OAuth tokens
├── gmail.json         # Gmail OAuth tokens (Connect with Google OAuth)
├── google.json        # The shared Google sign-in
├── slack.json         # Slack user token
├── notion.json        # Notion integration token
├── granola.json       # Granola API key
├── dropbox.json       # Dropbox access token
├── spotify.json       # Spotify OAuth tokens
├── strava.json        # Strava OAuth tokens
├── obsidian.json      # Obsidian vault folder
└── whatsapp.json      # WhatsApp export folder
```

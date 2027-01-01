# Channels & Connectors

ALP has two types of integrations:

- **Connectors** — your accounts and apps (Gmail, iMessage, Google Drive, Apple Reminders, Notion, etc.): ALP indexes them so you can search and research across them, and agents get tools to read and change data in them
- **Messaging channels** — ways to talk TO your agent from your phone or other platforms (iMessage/SMS, Slack)

---

# Messaging Channels

Connecting a messaging channel to an agent, or disconnecting it, changes who can reach the
agent and where its replies go, so it needs the
[operator session](approvals.md#what-needs-the-operator-session) (**Settings → Operator**).
Signed out, **Connect** and **Disconnect** say so and link to Settings. On a server that
offers no operator sessions, connect channels on the server itself.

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
   curl -X PUT https://api.sendblue.com/api/account/webhooks \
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
- A long answer arrives in parts. The first part ends with a note; text `/more` for the next one
- Removing the channel in the Messaging tab stops the agent from answering that number
- The server keeps the API Secret Key and never sends it back to the web UI. **Reconnect** and the test message use the saved key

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

# Connectors

A connector links ALP to one of your accounts or apps. Connected connectors do two things:

- **Sync:** most connectors index what they read into the local knowledge store, so
  research, `alp ask` and the `connectors_search` tool of the agents granted the connector
  can search it offline. Google Docs, Sheets and Slides only give agents tools; Google Drive
  already indexes their text.
- **Agent tools:** a managed agent you grant a connector gets its live tools, to search,
  read and change data in the service itself: create a reminder, draft an email, update a
  spreadsheet, append to a note. Each tool says whether it only reads or changes data, and
  every call that changes data asks for your approval first. No tool sends a message to
  other people on your behalf; agents create drafts instead. The **Connectors** page shows
  each connected connector's tools under **Agent tools**; grant a connector, or some of its
  tools, on the agent's **Connectors** tab or with `alp agents grant AGENT --connector ID`.
  See [Agents](agents.md#grants-what-a-managed-agent-may-use).

The **Connectors** page groups them in three sections: **Google**, **Apple** and
**External**.

---

## Google connectors

One Google sign-in connects every Google card; see [Google sign-in](#google-sign-in).

### Gmail

**What it indexes:** Email messages and threads from your Gmail inbox. After the first sync,
each sync reads only mail that arrived since the last one. When Gmail refuses a message, for
example over its daily limit, the sync stops with that reason and the next one reads the rest.

**Agent tools (app password):** `gmail_imap_list_mailboxes`, `gmail_imap_search` and
`gmail_imap_read_message` read (reading leaves a message unread); `gmail_imap_mark_read`,
`gmail_imap_flag`, `gmail_imap_move` and `gmail_imap_archive` change mail. They work in any
mailbox, while the sync covers only the Inbox. No tool sends or permanently deletes mail; to
delete, an agent moves the message to Trash. With Google OAuth instead, the agent gets the
Gmail MCP tools (see [Agent tools](#agent-tools)).

#### Setup (App Password — recommended)

1. **Enable 2-Factor Authentication** on your Google account:
   [Open Google Security Settings →](https://myaccount.google.com/signinoptions/two-step-verification)

2. **Generate an App Password** for "Mail":
   [Open App Passwords →](https://myaccount.google.com/apppasswords)
   - Select "Mail" as the app
   - Copy the 16-character password (e.g. `qpde kebj evhy zljc`)

3. **Connect in ALP:**
   - Desktop/Browser: Connectors → Gmail → Reconnect
   - CLI: `uv run alp connect gmail_imap`
   - Enter your email address and the app password

#### Troubleshooting

| Issue | Solution |
|-------|----------|
| "App Passwords" page not available | Enable 2-Factor Authentication first |
| Login failed | Make sure you're using the app password, not your regular Google password |
| Sync says "The Gmail server rejected the sign-in" | The app password was revoked or your Google password changed. Create a new app password, then disconnect Gmail and connect it again |
| No emails syncing | Check that IMAP is enabled: [Gmail Settings → Forwarding and POP/IMAP](https://mail.google.com/mail/u/0/#settings/fwdandpop) |
| Only getting recent emails | By default, the last 500 emails are synced. Increase with `max_messages` config |

#### Connect with Google OAuth (advanced)

**Advanced: Connect with Google OAuth** on the Gmail card signs in with Google instead of an
app password. ALP then reads Gmail through Google's Gmail MCP server, and the same sign-in
connects the other Google sources. See [Google sign-in](#google-sign-in) for the setup.

Gmail through Google OAuth reads mail threads, newest first, and skips Spam and Trash. The
first sync reads the whole mailbox; later syncs ask only for threads with mail from the day
before the last sync on, by the time the mail arrived and not the time it was sent. The morning digest reads only unread mail. The proactive agent can
move a message to Trash or archive it, after you approve.

#### Disconnecting

**Disconnect** on the Connectors page removes the saved connection and deletes the emails
ALP indexed. Gmail can be connected two ways, with an app password or with Google OAuth
(**Advanced: Connect with Google OAuth** on the Gmail card), and both store mail in the same
place. If both are connected, disconnecting one keeps the emails, and the confirmation says
so. Disconnect Gmail again to remove the other connection and delete them.

### Google sign-in

One Google sign-in connects nine sources: Gmail (with Google OAuth), Google Drive, Google
Calendar, Google Contacts, Google Tasks, Google Chat, Google Docs, Google Sheets and Google
Slides. You create your own OAuth client in Google Cloud once; ALP stores its client ID and
secret on your device. Each source keeps its own copy of the sign-in, so disconnecting one
leaves the others connected.

ALP works with Google through Google's remote MCP servers (`gmailmcp`, `drivemcp`,
`calendarmcp`, `tasksmcp`, `chatmcp`, `docsmcp`, `sheetsmcp` and `slidesmcp`, all on
`googleapis.com`, and the People MCP server at `people.googleapis.com/mcp/v1`). Contacts syncs
through the People API, because the People MCP server can only search contacts, not list
them. Google's MCP servers need two things the classic APIs don't: the product's **MCP API**
must be enabled next to its API, and the OAuth client must be marked for use by an AI agent.

#### Setup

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
   | Google Contacts | People API (`people.googleapis.com`); it serves the People MCP server too |
   | Google Chat | Google Chat API (`chat.googleapis.com`) and Chat MCP API (`chatmcp.googleapis.com`) |
   | Google Docs | Google Docs API (`docs.googleapis.com`) and Docs MCP API (`docsmcp.googleapis.com`) |
   | Google Sheets | Google Sheets API (`sheets.googleapis.com`) and Sheets MCP API (`sheetsmcp.googleapis.com`) |
   | Google Slides | Google Slides API (`slides.googleapis.com`) and Slides MCP API (`slidesmcp.googleapis.com`) |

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
   - Desktop/Browser: Connectors → any Google card → paste the Client ID and Client Secret →
     **Connect**, then approve access on Google's sign-in page. Leave every permission
     checked; a source whose permission you uncheck can't sync
   - CLI: `uv run alp connect gdrive` (or `gcalendar`, `gcontacts`, `google_tasks`, `gchat`,
     `gdocs`, `gsheets`, `gslides`) asks for the Client ID and Client Secret, then opens the
     sign-in page in your browser

ALP asks for the permissions its sync and agent tools use, and your name and email address:

| Product | Permissions |
|---|---|
| Gmail | Read, compose drafts and organize mail (`gmail.readonly`, `gmail.compose`, `gmail.modify`) |
| Drive | Read files, and change files ALP created or you opened with it (`drive.readonly`, `drive.file`) |
| Docs, Sheets, Slides | Read and edit (`documents`, `spreadsheets`, `presentations` and their `.readonly` scopes) |
| Calendar | List calendars, read free/busy, read and change events (`calendar.calendarlist.readonly`, `calendar.events.freebusy`, `calendar.events.readonly`, `calendar.events`) |
| Chat | Read spaces, members and messages, and mark them read (`chat.spaces.readonly`, `chat.memberships.readonly`, `chat.messages.readonly`, `chat.users.readstate`, `chat.users.spacesettings`) |
| Tasks | Read and change tasks (`tasks.readonly`, `tasks`) |
| Contacts | Read contacts and your organization's directory (`contacts.readonly`, `directory.readonly`) |

ALP does not ask to send Chat messages or to change Gmail settings. The proactive agent uses
the write permissions only after you approve an action: accept or decline an invitation,
trash or archive a message. Agents use them through their Google tools (below).

Access tokens expire after an hour. ALP renews them with the stored refresh token when a
Google server refuses one, and asks you to reconnect only when Google refuses the refresh
token too.

#### Agent tools

Agents get the live tools of each connected Google source's MCP server, named
`<prefix>_<tool>`. ALP reads the list from the server (`tools/list`) at most every five
minutes, so the tools are whatever Google serves now.

| Source | Prefix | Examples |
|---|---|---|
| Gmail | `gmail_` | search threads, read messages, create and update drafts, change labels |
| Google Drive | `gdrive_` | search, read and create files |
| Google Calendar | `gcalendar_` | list and search events, suggest a time, create, update and respond to events |
| Google Tasks | `gtasks_` | list, create, update and complete tasks |
| Google Contacts | `gpeople_` | your profile, search contacts, search the directory |
| Google Chat | `gchat_` | search conversations, list and search messages, mark as read or unread |
| Google Docs | `gdocs_` | read and update a document |
| Google Sheets | `gsheets_` | read values, append and update values, insert rows or columns |
| Google Slides | `gslides_` | read a presentation or a slide, update a presentation |

Each tool says whether it only reads or changes data, from Google's own read-only marker.
Some actions are never offered:

- Tools that send, reply to, forward or share. Agents create a Gmail draft for you to send.
- Deleting events or tasks, and sending mail. Google offers these only with an approval
  prompt that ALP's MCP client can't show yet.
- Gmail's `create_filter`, which would keep changing your mail after the agent is done.

Changes run without asking you first; the tool's read or change marker is advisory. Creating
or updating an event with guests may make Google email them, as it does when you save the
event in Google Calendar.

#### Troubleshooting

| Issue | Solution |
|-------|----------|
| "Access blocked: app has not completed verification" | Add your Google address as a test user (step 3) |
| "Error 400: redirect_uri_mismatch" | Add the exact redirect URI from step 3 of any Google card to the OAuth client (step 4); all Google cards show the same one. It must match character for character: `127.0.0.1` and `localhost` are different addresses, so open ALP at the address you registered, or add both |
| Sync says the MCP server "refused the access token (HTTP 401) even after ALP renewed it" | Open the OAuth client in Google Cloud Console, select **Use this client for an AI-powered agent** and save. Google doesn't let you change this setting on some existing clients; then create a new Web application client with it selected (step 4) and connect with its Client ID and secret. Then disconnect the source and connect it again |
| Sync or an agent tool says "Google refused the … request (HTTP 403)" | Enable the product API and its MCP API (step 2) in the project that owns the OAuth client. If you unchecked the source on Google's sign-in page, or connected it before ALP asked for that permission, disconnect it and connect it again |
| Sync says Google "is rate limiting ALP (HTTP 429)" | ALP already retried for about a minute. Wait a few minutes and try again |
| `gpeople_search_directory_people` finds no one | The directory exists only for Google Workspace accounts, not personal Gmail accounts |
| Sync asks you to disconnect and connect again | Google refused the refresh token: it expired, was revoked, or the client secret changed. Disconnect the source and connect it again |

### Google Drive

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

### Google Calendar

**What it indexes:** Events of every calendar you own or subscribe to, from one day before the
last sync (one day back on the first sync) to a year ahead, read through Google's Calendar
MCP server. Recurring events are expanded and cancelled events are skipped.

**Setup:** [Google sign-in](#google-sign-in), with the Google Calendar API and the Calendar
MCP API enabled.

| Issue | Solution |
|-------|----------|
| A shared calendar is missing | A calendar you can only see as free/busy can't list its events; ALP skips it and syncs the others |
| Past events are missing | Each sync reads from one day before the last sync. Disconnect and connect Calendar to read from one day back again |

### Google Contacts

**What it indexes:** Your contacts: names, email addresses, phone numbers and organizations,
read through the People API (`people.googleapis.com`).

**Setup:** [Google sign-in](#google-sign-in), with the People API enabled.

Agents can search your contacts and, with a Google Workspace account, your organization's
directory.

### Google Tasks

**What it indexes:** Open and completed tasks of all your task lists, with their list,
schedule, deadline and notes, read through Google's Tasks MCP server. The morning digest shows
them too.

**Setup:** [Google sign-in](#google-sign-in), with the Tasks MCP API enabled.

The Tasks MCP server has no "changed since" filter, so each sync lists every task and indexes
the ones modified since the last sync.

### Google Chat

**What it indexes:** Messages of your Chat spaces, group chats and direct messages, read
through Google's Chat MCP server, with the sender, the space and the thread. Messages without
text are skipped.

**Setup:** [Google sign-in](#google-sign-in), with the Google Chat API and the Chat MCP API
enabled. Reading needs nothing more. For the agent tools that change Chat (mark as read or
unread, notification settings), Google also needs a Chat app configured in the same
project: open the [Google Chat API configuration](https://console.cloud.google.com/apis/api/chat.googleapis.com/hangouts-chat),
enter an app name, avatar URL and description, turn off **Enable interactive features**,
and save.

The first sync reads all your Chat history; later syncs read messages since the last sync.
Google gives no link to a single message, so results open no page.

### Google Docs, Sheets and Slides

**What they index:** Nothing. These three sources give agents the Docs, Sheets and Slides
tools; [Google Drive](#google-drive) already indexes the text of your documents,
spreadsheets and presentations.

**Setup:** [Google sign-in](#google-sign-in), with each product's API and MCP API enabled.
**Sync** is not offered on their cards.

---

## Apple connectors

Apple connectors read the apps on this Mac. They need no account, only macOS permissions,
and they connect only when you click **Connect** on their card (or run
`alp connect <id>`): until then ALP reads nothing from the app and agents get none of its
tools. If ALP can't read the app, **Connect** says why, for example that it needs Full Disk
Access.

They read private data without asking for a password, so only the operator can connect them:
in a browser, sign in under **Settings → Operator** before you click **Connect**
([why](approvals.md#what-needs-the-operator-session)). `alp connect` needs no sign-in.

| Connector | Full Disk Access | Automation (System Settings → Privacy & Security → Automation) |
|---|---|---|
| Apple Notes | Yes | Notes, the first time an agent creates a note |
| Apple Calendar | Yes | Calendar, the first time an agent creates an event |
| Apple Contacts | Yes | No |
| iMessage | Yes | No |
| Apple Health | Yes, for `~/Library/Health`; an export file needs none | No |
| Apple Reminders | No | Reminders, from the first sync |
| Apple Mail | No | Mail, from the first sync |
| Apple Music | No | Music |
| iCloud Drive | No | No; macOS may ask once whether ALP may access iCloud Drive |

**Full Disk Access:** open System Settings → Privacy & Security → **Full Disk Access**, add
the app that runs ALP (the ALP desktop app, or your terminal — Terminal, iTerm2, Warp — for
`alp serve` and the CLI), turn the switch on and restart that app. **Automation:** macOS
asks the first time ALP controls an app; click **Allow**. You can change both later in the
same place.

**Disconnect** turns off the connector's agent tools and deletes what ALP indexed. It never
changes the app's own data.

### Apple Notes

**What it indexes:** Notes from the macOS Notes app.

**Agent tools:** `apple_notes_search` and `apple_notes_read` read; `apple_notes_create`
creates a note.

**Setup:** Full Disk Access, then **Connect** on the Apple Notes card.

ALP searches an indexed snapshot rather than querying Notes live. After creating notes in
Notes, click **Sync Now** on Apple Notes before searching for the new content.

| Issue | Solution |
|-------|----------|
| Connect says ALP needs Full Disk Access | Grant it to the app that runs ALP, restart that app and click **Connect** again |
| Notes content is garbled | Some very old notes may have encoding issues. Most notes should be clean. |
| New notes are missing | Click **Sync Now** on Apple Notes to refresh the index |
| Missing notes | Only notes stored locally or in iCloud are indexed. Notes in third-party accounts (Gmail, Exchange) may not appear. |

### Apple Calendar

**What it indexes:** Events from the macOS Calendar app, from one day back to seven days ahead.
It includes every account the Calendar app shows (iCloud, Google, Exchange and local
calendars). Each sync adds the events that have come within those seven days since the last one.

**Agent tools:** `apple_calendar_upcoming`, `apple_calendar_search` and
`apple_calendar_list_calendars` read; `apple_calendar_create_event` creates an event.

**Setup:** Full Disk Access, then **Connect** on the Apple Calendar card. ALP reads the
Calendar database read-only; it creates events through the Calendar app.

| Issue | Solution |
|-------|----------|
| Connect says ALP needs Full Disk Access | Grant it to the app that runs ALP, restart that app and click **Connect** again |
| Events missing | Open the Calendar app once so it finishes syncing its accounts |

### Apple Contacts

**What it indexes:** Contacts from the macOS Contacts app: names, organizations and job
titles, email addresses, phone numbers, birthdays and notes.

**Agent tools:** `apple_contacts_search` (names, email addresses and phone numbers) and
`apple_contacts_get`, both read-only.

**Setup:** Full Disk Access, then **Connect** on the Apple Contacts card. ALP opens the
Contacts database read-only.

### iMessage

**What it indexes:** Text messages from the macOS Messages app, including messages that
macOS stores only in their formatted form.

**Agent tools:** `imessage_search` and `imessage_read_conversation`, both read-only. No tool
sends a message.

**Setup:** Full Disk Access, then **Connect** on the iMessage card.

| Issue | Solution |
|-------|----------|
| Very slow sync | iMessage databases can be large (50K+ messages). First sync may take 10-30 seconds. |
| Missing recent messages | Messages sync from the local database. If Messages hasn't synced from iCloud yet, recent messages may be missing. |
| Some older messages were missing | Disconnect iMessage and connect it again to index the messages that were stored only in their formatted form |

### Apple Reminders

**What it indexes:** Every reminder of every list in the Reminders app, open and completed,
with its list, due date, priority and notes. After the first sync, each sync reads only
reminders that are new or changed.

**Agent tools:** `apple_reminders_list_lists` and `apple_reminders_search` read;
`apple_reminders_create`, `apple_reminders_update` and `apple_reminders_complete` (which
also marks a reminder open again) change reminders.

**Setup:** open Reminders once so your lists are on this Mac, then click **Connect**. When
macOS asks whether ALP may control Reminders, click **Allow**.

### Apple Mail

**What it indexes:** The Inbox and Sent mailboxes of every account in the Mail app. The first
sync reads the last 90 days; later syncs read the mail of those 90 days that ALP has not read
yet, also when Mail downloaded it late.

**Agent tools:** `apple_mail_search` and `apple_mail_read_message` read;
`apple_mail_create_draft` saves a draft in your Drafts mailbox and `apple_mail_set_status`
marks a message read, unread or flagged. Agents only save drafts: nothing is sent until you
send it from Mail.

**Setup:** add your accounts in Mail and let it download your mail, then click **Connect**.
When macOS asks whether ALP may control Mail, click **Allow**.

| Issue | Solution |
|-------|----------|
| Sync says ALP may not control Mail | Turn on Mail for the app that runs ALP in System Settings → Privacy & Security → Automation |

### iCloud Drive

**What it indexes:** Text, Markdown, CSV, PDF and Word (`.docx`) files in your iCloud Drive
that are downloaded to this Mac, up to 20 MB each. ALP never downloads files on its own:
files that are only in iCloud are skipped, as are hidden files and packages such as Pages
documents. After the first sync, each sync reads only files that are new or changed, also when
they arrive with an old date.

**Agent tools:** `icloud_drive_list_folder`, `icloud_drive_search` and
`icloud_drive_read_file` read; `icloud_drive_write_file` writes a `.txt`, `.md`,
`.markdown` or `.csv` file. Paths stay inside iCloud Drive, links that lead out of it are
refused, and an existing file is replaced only when the agent asks to overwrite it. macOS
uploads what an agent writes with its own iCloud sync.

**Setup:** turn on iCloud Drive in System Settings → Apple Account → iCloud, then click
**Connect**. To include a file that is only in iCloud, choose **Download Now** in Finder.

### Apple Music and Apple Health

Both are mainly for the [morning digest](morning-digest.md).

- **Apple Music** indexes your library through the Music app. Agent tools:
  `apple_music_search` and `apple_music_now_playing` read; `apple_music_play` and
  `apple_music_pause` control playback. A sync while Music is closed fails with a message.
- **Apple Health** indexes daily summaries from `~/Library/Health` or a Health export file. A new
  export is read completely, an unchanged one only once.
  Agent tool: `apple_health_summary`, read-only. ALP opens the Health database read-only.
  Days follow this Mac's time zone; disconnect and connect Apple Health to re-index days
  synced before.

---

## External connectors

### Slack

Slack serves two purposes in ALP:

- **Connector** — indexes channel messages, DMs, and threads so your agent can search them.
  It uses a **User OAuth Token** (`xoxp-...`), which sees everything you can see in Slack.
- **Messaging channel** — lets you DM your agent directly in Slack. It uses a **Bot Token**
  (`xoxb-...`) and an **App-Level Token** (`xapp-...`).

We recommend creating **one Slack app** that handles both. The App Manifest below requests the
user scopes for the connector and the bot scopes for the messaging channel.

**Agent tools:** `slack_list_channels`, `slack_read_channel`, `slack_read_thread` and
`slack_get_user`, all read-only. Agents can't post: the connector has no `chat:write` scope,
and no connector tool messages other people. Slack's live search needs `search:read`, which
the connector doesn't ask for, so agents search Slack with `connectors_search`. After the
first sync, each sync reads only messages posted since the last one; an edit to an older
message is not picked up.

#### Quick Setup (App Manifest — recommended)

1. **Go to [Slack App Settings →](https://api.slack.com/apps)**

2. **Create New App → "From an app manifest"** → select your workspace

3. **Paste this JSON manifest** (includes all scopes for connector + messaging):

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
   - the **User OAuth Token** (`xoxp-...`) for the connector, and
   - the **Bot User OAuth Token** (`xoxb-...`) for the messaging channel.

7. **Create an App-Level Token (for DMs):**
   - Go to Basic Information → App-Level Tokens → Generate Token
   - Name it "socket" → add the `connections:write` scope → Generate
   - Copy the token (`xapp-...`)

8. **(Optional) Set the app icon:**
   - Go to Basic Information → Display Information
   - Upload the [ALP icon](https://github.com/devsolux/alp/blob/main/assets/alp-slack-icon.jpg)

#### Required scopes (reference)

**User Token Scopes** (connector): `channels:read`, `channels:history`, `groups:read`,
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

#### Connecting in ALP

**As a connector** (read channel messages):
- Desktop/Browser: Connectors → Slack → paste the **user** token (`xoxp-...`)
- CLI: `uv run alp connect slack`
- ALP rejects a bot token (`xoxb-...`) here: a bot can't read your DMs or channels it was not
  invited to.

**As a messaging channel** (DM your agent):
- Desktop/Browser: Connectors → Messaging Channels → Slack → Set Up
- Enter both the **Bot Token** (`xoxb-...`) and **App Token** (`xapp-...`)
- Or: Agents → select agent → Messaging Channels → Slack → Set Up

**DM your agent:**
- In Slack, find **ALP** under Apps (or Direct Messages)
- If you don't see it: click "+" next to Direct Messages → search "ALP"
- Send a message → the agent responds in a thread

#### Important Notes

- **Reinstall after scope changes:** Every time you add new scopes or change event subscriptions, you MUST reinstall the app.
- **Which token where:** The User Token (`xoxp-`) is for the connector. The Bot Token
  (`xoxb-`) and the App Token (`xapp-`, Socket Mode) are for the messaging channel; you need
  both for DMs to work.
- **Channel visibility:** The connector indexes every channel, private channel, DM and group
  DM your user can see. The bot answers only in DMs and in channels it has been invited to
  (`/invite @ALP`).
- **Thread replies:** If you reply in a thread, the bot sees it. New top-level messages also work.

#### Troubleshooting

| Issue | Solution |
|-------|----------|
| "Bot tokens (xoxb-) can't read DMs" (connector) | Paste the **User OAuth Token** (`xoxp-...`) from OAuth & Permissions |
| "not_allowed_token_type" (messaging channel) | Use the **Bot** token (`xoxb-...`), not a user token (`xoxp-`) or session token (`xoxe-`) |
| "Sending messages to this app has been turned off" | Go to App Home → enable "Messages Tab" → check "Allow users to send messages from the messages tab" |
| Bot doesn't respond to DMs | Make sure Socket Mode is enabled, `message.im` event is subscribed, and the app was reinstalled after changes |
| "missing_scope" error | Add the missing scope in OAuth & Permissions → Reinstall the app |
| Bot not visible in Slack | Go to Install App → Reinstall to Workspace |
| No messages found (connector) | Check that the user token has all the user scopes above, then reinstall the app and paste the new token |
| Socket Mode connects but no events received | Verify `message.im` is in the manifest's `bot_events`, reinstall the app |

### Notion

**What it indexes:** Pages, databases, and their content.

The connector uses the pinned Notion API version `2022-06-28`. Database sync
reads every row-results page and refreshes rows during incremental syncs.
Databases with multiple data sources require Notion's newer data-source API;
that migration is separate from this connector's current database support.
See [Notion's API upgrade guide](https://developers.notion.com/guides/get-started/upgrade-guide-2025-09-03).

#### Setup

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
   - Desktop/Browser: Connectors → Notion → paste the token
   - CLI: `uv run alp connect notion`

   ALP checks the secret with Notion (one request for the integration's own bot user) before
   it saves it.

**Agent tools:** `notion_search`, `notion_read_page` and `notion_query_database` read;
`notion_create_page` (under a page shared with the integration) and `notion_append_text`
change pages. They see only the pages shared with the integration. Writing needs the
integration's **Insert content** capability.

#### Troubleshooting

| Issue | Solution |
|-------|----------|
| "Notion rejected the integration secret" | Copy the current Internal Integration Secret from the integration's page and paste all of it |
| "Notion refused the integration secret (HTTP 403)" | Turn on the integration's **Read content** capability, then connect again |
| An agent can't create or append to a page | Turn on the integration's **Insert content** capability, and share the parent page with the integration |
| 0 pages found | You must explicitly share pages with the integration (step 2). The integration can only see pages you've connected. |
| Missing database content | Share the database page itself, not just individual entries |
| Token expired | Notion integration tokens don't expire. If it stops working, regenerate at the integrations page. |

### Granola

**What it indexes:** AI meeting notes and transcripts from the Granola app.

#### Setup

1. **Open the Granola desktop app** → Settings → API
2. **Copy your API key** (starts with `grn_`)
3. **Connect in ALP:**
   - Desktop/Browser: Connectors → Granola → paste the key
   - CLI: `uv run alp connect granola`

**Agent tools:** `granola_list_notes` (filtered by title) and `granola_read_note`, both
read-only; Granola's API has no write endpoint.

#### Troubleshooting

| Issue | Solution |
|-------|----------|
| No API key in settings | Granola API is available on Business and Enterprise plans |
| 0 meeting notes | Check that you have meetings recorded in Granola |

### Outlook / Microsoft 365

**What it indexes:** Email in your Outlook inbox, read through Microsoft Graph.

**Agent tools:** `outlook_search_messages`, `outlook_list_messages`, `outlook_read_message`
and `outlook_list_folders` read. `outlook_create_draft` saves a new, reply or reply-all
draft in Drafts and never sends it; you send it from Outlook. `outlook_mark_read`,
`outlook_move_message` (to Archive, Deleted Items, Inbox, Junk Email or a folder) and
`outlook_flag_message` change a message. No tool sends or forwards mail.

ALP signs in with Microsoft (OAuth 2.0 authorization code flow) and asks for two
permissions: the delegated Microsoft Graph permission **Mail.ReadWrite** (read and change
your mail; ALP never sends it) and
**offline_access** (keep a refresh token, so ALP can stay signed in). It works with work
or school accounts (Microsoft 365) and personal accounts (Outlook.com, Hotmail, Live).
Microsoft has turned off app passwords and basic authentication for IMAP on most of these
accounts, so ALP no longer uses IMAP for Outlook.

Each sign-in uses PKCE (Proof Key for Code Exchange), as Microsoft recommends: the
sign-in link carries a one-time challenge, and only the ALP process that opened the link
can redeem the code Microsoft sends back. Finish a sign-in where you started it, on the
Connectors page, an agent's **Connectors** tab or `alp connect outlook`. ALP doesn't
accept a pasted authorization code for Outlook.

#### Setup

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
   Graph** → **Delegated permissions** → check **Mail.ReadWrite** → **Add permissions**.

4. **Create a client secret:** **Certificates & secrets** → **New client secret** →
   **Add**, then copy its **Value** at once; it is shown only once.

5. **Connect in ALP:**
   - Desktop/Browser: Connectors → Outlook → paste the **Application (client) ID** (from
     **Overview**) and the secret → **Connect**. A Microsoft sign-in window opens; sign in
     and accept the permissions.
   - CLI: `uv run alp connect outlook` asks for the client ID and secret (or reads
     `ALP_MICROSOFT_CLIENT_ID` and `ALP_MICROSOFT_CLIENT_SECRET`) and opens the sign-in page
     in your browser.

#### How it syncs

The first sync reads the whole inbox, newest first, with a Graph delta query
(`GET /me/mailFolders/inbox/messages/delta`). Each later sync asks Graph only for mail that
arrived or changed since the last one. Mail deleted or moved out of the inbox stays in
ALP's index until you disconnect Outlook. Only the inbox is synced.

Access tokens expire after a short time; ALP refreshes them with the stored refresh token.
If Microsoft refuses the refresh token (it was revoked, or the client secret expired), the
sync asks you to disconnect Outlook and connect it again.

#### Troubleshooting

| Issue | Solution |
|-------|----------|
| Microsoft says the redirect URI doesn't match | Add the exact address from step 2 of the Outlook card to the app registration, under **Web** |
| Microsoft says the app isn't set up for your account type | Under **Authentication**, set **Supported account types** to include personal Microsoft accounts |
| Microsoft asks for admin approval | Your organization lets only administrators allow **Mail.ReadWrite**. Ask your IT administrator to grant consent for the app |
| An agent tool says the permission is missing | The sign-in was made before ALP asked for **Mail.ReadWrite**. Add it to the app registration, then disconnect Outlook and connect it again |
| Sync asks you to disconnect Outlook and connect it again | The refresh token was revoked or the client secret expired. Create a new secret if needed, then disconnect Outlook and connect it again |
| Only getting Inbox | Currently only the Inbox folder is synced |

### Obsidian

**What it indexes:** The `.md`, `.markdown` and `.txt` files in your Obsidian vault, or in
any folder of Markdown notes. Hidden folders such as `.obsidian`, `.trash` and `.git` are
skipped. After the first sync, each sync reads only notes that are new or changed, also when
they arrive with an old date.

#### Setup

1. Find your Obsidian vault folder (the folder containing the `.obsidian` directory). In
   Finder, Control-click the folder, hold down Option and choose **Copy … as Pathname**.
2. **Connect in ALP:**
   - Desktop/Browser: Connectors → Obsidian → paste the vault path. In a browser, sign in under
     **Settings → Operator** first ([why](approvals.md#what-needs-the-operator-session))
   - CLI: `uv run alp connect obsidian --path /path/to/vault`

ALP saves the folder in `~/.alp/connectors/obsidian.json` (owner-only), so it is still
connected after a restart. **Disconnect** forgets the folder and deletes the indexed notes;
it never changes your files.

**Agent tools:** `obsidian_search_notes`, `obsidian_list_notes` and `obsidian_read_note`
read; `obsidian_create_note` and `obsidian_append_note` write. Paths are relative to the
vault: the tools refuse `..`, absolute paths, hidden folders and links that lead outside the
vault. They write only `.md` files, and creating a note never replaces an existing one unless
the agent asks to overwrite it.

A note's frontmatter (`tags:`, `aliases:` and so on) is kept with the note. Frontmatter keys
that ALP uses itself, such as `source:` or `url:`, can't replace where a search result came
from.

#### Troubleshooting

| Issue | Solution |
|-------|----------|
| "Not connected" | Double-check the path exists and contains a `.obsidian` folder |
| Missing files | Only `.md`, `.markdown`, and `.txt` files are indexed. Binary files and images are skipped. |
| Slow sync for large vaults | Vaults with 1000+ files may take a minute to sync |

### WhatsApp

**What it indexes:** Chats you export from WhatsApp as text files, one document per chat.
WhatsApp has no API for personal chats, so ALP reads the exports you save.

**Agent tools:** `whatsapp_list_chats`, `whatsapp_search_messages` and `whatsapp_read_chat`,
all read-only. They read only the exports in the connected folder.

#### Setup

1. **Export a chat** on your phone, without media:
   - Android: open the chat → ⋮ → More → **Export chat** → **Without media**
   - iPhone: open the chat → tap the contact or group name → **Export Chat** → **Without Media**
2. Unzip the export if your phone zipped it, and put the `.txt` files directly in one folder
   on this computer (subfolders are not read).
3. **Connect in ALP:**
   - Desktop/Browser: Connectors → WhatsApp → paste the folder path. In a browser, sign in
     under **Settings → Operator** first ([why](approvals.md#what-needs-the-operator-session))
   - CLI: `uv run alp connect whatsapp --path ~/WhatsApp-exports`

ALP saves the folder in `~/.alp/connectors/whatsapp.json` (owner-only). Export a chat again
and sync to pick up newer messages. Message times are read in this computer's time zone.

#### Troubleshooting

| Issue | Solution |
|-------|----------|
| "No WhatsApp chat exports" when connecting | The folder must contain the exported `.txt` files, not the zip |
| A chat is missing or empty | ALP reads Android and iPhone exports with a 12- or 24-hour clock and dates written with `/`, `.` or `-`, such as `1/15/24, 10:30 AM - Alice: Hi`, `15.01.24, 10:30 - Alice: Hi` and `[15/01/2024, 10:30:00] Alice: Hi`. Check that each message line in the `.txt` file starts with a date and time like these. WhatsApp's own notices ("Messages and calls are end-to-end encrypted", "Alice added Bob") are skipped |
| Dates have day and month swapped | ALP picks the order once per chat. A day above 12 settles it; otherwise ALP uses the order that keeps the messages in date order. If both orders do, dates with slashes and AM/PM (`1/5/24, 10:30 AM`, the US layout) are read month first and all others day first. A short chat from the first 12 days of a month can be read the wrong way: export more of it so a day above 12 appears |

### Dropbox

**What it indexes:** Files and documents from your Dropbox.

**Agent tools:** `dropbox_search`, `dropbox_list_folder` and `dropbox_read_file` read.
`dropbox_upload_text` saves text of up to 1 MB as a file; if the name is taken, Dropbox adds
a number unless the agent asks to overwrite. `dropbox_create_folder` creates a folder. No
tool deletes, moves or shares files. The two writing tools need `files.content.write`
(step 2).

#### Setup

1. **Create a Dropbox app:**
   [Open Dropbox App Console →](https://www.dropbox.com/developers/apps/create)
   - Choose "Scoped access" → "Full Dropbox"

2. **Set permissions:**
   - Under Permissions tab, enable `files.metadata.read` and `files.content.read`
     (`account_info.read`, which ALP uses to check the token, must stay on). Enable
     `files.content.write` too if agents may save files, then click **Submit**

3. **Generate an access token:**
   - Go to Settings tab → "Generated access token" → Generate

4. **Connect in ALP:**
   - Desktop/Browser: Connectors → Dropbox → paste the token
   - CLI: `uv run alp connect dropbox`

   ALP checks the token with Dropbox (one request for the token's own account) before it
   saves it.

#### Troubleshooting

| Issue | Solution |
|-------|----------|
| "Dropbox rejected the access token" or "has expired" when connecting | Generate a new token on the Settings tab and paste all of it |
| Connecting says the app "lacks the account_info.read permission" | Turn on `account_info.read` on the Permissions tab, then generate a new token |
| Sync says the stored access token "has expired or was revoked" | Generated access tokens are short-lived (about 4 hours) and can't be refreshed. Generate a new one, then disconnect Dropbox and connect it again |
| Sync failed with "Rate limited" | Dropbox limits how fast files can be downloaded. Wait a minute and sync again; files indexed earlier keep their text |
| Missing files | Check that you enabled the correct permissions (step 2) |
| An agent tool says the token lacks `files.content.write` | Enable it on the Permissions tab, click **Submit**, generate a new token, then disconnect Dropbox and connect it again with that token. Sync works without it |

### Email (IMAP)

**What it indexes:** Messages in the Inbox of any IMAP mailbox (Fastmail, iCloud, Yahoo, GMX,
your company's mail server and so on). After the first sync, each sync reads only mail that
arrived since the last one. When the server refuses a message, the sync stops with that reason
and the next one reads the rest.

**Agent tools:** `imap_list_mailboxes`, `imap_search` and `imap_read_message` read (reading
leaves a message unread); `imap_mark_read`, `imap_flag`, `imap_move` and `imap_archive`
change mail, in any mailbox. `imap_archive` moves to the mailbox your server marks as the
archive. No tool sends or permanently deletes mail.

#### Setup

1. Enable IMAP with your provider and create an **app password** (most providers refuse your
   normal password for IMAP when two-factor authentication is on).
2. **Connect in ALP:**
   - Desktop/Browser: Connectors → Email (IMAP) → enter your email address and app password
   - CLI: `uv run alp connect imap`

ALP detects the server for common providers (Gmail, iCloud, Yahoo, Fastmail, AOL, Zoho, GMX).
Microsoft has turned off password sign-in for IMAP on most Outlook.com, Hotmail, Live and MSN
accounts, including country domains such as `hotmail.co.uk` or `outlook.de`, so ALP detects
no server for these addresses and refuses `outlook.office365.com` and
`imap-mail.outlook.com` as the host: connect [Outlook / Microsoft 365](#outlook-microsoft-365)
instead, which signs in with Microsoft.
For any other provider, also enter the IMAP host, the port and the connection security:
**TLS** (usually port 993) or **STARTTLS** (usually port 143). ALP never connects without
encryption and refuses local or private addresses as the IMAP host.

#### Troubleshooting

| Issue | Solution |
|-------|----------|
| Login failed | Use an app password, and check that IMAP is enabled in your provider's settings |
| "Connect the Outlook connector instead" | Outlook.com, Hotmail, Live and MSN mail signs in with Microsoft: use [Outlook / Microsoft 365](#outlook-microsoft-365) |
| Sync says "The IMAP server rejected the sign-in" | The app password was revoked or changed. Create a new one, then disconnect Email (IMAP) and connect it again |
| Can't reach the server | Enter the host, port and security from your provider's IMAP help page |
| Only getting Inbox | Only the Inbox is synced. Agents can still search and read other mailboxes with the `imap_*` tools |
| Mail indexed before this release shows garbled text or HTML | Disconnect Email (IMAP) and connect it again to re-index it |

---

## General Troubleshooting

### All connectors

| Issue | Solution |
|-------|----------|
| "Connected — not synced yet" | The connector authenticated but hasn't synced. Click **Sync Now** in **Connectors**, or run `uv run alp connect --sync`. |
| Data seems stale | Connectors sync on demand. Click **Sync Now** in **Connectors**, or run `uv run alp connect --sync`. |
| Want to reset a connector | Click "Reconnect" on the Connectors page, or delete the credential file at `~/.alp/connectors/{connector}.json` |

### Connecting from the command line

`alp connect <source>` connects a connector without the app. It asks for what the source
needs; the mail sources, Slack, Notion, Granola, Dropbox, Oura, GitHub notifications and
Weather check it with the service before it is saved. Secrets are never taken as arguments: type them at the hidden
prompt, or export them and pass the variable's name.

```bash
uv run alp connect notion                       # asks for the integration secret
uv run alp connect gmail_imap --email you@gmail.com --password-env GMAIL_APP_PASSWORD
uv run alp connect imap --email me@example.com --host imap.example.com --security starttls
uv run alp connect weather --location "Berlin,DE" --token-env OPENWEATHER_KEY
uv run alp connect obsidian --path ~/vault
uv run alp connect apple_notes                  # a Mac app or Hacker News: connecting turns it on
uv run alp connect --list                       # what is connected, and when it last synced
uv run alp connect --sync                       # sync every connected source
uv run alp connect gmail_imap --sync            # sync one source
uv run alp connect --disconnect notion          # forget it and delete what ALP indexed
```

`--disconnect` does what **Disconnect** on the Connectors page does: it deletes the saved
credentials, the indexed content and the sync position, so the next connect indexes the source
again. A source that two connections share (Gmail with an app password and with Google OAuth)
keeps its data until both are disconnected. Disconnect on the Connectors page while
`alp serve` is syncing that source; the server stops the sync first.

`--sync` does what **Sync Now** does, in the terminal. A source that fails is reported and the
others still sync. `--list` also names each source whose last sync failed or could not read
everything, such as one of several feeds, with the reason.

Apple connectors, iMessage and Hacker News take nothing: `alp connect <source>` turns them
on, after checking that ALP can read the app, and exits with status `1` and what to fix
(Full Disk Access, an app that isn't installed) when it can't.

Google, Outlook, Spotify and Strava open a browser sign-in. The first time, ALP asks for the
client ID and client secret of the OAuth app you created. `alp connect` exits with status `1` when
the service refuses the credentials or a source fails to sync, and `2` when an option is missing or doesn't apply to
that source, so scripts can tell what went wrong.

While you sign in, `alp connect` listens on port `8789` for the browser to come back to
`/callback`. It accepts only the request that carries the one-time `state` of this sign-in;
any other request on that port gets `400` and changes nothing. It gives up after five
minutes and exits with status `1`; run the command again to retry.

### When a source asks you to reconnect

Google, Outlook, Spotify and Strava refresh their access tokens automatically. When a sync
can't continue with the saved sign-in (Outlook, Spotify or Strava refuses the refresh, a
pasted Dropbox token expires, or a mail server rejects the app password), the source shows a
message that ends with "Disconnect … and connect it again." Do that on the Connectors page;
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

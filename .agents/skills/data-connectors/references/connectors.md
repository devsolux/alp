# Connector catalog

Compiled from the code (`src/alp/connectors`, `src/alp/server/connectors_router.py`,
`frontend/src`, `tests/`, `docs/`). Paths below are relative to `src/alp/connectors/` unless
they start with a top-level directory. `<cfg>` is the ALP config dir (`$ALP_HOME`, else
`$XDG_DATA_HOME/alp`, else `~/.alp`). "Not pinned in code" means the code names no version
for that API beyond what its base URL shows.

When code and this file disagree, the code wins. Update this file in the same change.

## Count

**34 registered connectors.** That is every `@ConnectorRegistry.register` class imported by
`connectors/__init__.py`, confirmed at runtime with `ConnectorRegistry.keys()`.

The 34 ids, by auth type:

- `local` (11): apple_calendar, apple_contacts, apple_health, apple_mail, apple_music,
  apple_notes, apple_reminders, hackernews, icloud_drive, imessage, news_rss. All but
  news_rss connect only after an explicit Connect (see "Shared: local opt-in").
- `oauth` (18): dropbox, gcalendar, gchat, gcontacts, gdocs, gdrive, gmail, gmail_imap,
  google_tasks, granola, gsheets, gslides, imap, notion, outlook, slack, spotify, strava.
  Granola, Notion, Slack, Dropbox and the IMAP family store a pasted credential and only
  reuse the "oauth" label.
- `token` (3): github_notifications, oura, weather.
- `filesystem` (2): obsidian, whatsapp.

11 + 18 + 3 + 2 = 34. Three are tools-only (`syncs = False`): gdocs, gsheets and gslides.

**Not connectors (infrastructure):**

- `_stubs.py` (`BaseConnector`, `Document`), `__init__.py`
- `agent_tools.py` (`ConnectorTool`, `ConnectorsSearchTool`, `connected_connector_tools`)
- `oauth.py`, `google_auth.py`
- `google_mcp.py` (`GoogleMcpSession`, `google_agent_tools`, and `GoogleToolsConnector`, the
  unregistered base class of gdocs, gsheets and gslides)
- `_apple.py` (shared Apple plumbing), `_local_access.py` (the local opt-in)
- `_folder_settings.py` (saved folders of the `filesystem` connectors)
- `html_text.py` (`html_to_text`), `purge.py` (the disconnect purge)
- `pipeline.py`, `chunker.py`, `embeddings.py`, `embedding_store.py`, `store.py`
- `hybrid_search.py`, `retriever.py`, `reindex.py`, `attachment_store.py`
- `sync_engine.py`, `scheduler.py`

Outside the package: `src/alp/agents/tool_catalog.py` (`find_tools`/`call_tool`, used when
an agent's connector and MCP tools exceed `[tools] max_advertised_tools`, default 40).

The UI card `upload` ("Upload / Paste") is not a connector either: it is served by
`src/alp/server/upload_router.py`.

## Summary

Agent tools come from each connector's `agent_tools()` while it is connected; `(w)` marks
`writes=True`. A Google entry is the tool prefix: the tools are read live from that MCP
server's `tools/list`. Every agent with connector tools also gets `connectors_search` (full
text over the KnowledgeStore) when a connected connector syncs.

| connector_id | Display name | Module | auth_type | `source` written | Agent tools (writes marked) | Unit tests |
|---|---|---|---|---|---|---|
| apple_calendar | Apple Calendar | apple_calendar.py | local | apple_calendar | apple_calendar_upcoming, apple_calendar_search, apple_calendar_list_calendars, apple_calendar_create_event (w) | test_apple_calendar.py |
| apple_contacts | Apple Contacts | apple_contacts.py | local | apple_contacts | apple_contacts_search, apple_contacts_get | test_apple_contacts.py |
| apple_health | Apple Health | apple_health.py | local | apple_health | apple_health_summary | test_apple_health.py |
| apple_mail | Apple Mail | apple_mail.py | local | apple_mail | apple_mail_search, apple_mail_read_message, apple_mail_create_draft (w), apple_mail_set_status (w) | test_apple_mail.py |
| apple_music | Apple Music | apple_music.py | local | apple_music | apple_music_search, apple_music_now_playing, apple_music_play (w), apple_music_pause (w) | test_apple_music.py |
| apple_notes | Apple Notes | apple_notes.py | local | apple_notes | apple_notes_search, apple_notes_read, apple_notes_create (w) | test_apple_notes.py |
| apple_reminders | Apple Reminders | apple_reminders.py | local | apple_reminders | apple_reminders_list_lists, apple_reminders_search, apple_reminders_create (w), apple_reminders_update (w), apple_reminders_complete (w) | test_apple_reminders.py |
| dropbox | Dropbox | dropbox.py | oauth | dropbox | dropbox_search, dropbox_list_folder, dropbox_read_file, dropbox_upload_text (w), dropbox_create_folder (w) | test_dropbox.py |
| gcalendar | Google Calendar | gcalendar.py | oauth | gcalendar | `gcalendar_*`, live from tools/list | test_gcalendar.py |
| gchat | Google Chat | gchat.py | oauth | gchat | `gchat_*`, live from tools/list | test_gchat.py |
| gcontacts | Google Contacts | gcontacts.py | oauth | gcontacts | `gpeople_*`, live from tools/list (People MCP) | test_gcontacts.py |
| gdocs | Google Docs | gdocs.py | oauth | none (`syncs = False`) | `gdocs_*`, live from tools/list | test_gdocs_gsheets_gslides.py |
| gdrive | Google Drive | gdrive.py | oauth | gdrive | `gdrive_*`, live from tools/list | test_gdrive.py |
| github_notifications | GitHub Notifications | github_notifications.py | token | github_notifications | github_notifications_list, github_notifications_mark_read (w) | test_github_notifications.py |
| gmail | Gmail | gmail.py | oauth | gmail | `gmail_*`, live from tools/list | test_gmail.py |
| gmail_imap | Gmail (IMAP) | gmail_imap.py | oauth | gmail (`indexed_sources=("gmail",)`) | gmail_imap_list_mailboxes, gmail_imap_search, gmail_imap_read_message, gmail_imap_mark_read (w), gmail_imap_flag (w), gmail_imap_move (w), gmail_imap_archive (w) | test_gmail_imap.py, test_imap.py |
| google_tasks | Google Tasks | google_tasks.py | oauth | google_tasks | `gtasks_*`, live from tools/list | test_google_tasks.py |
| granola | Granola | granola.py | oauth | granola | granola_list_notes, granola_read_note | test_granola.py |
| gsheets | Google Sheets | gsheets.py | oauth | none (`syncs = False`) | `gsheets_*`, live from tools/list | test_gdocs_gsheets_gslides.py |
| gslides | Google Slides | gslides.py | oauth | none (`syncs = False`) | `gslides_*`, live from tools/list | test_gdocs_gsheets_gslides.py |
| hackernews | Hacker News | hackernews.py | local | hackernews | hackernews_stories, hackernews_read_story | test_hackernews.py |
| icloud_drive | iCloud Drive | icloud_drive.py | local | icloud_drive | icloud_drive_list_folder, icloud_drive_search, icloud_drive_read_file, icloud_drive_write_file (w) | test_icloud_drive.py |
| imap | Email (IMAP) | imap.py | oauth | imap (`indexed_sources=("imap",)`) | imap_list_mailboxes, imap_search, imap_read_message, imap_mark_read (w), imap_flag (w), imap_move (w), imap_archive (w) | test_imap.py |
| imessage | iMessage | imessage.py | local | imessage | imessage_search, imessage_read_conversation | test_imessage.py |
| news_rss | News / RSS | news_rss.py | local | news_rss | news_rss_list_feeds, news_rss_latest, news_rss_search | test_news_rss.py |
| notion | Notion | notion.py | oauth | notion | notion_search, notion_read_page, notion_query_database, notion_create_page (w), notion_append_text (w) | test_notion.py |
| obsidian | Obsidian / Markdown | obsidian.py | filesystem | obsidian | obsidian_search_notes, obsidian_list_notes, obsidian_read_note, obsidian_create_note (w), obsidian_append_note (w) | test_obsidian.py, test_live_smoke.py |
| oura | Oura Ring | oura.py | token | oura | oura_daily_summaries | test_oura.py |
| outlook | Outlook / Microsoft 365 | outlook.py | oauth | outlook (`indexed_sources=("outlook",)`) | outlook_search_messages, outlook_list_messages, outlook_read_message, outlook_list_folders, outlook_create_draft (w), outlook_mark_read (w), outlook_move_message (w), outlook_flag_message (w) | test_outlook.py |
| slack | Slack | slack_connector.py | oauth | slack | slack_list_channels, slack_read_channel, slack_read_thread, slack_get_user | test_slack_connector.py |
| spotify | Spotify | spotify.py | oauth | spotify | spotify_recently_played | test_spotify.py |
| strava | Strava | strava.py | oauth | strava | strava_recent_activities, strava_get_activity | test_strava.py |
| weather | Weather | weather.py | token | weather | weather_current, weather_forecast | test_weather.py, tests/tools/test_weather.py |
| whatsapp | WhatsApp | whatsapp.py | filesystem | whatsapp | whatsapp_list_chats, whatsapp_search_messages, whatsapp_read_chat | test_whatsapp.py |

**Python dependencies.** Connector modules import only the standard library, `httpx` and
ALP's own packages (`google_mcp.py` uses `alp.mcp`'s client and transport). `httpx>=0.28.1`
is a core dependency in `pyproject.toml`; the IMAP family, iMessage and the Apple connectors
need only the stdlib. The pipeline's extras are optional:

- `pdfplumber` (`memory-pdf`), for attachment text and the PDFs in iCloud Drive.
- `numpy` (`memory-faiss`, `desktop`, `voice`), for vectors.
- `colbert-ai` and `torch` (`memory-colbert`), for reranking.

**Cross-cutting tests:**

- `test_connector_health.py`, `test_stubs.py`, `test_integration.py`
- `test_agent_tools.py` (the `ConnectorTool` framework), `tests/agents/test_tool_catalog.py`
- `test_local_access.py`, `test_apple_common.py` (`_apple.py`), `apple_fakes.py`
- `imap_fake.py` (the IMAP server double of the IMAP family tests)
- `test_incremental_sync.py`, `test_sync_engine.py`, `test_scheduler.py`
- `test_pipeline.py`, `test_pipeline_attachments.py`, `test_chunker.py`
- `test_store.py`, `test_store_migrations.py`, `test_purge.py`
- `test_oauth_flow.py`, `test_connectors_router_oauth.py`
- `test_google_mcp.py` (the shared Google MCP session and agent toolsets, against an
  `httpx.MockTransport` server), `google_mcp_fake.py` (`FakeGoogleMcp`, used by the Google
  connector tests), `test_html_text.py`
- `tests/server/test_connectors_router.py`, `tests/server/test_connector_test_isolation.py`

**Live tests:**

- `test_live_smoke.py`: `@pytest.mark.live`, Obsidian through the full pipeline on temp files.
- `test_new_connectors_live.py`: `@pytest.mark.cloud`, covering Oura, Strava, Spotify and
  Google Tasks.

Markers are declared in `pyproject.toml`, and `make test` runs
`-m "not live and not cloud and not hub"`.

**Frontend.** The page is `frontend/src/pages/ConnectorsPage.tsx`, route `/connectors`
(`App.tsx`). Its connectors section lists the cards in three groups, Google, Apple and
External (`CONNECTOR_GROUPS` and `connectorSections` in `components/setup/connector-ui.ts`).
Each `SOURCE_CATALOG` entry in `frontend/src/types/connectors.ts` carries its `group`;
`connectorGroup()` folds `gmail` into the `gmail_imap` card and puts a connector the
catalog doesn't know under External.

- Google cards: gmail_imap (with the `gmail` OAuth flow under "Advanced"), gdrive,
  gcalendar, gcontacts, google_tasks, gchat, gdocs, gsheets, gslides. Every card but Gmail is
  built by `googleConnector()` and shares `GOOGLE_OAUTH_STEPS`,
  `GOOGLE_OAUTH_TROUBLESHOOTING` and `GOOGLE_OAUTH_FIELDS`; the Gmail OAuth form
  (`GmailOAuthSetup`) shows the same steps.
- Apple cards: apple_notes, apple_calendar, apple_contacts, imessage, apple_reminders,
  apple_mail, icloud_drive, apple_music (each with steps and a `LocalConnectButton`) and
  apple_health (no steps, so `GenericConnectPanel`).
- External cards: imap, outlook, slack, notion, granola, obsidian, dropbox, whatsapp (a
  folder of chat exports), then the digest sources and upload:
  - github_notifications, oura and weather have steps with a link and a token form (`token`;
    Weather adds `location`, which `connectRequestFromInputs` sends as `config.location`).
  - hackernews has one step and a `LocalConnectButton`.
  - news_rss, spotify and strava have a description but no steps, so the page uses
    `GenericConnectPanel`. It has special forms for `news_rss` (feed URLs) and the OAuth
    flow, and a Connect button for other `local` connectors (the opt-in).
  - The agent's Connectors tab has no generic panel; for those three it points to the
    Connectors page.

Only `GenericConnectPanel` renders `OAuthSetupNotice` (OAuth sources without catalog steps:
spotify, strava). It shows the provider's `oauth_setup.setup_hint`, or, for a provider listed
in `OAUTH_SERVER_FLOW_HINTS` (spotify, whose hint names the CLI callback), that text plus the
`oauth_setup.redirect_uri` the detail endpoint returns for this server. A catalog step with
`redirectUri: true` (Outlook and the Google cards) shows the server's redirect URI for that
card through `useOAuthRedirectUri` (`RedirectUriField`); those cards never render
`OAuthSetupNotice`.

A connected card has an "Agent tools" disclosure (`ConnectorToolsDisclosure`,
`ConnectorToolsPanel`) that loads `tools` from the detail endpoint the first time it opens
and marks each tool "Reads" or "Changes data" from `writes`. A tools-only card (`syncs`
false) shows "Agents can use its tools" instead of a sync status and is never polled for one.

The agent's Connectors tab (`AgentConnectorsTab` in `AgentsPage.tsx`) lists the connectors,
counts each connected connector's tools (`getConnectorTools`), turns the agent's
`connector_tools` config on or off (`setAgentConnectorTools`), and connects through
`connectAgentConnector`, which opens the consent page with `startServerOAuth` when
`/connect` answers `oauth_required`, as the Connectors page does.

Icons come from `connectorIcon()` in `frontend/src/lib/connector-icons.ts`, shared by the
Connectors page and the agent's Connectors tab (`ConnectorIcon` in `AgentsPage.tsx`). It
covers every catalog card (`connector-icons.test.ts` checks this); an unknown connector gets
the `Link2` fallback.

## Shared: Google OAuth provider (`oauth.py`, `google_auth.py`)

- **Provider:** `OAUTH_PROVIDERS["google"]`.
  - `auth_endpoint`: `https://accounts.google.com/o/oauth2/v2/auth`.
  - `token_endpoint`: `https://oauth2.googleapis.com/token`.
  - `extra_auth_params={"access_type": "offline", "prompt": "consent"}`.
  - `setup_url`: `https://console.cloud.google.com/apis/credentials`. `setup_hint` asks for a
    **Web application** client with the redirect URI `http://127.0.0.1:8789/callback` and
    "Use this client for an AI-powered agent" selected, plus the Gmail, Google Drive, Google
    Docs, Google Sheets, Google Slides, Google Calendar, Google Chat and Google People APIs
    and the Gmail, Drive, Docs, Sheets, Slides, Calendar, Chat and Tasks MCP APIs.
- **Scopes:** `GOOGLE_ALL_SCOPES`, requested once for every Google connector (all but the
  first three under `https://www.googleapis.com/auth/`):
  - `openid`, `email`, `profile`
  - Gmail: `gmail.readonly`, `gmail.compose`, `gmail.modify`
  - Drive, Docs, Sheets, Slides: `drive.readonly`, `drive.file`, `documents.readonly`,
    `documents`, `spreadsheets.readonly`, `spreadsheets`, `presentations.readonly`,
    `presentations`
  - Calendar: `calendar.calendarlist.readonly`, `calendar.events.freebusy`,
    `calendar.events.readonly`, `calendar.events`
  - Chat: `chat.spaces.readonly`, `chat.memberships.readonly`, `chat.messages.readonly`,
    `chat.users.readstate`, `chat.users.spacesettings`
  - Tasks: `tasks.readonly`, `tasks`
  - People: `contacts.readonly`, `directory.readonly`
  - Left out on purpose: `gmail.settings.basic` (only Gmail's `create_filter`) and
    `chat.messages.create` (only Chat's `send_message`).
- **Connectors covered (9):** gdrive, gcalendar, gcontacts, gmail, google_tasks, gchat, gdocs,
  gsheets, gslides (`connector_ids`).
- **Credential files (10):** one consent writes the same payload (`access_token`,
  `refresh_token`, `token_type`, `expires_in`, `client_id`, `client_secret`) to `google.json`,
  `gdrive.json`, `gcalendar.json`, `gcontacts.json`, `gmail.json`, `google_tasks.json`,
  `gchat.json`, `gdocs.json`, `gsheets.json` and `gslides.json` under `<cfg>/connectors/`
  (`save_provider_tokens`).
  - Each connector reads only its own file; there is no fallback to `google.json`. So
    disconnecting one deletes its file and it stays disconnected, while `google.json` keeps
    the OAuth client for the next sign-in.
  - Client credentials can also come from `ALP_GOOGLE_CLIENT_ID` and
    `ALP_GOOGLE_CLIENT_SECRET`, following the `ALP_{PROVIDER}_CLIENT_ID/SECRET` pattern.
- **`google_auth.py`:** `google_connected(path)` (an access token is stored),
  `google_auth_url(path)` (consent URL for `GOOGLE_ALL_SCOPES` with the stored `client_id`,
  else the Credentials page), `exchange_google_code(connector_id, code, path)` and
  `refresh_google_token(client_id, client_secret, refresh_token)`, the `refresh_fn` for
  `oauth.refresh_stored_token` and `call_with_token_refresh`. A refused or impossible refresh
  raises `oauth.ReconnectRequiredError`.
- **Flows:** the server flow redirects to `<server>/v1/connectors/oauth/google/callback`, one
  URI for every Google card (the state records which card started it). The CLI flow
  (`run_connector_oauth`) uses `cli_redirect_uri(OAUTH_PROVIDERS["google"])`,
  `http://127.0.0.1:8789/callback`. The connectors' `auth_url()` (`build_google_auth_url`,
  default `oauth._GOOGLE_REDIRECT_URI`) and the exchange of a pasted code
  (`google_auth.exchange_google_code` → `oauth.exchange_code_and_save`) use the same URI, as
  Google's token endpoint requires.

## Shared: Google Workspace MCP servers (`google_mcp.py`)

The Google connectors read and act through Google's remote MCP servers (Streamable HTTP,
stateless, OAuth 2.0 bearer token). Reference:
<https://developers.google.com/workspace/guides/mcp-server-tools> and the per-product MCP
reference pages.

- **Servers** (`GOOGLE_MCP_SERVERS`, `GoogleMcpServer(product, url, mcp_api, product_api,
  tool_prefix, excluded_tools)`):

  | Key | Host | Endpoint | Product API | Tool prefix | Excluded tools |
  |---|---|---|---|---|---|
  | gmail | `gmailmcp.googleapis.com` | `/mcp/v1self` | `gmail.googleapis.com` | `gmail` | `create_filter` |
  | drive | `drivemcp.googleapis.com` | `/mcp/v1self` | `drive.googleapis.com` | `gdrive` | `request_access` |
  | docs | `docsmcp.googleapis.com` | `/mcp/v1self` | `docs.googleapis.com` | `gdocs` | |
  | sheets | `sheetsmcp.googleapis.com` | `/mcp/v1self` | `sheets.googleapis.com` | `gsheets` | |
  | slides | `slidesmcp.googleapis.com` | `/mcp/v1self` | `slides.googleapis.com` | `gslides` | |
  | calendar | `calendarmcp.googleapis.com` | `/mcp/v1self` | `calendar-json.googleapis.com` | `gcalendar` | |
  | chat | `chatmcp.googleapis.com` | `/mcp/v1self` | `chat.googleapis.com` | `gchat` | |
  | tasks | `tasksmcp.googleapis.com` | `/mcp/v1self` | none | `gtasks` | |
  | people | `people.googleapis.com` | `/mcp/v1` | `people.googleapis.com` | `gpeople` | |

  - `create_filter` needs `gmail.settings.basic`, which ALP does not request, and a filter can
    forward mail. `request_access` emails the file's owner on the user's behalf.
  - `/mcp/v1` is the same server with every tool, approvals arriving as MCP form
    elicitation; `/mcp/v1self` has the tools that need no interactive approval. ALP's MCP
    client offers no elicitation and syncs run unattended, so it uses `v1self`. People has
    only `/mcp/v1`, and none of its tools asks for approval.
- **Who uses which server:** sync and agent tools for gmail, gdrive, gcalendar, google_tasks
  (`tasks`) and gchat; agent tools only for gdocs, gsheets, gslides and gcontacts (`people`;
  the Contacts sync uses REST).
- **Prerequisites (user setup):** the product API and its MCP API enabled in the OAuth
  client's project (`gcloud services enable drivemcp.googleapis.com`), and the OAuth client
  marked "Use this client for an AI-powered agent". Without the mark the servers answer 401
  `invalid_token` even with a fresh token.
- **`GoogleMcpSession(server, *, credentials_path, display_name, http_transport=None,
  sleep=time.sleep)`:** a context manager; connects lazily (`MCPClient` +
  `StreamableHTTPTransport(token=..., max_message_bytes=32 MiB)`; 10 s connect, 30 s
  handshake, 120 s per call).
  - `call(tool, arguments, *, read_only=True)` returns `tool_payload()`: `structuredContent`
    when it is an object, else the JSON text content, `{}` when empty; `isError` raises
    `GoogleMcpToolError(product, tool, detail)` with a printable excerpt of at most 300
    characters. `call_result()` returns the MCP result unchanged (the agent tools use it);
    `list_tools()` runs `tools/list`.
  - `MCPAuthError("auth_rejected")` (401): renews the token once
    (`refresh_stored_token(..., refresh_fn=refresh_google_token, rejected_token=...)`),
    reconnects and retries; a second 401 raises `ReconnectRequiredError` naming the AI-agent
    option.
  - `forbidden` (403): `SetupRequiredError` naming the product API and MCP API to enable.
  - `MCPTransportError("rate_limited")` (429): read-only calls retry up to 5 times with
    exponential backoff and jitter (at most 60 s); writes never retry. Then `RuntimeError`
    "<product> is rate limiting ALP (HTTP 429)…".
  - Any other `MCPError`: `GoogleMcpToolError`.
- **Agent toolsets (`google_agent_tools(server_key, *, credentials_path, connector_id,
  connector_name, session_factory)`):**
  - The `tools/list` answer is cached per server and credentials file for 300 s
    (`_TOOLS_TTL`), one listing per key at a time. A failed listing is logged and answered
    with the last good list (empty when there is none), and the server is not asked again
    for 60 s (`_TOOLS_RETRY_AFTER`). `clear_agent_tool_cache()` forgets every list.
  - Names are `<tool_prefix>_<tool>` in `[a-z0-9_]`, at most 64 characters. Dropped: the
    server's `excluded_tools`, and any tool whose name has a `send`, `reply`, `forward` or
    `share` part (`_MESSAGES_OTHERS_RE`).
  - `writes` comes from the tool's `readOnlyHint` annotation; without one, only names
    starting with `get_`, `list_`, `search_`, `read_`, `query_`, `find_`, `lookup_` or
    `download_` count as reads. A write call is never retried after a 429.
  - A call drops `null` arguments, opens a session through the connector's factory and
    returns `structuredContent`, else the text (parsed as JSON when it is), naming any
    non-text content. `isError` becomes a `ConnectorToolError` with Google's message (up to
    800 characters). Each tool gets 180 s.
- **`GoogleToolsConnector`:** the base of gdocs, gsheets and gslides: `auth_type="oauth"`,
  `syncs=False`, a `mcp_server` key, a `default_credentials_path` and the `_mcp_session()`
  factory. `is_connected()` is `google_connected()`; `sync()` yields nothing;
  `agent_tools()` is that server's toolset.
- **Import cycle:** `alp.mcp` is imported inside the functions that use it (`MCPClient` only
  under `TYPE_CHECKING`): importing `alp.mcp` loads `alp.tools`, whose built-in tools load
  every connector, this module included.
- **Tests:** connector modules expose a factory (`_gmail_mcp`, `_drive_mcp`,
  `_calendar_mcp`, `_tasks_mcp`, `_chat_mcp`, `_people_mcp`, `_docs_mcp`, `_sheets_mcp`,
  `_slides_mcp`) that tests replace with `FakeGoogleMcp`. Payload shapes follow each tool's
  `outputSchema` from `tools/list`.

## Shared: local opt-in (`_local_access.py`) and Apple plumbing (`_apple.py`)

- **Opt-in.** A `local` connector other than news_rss is connected only after the user
  connects it: `POST /v1/connectors/{id}/connect` (the router's `local` branch) and
  `alp connect <id>` (the CLI's local branch) call `_local_access.connect_local(id,
  connector)`. It writes `<cfg>/connectors/<id>.json` = `{"enabled": true}` (mode 0600),
  then calls `local_setup_problem()` and, if that finds nothing, `is_connected()`. On a
  problem it deletes the file again and raises `LocalAccessError` (a `ValueError`; the
  router answers 400 with the message). `alp deep-research-setup` calls it too.
  `is_connected()` checks `_local_access.granted(id)` first; `disconnect()` calls
  `_local_access.revoke(id)`. news_rss has no opt-in: its saved feed list is one.
- **`BaseConnector.local_setup_problem()`** returns what keeps ALP from reading the source,
  without a network call (Full Disk Access, an app that is not installed, no database, not a
  Mac), or `None`. The default (Hacker News) finds nothing.
- **`_apple.py`:**
  - `run_jxa(script, payload, *, app, timeout)` runs a static JXA script through
    `/usr/bin/osascript -l JavaScript` with the payload as one JSON `argv[0]`, so values
    never become script source. osascript errors map to messages by number (-1743 Automation
    refused, -1712 timeout, -600 not running, -1728 no such object); a script reports its own
    message with `throw new Error("ALP:...")`. Timeouts: `TOOL_TIMEOUT` 45 s,
    `SYNC_TIMEOUT` 300 s.
  - `open_readonly(path, *, app)` opens a SQLite store with `?mode=ro`; a missing file or a
    refused open raises `AppleError` with the Full Disk Access message.
  - `present`, `app_installed`, `app_problem` (not a Mac, app missing) and `store_problem`
    (opens and closes the store) back `is_connected()` and `local_setup_problem()`.
    `app_problem` cannot check the Automation permission: macOS asks for it the first time
    ALP controls the app.
  - `connector_tool(...)` builds a `ConnectorTool` whose handler turns `AppleError` and
    `sqlite3.Error` into `ConnectorToolError`.

## Per-connector entries

### gmail

- **Code:** `gmail.py`, `GmailConnector`. Auth via the shared Google provider; credentials in
  `<cfg>/connectors/gmail.json` only.
- **Server:** Gmail MCP (`gmailmcp.googleapis.com/mcp/v1self`) through `_gmail_mcp`.
- **Sync:** `sync(*, since=None, cursor=None, unread_only=False)`.
  - `search_threads` (`pageSize` 50, `view` `THREAD_VIEW_IDS_ONLY`, `query`, `pageToken`),
    then `get_thread` (`messageFormat` `PLAIN_TEXT`) per thread. A message without plain text
    is read again with `get_message` (`FULL_CONTENT`) and its HTML goes through
    `html_text.html_to_text`.
  - `since` becomes `after:<UTC date of since − 1 day>` (Gmail's `after:` takes a date);
    messages that arrived (`internalDate`) before `since` are dropped. The document keeps the
    message's own `date`. `unread_only` adds `is:unread` and drops read messages
    (`digest_collect` uses it).
  - Messages labelled `SPAM` or `TRASH` are skipped.
  - `cursor` is the `pageToken`; the next token is reported after the page's documents.
  - `doc_id` is `gmail:<message id>`, with `source_id`, `thread_id`, `participants`
    (lowercase from, to, cc), `author` "Name <address>" from `addressDisplayNames`, a
    `channel` derived from the labels and `url` = `viewUrl`.
- **Writes (outside agent tools):** `delete_message` (`trash_message`) and `archive_message`
  (`unlabel_message` with `INBOX`), both `read_only=False`, called by
  `src/alp/tools/proactive_tools.py`. They accept an id or `gmail:<id>`.
- **Agent tools:** `gmail_*` from the server, without `create_filter`; `/mcp/v1self` has no
  tool that sends, replies to or forwards mail.
- **Auth:** `handle_callback(code)` exchanges the code with `exchange_code_and_save`.
- **Docs and UI:** "Gmail" and "Google sign-in" in `channels-and-connectors.md`. In the UI it
  is the "Advanced: Connect with Google OAuth" form on the `gmail_imap` card.

### gmail_imap

- **Code:** `gmail_imap.py`, `GmailIMAPConnector` (base class for `imap`).
- **Credentials:** email and app password through `connect_with_credentials`, which logs in
  before saving. Stored in `<cfg>/connectors/gmail_imap.json` with the keys `email`,
  `password`, `imap_host`, `imap_port`, `imap_security` and `validated`. The app password is
  stored in plain JSON with mode 0600.
- **Endpoint:** `imap.gmail.com`, TLS, stdlib `imaplib` with a 30 s timeout; the sync selects
  INBOX read-only.
- **Sync:**
  - Without `since` it runs `UID SEARCH ALL`. With `since` it runs `UID SEARCH SINCE <date of
    since − 1 day>` (IMAP compares dates only), then `UID FETCH (INTERNALDATE)` in chunks of
    500 and keeps the messages that arrived at or after `since` (one without an arrival time
    is kept). `cursor` is ignored. Messages are fetched newest first with `RFC822`.
  - `max_messages` is unlimited by default. It stops if `UIDVALIDITY` changes during a
    reconnect.
  - `doc_id` is `<source>:<Message-ID>` (else `<source>:<uidvalidity>:<uid>`) with
    `source=_document_source()` (`gmail` here, so it shares the source with `gmail`);
    `channel="INBOX"`, `url` = the Gmail inbox, metadata `message_id`, `imap_uid`,
    `imap_uidvalidity`. Unchanged mail is skipped by the pipeline's hash check.
  - Failures raise instead of ending the generator early, so SyncEngine records an error:
    `_open_imap_for_sync` turns a refused login (`IMAP4.error`, but not `IMAP4.abort`) into
    `ReconnectRequiredError` and clears the instance's `validated` flag. Network and DNS
    errors propagate and keep the sign-in. A failed `UID SEARCH`, a refused `UID FETCH` (NO or
    BAD, often a quota), five failed reconnects or a refused reconnect also raise. Only an OK
    answer without a message (deleted since the search) is skipped.
  - A malformed message never fails the sync: broken encoded words stay as written, an unusable
    charset is read as UTF-8, an unusable date becomes now, and a message nested deeper than
    Python recurses is skipped with a warning.
- **Agent tools:** list mailboxes, search, read (reading leaves a message unread); the writes
  mark read or unread, flag, move and archive, at most 100 UIDs per call, with an optional
  `uidvalidity` check. Archive moves to the mailbox with the special-use attribute `\All`
  (Gmail's All Mail). No tool sends mail.
- **Docs and UI:** the "Gmail" setup in `channels-and-connectors.md`, and the default flow of
  the Gmail card.

### imap

- **Code:** `imap.py`, `IMAPConnector(GmailIMAPConnector)`; credentials in
  `<cfg>/connectors/imap.json`.
- **Host:** guessed by `resolve_imap_host` from the `_PROVIDER_HOSTS` table, else
  `imap.<domain>`. The user can supply `host`, `port` and `security` (`tls` or `starttls`).
  - Outlook.com consumer domains (`_is_microsoft_mail_domain`: `outlook`, `hotmail`, `live`
    or `msn` followed by `com`, a two-letter country code, or `co.`/`com.` and one) get no
    host, and Microsoft's own IMAP hosts (`outlook.office365.com`, `imap-mail.outlook.com`)
    are refused: `connect_with_credentials` raises `ValueError` pointing to the Outlook
    connector before any network call. A Microsoft 365 custom domain can't be recognised
    and falls back to `imap.<domain>`.
  - `validate_imap_endpoint` resolves the host once, rejects non-public addresses and pins the
    connection to the resolved IP (`_PinnedIMAP4`, `_PinnedIMAP4SSL`).
- **Sync:** the parent's sync with `source="imap"` (`indexed_sources=("imap",)`),
  `doc_id` `imap:<Message-ID>` and `url=""`.
- **Agent tools:** the parent's, prefixed `imap_`; archive moves to the mailbox marked
  `\Archive`.
- **Docs:** "Email (IMAP)".

### outlook

- **Code:** `outlook.py`, `OutlookConnector(BaseConnector)`; credentials in
  `<cfg>/connectors/outlook.json` (`access_token`, `refresh_token`, `client_id`,
  `client_secret`). Constructor: `OutlookConnector(*, credentials_path="")`.
- **Provider:** `OAUTH_PROVIDERS["microsoft"]` (Microsoft identity platform v2.0):
  - `https://login.microsoftonline.com/common/oauth2/v2.0/authorize` and `/token`.
    `common` takes work or school and personal Microsoft accounts, so the app registration
    must allow "any organizational directory and personal Microsoft accounts".
  - Scopes `MICROSOFT_MAIL_SCOPES`: `offline_access` (without it there is no refresh token)
    and `https://graph.microsoft.com/Mail.ReadWrite` (delegated: read and change mail, never
    send). A token granted before a scope change keeps its old grant.
  - `extra_auth_params={"response_mode": "query", "prompt": "select_account"}`,
    `token_auth="body"` (client secret in the form body; the app is a confidential Web app).
  - `callback_host="localhost"`: the CLI redirect is `http://localhost:8789/callback`.
    Microsoft allows plain `http` only for localhost, and its portal refuses
    `http://127.0.0.1` (add it to `replyUrlsWithType` in the manifest instead), which the
    desktop app's server callback uses. The card's step with `redirectUri: true` shows the
    server's exact callback.
  - Client credentials can also come from `ALP_MICROSOFT_CLIENT_ID` / `_SECRET`.
  - `pkce=True` (RFC 7636, `S256`; Microsoft recommends PKCE for confidential clients too).
    `run_connector_oauth` keeps the verifier in memory; `oauth/start` keeps it in the
    router's `_OAuthFlow` under the single-use `state`, and the callback passes it to
    `_exchange_token(..., code_verifier=)`. Refresh requests take no PKCE parameter.
- **Endpoint:** `https://graph.microsoft.com/v1.0/me/mailFolders/inbox/messages/delta`, with
  `$select=id,internetMessageId,conversationId,subject,from,toRecipients,ccRecipients,receivedDateTime,body,webLink`,
  `$orderby=receivedDateTime desc` and headers `Prefer: outlook.body-content-type="text"`
  and `Prefer: odata.maxpagesize=50`. API version `v1.0`, in the path.
- **Sync:**
  - A round follows `@odata.nextLink` until `@odata.deltaLink`. The connector reports the
    next link after each page's documents and the delta link at the end; SyncEngine keeps
    the delta link as the change cursor, so later syncs fetch only changes. A cursor
    replaces `since`.
  - Without a cursor, `since` adds `$filter=receivedDateTime ge <UTC>` (Graph returns at most
    5,000 messages for a filtered delta query); `digest_collect` relies on this.
  - `410 Gone` or a 4xx with `syncStateNotFound` on a stored link starts a new round.
  - Links are followed only on `https://graph.microsoft.com/v1.0/` (a stored cursor
    elsewhere is ignored; a returned link elsewhere, or a repeated next link, raises).
  - `@removed` entries and entries without `body` are skipped; HTML bodies go through
    `html_text.html_to_text`.
  - `doc_id` is `outlook:<internetMessageId>` (the Graph `id` when missing), `source_id` the
    same, `thread_id` = `conversationId`, `url` = `webLink`, `channel="inbox"`,
    `metadata={"graph_id": ...}`; participants from `from`, `toRecipients`, `ccRecipients`.
- **Agent tools:** search (`GET /me/messages` with `$search`), list a well-known folder
  (`inbox`, `sentitems`, `drafts`, `archive`, `deleteditems`, `junkemail`), read a message,
  list folders; the writes create a draft (`POST /me/messages`, or `createReply`/
  `createReplyAll` with a comment), mark read, move (`/move` to `archive`, `deleteditems`,
  `inbox`, `junkemail` or a folder id) and flag. None sends or forwards mail.
- **Auth:** `_get` uses `call_with_token_refresh` with `_graph_refresh_token` (sends `scope`;
  Microsoft rotates the refresh token). A refused refresh raises `ReconnectRequiredError`.
  No stateless path can keep a PKCE verifier, so `auth_url()` raises `NotImplementedError`
  (the detail endpoint reports `auth_url: null`) and `handle_callback(code)` raises
  `ValueError` (`/connect` with a bare code answers 400); both name `oauth.pkce_sign_in_hint`'s
  two sign-ins. `exchange_code_and_save` refuses any `pkce` provider the same way.
- **Also used by:** `alp deep-research-setup` (detected when a token is stored; it points to
  `alp connect outlook` instead of prompting).
- **Docs:** "Outlook / Microsoft 365".

### gdrive

- **Code:** `gdrive.py`; Google provider; `<cfg>/connectors/gdrive.json`.
  `handle_callback(code)` exchanges a CLI-redirect code through
  `google_auth.exchange_google_code`, as `gmail` does; it refuses a client pair.
- **Server:** Drive MCP (`drivemcp.googleapis.com/mcp/v1self`) through `_drive_mcp`.
- **Sync:**
  - `search_files` with the Drive query `trashed = false and mimeType !=
    'application/vnd.google-apps.folder'`, plus `and modifiedTime > '<since UTC>'` when
    `since` is set; `pageSize` 100, `orderBy` `modifiedTime desc`, `excludeContentSnippets`,
    `includeRichMetadata`, `pageToken`.
  - `read_file_content` per file whose type is in `_READABLE_TYPES` (Google Docs, Sheets,
    Slides, PDF, Office, OpenDocument, RTF, JSON, ...) or starts with `text/` or `video/`.
    An unreadable type, `textFormattingNotSupported` or empty text gives the metadata text
    `Title / Type / Owner`. A `GoogleMcpToolError` for one file skips it (logged), so the
    stored text stays.
  - `cursor` is the `pageToken`, reported after each page. `doc_id` is `gdrive:<id>`, with
    `doc_type=document`, `url` = `viewUrl`, `author` = owner name or address, metadata
    `file_id`, `mime_type`, `owner`, `modified_time`.
- **Agent tools:** `gdrive_*` from the server, without `request_access`.
- **Docs:** "Google Drive" and "Google sign-in".

### gcalendar

- **Code:** `gcalendar.py`; Google provider; `<cfg>/connectors/gcalendar.json`.
  `handle_callback(code)` exchanges a CLI-redirect code through
  `google_auth.exchange_google_code`; it refuses a client pair.
- **Server:** Calendar MCP (`calendarmcp.googleapis.com/mcp/v1self`) through `_calendar_mcp`.
  - `list_calendars` (paged, `pageSize` 250).
  - `list_events` per calendar: `startTime` = `since` (default now − 1 day) and `endTime` =
    now + 365 days, both UTC without offset and `timeZone` `UTC`; `pageSize` 250. Recurring
    events come expanded; `cancelled` ones are skipped.
  - `respond_to_event` (`eventId`, `calendarId`, `responseStatus`) for accept and decline.
- **Sync:** `doc_id` is `gcalendar:<eventId>`, with `doc_type=event` (one chunk each),
  `timestamp` = start (an offset-less `dateTime` read in the event's `timeZone`, an all-day
  `date` at midnight UTC), metadata `calendar_id`, `event_id`, `response_status` (the `self`
  attendee's). A `GoogleMcpToolError` for one calendar skips it; the sync raises only when
  every calendar fails. `cursor` is ignored and none is reported: page tokens are per
  calendar.
- **Writes (outside agent tools):** `accept_event`, `decline_event` (used by
  `proactive_tools`), `read_only=False`; they need `calendar.events`.
- **Agent tools:** `gcalendar_*` from the server.
- **Docs:** "Google Calendar" and "Google sign-in".

### gcontacts

- **Code:** `gcontacts.py`; Google provider; `<cfg>/connectors/gcontacts.json`.
  `handle_callback(code)` exchanges a CLI-redirect code through
  `google_auth.exchange_google_code`; it refuses a client pair.
- **Sync endpoint:** REST, not MCP (People's `search_contacts` needs a query and returns at
  most 30 matches): `https://people.googleapis.com/v1/people/me/connections`, with
  `personFields=names,emailAddresses,phoneNumbers,organizations` and `pageSize=100`, through
  `call_with_token_refresh(..., refresh_fn=refresh_google_token)`.
- **Sync:** `since` is ignored, so every sync is a full listing; `cursor` is the
  `nextPageToken`, reported after each page. `doc_id` is `gcontacts:<resourceName>`, with
  `doc_type=contact` and `source_id` = `resourceName`. No stored token raises
  `ReconnectRequiredError`.
- **Agent tools:** the People MCP server's (`people.googleapis.com/mcp/v1`, through
  `_people_mcp`), prefixed `gpeople_`. The module docstring names `get_user_profile`,
  `search_contacts` and `search_directory_people` (the directory needs a Workspace account).
- **Docs:** "Google Contacts" and "Google sign-in".

### google_tasks

- **Code:** `google_tasks.py`; Google provider; `<cfg>/connectors/google_tasks.json`.
  `handle_callback(code)` exchanges a CLI-redirect code through
  `google_auth.exchange_google_code`; it refuses a client pair.
- **Server:** Tasks MCP (`tasksmcp.googleapis.com/mcp/v1self`) through `_tasks_mcp`:
  `list_task_lists` (`pageSize` 100, for list titles) and `list_tasks` (`filter.state`
  `ALL`, `pageSize` 100, `pageToken`). The server has no "updated since" filter, so tasks
  whose `lastModified` is before `since` are dropped client-side.
- **Sync:** `doc_id` is `google_tasks:<id>` (MCP task ids differ from the REST API's), with
  `doc_type=task`, `url` = `link`, metadata `task_list`, `task_list_id`, `status`
  (`completed`/`needsAction`), `due`, `deadline_date`, `scheduled_date`. Deleted tasks are
  skipped. `cursor` is the `pageToken`, reported after each page.
- **Agent tools:** `gtasks_*` from the server (the prefix is not the connector id).
- **Docs:** "Google Tasks" and "Google sign-in" in `channels-and-connectors.md`;
  `morning-digest.md`.
- **UI:** a catalog card with the shared Google steps.
- **Live test:** `test_new_connectors_live.py::TestGoogleTasksLive`.

### gchat

- **Code:** `gchat.py`, `GChatConnector`; Google provider; `<cfg>/connectors/gchat.json`.
  `handle_callback(code)` exchanges a CLI-redirect code through
  `google_auth.exchange_google_code`.
- **Server:** Chat MCP (`chatmcp.googleapis.com/mcp/v1self`) through `_chat_mcp`.
  - `search_conversations` (`pageSize` 1000, at most 10 pages) names the spaces, group chats
    and direct messages, best effort: a `GoogleMcpToolError` only leaves the names out.
  - `search_messages` (`searchParameters.startTime`, `pageSize` 100, `pageToken`).
- **Sync:**
  - `since` becomes `startTime` (RFC 3339 UTC). A first sync uses the fixed
    `_FIRST_SYNC_START` `2000-01-01T00:00:00Z`, so the query, and its page tokens, stay the
    same between runs. Messages older than `since` are dropped.
  - `cursor` is the `pageToken`, reported after each page; a repeated token raises.
  - Messages without `plaintextBody` (an attachment only) are skipped.
  - `doc_id` is `gchat:spaces/<space>/messages/<message>`, with `doc_type=message`,
    `thread_id` = `threadId`, `channel` = the conversation's display name ("Direct message"
    or the conversation id without one), `author` "Name <email>", `participants` the
    lowercase email, `url=None` (Google documents no stable link to one message), metadata
    `message_id`, `conversation_id`, `conversation_type`, `sender_id`, `sender_type`,
    `threaded_reply`, `attachments` (file names).
- **Agent tools:** `gchat_*` from the server; `/mcp/v1self` has no tool that sends a message,
  and `chat.messages.create` is not requested.
- **Docs:** "Google Chat". **UI:** a Google card.

### gdocs, gsheets, gslides (tools only)

- **Code:** `gdocs.py` (`GDocsConnector`, server `docs`, `_docs_mcp`), `gsheets.py`
  (`GSheetsConnector`, `sheets`, `_sheets_mcp`) and `gslides.py` (`GSlidesConnector`,
  `slides`, `_slides_mcp`), each a `GoogleToolsConnector`. Google provider; credentials in
  `<cfg>/connectors/gdocs.json`, `gsheets.json` and `gslides.json`.
- **Sync:** none (`syncs = False`): Google Drive already indexes the text of their files.
  The router starts no sync on connect, and `POST /{id}/sync` answers 400.
- **Agent tools:** `gdocs_*`, `gsheets_*` and `gslides_*`, live from `tools/list`. The module
  docstrings name what Google served when they were written (Docs `read_doc`, `update_doc`;
  Sheets `get_spreadsheet`, `get_values`, `update_values`, `append_values` and more; Slides
  `read_presentation`, `read_slide_page`, `read_slide_page_thumbnail`,
  `update_presentation`); the live list wins.
- **Docs:** "Google Docs, Sheets and Slides". **UI:** Google cards without a unit label.

### notion

- **Code:** `notion.py`. `handle_callback` checks a pasted internal-integration secret with
  `_notion_api_check_token` (`GET /users/me`: 401 `unauthorized`, 403 `restricted_resource`
  without a content capability) and only then saves `{"token": ...}` in
  `<cfg>/connectors/notion.json`; a refusal raises `NotionTokenError`. There is no OAuth
  provider; `auth_url()` returns `https://www.notion.so/my-integrations`.
- **API:** base `https://api.notion.com/v1`. **`Notion-Version: 2022-06-28`** is pinned in
  `_NOTION_VERSION`. Every call goes through `_notion_request` (30 s timeout): a 429 is
  retried twice after `Retry-After` (1 to 30 s); the last one and other errors raise
  `httpx.HTTPStatusError`. During sync `_call` turns a 401 into `ReconnectRequiredError`.
- **Endpoints:**
  - `GET /users/me` (connect-time check only)
  - `POST /search` (`page_size` 100, no filter, so databases are listed too)
  - `POST /databases/{id}/query`
  - `GET /blocks/{id}/children` (`page_size` 100)
  - Agent tools also: `GET /pages/{id}`, `POST /pages`, `PATCH /blocks/{id}/children` (at
    most 100 blocks a request; writes need the integration's Insert content capability)
- **Sync:**
  - It paginates `/search` with `start_cursor` and reports `next_cursor` as the cursor.
  - A page's blocks follow `next_cursor` until `has_more` is false; an invalid or repeated
    cursor raises. Only the page's own blocks are read: nested children are not fetched.
  - `since` skips *pages* edited before it. Database rows are always re-queried (guarded
    against repeated cursors), and the newest row edit becomes the database's timestamp.
  - `doc_id` is `notion:<id>`.
- **Docs:** "Notion". The docs page states the pinned version and links Notion's 2025-09-03
  upgrade guide (databases with several data sources are not supported).

### slack

- **Code:** `slack_connector.py`. It needs a **user** token (`xoxp-`); `_validate_user_token`
  rejects `xoxb-`. `handle_callback` checks the token with `auth.test` before saving
  `{"token": ...}` to `<cfg>/connectors/slack.json`.
- **Auth URL:** there is no `OAuthProvider`; `auth_url()` returns `https://api.slack.com/apps`,
  where the user installs their own app and copies its User OAuth Token.
- **Endpoints:** `https://slack.com/api/` methods `conversations.list`
  (`types=public_channel,private_channel,mpim,im`, `exclude_archived=true`),
  `conversations.history`, `users.list` and `auth.test`; the agent tools also call
  `conversations.replies` and `users.info`.
  - `_slack_api_with_retry`: up to 3 retries, honoring `Retry-After` on 429 (at most 30 s)
    and retrying an `ok: false` `ratelimited` answer after 5 s.
  - `_slack_ok`: `invalid_auth`, `not_authed`, `token_revoked`, `token_expired` and
    `account_inactive` raise `ReconnectRequiredError`; other errors raise `SlackAPIError`.
  - API version not pinned in code.
- **Scopes:** `_SLACK_USER_SCOPES` = channels:read, channels:history, groups:read,
  groups:history, im:read, im:history, mpim:read, mpim:history, users:read.
- **Sync:**
  - `since` becomes `conversations.history`'s `oldest`; `cursor` is ignored (every run lists
    every conversation). A first sync reads the full history.
  - Only `conversations.history` is read, so thread replies are not synced.
  - A conversation answering `channel_not_found` or `not_in_channel` is skipped. One that
    needs a missing scope is skipped too, and the run raises once every other conversation
    has been yielded.
  - `doc_id` is `slack:<team_domain>:<channel>:<ts>`, with `thread_id=thread_ts`,
    `channel` and a workspace permalink.
- **Agent tools:** read only (the token has no write or search scope).
- **Docs:** "Slack" under External connectors.

### granola

- **Code:** `granola.py`. API key saved as `{"token": ...}` in
  `<cfg>/connectors/granola.json`. `handle_callback` verifies it first with
  `GET /v1/notes?limit=1` and raises `GranolaKeyError` if it fails.
- **Endpoints:** base `https://public-api.granola.ai`, using `GET /v1/notes`
  (`page_size=30`, `cursor`, `created_after`) and `GET /v1/notes/{id}`, with a Bearer header.
  API version: v1, in the path.
- **Sync:** `since` becomes `created_after`, so a note edited after its first sync is not
  fetched again. A missing key or a 401 raises `ReconnectRequiredError`; a page that says
  there is more without a new cursor raises `ValueError`. `doc_id` is `granola:<id>`, with
  `thread_id` and `channel` set.
- **Agent tools:** read only (the connector uses no Granola write endpoint).
- **Docs:** "Granola".

### dropbox

- **Code:** `dropbox.py`. `handle_callback` checks a pasted "generated access token" with
  `_dropbox_api_check_token` (`POST /2/users/get_current_account`, no body, scope
  `account_info.read`; a 401 carries an `auth_apiv2.AuthError` tag such as
  `expired_access_token` or `missing_scope`) and only then saves `{"token": ...}` in
  `<cfg>/connectors/dropbox.json`; a refusal raises `DropboxTokenError`, whose message never
  includes the response body. There is no `OAuthProvider` and no refresh: `_call` turns a 401
  during sync into `ReconnectRequiredError`.
- **Auth URL:** `auth_url()` returns the App Console, `https://www.dropbox.com/developers/apps`.
  The app needs `_DROPBOX_SCOPES`: `files.metadata.read`, `files.content.read` and
  `files.content.write` (the write tools only; a token without it still syncs, and the tool
  reports `missing_scope`).
- **Endpoints:** `https://api.dropboxapi.com/2/files/list_folder` (`recursive=true`) and
  `/files/list_folder/continue`; `https://content.dropboxapi.com/2/files/download` (streamed,
  60 s). Agent tools also: `files/search_v2`, `files/upload` (mode `add` with `autorename`,
  or `overwrite` when asked), `files/create_folder_v2`. API version: 2, in the path.
- **Sync:**
  - `since` is ignored. The first sync is a full recursive listing; its final list cursor is
    reported in `sync_status()` and saved by SyncEngine, so later syncs call
    `/files/list_folder/continue` and get only changes. Deleted entries are skipped, not
    purged from the store.
  - Mid-listing it reports no cursor (SyncEngine's `reset_sync_cursor()` clears the last
    run's before each run), so a listing that fails restarts from the beginning, or from
    the cursor the run started with.
  - Only files whose extension is in `_TEXT_EXTENSIONS` and whose size is at most 2 MiB
    (`_MAX_SYNC_TEXT_BYTES`) are downloaded; others are indexed as `[File: <name>]`. A
    download that returns 409 is indexed as `[File: <name>]` too; any other HTTP error (429,
    5xx, 403), a transport error or a 401 fails the sync, so a placeholder never replaces
    indexed text.
  - `doc_id` is `dropbox:<path_lower>`.
- **Agent tools:** no tool deletes, moves or shares a file; uploads take at most 1 MiB of text.
- **Docs:** "Dropbox".

### spotify

- **Code:** `spotify.py`. Provider `OAUTH_PROVIDERS["spotify"]`:
  - `https://accounts.spotify.com/authorize` and `https://accounts.spotify.com/api/token`.
  - `token_auth="basic"`, CLI callback port 8888.
  - Scope: `user-read-recently-played`.
  - Credentials in `<cfg>/connectors/spotify.json`.
- **Endpoint:** `https://api.spotify.com/v1/me/player/recently-played` (`limit=50`,
  `after=<ms>`, defaulting to now − 1 day).
- **Sync:** `doc_id` is `spotify-<track>-<played_at>`; a removed track (null) is skipped, and
  `played_at` is parsed as aware UTC.
- **Auth:** `_api_get` uses `call_with_token_refresh` with `_spotify_refresh_token`; a
  refused refresh raises `ReconnectRequiredError`.
- **Agent tools:** `spotify_recently_played` only; the scope allows nothing else.
- **Docs:** `morning-digest.md`.
- **Live test:** `TestSpotifyLive`.

### strava

- **Code:** `strava.py`. Provider `OAUTH_PROVIDERS["strava"]`:
  - `https://www.strava.com/oauth/authorize` and `https://www.strava.com/oauth/token`.
  - Scope: `activity:read_all` (no writes).
  - Credentials in `<cfg>/connectors/strava.json`.
- **Endpoint:** `https://www.strava.com/api/v3/athlete/activities` (`after=<epoch>`,
  defaulting to now − 7 days, `per_page=200`, `page=1..`; stops at a short page or after
  `_MAX_PAGES`, 500).
- **Sync:** `doc_id` is `strava-<id>`, `url` the activity page. The timestamp is
  `start_date` (UTC): `start_date_local` carries a `Z` but is the athlete's wall-clock time.
- **Auth:** `_api_get` uses `call_with_token_refresh` with `_strava_refresh_token`.
- **Docs:** `morning-digest.md`.
- **Live test:** `TestStravaLive`.

### github_notifications

- **Code:** `github_notifications.py`. A classic personal access token (`notifications` or
  `repo` scope) goes through `set_token`, which checks it with one API call and then writes
  `{"token": ...}` to `<cfg>/connectors/github.json`.
- **Endpoint:** `https://api.github.com/notifications`, with
  `Accept: application/vnd.github+json` and **`X-GitHub-Api-Version: 2022-11-28`**
  (`_GITHUB_API_VERSION`). Agent tools also call `PATCH /notifications/threads/{id}`.
- **Sync:** pages of 50 (`per_page`, `page=1..`), at most 20 pages (`_MAX_PAGES`), stopping
  at a short page; `since=<UTC>Z` when set. A missing token or a 401 raises
  `ReconnectRequiredError`. `doc_id` is `github-notification-<id>`, `url` the issue, pull
  request or commit page, else the repository's.
- **Docs:** `morning-digest.md`.

### oura

- **Code:** `oura.py`. A personal access token goes through `set_token`, which validates it
  with `personal_info` and writes `{"token": ...}` to `<cfg>/connectors/oura.json`.
- **Endpoints:** `https://api.ouraring.com/v2/usercollection/{sleep,daily_readiness,daily_activity,personal_info}`,
  with `start_date` (`since` as a local date, default today − 7 days) and `end_date` (the day
  after today, so today is included).
- **Sync:** follows `next_token` (at most 50 pages per type). A 401 raises
  `ReconnectRequiredError`; 403, 429 and 5xx propagate. `doc_id` is `oura-<type>-<day>`; a
  day with several sleep periods keeps that id for the longest and adds `-<period id>` for
  the others. The content is the raw JSON item.
- **Docs:** `morning-digest.md`.
- **Live test:** `TestOuraLive`.

### weather

- **Code:** `weather.py`. `configure(api_key, location)` validates with a live request, then
  writes `{"api_key", "location"}` to `<cfg>/connectors/weather.json`.
- **Endpoints:** OpenWeather `https://api.openweathermap.org/data/2.5/weather` and
  `/data/2.5/forecast` (`q`, `appid`, `units`, `lang`, `cnt`); the sync asks for
  `units=imperial` and `lang=en`.
  - The API version, 2.5, is in the path.
  - `_WeatherRequestLogFilter` redacts `appid` from httpx logs.
- **Sync:** `since` is ignored. It writes `weather-current-<location>` and
  `weather-forecast-<location>`.
- **Agent tools:** default to the saved location and to `[tools.weather]` units (metric).
- **Also used by:** the `get_weather` tool (`src/alp/tools/weather.py`).
- **Docs:** `morning-digest.md`, `tools.md`, `getting-started/configuration.md`.

### hackernews

- **Code:** `hackernews.py`; local, no credentials. `is_connected()` is the opt-in
  (`_local_access.granted`); `local_setup_problem()` is the default (nothing).
- **Endpoints:** `https://hacker-news.firebaseio.com/v0/topstories.json` and
  `/item/{id}.json`; the agent tools also read `newstories`, `beststories`, `askstories` and
  `showstories` (8 parallel item requests).
- **Sync:** `since` is ignored. It fetches the top 5 stories as `hn-<id>`.
- **Docs:** `morning-digest.md`.

### news_rss

- **Code:** `news_rss.py`. `configure(feeds)` writes `{"feeds": [...]}` to
  `<cfg>/connectors/news_rss.json`; `is_connected()` is true when that list is not empty
  (no separate opt-in).
- **Fetch:** stdlib `http.client`, pinned to addresses resolved and checked as public through
  `alp.security.ssrf`, with at most 5 redirects and 10 MB per feed. RSS and Atom are parsed
  with `xml.etree` (Atom: the `alternate` link, `content` when there is no `summary`,
  `published` when there is no `updated`).
- **Sync:** up to 5 items per feed; `doc_id` is `news_rss:<hash of the feed URL and the item's
  guid, else its link, else its title and date>`. A feed that fails is skipped and named in `sync_status().error` (HTTP status, unreachable, not a feed;
  never the URL, which can hold a key); when every feed fails the sync raises.
- **Cursor and `since`:** the cursor lists the items the last sync read, each with a hash of its
  fields; every other item in a feed is read, however old. Without a cursor (the digest),
  `since` is compared with the parsed date, which `_parse_pub_date` makes aware UTC (a date
  without a zone is read as UTC).
- **Agent tools:** read and search only the configured feeds; they fetch no other URL.
- **Docs:** `morning-digest.md`.
- **UI:** generic panel with a feed-URL form.

### obsidian

- **Code:** `obsidian.py`, filesystem. The vault path comes from the constructor or from
  `set_path()`, which validates it with `_folder_settings.validate_folder` and saves it in
  `<cfg>/connectors/obsidian.json` (0600). `disconnect()` forgets it.
- **Sync:** walks `.md`, `.markdown` and `.txt` (`_iter_text_files`, sorted), skipping hidden
  folders and `_SKIP_DIRS`; a file removed or unreadable since the walk is skipped. It parses
  frontmatter into `metadata` (the pipeline never lets it overwrite provenance keys). The
  cursor lists each file's size and mtime: new and changed files are read however old their
  mtime is, unchanged ones are not opened. `since` is compared with the mtime only without a
  cursor. `doc_id` is `obsidian:<relative path>`, `url` `obsidian://open?vault=...&file=...`;
  bytes of a Linux file name that aren't UTF-8 are written as `\udcfc` in both (`_utf8`).
- **Agent tools:** paths are relative to the vault; create refuses an existing note unless
  `overwrite` is true.
- **Docs:** "Obsidian".
- **Live test:** `test_live_smoke.py` (`live`).

### whatsapp

- **Code:** `whatsapp.py`, filesystem. It parses WhatsApp **chat export `.txt` files**
  (top level of the folder only) into one document per chat:
  `whatsapp:<sha1(filename)[:16]>`, `doc_type=message`. The folder comes from the
  constructor or `set_path()`, saved in `<cfg>/connectors/whatsapp.json` (0600); `set_path`
  refuses a folder without `.txt` exports.
- **Parsing:** `_HEADER_RE` reads Android (`1/15/24, 10:30 AM - Sender: text`, 24-hour,
  dotted `15.01.24`, year-first `2024-01-15`) and iPhone (`[15/01/2024, 10:30:00] Sender:
  text`) lines, with U+200E marks, narrow no-break spaces and `a. m.`/`p. m.`. The day/month
  order is chosen once per file (`_date_order`). Undated lines continue the message above;
  dated lines without `Sender:` (notices) are skipped.
- **Sync:** the cursor lists each export's name, size and mtime. A new or changed export is
  read however old its messages are; an unchanged one is not opened. `since` filters by
  message time only without a cursor (the digest).
- **Times:** each content line is labelled with the wall-clock time the export shows
  (`_Message.wall_time`); the document `timestamp` reads those times as the computer's local
  time and converts them to UTC (`to_utc`). A naive `since` is local time too.
- **Agent tools:** read only, over the exports.
- **Docs:** "WhatsApp" in `channels-and-connectors.md`. `docs/user-guide/channels.md` covers
  the WhatsApp *channels*.

### imessage

- **Code:** `imessage.py`, local, macOS. Reads `~/Library/Messages/chat.db` through
  `_apple.open_readonly` (Full Disk Access; a refused open raises `AppleError`).
- **Connected:** the opt-in and the file exists. `local_setup_problem()`:
  `_apple.store_problem(..., app="Messages")`. `disconnect()` deletes the opt-in.
- **Sync:** one document per message with text, `imessage:<ROWID>`, `thread_id` = chat
  identifier, `channel` = chat name. `since` is applied in SQL (`date >= ?`, Apple epoch in
  nanoseconds). The cursor is the highest `ROWID` read: later rows are read whatever their
  date, because `date` is when a message was sent, not when this Mac received it. When
  `message.text` is NULL the text is read from `attributedBody`
  (typedstream) where that column exists.
- **Agent tools:** read only; nothing sends a message.
- **Docs:** "iMessage".

### apple_notes

- **Code:** `apple_notes.py`, local, macOS, Full Disk Access. Reads
  `~/Library/Group Containers/group.com.apple.notes/NoteStore.sqlite` through
  `_apple.open_readonly`.
- **Connected:** the opt-in and the file exists. `local_setup_problem()`:
  `_apple.store_problem(..., app="Notes")`.
- **Sync:** `ZICNOTEDATA.ZDATA` holds gzip-compressed protobuf, which is reduced to text.
  The modification date comes from `ZMODIFICATIONDATE1` or `ZMODIFICATIONDATE`. The cursor
  lists it for each note read, so a note iCloud delivers late is read; a note without text yet
  is not listed. `since` filters only without a cursor. `doc_id` is `apple_notes:<identifier>`.
- **Agent tools:** search and read use SQLite; `apple_notes_create` scripts Notes.app (JXA)
  and needs the Automation permission for Notes.
- **Docs:** "Apple Notes".

### apple_contacts

- **Code:** `apple_contacts.py`, local, macOS, Full Disk Access. Reads
  `~/Library/Application Support/AddressBook/AddressBook-v22.abcddb` and every
  `Sources/<UUID>/AddressBook-v22.abcddb`, all read-only.
  - Listing `Sources` without Full Disk Access raises `PermissionError`; `_all_db_paths`
    turns any `OSError` there (other than a missing folder) into `AppleError` with the Full
    Disk Access message. `_open_all` raises when no database exists or none can be opened.
- **Connected:** the opt-in and a database exists (`is_connected()` never raises).
  `local_setup_problem()`: not a Mac, or `_open_all`'s error.
- **Sync:** `since` is compared with `ZMODIFICATIONDATE` (else the creation date). A contact
  in several databases is yielded once. `doc_id` is `apple_contacts:<unique id>`, with
  `doc_type=contact`.
- **Agent tools:** read only (SQLite).
- **Docs:** "Apple Contacts".

### apple_calendar

- **Code:** `apple_calendar.py`, local, macOS, Full Disk Access. Reads
  `~/Library/Group Containers/group.com.apple.calendar/Calendar.sqlitedb` through
  `_apple.open_readonly`, so a missing or unreadable store fails the sync.
- **Connected:** the opt-in and the file exists. `local_setup_problem()`:
  `_apple.store_problem(..., app="Calendar")`.
- **Sync:** the window runs from now − `days_behind` (default 1) to now + `days_ahead`
  (default 7). The cursor lists the events of the window that were read, with their last
  modification (else their start); every other event in the window is read, so events and
  occurrences are indexed when the window reaches them. `since` is compared with the last
  modification only without a cursor.
  `doc_id` is `apple_calendar:<uuid or rowid>`, plus `:<start>` for an occurrence of a
  recurring event; `doc_type=calendar_event`.
- **Agent tools:** upcoming, search and list calendars use SQLite;
  `apple_calendar_create_event` scripts Calendar.app (JXA), needs the Automation permission
  for Calendar and sends no invitations.
- **Docs:** "Apple Calendar".

### apple_music

- **Code:** `apple_music.py`, local, macOS. Scripts Music.app with JXA (`_apple.run_jxa`
  through `_music_api`); the library is found by its source kind, not its localized name,
  and each track property is read for the whole library in one Apple event.
- **Connected:** the opt-in, macOS and Music.app installed (two `stat` calls, no script).
  `local_setup_problem()`: `_apple.app_problem` (Automation is asked for on first use).
- **Sync:** only while Music is running (it never opens the app; otherwise the script raises
  "Music is not running"), with `SYNC_TIMEOUT` (300 s). `since` skips tracks last played
  before it; never-played tracks are always yielded. `doc_id` is
  `apple_music-<sha256(name:artist)[:12]>`, with `doc_type=track`.
- **Agent tools:** search and now playing; play and pause (search may open Music).
- **Docs:** "Apple Music and Apple Health"; `morning-digest.md`.

### apple_health

- **Code:** `apple_health.py`, local. It prefers the HealthKit database
  `~/Library/Health/healthdb_secure.sqlite` (opened through `_apple.open_readonly`) and falls
  back to an export at `<cfg>/connectors/apple_health_export/export.xml`, parsed with
  `ET.iterparse`. When neither can be read the sync raises.
- **Connected:** the opt-in and either source exists. `local_setup_problem()`: nothing when
  the export exists; the HealthKit store's problem when only it exists; else a message on
  exporting from the iPhone's Health app.
- **Sync:** daily documents, `apple_health-<steps|sleep|heart_rate|active_energy>-<day>`,
  plus `apple_health-workout-<digest>`.
  - A daily document is a total: `since` starts at the beginning of its local day (the record's
    own zone in the export), so a later sync never replaces a total with a part of it.
  - The HealthKit database is read whole by the first sync that can open it (the cursor notes
    that), then from 30 days before `since` (`_LATE_SAMPLES`), because the watch and the phone
    deliver samples late. A sample over 30 days late is missing from its day's total. The
    digest has no cursor and gets only the days it asks for.
  - The cursor also holds the export's size and mtime. An unchanged export is not parsed
    again, and a new one is read whole, without `since`.
- **Agent tools:** `apple_health_summary` totals and averages a metric over a date range
  from the daily documents in `knowledge.db`, not from HealthKit.
- **Docs:** "Apple Music and Apple Health"; `morning-digest.md`.

### apple_reminders

- **Code:** `apple_reminders.py`, local, macOS. Reminders' Core Data store is shielded even
  from listing without Full Disk Access, so the connector scripts Reminders.app with JXA
  (`_reminders_api`), reading each property for a whole list in one Apple event.
- **Connected:** the opt-in, macOS and Reminders.app installed (no script).
  `local_setup_problem()`: `_apple.app_problem`. Automation is asked for on first use.
- **Sync:** every reminder, open and completed, in one read (`SYNC_TIMEOUT`). The cursor
  lists them with their modification date (else creation), so a change iCloud delivers late
  is read; `since` is compared with that date only without a cursor. `doc_id` is
  `apple_reminders:<UUID>` (the `x-apple-reminder://` id without its prefix),
  `doc_type=task`, `channel` = list, metadata `list`, `due`, `all_day`, `priority`,
  `flagged`, `completed`, `completed_at`. A failure raises `AppleError`.
- **Agent tools:** list lists and search; create, update (title, notes, due, priority,
  flag) and complete or reopen.
- **Docs:** "Apple Reminders".

### apple_mail

- **Code:** `apple_mail.py`, local, macOS. Mail's index and `.emlx` files need Full Disk
  Access and have a private schema, so the connector scripts Mail.app with JXA (`_mail_api`).
  Scripting Mail opens it.
- **Connected:** the opt-in, macOS, Mail.app installed and `~/Library/Mail` present (no
  script). `local_setup_problem()`: `_apple.app_problem`, or "Mail is not set up".
- **Sync:**
  - The Inbox and Sent mailboxes of every account, the last `days_back` (90) days. The cursor
    lists the messages read (Mail's `id` to the second received); a later sync asks for the
    same days and opens only the others, because `date received` is when the server got a
    message, not when Mail downloaded it. Without a cursor, `since` limits the range.
  - The first sync reads 7-day windows, a later one asks once for each mailbox. A window with
    more than 400 messages to open is halved until it fits (no limit below 1 hour). Bodies
    are cut at 100,000 characters (`body_truncated`).
  - `doc_id` is `apple_mail:<Message-ID>` (without `<>`), else `apple_mail:mail-<id>`;
    `doc_type=email`, `url` = `message://<Message-ID>`, `channel` = mailbox, participants
    the normalized addresses, metadata `account`, `mailbox`, `read`, `flagged`, `mail_id`.
- **Agent tools:** search (subject or sender) and read; save a draft in Drafts and set read
  or flag status. No script calls `send`.
- **Docs:** "Apple Mail".

### icloud_drive

- **Code:** `icloud_drive.py`, local, macOS. Reads
  `~/Library/Mobile Documents/com~apple~CloudDocs` directly.
- **Connected:** the opt-in and the folder exists. `local_setup_problem()`: not a Mac, or the
  folder missing or unreadable (Files and Folders or Full Disk Access).
- **Sync:**
  - Indexes `.txt`, `.md`, `.markdown`, `.csv`, `.pdf` (needs `memory-pdf`) and `.docx`
    through `alp.tools.storage.ingest.read_document`, up to 20 MB a file.
  - Skips hidden entries, `.icloud` stubs, package folders (`.pages`, `.epub`, `.app` and the
    like), symbolic links and dataless (not downloaded) files, so ALP never triggers a
    download. The cursor lists each file's size and mtime: a file that is new, changed or
    downloaded since is read however old its mtime is. `since` is compared with the mtime only
    without a cursor.
  - `doc_id` is `icloud_drive:<relative path>`, `doc_type=document`, `url` the file URI.
- **Agent tools:** list, search by name and read; write a `.txt`, `.md`, `.markdown` or
  `.csv` file (an existing one only with `overwrite`). Paths stay inside the folder after
  symbolic links are resolved.
- **Docs:** "iCloud Drive".

## Known gaps (facts found in code, 2026-12-08)

Fixed gaps are removed from this list; `CHANGELOG.md` records them.

1. **Dropbox has no OAuth provider.** It stores a generated access token without a refresh
   token (the user docs say it lasts about 4 hours) and cannot renew it. Its change cursor
   also skips `deleted` entries, so removed files stay indexed. No connector removes items
   deleted at the source.
2. **No incremental sync** for gcontacts (a full listing each run) and google_tasks (lists
   every task and filters by `lastModified` locally). Notion re-queries every database, and
   Apple Music reads the whole library each run. They rely on the pipeline's hash check.
3. **`SyncScheduler` is never started** outside tests; syncs run on demand.
4. **Hardcoded API versions likely to need upgrades:**
   - Notion `2022-06-28`; its docs link the 2025-09-03 data-source migration.
   - GitHub `X-GitHub-Api-Version: 2022-11-28`.
   - OpenWeather `data/2.5`.
   - People `v1`, Google MCP `/mcp/v1self` (People `/mcp/v1`), Dropbox `2`, Strava `v3`,
     Oura `v2`, Spotify `v1`, Microsoft Graph `v1.0` and Hacker News `v0`, all as URL paths.
5. **Google tools behind approval are absent.** `/mcp/v1self` serves only tools that need no
   interactive approval; the rest are on `/mcp/v1`, where Google asks the user through MCP
   form elicitation, which ALP's MCP client does not offer. Sending mail is one (the code
   comments name `send_message`, `reply` and `forward`); the user docs add deleting events
   and tasks.
6. **Automation can't be checked at Connect.** `_apple.app_problem` checks only the Mac and
   the app: macOS asks for the Automation permission the first time ALP scripts the app, so
   Reminders, Mail, Music and the Calendar and Notes write tools can still fail on first use.
7. **Nested Notion blocks are not fetched.** A page's own blocks are paginated, but children
   of a block (toggles, nested lists, columns) are not read.
8. **Slack thread replies are not synced.** The sync reads `conversations.history` only;
   `conversations.replies` is used by the `slack_read_thread` tool alone.
9. **Late contacts.** `apple_contacts` compares `since` with `ZMODIFICATIONDATE`. Whether
   iCloud can deliver a contact with a date older than its arrival is not known.
10. **`reset_sync_cursor()` only knows `_last_cursor`.** SyncEngine clears the reported cursor
    before each run through `BaseConnector.reset_sync_cursor()`. A connector that reports its
    cursor from another attribute must override it, or reset that attribute at the top of
    `sync()` as Outlook does with `_status`; otherwise a cursor from an earlier run on the
    same instance can be checkpointed mid-run again.
11. **The Gmail channel** (`src/alp/channels/gmail.py`) stays on `googleapiclient` and the
    Gmail REST API by design. The Gmail MCP server has `send_message` and `reply` only on
    `/mcp/v1`, where each send needs the user's approval through MCP form elicitation, which
    ALP's MCP client does not offer; `/mcp/v1self` has no tool that sends mail. Moving the
    channel needs elicitation support in ALP's MCP client first.

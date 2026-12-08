# Connector catalog

Compiled from the code (`src/alp/connectors`, `src/alp/server/connectors_router.py`,
`frontend/src`, `tests/`, `docs/`). Paths below are relative to `src/alp/connectors/` unless
they start with a top-level directory. `<cfg>` is the ALP config dir (`$ALP_HOME`, else
`$XDG_DATA_HOME/alp`, else `~/.alp`). "Not pinned in code" means the code names no version
for that API beyond what its base URL shows.

When code and this file disagree, the code wins. Update this file in the same change.

## Count

**27 registered connectors.** That is every `@ConnectorRegistry.register` class imported by
`connectors/__init__.py`, confirmed at runtime with `ConnectorRegistry.keys()`.

The 27 ids, by auth type:

- `oauth` (14): gmail, gmail_imap, imap, outlook, gdrive, gcalendar, gcontacts,
  google_tasks, notion, slack, granola, dropbox, spotify, strava. Granola, Notion, Slack,
  Dropbox and the IMAP family store a pasted credential and only reuse the "oauth" label.
- `local` (8): apple_calendar, apple_contacts, apple_health, apple_music, apple_notes,
  imessage, hackernews, news_rss.
- `token` (3): github_notifications, oura, weather.
- `filesystem` (2): obsidian, whatsapp.

14 + 8 + 3 + 2 = 27.

**Not connectors (infrastructure):**

- `_stubs.py`, `__init__.py`
- `oauth.py`, `google_auth.py`
- `pipeline.py`, `chunker.py`, `embeddings.py`, `embedding_store.py`, `store.py`
- `hybrid_search.py`, `retriever.py`, `reindex.py`, `attachment_store.py`
- `sync_engine.py`, `scheduler.py`

The UI card `upload` ("Upload / Paste") is not a connector either: it is served by
`src/alp/server/upload_router.py`.

## Summary

| connector_id | Display name | Module | auth_type | `source` written | `mcp_tools()` names (metadata only) | Unit tests |
|---|---|---|---|---|---|---|
| apple_calendar | Apple Calendar | apple_calendar.py | local | apple_calendar | calendar_upcoming, calendar_search (the only executable ones: `src/alp/tools/apple_calendar.py`) | test_apple_calendar.py |
| apple_contacts | Apple Contacts | apple_contacts.py | local | apple_contacts | contacts_search, contacts_get_contact | test_apple_contacts.py |
| apple_health | Apple Health | apple_health.py | local | apple_health | none | test_apple_health.py |
| apple_music | Apple Music | apple_music.py | local | apple_music | none | test_apple_music.py |
| apple_notes | Apple Notes | apple_notes.py | local | apple_notes | notes_search, notes_get_note | test_apple_notes.py |
| dropbox | Dropbox | dropbox.py | oauth | dropbox | dropbox_search_files, dropbox_get_file, dropbox_list_recent | test_dropbox.py |
| gcalendar | Google Calendar | gcalendar.py | oauth | gcalendar | none | test_gcalendar.py |
| gcontacts | Google Contacts | gcontacts.py | oauth | gcontacts | none | test_gcontacts.py |
| gdrive | Google Drive | gdrive.py | oauth | gdrive | none | test_gdrive.py |
| github_notifications | GitHub Notifications | github_notifications.py | token | github_notifications | none | test_github_notifications.py |
| gmail | Gmail | gmail.py | oauth | gmail | none | test_gmail.py |
| gmail_imap | Gmail (IMAP) | gmail_imap.py | oauth | gmail (`indexed_sources=("gmail",)`) | gmail_search_emails, gmail_list_unread | no own file; covered by test_connector_health.py, test_imap.py |
| google_tasks | Google Tasks | google_tasks.py | oauth | google_tasks | none | test_google_tasks.py |
| granola | Granola | granola.py | oauth | granola | granola_search_notes, granola_get_note | test_granola.py |
| hackernews | Hacker News | hackernews.py | local | hackernews | none | test_hackernews.py |
| imap | Email (IMAP) | imap.py | oauth | imap | none (overridden to `[]`) | test_imap.py |
| imessage | iMessage | imessage.py | local | imessage | imessage_search_messages, imessage_get_conversation | test_imessage.py |
| news_rss | News / RSS | news_rss.py | local | news_rss | none | test_news_rss.py |
| notion | Notion | notion.py | oauth | notion | notion_search_pages, notion_get_page | test_notion.py |
| obsidian | Obsidian / Markdown | obsidian.py | filesystem | obsidian | obsidian_search_notes | test_obsidian.py, test_live_smoke.py |
| oura | Oura Ring | oura.py | token | oura | none | test_oura.py |
| outlook | Outlook / Microsoft 365 | outlook.py | oauth | outlook (`indexed_sources=("outlook",)`) | outlook_search_emails, outlook_list_unread | test_outlook.py |
| slack | Slack | slack_connector.py | oauth | slack | slack_search_messages, slack_get_thread, slack_list_channels | test_slack_connector.py |
| spotify | Spotify | spotify.py | oauth | spotify | none | test_spotify.py |
| strava | Strava | strava.py | oauth | strava | none | test_strava.py |
| weather | Weather | weather.py | token | weather | none | test_weather.py, tests/tools/test_weather.py |
| whatsapp | WhatsApp | whatsapp.py | filesystem | whatsapp | whatsapp_search_messages, whatsapp_get_chat | test_whatsapp.py |

**Python dependencies.** Every connector imports only the standard library plus `httpx`.
`httpx>=0.28.1` is a core dependency in `pyproject.toml`; the IMAP family, iMessage and the
Apple connectors need only the stdlib. The pipeline's extras are optional:

- `pdfplumber` (`memory-pdf`), for attachment text.
- `numpy` (`memory-faiss`, `desktop`, `voice`), for vectors.
- `colbert-ai` and `torch` (`memory-colbert`), for reranking.

**Cross-cutting tests:**

- `test_connector_health.py`, `test_stubs.py`, `test_integration.py`
- `test_incremental_sync.py`, `test_sync_engine.py`, `test_scheduler.py`
- `test_pipeline.py`, `test_pipeline_attachments.py`, `test_chunker.py`
- `test_store.py`, `test_store_migrations.py`
- `test_oauth_flow.py`, `test_connectors_router_oauth.py`
- `test_google_mcp.py` (the shared Google MCP session, against an `httpx.MockTransport`
  server), `google_mcp_fake.py` (`FakeGoogleMcp`, used by the Google connector tests),
  `test_html_text.py`
- `tests/server/test_connectors_router.py`, `tests/server/test_connector_test_isolation.py`

**Live tests:**

- `test_live_smoke.py`: `@pytest.mark.live`, Obsidian through the full pipeline on temp files.
- `test_new_connectors_live.py`: `@pytest.mark.cloud`, covering Oura, Strava, Spotify and
  Google Tasks.

Markers are declared in `pyproject.toml`, and `make test` runs
`-m "not live and not cloud and not hub"`.

**Frontend.** These connectors have a `SOURCE_CATALOG` card in
`frontend/src/types/connectors.ts`: gmail_imap (with the `gmail` OAuth flow under
"Advanced"), imap, slack, notion, granola, imessage, obsidian, gdrive, gcalendar, gcontacts,
google_tasks, apple_notes, apple_calendar, apple_contacts, outlook, dropbox and whatsapp (a
folder of chat exports). The four Google cards share `GOOGLE_OAUTH_STEPS`,
`GOOGLE_OAUTH_TROUBLESHOOTING` and `GOOGLE_OAUTH_FIELDS`; the Gmail OAuth form
(`GmailOAuthSetup`) shows the same steps. The rest use `GenericConnectPanel`, which has special forms for `news_rss` (feed
URLs) and `weather` (key plus location). Only `GenericConnectPanel` renders
`OAuthSetupNotice` (OAuth sources without catalog steps: spotify, strava). It
shows the provider's `oauth_setup.setup_hint`, or, for a provider listed in
`OAUTH_SERVER_FLOW_HINTS` (spotify, whose hint names the CLI callback), that text plus the
`oauth_setup.redirect_uri` the detail endpoint returns for this server. A catalog step with
`redirectUri: true` (Outlook and the Google cards) shows the server's redirect URI for that
card through `useOAuthRedirectUri` (`RedirectUriField`); those cards never render
`OAuthSetupNotice`.
The agent's Data Sources tab (`ChannelsTab` in `AgentsPage.tsx`) connects through
`connectAgentSource`, which opens the consent page with `startServerOAuth` when `/connect`
answers `oauth_required`, as the Data Sources page does.

Icons come from `connectorIcon()` in `frontend/src/lib/connector-icons.ts`, shared by the
Data Sources page and the agent's Data Sources tab (`SourceIcon` in `AgentsPage.tsx`). It
has no entry for apple_health, apple_music, hackernews, news_rss, github_notifications,
oura, weather, spotify or strava, so they get the `Link2` fallback (google_tasks has
`ListChecks`). Its
`gmail_api` key matches no registered connector.

## Shared: Google OAuth provider (`oauth.py`, `google_auth.py`)

- **Provider:** `OAUTH_PROVIDERS["google"]`.
  - `auth_endpoint`: `https://accounts.google.com/o/oauth2/v2/auth`.
  - `token_endpoint`: `https://oauth2.googleapis.com/token`.
  - `extra_auth_params={"access_type": "offline", "prompt": "consent"}`.
  - `setup_url`: `https://console.cloud.google.com/apis/credentials`. `setup_hint` asks for a
    **Web application** client with "Use this client for an AI-powered agent" selected and
    the product and MCP APIs enabled.
- **Scopes:** `GOOGLE_ALL_SCOPES`, requested once for every Google connector:
  - `openid`, `email`, `profile`
  - `drive.readonly`
  - `calendar` (full, so the agent can accept or decline events)
  - `contacts.readonly`
  - `gmail.modify` (trash and archive)
  - `tasks.readonly`
- **Connectors covered:** gdrive, gcalendar, gcontacts, gmail, google_tasks.
- **Credential files:** one consent writes the same payload (`access_token`,
  `refresh_token`, `token_type`, `expires_in`, `client_id`, `client_secret`) to `google.json`,
  `gdrive.json`, `gcalendar.json`, `gcontacts.json`, `gmail.json` and `google_tasks.json` under
  `<cfg>/connectors/`.
  - `resolve_google_credentials()` prefers the connector's own file and falls back to
    `google.json`.
  - Client credentials can also come from `ALP_GOOGLE_CLIENT_ID` and
    `ALP_GOOGLE_CLIENT_SECRET`, following the `ALP_{PROVIDER}_CLIENT_ID/SECRET` pattern.
- **`google_auth.py`:** `google_connected(path)` (an access token is stored),
  `google_auth_url(path)` (consent URL with the stored `client_id`, else the Credentials page),
  `exchange_google_code(connector_id, code, path)` and `refresh_google_token(client_id,
  client_secret, refresh_token)`, the `refresh_fn` for `oauth.refresh_stored_token` and
  `call_with_token_refresh`. A refused or impossible refresh raises
  `oauth.ReconnectRequiredError`.
- **Flows:** the server flow redirects to `<server>/v1/connectors/oauth/google/callback`, one
  URI for every Google card (the state records which card started it). The CLI flow (`run_connector_oauth`) uses
  `cli_redirect_uri(OAUTH_PROVIDERS["google"])`, `http://127.0.0.1:8789/callback`. The
  connectors' `auth_url()` (`build_google_auth_url`, default `oauth._GOOGLE_REDIRECT_URI`) and
  the exchange of a pasted code (`google_auth.exchange_google_code` →
  `oauth.exchange_code_and_save`) use the same URI, as Google's token endpoint requires.

## Shared: Google Workspace MCP servers (`google_mcp.py`)

Gmail, Drive, Calendar and Tasks call Google's remote MCP servers (Streamable HTTP, stateless,
OAuth 2.0 bearer token). Reference: <https://developers.google.com/workspace/guides/configure-mcp-servers>
and the per-product MCP reference pages.

- **Servers** (`GOOGLE_MCP_SERVERS`): `gmailmcp.googleapis.com`, `drivemcp.googleapis.com`,
  `calendarmcp.googleapis.com`, `tasksmcp.googleapis.com`, each at `/mcp/v1self`. `/mcp/v1`
  is the same server with form elicitation for write confirmations; ALP's MCP client offers
  no elicitation and syncs run unattended, so it uses `v1self`. Each entry names the product
  API and the MCP API for the 403 message. People (`people.googleapis.com/mcp/v1`) is not
  used: `search_contacts` needs a query and returns 30 matches. Docs, Sheets, Slides and Chat
  MCP servers exist but are not connectors; Drive's `read_file_content` covers Docs, Sheets
  and Slides text.
- **Prerequisites (user setup):** the product API and its MCP API enabled in the OAuth
  client's project (`gcloud services enable drivemcp.googleapis.com`), and the OAuth client
  marked "Use this client for an AI-powered agent". Without the mark the servers answer 401
  `invalid_token` even with a fresh token.
- **`GoogleMcpSession(server, *, credentials_path, display_name, http_transport=None,
  sleep=time.sleep)`:** a context manager; connects lazily (`MCPClient` +
  `StreamableHTTPTransport(token=..., max_message_bytes=32 MiB)`, 120 s timeout). `call(tool,
  arguments, *, read_only=True)` returns `tool_payload()`: `structuredContent` when it is an
  object, else the JSON text content, `{}` when empty; `isError` raises
  `GoogleMcpToolError(product, tool, detail)` with a printable excerpt of at most 300
  characters.
  - `MCPAuthError("auth_rejected")` (401): renews the token once
    (`refresh_stored_token(..., refresh_fn=refresh_google_token, rejected_token=...)`),
    reconnects and retries; a second 401 raises `ReconnectRequiredError` naming the AI-agent
    option.
  - `forbidden` (403): `SetupRequiredError` naming the product API and MCP API to enable.
  - `MCPTransportError("rate_limited")` (429): read-only calls retry up to 5 times with
    exponential backoff and jitter (at most 60 s); writes never retry. Then `RuntimeError`
    "<product> is rate limiting ALP (HTTP 429)…".
  - Any other `MCPError`: `GoogleMcpToolError`.
- **Tests:** connector modules expose a factory (`_gmail_mcp`, `_drive_mcp`,
  `_calendar_mcp`, `_tasks_mcp`) that tests replace with `FakeGoogleMcp`. Payload shapes
  follow each tool's `outputSchema` from `tools/list`.

## Per-connector entries

### gmail

- **Code:** `gmail.py`, `GmailConnector`. Auth via the shared Google provider; credentials in
  `<cfg>/connectors/gmail.json`, falling back to `google.json`. `mcp_tools()` returns `[]`.
- **Server:** Gmail MCP (`gmailmcp.googleapis.com/mcp/v1self`) through `_gmail_mcp`.
- **Sync:** `sync(*, since=None, cursor=None, unread_only=False)`.
  - `search_threads` (`pageSize` 50, `view` `THREAD_VIEW_IDS_ONLY`, `query`, `pageToken`),
    then `get_thread` (`messageFormat` `PLAIN_TEXT`) per thread. A message without plain text
    is read again with `get_message` (`FULL_CONTENT`) and its HTML goes through
    `html_text.html_to_text`.
  - `since` becomes `after:<UTC date of since − 1 day>` (Gmail's `after:` takes a date);
    messages older than `since` are dropped. `unread_only` adds `is:unread` and drops read
    messages (`digest_collect` uses it).
  - Messages labelled `SPAM` or `TRASH` are skipped.
  - `cursor` is the `pageToken`; the next token is reported after the page's documents.
  - `doc_id` is `gmail:<message id>`, with `source_id`, `thread_id`, `participants`
    (lowercase from, to, cc), `author` "Name <address>" from `addressDisplayNames`, a
    `channel` derived from the labels and `url` = `viewUrl`.
- **Writes:** `delete_message` (`trash_message`) and `archive_message` (`unlabel_message`
  with `INBOX`), both `read_only=False`, called by `src/alp/tools/proactive_tools.py`. They
  accept an id or `gmail:<id>`.
- **Auth:** `handle_callback(code)` exchanges the code with `exchange_code_and_save`.
- **Docs and UI:** "Gmail" and "Google sign-in" in `channels-and-connectors.md`. In the UI it
  is the "Advanced: Connect with Google OAuth" form on the `gmail_imap` card.

### gmail_imap

- **Code:** `gmail_imap.py`, `GmailIMAPConnector` (base class for `imap`).
- **Credentials:** email and app password through `connect_with_credentials`, which logs in
  before saving. Stored in `<cfg>/connectors/gmail_imap.json` with the keys `email`,
  `password`, `imap_host`, `imap_port`, `imap_security` and `validated`. The app password is
  stored in plain JSON with mode 0600.
- **Endpoint:** `imap.gmail.com`, TLS, stdlib `imaplib` with a 30 s timeout; INBOX is
  selected read-only.
- **Sync:**
  - `since` and `cursor` are ignored. It runs `UID SEARCH ALL` and fetches newest first with
    `RFC822`.
  - `max_messages` is unlimited by default. It stops if `UIDVALIDITY` changes during a
    reconnect.
  - `doc_id` is `<source>:<Message-ID>` with `source=_document_source()` (`gmail` here, so it
    shares the source with `gmail`). Unchanged mail is skipped by the pipeline's hash check.
  - Failures raise instead of ending the generator early, so SyncEngine records an error:
    `_open_imap_for_sync` turns a refused login (`IMAP4.error`, but not `IMAP4.abort`) into
    `ReconnectRequiredError` and clears `validated`. Network and DNS errors propagate and
    keep the sign-in. A failed `UID SEARCH`, five failed reconnects or a refused reconnect
    also raise.
- **Docs and UI:** the "Gmail" setup in `channels-and-connectors.md`, and the default flow of
  the Gmail card.

### imap

- **Code:** `imap.py`, `IMAPConnector(GmailIMAPConnector)`; credentials in
  `<cfg>/connectors/imap.json`.
- **Host:** guessed by `resolve_imap_host` from the `_PROVIDER_HOSTS` table, else
  `imap.<domain>`. The user can supply `host`, `port` and `security` (`tls` or `starttls`).
  - `_MICROSOFT_MAIL_DOMAINS` (outlook.com, hotmail.com, live.com) get no host: Microsoft
    turned off password sign-in for IMAP on most of those accounts. Without a host the
    user entered, `connect_with_credentials` raises `ValueError` pointing to the Outlook
    source before any network call. An entered host (even `outlook.office365.com`) is tried.
  - `validate_imap_endpoint` resolves the host once, rejects non-public addresses and pins the
    connection to the resolved IP (`_PinnedIMAP4`, `_PinnedIMAP4SSL`).
- **Sync:** the parent's sync with `source="imap"` (`indexed_sources=("imap",)`),
  `doc_id` `imap:<Message-ID>` and `url=""`. `mcp_tools()` returns `[]`.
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
    and `https://graph.microsoft.com/Mail.Read` (delegated).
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
- **Writes:** `accept_event`, `decline_event` (used by `proactive_tools`), `read_only=False`.
- **Docs:** "Google Calendar" and "Google sign-in".

### gcontacts

- **Code:** `gcontacts.py`; Google provider; `<cfg>/connectors/gcontacts.json`.
  `handle_callback(code)` exchanges a CLI-redirect code through
  `google_auth.exchange_google_code`; it refuses a client pair. `mcp_tools()` returns `[]`.
- **Endpoint:** REST, not MCP (the People MCP server only searches):
  `https://people.googleapis.com/v1/people/me/connections`, with
  `personFields=names,emailAddresses,phoneNumbers,organizations` and `pageSize=100`, through
  `call_with_token_refresh(..., refresh_fn=refresh_google_token)`.
- **Sync:** `since` is ignored, so every sync is a full listing. `doc_id` is
  `gcontacts:<resourceName>`, with `doc_type=contact` and `source_id` = `resourceName`. No
  stored token raises `ReconnectRequiredError`.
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
- **Docs:** "Google Tasks" and "Google sign-in" in `channels-and-connectors.md`;
  `morning-digest.md`.
- **UI:** a catalog card with the shared Google steps.
- **Live test:** `test_new_connectors_live.py::TestGoogleTasksLive`.

### notion

- **Code:** `notion.py`. `handle_callback` checks a pasted internal-integration secret with
  `_notion_api_check_token` (`GET /users/me`: 401 `unauthorized`, 403 `restricted_resource`
  without a content capability) and only then saves `{"token": ...}` in
  `<cfg>/connectors/notion.json`; a refusal raises `NotionTokenError`. There is no OAuth
  provider.
- **API:** base `https://api.notion.com/v1`. **`Notion-Version: 2022-06-28`** is pinned in
  `_NOTION_VERSION`.
- **Endpoints:**
  - `GET /users/me` (connect-time check only)
  - `POST /search`
  - `POST /databases/{id}/query`
  - `GET /blocks/{id}/children`
- **Sync:**
  - It paginates `/search` with `start_cursor`.
  - `since` skips *pages* edited before it. Database rows are always re-queried, with a guard
    against repeated cursors.
  - `doc_id` is `notion:<id>`.
- **Docs:** "Notion". The docs page states the pinned version and links Notion's 2025-09-03
  upgrade guide (databases with several data sources are not supported).

### slack

- **Code:** `slack_connector.py`. It needs a **user** token (`xoxp-`); `_validate_user_token`
  rejects `xoxb-`. `handle_callback` checks the token with `auth.test` before saving
  `{"token": ...}` to `<cfg>/connectors/slack.json`.
- **Auth URL:** `auth_url()` builds `https://slack.com/oauth/v2/authorize` with `user_scope`.
  There is no `OAuthProvider`, so the router has no server-side code exchange for Slack.
- **Endpoints:** `https://slack.com/api/` methods `conversations.list`
  (`types=public_channel,private_channel,mpim,im`, `exclude_archived=true`),
  `conversations.history`, `users.list` and `auth.test`.
  - Up to 3 retries, honoring `Retry-After` on 429.
  - API version not pinned in code.
- **Scopes:** `_SLACK_USER_SCOPES` = channels:read, channels:history, groups:read,
  groups:history, im:read, im:history, mpim:read, mpim:history, users:read.
- **Sync:**
  - `since` and `cursor` are ignored. Every sync walks the full history of every
    conversation, with no `oldest`.
  - `doc_id` is `slack:<team_domain>:<channel>:<ts>`, with `thread_id=thread_ts` and
    `channel`.
- **Docs:** "Slack" under Data Connectors.

### granola

- **Code:** `granola.py`. API key saved as `{"token": ...}` in
  `<cfg>/connectors/granola.json`. `handle_callback` verifies it first with
  `GET /v1/notes?limit=1` and raises `GranolaKeyError` if it fails.
- **Endpoints:** base `https://public-api.granola.ai`, using `GET /v1/notes`
  (`page_size=30`, `cursor`, `created_after`) and `GET /v1/notes/{id}`, with a Bearer header.
  API version: v1, in the path.
- **Sync:** `since` becomes `created_after`, so a note edited after its first sync is not
  fetched again. `doc_id` is `granola:<id>`, with `thread_id` and `channel` set.
- **Docs:** "Granola".

### dropbox

- **Code:** `dropbox.py`. `handle_callback` checks a pasted "generated access token" with
  `_dropbox_api_check_token` (`POST /2/users/get_current_account`, no body, scope
  `account_info.read`; a 401 carries an `auth_apiv2.AuthError` tag such as
  `expired_access_token` or `missing_scope`) and only then saves `{"token": ...}` in
  `<cfg>/connectors/dropbox.json`; a refusal raises `DropboxTokenError`, whose message never
  includes the response body. There is no `OAuthProvider` and no refresh: `_call` turns a 401
  during sync into `ReconnectRequiredError`.
- **Auth URL:** `auth_url()` builds `https://www.dropbox.com/oauth2/authorize` with scopes
  `files.metadata.read` and `files.content.read`.
- **Endpoints:** `https://api.dropboxapi.com/2/files/list_folder` (`recursive=true`) and
  `/files/list_folder/continue`; `https://content.dropboxapi.com/2/files/download`. API
  version: 2, in the path.
- **Sync:**
  - `since` is ignored. The first sync is a full recursive listing; its final list cursor is
    reported in `sync_status()` and saved by SyncEngine, so later syncs call
    `/files/list_folder/continue` and get only changes. Deleted entries are skipped, not
    purged from the store.
  - Mid-listing it reports no cursor (SyncEngine's `reset_sync_cursor()` clears the last
    run's before each run), so a listing that fails restarts from the beginning, or from
    the cursor the run started with.
  - Only files whose extension is in `_TEXT_EXTENSIONS` are downloaded. A download that
    returns 409 is indexed as `[File: <name>]`; any other HTTP error (429, 5xx, 403), a
    transport error or a 401 fails the sync, so a placeholder never replaces indexed text.
  - `doc_id` is `dropbox:<path_lower>`.
- **Docs:** "Dropbox".

### spotify

- **Code:** `spotify.py`. Provider `OAUTH_PROVIDERS["spotify"]`:
  - `https://accounts.spotify.com/authorize` and `https://accounts.spotify.com/api/token`.
  - `token_auth="basic"`, CLI callback port 8888.
  - Scope: `user-read-recently-played`.
  - Credentials in `<cfg>/connectors/spotify.json`.
- **Endpoint:** `https://api.spotify.com/v1/me/player/recently-played` (`limit=50`,
  `after=<ms>`, defaulting to now − 1 day).
- **Sync:** `doc_id` is `spotify-<track>-<played_at>`.
- **Auth:** `_api_get` uses `call_with_token_refresh` with `_spotify_refresh_token`; a
  refused refresh raises `ReconnectRequiredError`.
- **Docs:** `morning-digest.md`.
- **Live test:** `TestSpotifyLive`.

### strava

- **Code:** `strava.py`. Provider `OAUTH_PROVIDERS["strava"]`:
  - `https://www.strava.com/oauth/authorize` and `https://www.strava.com/oauth/token`.
  - Scope: `activity:read_all`.
  - Credentials in `<cfg>/connectors/strava.json`.
- **Endpoint:** `https://www.strava.com/api/v3/athlete/activities` (`after=<epoch>`,
  defaulting to now − 7 days, `per_page=200`, `page=1..`; stops at a short page or after
  `_MAX_PAGES`).
- **Sync:** `doc_id` is `strava-<id>`. The timestamp is `start_date` (UTC):
  `start_date_local` carries a `Z` but is the athlete's wall-clock time.
- **Auth:** `_api_get` uses `call_with_token_refresh` with `_strava_refresh_token`.
- **Docs:** `morning-digest.md`.
- **Live test:** `TestStravaLive`.

### github_notifications

- **Code:** `github_notifications.py`. A personal access token goes through `set_token`,
  which checks it with one API call and then writes `{"token": ...}` to
  `<cfg>/connectors/github.json`.
- **Endpoint:** `https://api.github.com/notifications`, with
  `Accept: application/vnd.github+json` and `since=<iso>Z`. No `X-GitHub-Api-Version` header
  is pinned.
- **Sync:** `doc_id` is `github-notification-<id>`.
- **Docs:** `morning-digest.md`.

### oura

- **Code:** `oura.py`. A personal access token goes through `set_token`, which validates it
  with `personal_info` and writes `{"token": ...}` to `<cfg>/connectors/oura.json`.
- **Endpoints:** `https://api.ouraring.com/v2/usercollection/{sleep,daily_readiness,daily_activity,personal_info}`,
  with `start_date` (`since`, default now − 7 days) and `end_date`.
- **Sync:** `doc_id` is `oura-<type>-<day>`, and the content is the raw JSON item.
- **Docs:** `morning-digest.md`.
- **Live test:** `TestOuraLive`.

### weather

- **Code:** `weather.py`. `configure(api_key, location)` validates with a live request, then
  writes `{"api_key", "location"}` to `<cfg>/connectors/weather.json`.
- **Endpoints:** OpenWeather `https://api.openweathermap.org/data/2.5/weather` and
  `/data/2.5/forecast` (`q`, `appid`, `units=imperial`, `lang`, `cnt=4`).
  - The API version, 2.5, is in the path.
  - `_WeatherRequestLogFilter` redacts `appid` from httpx logs.
- **Sync:** `since` is ignored. It writes `weather-current-<location>` and
  `weather-forecast-<location>`.
- **Also used by:** the `get_weather` tool (`src/alp/tools/weather.py`).
- **Docs:** `morning-digest.md`, `tools.md`, `getting-started/configuration.md`.

### hackernews

- **Code:** `hackernews.py`; no credentials. `is_connected()` is always true.
- **Endpoints:** `https://hacker-news.firebaseio.com/v0/topstories.json` and
  `/item/{id}.json`.
- **Sync:** `since` is ignored. It fetches the top 5 stories as `hn-<id>`.
- **Docs:** `morning-digest.md`.

### news_rss

- **Code:** `news_rss.py`. `configure(feeds)` writes `{"feeds": [...]}` to
  `<cfg>/connectors/news_rss.json`.
- **Fetch:** stdlib `http.client`, pinned to addresses resolved and checked as public through
  `alp.security.ssrf`, with at most 5 redirects and 10 MB per feed. RSS and Atom are parsed
  with `xml.etree`.
- **Sync:** `doc_id` is `rss-<feed>-<title[:40]>`.
- **Sync `since`:** compared with the parsed date, which `_parse_pub_date` makes aware (a
  date without a zone is read as UTC).
- **Docs:** `morning-digest.md`.
- **UI:** generic panel with a feed-URL form.

### obsidian

- **Code:** `obsidian.py`, filesystem. The vault path comes from the constructor or from
  `set_path()`, which validates it with `_folder_settings.validate_folder` and saves it in
  `<cfg>/connectors/obsidian.json` (0600). `disconnect()` forgets it.
- **Sync:** walks `.md`, `.markdown` and `.txt`, skipping hidden folders and `_SKIP_DIRS`,
  and parses frontmatter into `metadata` (the pipeline never lets it overwrite provenance
  keys). `since` is compared with the file's tz-aware mtime. `doc_id` is
  `obsidian:<relative path>`.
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
- **Times:** each content line is labelled with the wall-clock time the export shows
  (`_Message.wall_time`); the document `timestamp` reads those times as the computer's local
  time and converts them to UTC (`to_utc`). A naive `since` is local time too.
- **Docs:** "WhatsApp" in `channels-and-connectors.md`. `docs/user-guide/channels.md` covers
  the WhatsApp *channels*.

### imessage

- **Code:** `imessage.py`, local, macOS only. Reads `~/Library/Messages/chat.db`, opened
  read-only through `file:...?mode=ro`. Needs Full Disk Access.
- **Sync:** one document per message, `imessage:<ROWID>`. `since` is applied per row (Apple
  epoch in nanoseconds).
- **Docs:** "iMessage". `disconnect()` cannot revoke access, because `is_connected()` only
  checks that the file exists.

### apple_notes

- **Code:** `apple_notes.py`, local, macOS, Full Disk Access. Reads
  `~/Library/Group Containers/group.com.apple.notes/NoteStore.sqlite` read-only.
- **Sync:** `ZICNOTEDATA.ZDATA` holds gzip-compressed protobuf, which is reduced to text.
  The modification date comes from `ZMODIFICATIONDATE1` or `ZMODIFICATIONDATE`.
  `doc_id` is `apple_notes:<identifier>`.
- **Docs:** "Apple Notes".

### apple_contacts

- **Code:** `apple_contacts.py`, local, macOS, Full Disk Access. Reads
  `~/Library/Application Support/AddressBook/AddressBook-v22.abcddb` and every
  `Sources/<UUID>/AddressBook-v22.abcddb`, all read-only.
- **Sync:** `since` is compared with `ZMODIFICATIONDATE`. `doc_id` is
  `apple_contacts:<unique id>`, with `doc_type=contact`.
- **Docs:** none.

### apple_calendar

- **Code:** `apple_calendar.py`, local, macOS, Full Disk Access. Reads
  `~/Library/Group Containers/group.com.apple.calendar/Calendar.sqlitedb` read-only.
- **Sync:** the window runs from now − `days_behind` (default 1) to now + `days_ahead`
  (default 7), and `since` filters it further. `doc_type=calendar_event`.
- **Tools:** the specs back the real tools `calendar_upcoming` and `calendar_search` in
  `src/alp/tools/apple_calendar.py`.
- **Docs:** none.

### apple_music

- **Code:** `apple_music.py`, local, macOS only (`sys.platform == "darwin"`). Runs
  AppleScript against Music.app through `osascript` (`subprocess`, 120 s timeout).
  `is_connected()` runs a library check with a 10 s timeout.
- **Sync:** `since` is compared with each track's played date. `doc_id` is a hash of name
  and artist, with `doc_type=track`.
- **Docs:** `morning-digest.md`.

### apple_health

- **Code:** `apple_health.py`, local. It prefers the HealthKit database
  `~/Library/Health/healthdb_secure.sqlite` and falls back to an export at
  `<cfg>/connectors/apple_health_export/export.xml`, parsed with `ET.iterparse`.
- **Sync:** daily documents, `apple_health-<steps|sleep|heart_rate|active_energy>-<day>`,
  plus `apple_health-workout-<digest>`.
- **Docs:** `morning-digest.md`.

## Known gaps (facts found in code, 2026-12-07)

Fixed gaps are removed from this list; `CHANGELOG.md` records them.

1. **Dropbox has no OAuth provider.** It stores a short-lived generated token (about 4 hours)
   and cannot refresh it. Its change cursor also skips `deleted` entries, so removed files
   stay indexed. No connector removes items deleted at the source.
2. **No incremental sync** for gcontacts, slack and the IMAP family: they re-read everything
   and rely on the pipeline's hash check. google_tasks lists every task and filters by
   `lastModified` locally.
3. **`SyncScheduler` is never started** outside tests; syncs run on demand.
4. **Hardcoded API versions likely to need upgrades:**
   - Notion `2022-06-28`; its docs link the 2025-09-03 data-source migration.
   - OpenWeather `data/2.5`.
   - People `v1`, Google MCP `/mcp/v1self`, Dropbox `2`, Strava `v3`, Oura `v2`, Spotify
     `v1`, Microsoft Graph `v1.0` and Hacker News `v0`, all as URL paths.
   - GitHub sends no `X-GitHub-Api-Version` header.
5. **The Google MCP servers are not offered as agent tools:** the MCP runtime's HTTP servers
   take a static bearer token, not a refreshing one.
6. **`reset_sync_cursor()` only knows `_last_cursor`.** SyncEngine clears the reported cursor
   before each run through `BaseConnector.reset_sync_cursor()`. A connector that reports its
   cursor from another attribute must override it, or reset that attribute at the top of
   `sync()` as Outlook does with `_status`; otherwise a cursor from an earlier run on the
   same instance can be checkpointed mid-run again.
7. **IMAP recognises three Microsoft domains only.** `_MICROSOFT_MAIL_DOMAINS` is outlook.com,
   hotmail.com and live.com. Other Outlook.com domains (msn.com, country domains) and
   Microsoft 365 custom domains fall back to `imap.<domain>`, and an entered
   `outlook.office365.com` host is tried even though Microsoft refuses password sign-in there.
8. **`DropboxConnector.auth_url()`** builds a URL with an empty `client_id` placeholder.
9. **The Gmail channel** (`src/alp/channels/gmail.py`) stays on `googleapiclient` and the
   Gmail REST API by design. The Gmail MCP server has `send_message` and `reply` only on
   `/mcp/v1`, where each send needs the user's approval through MCP form elicitation, which
   ALP's MCP client does not offer; `/mcp/v1self` has no tool that sends mail. Moving the
   channel needs elicitation support in ALP's MCP client first.

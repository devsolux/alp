---
name: data-connectors
description: >-
  Connectors for ALP ("Connectors" in the UI): the BaseConnector framework in
  src/alp/connectors, the /v1/connectors router, OAuth and token storage, the ingestion
  pipeline (chunk, embed, KnowledgeStore), the retrieval tools and the Connectors page. Use
  whenever you add, update, upgrade, debug or remove a connector: an upstream API or version
  change (Gmail, Notion-Version, Slack scopes), an OAuth flow or scope change, a sync, cursor
  or dedup bug, a KnowledgeStore schema change, or a connector dependency bump.
---

# Connectors for ALP

ALP registers **34 connectors**. Each one turns an outside source into `Document` objects
that are chunked and indexed into the local KnowledgeStore, gives agents live tools, or both
(gdocs, gsheets and gslides only give tools). Per-connector facts (endpoints,
versions, scopes, credential files, sync strategy, tests, docs, known gaps) are in
[`references/connectors.md`](references/connectors.md). Read the connector's entry there
before you change it, then confirm it against the code: the code is the source of truth.

## Map

| Path | Role |
|---|---|
| `src/alp/connectors/_stubs.py` | `BaseConnector`, `Document`, `Attachment`, `SyncStatus` |
| `src/alp/connectors/__init__.py` | Imports every connector module so `@ConnectorRegistry.register` runs |
| `src/alp/core/registry.py` | `ConnectorRegistry` (key = `connector_id`) |
| `src/alp/connectors/oauth.py` | `OAUTH_PROVIDERS` (google, microsoft, strava, spotify), `GOOGLE_ALL_SCOPES`, token files, code exchange, CLI callback server |
| `src/alp/connectors/google_auth.py` | Google sign-in helpers: `google_connected`, `google_auth_url`, `exchange_google_code`, `refresh_google_token` |
| `src/alp/connectors/google_mcp.py` | `GoogleMcpSession` for Google's Workspace MCP servers (401 renew, 403 setup error, 429 retry); the cached agent toolsets (`google_agent_tools`); `GoogleToolsConnector`, the base of tools-only Google sources |
| `src/alp/connectors/agent_tools.py` | `ConnectorTool`, `ConnectorToolError`, argument helpers, `ConnectorsSearchTool`, `connected_connector_tools`, `agent_connector_tools` |
| `src/alp/agents/tool_catalog.py` | `find_tools` and `call_tool`, advertised instead of the tools when there are too many |
| `src/alp/connectors/_local_access.py` | The opt-in of `local` connectors (`<config dir>/connectors/<id>.json`, `{"enabled": true}`): `grant`, `revoke`, `granted`, `connect_local` |
| `src/alp/connectors/_apple.py` | Shared Apple plumbing: `run_jxa` (osascript JXA), `open_readonly`, `store_problem`, `app_problem`, `connector_tool` |
| `src/alp/connectors/html_text.py` | `html_to_text`, shared by Gmail and Outlook |
| `sync_engine.py`, `scheduler.py` | Checkpointed sync (`<config dir>/sync_state.db`); `SyncScheduler` exists but nothing in `src/` starts it |
| `pipeline.py`, `chunker.py`, `embeddings.py` | Dedup, type-aware chunking, optional embedding |
| `store.py` | `KnowledgeStore` (`<config dir>/knowledge.db`, FTS5, `MIGRATIONS`) |
| `hybrid_search.py`, `retriever.py`, `embedding_store.py`, `reindex.py`, `attachment_store.py` | Retrieval, ColBERT cache, re-embedding, attachment blobs |
| `src/alp/server/connectors_router.py` | `/v1/connectors` endpoints, OAuth state and callback, background sync |
| `src/alp/connectors/purge.py` | `connector_sources`, `sources_to_purge`, `purge_connector_data`: the disconnect purge shared by the router and `alp connect --disconnect` |
| `src/alp/cli/connect_cmd.py` | `alp connect <id>`: per-auth-type flows, hidden prompts, `--token-env`/`--password-env`, exit 1 (refused) or 2 (usage) |
| `_folder_settings.py` | Saved folder for `filesystem` connectors (`<config dir>/connectors/<id>.json`, 0600): `validate_folder`, `save_folder`, `load_folder`, `forget_folder` |
| `frontend/src/types/connectors.ts` | `SOURCE_CATALOG` (cards, steps, fields, `group`) and API types |
| `frontend/src/lib/connectors-api.ts` | All `/v1/connectors` calls (through `apiFetch`) |
| `frontend/src/pages/ConnectorsPage.tsx` | Cards in Google, Apple and External sections (`connectorSections` in `components/setup/connector-ui.ts`), `GenericConnectPanel`, `LocalConnectButton`, `OAuthSetupNotice`, Gmail dual flow, the agent-tools disclosure |
| `frontend/src/lib/connector-icons.ts` | `connectorIcon(id)`, shared by the Connectors page and the agent's Connectors tab |
| `frontend/src/locales/translations.ts` | Translation rows: English key plus tr, de, fr, it, nl, ru, ar |
| `docs/user-guide/channels-and-connectors.md`, `docs/user-guide/morning-digest.md`, `docs/telemetry.md` | User docs and the network-connection table |

`<config dir>` is `$ALP_HOME`, else `$XDG_DATA_HOME/alp`, else `~/.alp` (`src/alp/core/paths.py`).

## Data flow

1. **Register.** A `BaseConnector` subclass carries `@ConnectorRegistry.register("<id>")` and
   is imported in `connectors/__init__.py` inside `try/except ImportError`. The router's
   `_ensure_connectors_registered()` reloads connector modules when tests cleared the registry.
2. **Connect.** `POST /v1/connectors/{id}/connect` takes `ConnectRequest` (`path`, `token`,
   `code`, `email`, `password`, `config`, `host`, `port`, `security`). The handler branches on
   `auth_type`, then on `connector_id`:
   - `filesystem`: `set_path(path)`, which validates the folder and saves it
     (`_folder_settings.py`), so it survives a restart.
   - `oauth`: a pasted `client_id:client_secret` returns `status: "oauth_required"`, then
     `POST /{id}/oauth/start` builds the consent URL with a single-use `state` (10 min) and
     `redirect_uri = <server>/v1/connectors/oauth/{provider}/callback`: one URI per provider,
     so every Google card shares one, and the state records the card that started the flow.
     The callback is exempt from API-key auth, so the state is what authenticates it. For
     a provider with `pkce=True` (Microsoft) the consent URL also carries an `S256` code
     challenge, and the state keeps the verifier for the exchange. It exchanges the code in
     a threadpool, checks `require_access_token`, and writes the token payload to every
     `provider.credential_files`. Otherwise `email`+`password` call `connect_with_credentials`
     (IMAP family) and `code`/`token` go to `handle_callback` (the UI always sends `code`).
   - `github_notifications`, `oura`: `set_token`. `weather`: `configure(api_key, location)`.
     `news_rss`: `configure(feeds)`. Any other `local` connector takes no credential: the
     click is the user's opt-in. `_local_access.connect_local` stores it, then calls
     `local_setup_problem()` and `is_connected()`; on a problem it deletes the opt-in again
     and the 400 says what to fix. `alp connect <id>` does the same. Any other connector
     answers 400; the router never writes a connector's private fields.
   - Every handler is a plain `def`, so FastAPI runs it in the threadpool: connect,
     disconnect and the OAuth callback validate over the network, and listing, detail and
     sync status call `is_connected()`/`sync_status()` (Apple Music runs osascript).
     Lifecycle handlers share `_serialized_sync`. Never make one `async def`.
   - When connected, a background sync starts at once, unless the connector has
     `syncs = False`.
3. **Sync.** `_start_sync` runs `SyncEngine.sync(connector, cancel_event)` in a daemon thread.
   It calls `connector.sync(since=..., cursor=...)`, feeds batches of 100 to
   `IngestionPipeline.ingest`, and checkpoints after each batch.
   - `since` is the **start time of the last successful sync**, tz-aware UTC, or `None` on a
     first sync or after a disconnect.
   - `cursor` is the stored checkpoint cursor: what the connector reported in
     `sync_status().cursor` after the last ingested batch, or on completion of the last
     successful sync. Report a position only once every document before it has been yielded
     (set a page token after the page's documents, not before). Report `None` when pagination
     ends, unless the cursor means "changes since" (Dropbox's list cursor). A page token must
     belong to the same query: `gcalendar` reports none because its tokens are per calendar.
     Keep the position in `self._last_cursor`: SyncEngine calls
     `BaseConnector.reset_sync_cursor()` before each run, so a cursor an earlier run left on
     the instance (the router keeps instances across a disconnect) is never checkpointed. A
     connector that reports it from another attribute overrides that method.
   - A run that started from a saved cursor and failed before yielding anything drops the
     cursor, so an expired token can't block later syncs.
   - Cancellation is checked between yielded documents. Disconnect waits 5 s, then returns 409.
4. **Ingest.** `IngestionPipeline` skips repeated `doc_id`s within a call and prefixes
   `thread_id` with `{source}:`. It derives `source_id` from a `{source}:` prefix of `doc_id`
   when unset, then chunks by `doc_type` (`SemanticChunker`, 512 tokens):
   - `event`, `contact`: one chunk.
   - `email`: split on reply boundaries.
   - `message`: split on blank lines.
   - anything else: split on `##` headings.

   It compares chunk hashes with the stored ones: an unchanged document is skipped, a changed
   one is deleted and rewritten. Chunks are embedded only when `available_embedder()` (Ollama)
   is up. The router and CLI build the pipeline without an `AttachmentStore`, so
   `Document.attachments` are not indexed there.
5. **Store.** `KnowledgeStore.store()` writes `knowledge_chunks` with the FTS5 index. The
   unique key is `(source, source_id, chunk_index)`.
6. **Retrieve.**
   - The `knowledge_search` tool uses `TwoStageRetriever` (BM25 plus an optional ColBERT
     rerank). The `knowledge_sql` and `scan_chunks` tools query `KnowledgeStore` directly.
   - `HybridSearch` (BM25 and cosine, fused with RRF) serves `/api/research` and `alp ask`.
   - Live callers bypass the store: `digest_collect` calls `connector.sync(since=<naive now -
     hours>)` and passes `unread_only=True` to Gmail; `proactive_tools` call Gmail
     `delete_message`/`archive_message` and Calendar `accept_event`/`decline_event`;
     `get_weather` calls `weather.fetch_weather`.
7. **Status and disconnect.** `GET /{id}/sync` merges `sync_status()` with the SyncEngine
   checkpoint, which supplies `items_synced` and `last_sync`. Disconnect cancels the worker,
   calls `disconnect()`, then `purge.purge_connector_data`: it resets the checkpoint and runs
   `delete_by_sources(knowledge_sources())`, restoring the checkpoint if the delete fails. It
   keeps any source shared with another connected connector: `gmail` and `gmail_imap` both
   write `source="gmail"`. `alp connect --disconnect` runs the same routine (exit 1 on
   failure); it cannot stop a sync running inside `alp serve`.

## Agent tools (`agent_tools()`)

`BaseConnector.agent_tools()` returns live, executable tools that every tool-using managed
agent gets while the connector is connected. The framework is
`src/alp/connectors/agent_tools.py`:

- A tool is a `ConnectorTool`: name `^[a-z0-9_]{1,64}$` prefixed with the connector id or
  product (`apple_reminders_create`, `gmail_create_draft`), a JSON-schema `parameters`
  object, a `handler(**kwargs)` that returns text or a JSON-serializable value, and
  `writes=True` when it changes data in the service. The spec carries `readOnlyHint`/
  `destructiveHint`, `category="connector"` and `required_capabilities=["tool:invoke"]`.
- Handlers validate their arguments (`require_str`, `optional_str`, `bounded_int`,
  `optional_bool`) and raise `ConnectorToolError` for a failure the model should read.
  `ConnectorTool.execute` binds the arguments to the handler's signature first, so only a
  mismatch there reads "Invalid arguments"; any other exception (a `TypeError` inside the
  handler too) is logged and becomes a short, token-free failure.
- No tool sends a message to other people (email, chat, SMS): agents create drafts. Such
  actions need the user's approval, which agent tool calls do not have.
- `agent_tools()` runs on every agent turn: keep it cheap. Network listing must be cached
  (the Google MCP toolsets list `tools/list` with a TTL and a failure backoff).
- A connector with `syncs = False` only gives tools (Google Docs, Sheets, Slides): its
  `sync()` yields nothing and the router never starts a sync for it.
- `connected_connector_tools()` collects every connected connector's tools plus
  `connectors_search` (full-text search over the KnowledgeStore, per connector or all). It
  checks `is_connected()` and lists `agent_tools()` on up to 8 threads, keeps the order by
  connector id, skips a connector whose listing fails and drops a duplicate name (first
  wins).
  `agent_connector_tools()` honors the agent config `connector_tools = false`; the streaming
  route (`agent_manager_routes.py`) and `agents/executor.py` pass them to
  `resolve_agent_tools(connector_tools=...)`.
- When an agent's connector and MCP tools exceed `[tools] max_advertised_tools` (40), the
  resolver advertises `find_tools` and `call_tool` (`agents/tool_catalog.py`) in their
  place; `call_tool` requires every capability of the tools it can run.
- `GET /v1/connectors/{id}` returns `tools: [{name, description, writes}]` and `syncs`.

## Contract every connector honors

- **Identity.**
  - `connector_id` equals the registry key, and `display_name` is set.
  - `auth_type` is one of `"oauth"`, `"token"`, `"local"` or `"filesystem"`.
  - Set `indexed_sources` when the connector writes `source` values other than its id.
    `knowledge_sources()` drives chunk counts and the purge on disconnect.
- **`is_connected()`** is cheap, local and never raises: no network calls. It answers whether
  credentials, a path or a database are present. A `local` connector (but `news_rss`) checks
  `_local_access.granted(id)` first: finding the data says nothing about the user's consent.
- **`local_setup_problem()`** (`local` connectors) names, without a network call, what keeps
  ALP from reading the source (Full Disk Access, a missing app or database, not a Mac), or
  returns `None`. Use `_apple.store_problem` or `_apple.app_problem` for Apple sources.
- **`disconnect()`** deletes only this connector's credentials (a `local` connector's
  opt-in, through `_local_access.revoke`) and is idempotent. The router purges indexed data.
- **`sync()`**
  - It is a generator that yields as it goes, and every HTTP call has a timeout (the code
    uses `timeout=30.0`).
  - It raises on auth and HTTP errors and keeps the status code in the message, so
    `_sync_error_message` can map 401, 403, 429 and timeouts. It never swallows an error
    into an empty sync, and never indexes a placeholder in place of content it failed to
    fetch (a later sync would replace indexed text with it).
  - A credential that no longer works and cannot be refreshed raises
    `oauth.ReconnectRequiredError(display_name, problem)`; the router shows its message
    unchanged. OAuth connectors call the API through `oauth.call_with_token_refresh`, which
    refreshes once after a 401 (`refresh_stored_token`, one lock per token file).
  - It accepts naive and tz-aware `since` and normalizes with `to_utc()` from `_stubs.py`
    before comparing or formatting (a naive value is local time). SyncEngine passes aware
    values; `digest_collect` passes naive local ones. Never `replace(tzinfo=...)` a `since`.
- **`Document` provenance**
  - `doc_id` is stable across syncs, preferably `f"{source}:{native_id}"`. Changing its
    format re-keys every row.
  - `source` must be in `knowledge_sources()`, and `source_id` is the native id.
  - `doc_type` selects the chunk strategy.
  - `timestamp` is tz-aware UTC. The pipeline stores `isoformat()` exactly as given.
  - Fill `participants` (normalized addresses), `participants_raw`, native `thread_id`,
    `channel` and a deep-link `url`.
  - `metadata` is JSON-serializable. The pipeline adds it with `setdefault`, so the
    provenance keys (`title`, `author`, `source`, `source_id`, `doc_type`, `url`,
    `thread_id`, `channel`) always win; user-written keys such as Obsidian frontmatter can't
    replace them. Don't use those names for metadata you need.
- **Untrusted input.** Service content, filenames and user-supplied hosts are data. Strip
  HTML to text (`html_text.html_to_text`). Escape anything rendered as HTML (the OAuth
  result pages use `html.escape`). Reject private addresses and pin DNS for user-chosen
  endpoints (`imap.validate_imap_endpoint`, `news_rss._resolve_host_addresses` with
  `alp.security.ssrf`). Cap response sizes and redirects.
- **No blocking I/O on the event loop.** Connectors are synchronous (`httpx` sync client,
  `sqlite3`, `subprocess`). Call them only from the sync worker or through
  `starlette.concurrency.run_in_threadpool`.
- **Secrets.**
  - Persist only through `oauth.save_tokens` or `alp.security.file_utils.secure_write_json`
    (mode 0600) under `<config dir>/connectors/<file>.json`.
  - Never log a token, or a URL or exception text that carries one. `weather.py` redacts
    `appid` with a logging filter, and the Google refresh logs nothing from the token
    response.
  - Keep secrets out of `Document` and `metadata`.
- **Network.** Every endpoint a connector calls is listed in its catalog entry and is covered
  by `docs/telemetry.md`.

## Upgrade a connector

Typical triggers: an API version bump, an endpoint deprecation, a scope or OAuth change, or a
new dependency version.

1. **Read first:** the catalog entry, the module, its tests, the router branches for its id,
   its `SOURCE_CATALOG` entry and its docs section.
2. **Read the upstream changelog**, deprecation notice and migration guide for the exact
   target version. Never guess an endpoint, version string, scope or field name; quote the
   upstream page in your report.
3. **Change the constants** where they are defined, and adapt parsing and pagination to
   match. Examples: `_NOTION_VERSION`, `_GITHUB_API_VERSION`, `_*_API_BASE`,
   `GOOGLE_ALL_SCOPES`, `GOOGLE_MCP_SERVERS` and `OAUTH_PROVIDERS[...]`,
   `MICROSOFT_MAIL_SCOPES`, `_SLACK_USER_SCOPES`, `_DROPBOX_SCOPES`, People `personFields`.
4. **OAuth and scope changes need re-consent.** Existing token files keep their old grant,
   and refreshing does not add scopes.
   - One Google consent covers nine connectors (`gdrive`, `gcalendar`, `gcontacts`, `gmail`,
     `google_tasks`, `gchat`, `gdocs`, `gsheets`, `gslides`), and the token is copied to the
     ten `credential_files` (`google.json` plus one per connector). Each connector reads only
     its own file, with no fallback to `google.json`. Changing `GOOGLE_ALL_SCOPES` therefore
     means every Google connector must reconnect.
   - Slack scopes are user scopes (`xoxp-`): add them to the Slack app, reinstall it and paste
     the new token.
   - Update the UI steps, the docs, and an upgrade step under `CHANGELOG.md` `[Unreleased]`
     that says disconnect and reconnect (this purges and re-indexes the connector's data).
5. **Document shape.** If `doc_id`, `source` or `source_id` changes, the old rows are not
   replaced and duplicate the new ones. Purge them (disconnect) or ship a migration, and say
   so in the changelog.
6. **KnowledgeStore schema.**
   - Append `Migration(n + 1, ...)` to `store.MIGRATIONS`. Use `conn.execute` only. Never edit,
     renumber or remove a released step.
   - Extend `tests/connectors/test_store_migrations.py` with
     `tests/core/sqlite_migration_checks.py`: a fresh file, an upgrade from every version and
     an idempotent rerun.
   - `sync_state.db`, `attachments.db` and the ColBERT index use unversioned
     `CREATE TABLE IF NOT EXISTS`. Ask before you change their schema.
7. **Dependencies.** Connectors use only the stdlib and `httpx` (a core dependency). Adding
   an SDK or changing a version floor needs maintainer approval: load the
   `dependency-and-runtime-standards` skill
   (`.agents/skills/dependency-and-runtime-standards/SKILL.md`) and follow it. The lockfiles
   are regenerated, never hand-edited.
8. **Tests.**
   - Tests patch the module-level `_<svc>_api_*` helpers with inline payload dicts. There are
     no recorded fixture files. The Google MCP connectors patch their `_<product>_mcp`
     factory with `tests/connectors/google_mcp_fake.FakeGoogleMcp`. Apple connectors use
     `apple_fakes.py` (`FakeScripts` for the `_<app>_api` helper, `fresh_opt_in`) and the IMAP family `imap_fake.py`.
   - Copy payload shapes from the upstream reference, keep them minimal, and include no real
     tokens or personal data.
   - Cover pagination, naive and aware `since`, the 401 refresh path, 429 and 403 handling, and
     a regression test for the change.
9. **Live check (optional, manual).**
   - `cloud` and `live` tests are excluded from `make test`.
   - `tests/conftest.py` points `ALP_HOME` at a fresh temp dir, so tests that rely on default
     credential paths cannot see real credentials. Pass an explicit path, or check with a
     short script outside pytest.
   - Report what you could not verify live.
10. **Docs.**
    - The connector's section in `docs/user-guide/channels-and-connectors.md`, or
      `morning-digest.md` for the digest-only sources.
    - `docs/telemetry.md`, if the hosts or the trigger changed.
    - `CHANGELOG.md` under `[Unreleased]`.
    - The `SOURCE_CATALOG` text, plus translation rows for every changed string.

## Add a connector

1. **Module.** Create `src/alp/connectors/<module>.py`.
   - Module-level `_<svc>_api_*` functions (patchable, with timeouts).
   - The class with the four abstract methods, plus `agent_tools()` with the connector's
     read and write tools (see "Agent tools" above).
   - Credentials in `<config dir>/connectors/<id>.json`.
   - A `local` connector stores nothing there itself: that file is its opt-in. Its
     `is_connected()` checks `_local_access.granted(id)` before looking for the data, its
     `disconnect()` calls `_local_access.revoke(id)`, and it overrides
     `local_setup_problem()` (Apple sources through `_apple.store_problem` or
     `_apple.app_problem`).
   - A source that only gives tools sets `syncs = False` (Google: subclass
     `GoogleToolsConnector`).
2. **Registration.** Add the import to `connectors/__init__.py`. If the module is
   infrastructure and must not be reloaded, extend the exclusion list in
   `_ensure_connectors_registered`.
3. **Authentication.**
   - A standard authorization-code flow gets an `OAuthProvider` (endpoints, scopes,
     `token_auth`, `extra_auth_params`, `connector_ids`, `credential_files`, and `pkce=True`
     when the provider supports PKCE). Build consent URLs with `oauth.consent_url()`.
   - A pasted credential is verified inside `handle_callback` against a cheap endpoint before
     anything touches disk (Slack `auth.test`, Granola `GET /v1/notes`).
4. **Router.** Inputs beyond token, path or email+password need an explicit branch in
   `connect_connector`. Validate every field on the server. The handler is a plain `def`, so
   network validation already runs in the threadpool.
5. **Frontend.**
   - A `SOURCE_CATALOG` entry with its `group` (`google`, `apple` or `external`) and a
     description: without one the card shows "Not connected". Give it `steps` (and
     `inputFields`) for the catalog form, or leave the steps out to use `GenericConnectPanel`
     (it handles `local`, `token` and `oauth`, the RSS feed list and the OAuth setup
     notice); the agent's Connectors tab then points to the Connectors page. A `local`
     connector without `inputFields` gets the bare Connect button
     (`connectsWithoutCredentials`).
   - An entry in `frontend/src/lib/connector-icons.ts`, and the `auth_type` union if needed.
   - A row in `translations.ts` for every new non-brand string (seven columns:
     tr, de, fr, it, nl, ru, ar; the key is English).
   - `i18n.test.tsx` only checks literal `t('...')` calls. Catalog strings pass through
     `t(variable)`, so check them yourself.
6. **Tests.** `tests/connectors/test_<module>.py` (including each agent tool's handler), the lists in `test_connector_health.py`,
   and router cases in `tests/server/test_connectors_router.py` for any new branch.
7. **Docs.** A docs section, a `docs/telemetry.md` entry and a changelog **Added** line.

**Remove a connector:**

- Delete the module, its import, its provider entry and router branches, its catalog,
  `connector-icons.ts` and translation rows, its tests and docs.
- Add a changelog **Removed** entry. Indexed rows stay in `knowledge.db`, and the
  credential file or local opt-in `<config dir>/connectors/<id>.json` stays on disk, until
  the user disconnects, so give that step (disconnect before upgrading).
- No aliases.

## Commands

```bash
# One connector (test files are named after the module, e.g. test_slack_connector.py)
LANGUAGE=en uv run pytest tests/connectors/test_notion.py -q
# Framework: pipeline, sync, store, migrations, OAuth, router
LANGUAGE=en uv run pytest tests/connectors/test_pipeline.py tests/connectors/test_sync_engine.py \
  tests/connectors/test_incremental_sync.py tests/connectors/test_store.py \
  tests/connectors/test_store_migrations.py tests/connectors/test_oauth_flow.py \
  tests/connectors/test_connectors_router_oauth.py tests/server/test_connectors_router.py \
  tests/connectors/test_agent_tools.py tests/connectors/test_local_access.py -q
# Whole connector suite, as make test selects it
LANGUAGE=en uv run pytest tests/connectors -q -m "not live and not cloud and not hub"
# Opt-in live tests (real credentials; see step 9 above)
LANGUAGE=en uv run pytest tests/connectors/test_new_connectors_live.py -m cloud -v
# Connectors UI
cd frontend && npx vitest run src/pages/ConnectorsPage.i18n.test.tsx \
  src/pages/ConnectorsPage.lifecycle.test.tsx src/lib/connectors-api.auth.test.ts src/lib/i18n.test.tsx
```

Gates: `make lint test` for Python, plus `make frontend` if `frontend/` changed and
`make docs` if `docs/` changed. When the task includes a push, skip them: the push runs
`make ci`. Report every check you ran and every one you could not run.

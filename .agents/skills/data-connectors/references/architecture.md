# Connector framework

How the connector framework is put together: the files, the data flow from connect to
disconnect, and how agent tools reach an agent. `SKILL.md` defines `<config dir>` and the
contract every connector honors. When the code and this file disagree, the code wins. Update
this file in the same change.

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
| `src/alp/connectors/_read_items.py` | The cursor of connectors that list their whole source: `{item: version}` of what was read (Calendar, Mail, Notes, Reminders, Health, iCloud Drive, Obsidian, WhatsApp, RSS) |
| `sync_engine.py`, `scheduler.py` | Checkpointed sync (`<config dir>/sync_state.db`) and `sync_error_message`, the text a failed sync shows; `SyncScheduler` exists but nothing in `src/` starts it |
| `pipeline.py`, `chunker.py`, `embeddings.py` | Dedup, type-aware chunking, optional embedding |
| `store.py` | `KnowledgeStore` (`<config dir>/knowledge.db`, FTS5, `MIGRATIONS`) |
| `hybrid_search.py`, `retriever.py`, `embedding_store.py`, `reindex.py`, `attachment_store.py` | Retrieval, ColBERT cache, re-embedding, attachment blobs |
| `src/alp/server/connectors_router.py` | `/v1/connectors` endpoints, OAuth state and callback, background sync |
| `src/alp/connectors/purge.py` | `connector_sources`, `sources_to_purge`, `purge_connector_data`: the disconnect purge shared by the router and `alp connect --disconnect` |
| `src/alp/cli/connect_cmd.py` | `alp connect <id>`: per-auth-type flows, hidden prompts, `--token-env`/`--password-env`, exit 1 (refused) or 2 (usage); `--sync` (one source or every connected one, exit 1 when one fails); `--list` with the last sync from the checkpoints |
| `_folder_settings.py` | Saved folder for `filesystem` connectors (`<config dir>/connectors/<id>.json`, 0600): `validate_folder`, `save_folder`, `load_folder`, `forget_folder` |
| `frontend/src/types/connectors.ts` | `SOURCE_CATALOG` (cards, steps, fields, `group`) and API types |
| `frontend/src/lib/connectors-api.ts` | All `/v1/connectors` calls (through `apiFetch`) |
| `frontend/src/pages/ConnectorsPage.tsx` | Cards in Google, Apple and External sections (`connectorSections` in `components/setup/connector-ui.ts`), `GenericConnectPanel`, `LocalConnectButton`, `OAuthSetupNotice`, Gmail dual flow, the agent-tools disclosure |
| `frontend/src/lib/connector-icons.ts` | `connectorIcon(id)`, shared by the Connectors page and the agent's Connectors tab |
| `frontend/src/locales/translations.ts` | Translation rows: English key plus de, tr, es, fr, ar |
| `docs/user-guide/channels-and-connectors.md`, `docs/user-guide/morning-digest.md`, `docs/telemetry.md` | User docs and the network-connection table |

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
     successful sync. The cursor rules in the `SKILL.md` contract say what a connector may
     report there.
   - A run that started from a saved cursor and failed before yielding anything drops the
     cursor, so an expired token can't block later syncs. A connector with
     `cursor_expires = False` (its cursor lists what was read) keeps it.
   - The checkpoint's `error` is the failure of a failed run, or, after a completed one, what
     the connector reports in `sync_status().error`: a part it could not read, such as one of
     several feeds. Clear that attribute at the start of `sync()`.
   - Cancellation is checked between yielded documents. Disconnect waits 5 s, then returns 409.
4. **Ingest.** `IngestionPipeline` replaces lone surrogates in every text field with U+FFFD
   (UTF-8, and so SQLite, can't hold them), skips repeated `doc_id`s within a call and prefixes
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

## Agent tools

`BaseConnector.agent_tools()` returns live, executable tools that every tool-using managed
agent gets while the connector is connected. The rules for writing one are under "Agent
tools" in the `SKILL.md` contract. The framework is `src/alp/connectors/agent_tools.py`:

- A connector with `syncs = False` only gives tools (Google Docs, Sheets, Slides): its
  `sync()` yields nothing and the router never starts a sync for it.
- `connected_connector_tools()` collects every connected connector's tools plus
  `connectors_search` (full-text search over the KnowledgeStore, per connector or all). It
  checks `is_connected()` and lists `agent_tools()` on up to 8 threads, keeps the order by
  connector id, skips a connector whose listing fails and drops a duplicate name (first
  wins).
- `agent_connector_tools()` honors the agent config `connector_tools = false`; the streaming
  route (`agent_manager_routes.py`) and `agents/executor.py` pass them to
  `resolve_agent_tools(connector_tools=...)`.
- When an agent's connector and MCP tools exceed `[tools] max_advertised_tools` (40), the
  resolver advertises `find_tools` and `call_tool` (`agents/tool_catalog.py`) in their
  place; `call_tool` requires every capability of the tools it can run.
- `GET /v1/connectors/{id}` returns `tools: [{name, description, writes}]` and `syncs`.

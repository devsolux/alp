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
(gdocs, gsheets and gslides only give tools). `<config dir>` is `$ALP_HOME`, else
`$XDG_DATA_HOME/alp`, else `~/.alp` (`src/alp/core/paths.py`).

Read the reference that covers what you change, then confirm it against the code: the code is
the source of truth.

| Reference | Read it before you change |
|---|---|
| [`references/connectors.md`](references/connectors.md) | A connector. Its entry lists the endpoints, versions, scopes, credential files, sync strategy, tests, docs and known gaps |
| [`references/architecture.md`](references/architecture.md) | The framework, router, sync, ingestion, store, retrieval or agent-tool plumbing. It has the file map, the data flow from connect to disconnect, and how agent tools reach an agent |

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
    `sync_engine.sync_error_message` can map 401, 403, 429 and timeouts. It never swallows
    an error into an empty sync, and never indexes a placeholder in place of content it
    failed to fetch (a later sync would replace indexed text with it).
  - A credential that no longer works and cannot be refreshed raises
    `oauth.ReconnectRequiredError(display_name, problem)`; the router shows its message
    unchanged. OAuth connectors call the API through `oauth.call_with_token_refresh`, which
    refreshes once after a 401 (`refresh_stored_token`, one lock per token file).
  - It accepts naive and tz-aware `since` and normalizes with `to_utc()` from `_stubs.py`
    before comparing or formatting (a naive value is local time). SyncEngine passes aware
    values; `digest_collect` passes naive local ones. Never `replace(tzinfo=...)` a `since`.
  - **Cursor.** Report a position in `sync_status().cursor` only once every document before
    it has been yielded (set a page token after the page's documents, not before). Report
    `None` when pagination ends, unless the cursor means "changes since" (Dropbox's list
    cursor). A page token must belong to the same query: `gcalendar` reports none because
    its tokens are per calendar. Keep the position in `self._last_cursor`: SyncEngine calls
    `BaseConnector.reset_sync_cursor()` before each run, so a cursor an earlier run left on
    the instance (the router keeps instances across a disconnect) is never checkpointed. A
    connector that reports it from another attribute overrides that method.
  - **Late items.** Compare `since` with the time an item *arrived* (Gmail's `internalDate`,
    IMAP's `INTERNALDATE`), never with a date of its own: one sent, edited or copied with an
    older date would be skipped for good. A source without an arrival time that is listed in
    full each run reports what it has read as its cursor (`_read_items.py`: item to version),
    reads everything else, and filters by `since` only without a cursor (the digest). It sets
    `cursor_expires = False`, so SyncEngine keeps the cursor after a failed run.
  - A document that sums up a period (a day's steps) is always built from the whole period.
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
- **Agent tools** (`agent_tools()`, built with `src/alp/connectors/agent_tools.py`).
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
   - `sync_state.db` has its own history in `sync_engine.MIGRATIONS`, tested in
     `tests/connectors/test_sync_state_migrations.py`.
   - `attachments.db` and the ColBERT index use unversioned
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
     read and write tools (see "Agent tools" in the contract above).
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

Then run Ruff on the changed files, and `make docs` if `docs/` changed. The full checks belong to
a release: do not run them for a commit, a push or at the end of a task. Report every check you ran
and every one you could not run.

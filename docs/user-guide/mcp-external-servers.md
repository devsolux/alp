# External MCP Servers

ALP agents can use tools from external
[Model Context Protocol (MCP)](https://modelcontextprotocol.io/) servers: file
systems, Git, web fetchers, search engines, Home Assistant, databases or your
own services. ALP is an MCP client. It speaks exactly one protocol revision,
**MCP 2026-07-28**, over **stdio** (a local program) and **Streamable HTTP**
(a URL). A server that supports only earlier revisions (the ones that start
with an `initialize` handshake) is reported as incompatible with the code
`unsupported_protocol`; ALP never falls back to an older revision. Update such
a server, then test it again.

This page is about ALP using other servers' tools. To let another MCP client
(Claude Code, Codex CLI and others) use ALP's tools, see
[Use ALP from another MCP client](mcp-server.md).

There are two ways to add a server, and they differ in who may use it:

| | MCP Servers page (web UI, desktop app) | `alp add` / `[tools.mcp] servers` |
|---|---|---|
| Who uses it | Only managed agents you **grant** it to | The server's own chat agent, `alp ask` and `alp chat`; managed agents only when you grant it to them |
| Tool choice | Per server (`include_tools` / `exclude_tools`), then per agent grant: all tools or a selection | Per server: `include_tools` / `exclude_tools`, then per agent grant |
| Secrets | Owner-only secret file, never shown again | In the servers JSON file (owner-only) |
| Editing | In the UI | `alp add`, or edit the file; read-only in the UI |

Directories such as [mcpservers.org](https://mcpservers.org) and the
[official MCP Registry](https://registry.modelcontextprotocol.io) list servers.
Each entry tells you the command (`npx …`, `uvx …`, `docker run …`) or the URL
to enter in ALP.

## The MCP Servers page

Open **MCP Servers** in the sidebar (just above **Connectors**). The page lists
every server with its transport, **Active** or **Inactive**, its health
(unchecked, connecting, connected or error) and how many tools it offers.
Servers from `config.toml` appear too, marked as read-only.

**Add server** asks for:

- **stdio:** a name, the program and its arguments (one per row, passed to
  the program exactly as entered, never through a shell), an optional working
  directory and environment variables. Variable values are secrets.
- **Streamable HTTP:** a name, the full `http://` or `https://` URL and,
  optionally, a bearer token.
- Optional tool filters. A tool on the exclude list is never offered, even if
  it is also on the include list.

**Test connection** starts a temporary connection, asks the server which
revisions it supports (`server/discover`) and lists the server's tools. It calls no tool and saves nothing. **Refresh tools**
reconnects a saved server and lists its tools again. You rarely need it: tool
lists also update on their own (see [Connection behavior](#connection-behavior)).

**Check for Updates** looks up the newest release of every server that runs an
npm or PyPI package (see [Package updates](#package-updates)) and shows the
result on each card. **Update to …** pins a UI-managed server to that release;
a major update asks first. Servers from `config.toml` show the
`alp add --update` command instead.

New servers are **Active**, but no agent uses one until you grant it on that
agent's **MCP Servers** tab. **Deactivate** keeps the server's settings and the
agents' grants but disconnects it and withholds its tools from every agent.
**Remove** deletes the server, every agent's grant of it and every skill slot
bound to it; the confirmation lists the agents that lose access.

Adding, editing, activating or deactivating, updating and removing a server
need the [operator session](approvals.md#what-needs-the-operator-session)
(**Settings → Operator**). A change reaches every agent the server is granted
to: an edited command or URL is what those agents run on their next call.
Signed out, the page says so and links to Settings, and a refused save shows
the same link in the dialog. On a server that offers no operator sessions
these buttons are off; change servers in `config.toml` instead (see
[`alp add` and config servers](#alp-add-and-config-servers)). **Test
connection**, **Refresh tools** and **Check for Updates** need only the API
key, because they save no settings.

### A server's tools in each agent

Open an agent and its **MCP Servers** tab (just before **Connectors**). It lists
the servers granted to the agent, the other servers, and the servers from
`config.toml`. From there you can:

- **Grant** a server to this agent, or **Revoke** it;
- turn a granted server off for this agent only (the switch), and on again;
- choose **All permitted tools** (every tool the server's filters permit,
  including tools it adds later) or **Selected tools**. *Selected* with nothing
  checked gives the agent no tools from that server;
- create a new server, which is granted to this agent only, or edit a server's
  connection. The server is shared, so the dialog lists the other agents the
  change affects.

Changes wait until you choose **Review Changes**; ALP shows its plan and applies
it with **Apply Changes**, which needs the
[operator session](approvals.md#what-needs-the-operator-session) (**Settings →
Operator**). The tab shows the state of each granted server for
the agent, for example *off for this agent*, *server inactive*, *can't connect*
(with the connection error) or *no tools*. The CLI does the same with
`alp agents grant` and `alp agents revoke` ([CLI](cli.md#alp-agents)).

Each server keeps one connection per ALP process, shared by its agents.

### What an agent can use

A managed agent gets a tool from a server when all of these hold:

1. the agent holds a grant of the server, and the grant is on;
2. the server is active and reachable;
3. the server's include/exclude filters permit the tool;
4. the grant's tool selection includes it (or is *All permitted tools*, the
   default);
5. the agent's type uses tools, and its config does not set `mcp_tools = false`.

ALP checks this again right before every call. A run that started before you
revoked or turned off a grant, deactivated the server or narrowed the selection
cannot call that server's tools afterwards: the call returns `access_revoked`.
Every call of an MCP tool also asks for your approval first, unless you trust
the tool as a read ([Approvals](approvals.md#effects)). A call that was already running finishes; its
effects on the server cannot be undone. ALP never retries a failed tool call
by itself, because the server may already have carried it out.

Tools of UI-managed servers are offered to the model as
`mcp_<server id>_<tool>` (at most 64 characters), with the server's name in the
description, so two servers can both offer a tool named `echo`. Renaming a
server does not change its ID, its tool names or the agents' grants of it.
Servers from `config.toml` keep their own tool names.
When an agent's connector and MCP tools are more than
`[tools] max_advertised_tools` (40 by default), the model finds them with
`find_tools` and runs them with `call_tool` instead of seeing each one; see
[Configuration](../getting-started/configuration.md).

An archived agent uses no server and can't be changed; its grants are kept.

Agent types that drive an external program (`claude_code`, `opencode`) do not
call ALP tools. The tab says so, and their runs skip MCP discovery.

## `alp add` and config servers

`alp add` saves a server for the server's chat agent, `alp ask` and `alp chat`;
a managed agent uses it once you grant it (`alp agents grant AGENT --config-mcp
NAME`). It writes the file that
`[tools.mcp] servers` names (`mcp-servers.json` in the ALP home directory,
created owner-only) and sets `servers = "mcp-servers.json"` in `config.toml`
when nothing is configured yet.

```bash
alp add --list                              # templates and configured servers
alp add filesystem ~/Documents ~/Projects   # folders the server may use
alp add fetch
alp add brave-search                        # asks for BRAVE_API_KEY
alp add github                              # asks for a personal access token
alp add tickets --command uvx -- tickets-mcp --readonly
alp add docs --url https://mcp.example.com/mcp --token-env DOCS_TOKEN
alp add --update --check                    # show newer package releases
alp add --update                            # apply them (asks first)
alp add filesystem --remove
```

| Template | Server |
|---|---|
| `filesystem` | Read, write and search files in the folders you name |
| `memory` | Knowledge-graph memory in a local file |
| `sequential-thinking` | Step-by-step problem solving |
| `everything` | MCP reference test server |
| `fetch` | Fetch web pages as Markdown (`uvx`) |
| `git` | Local Git repositories (`uvx`) |
| `time` | Current time and time-zone conversion (`uvx`) |
| `playwright` | Browser automation |
| `brave-search` | Brave Search (needs `BRAVE_API_KEY`) |
| `github` | GitHub's hosted MCP server (needs a personal access token) |

Templates pin an exact package version: `npx` and `uvx` install without a
lockfile, so an unpinned name would run whatever was published last. Each
template names its package and the release it was tested with. `alp add`
pins the newest release in that release's major line that is at least
`update_min_age_days` old (3 days by default), and never an older one than
the tested release. It prints the version it pinned. If the registry cannot be
reached, it pins the tested release. `--offline` skips the lookup. `npx`
templates need Node.js 24 or newer; `uvx` templates need
[uv](https://docs.astral.sh/uv/).

Options:

- `--env NAME=VALUE` sets a variable for a stdio server. `--env NAME` copies the
  value from your current environment; use that for secrets, so they stay out
  of your shell history.
- `--token-env NAME` reads an HTTP server's bearer token from an environment
  variable. Without it, ALP asks with hidden input.
- `--cwd DIR`, `--include-tool NAME`, `--exclude-tool NAME` (repeatable).
- `--as NAME` saves a template under another name; `--replace` overwrites a
  server with the same name.
- `--test` connects once after saving and lists the server's tools.
- `--offline` pins a template's tested release without asking the registry.
- `--update [NAME]` checks the packages of all config servers, or of `NAME`;
  see [Package updates](#package-updates). With `--check` it only lists them,
  `--major` also applies major updates and `--yes` applies without asking
  (required without a terminal).

Restart `alp serve` after changing config servers.

### The servers file

You can also edit the file, or put the list inline in `config.toml`:

```toml
[tools.mcp]
enabled = true
servers = "mcp-servers.json"
```

```json
[
  {
    "name": "homeassistant",
    "url": "https://ha.example.com/api/mcp",
    "token": "<long-lived access token>"
  },
  {
    "name": "files",
    "command": "npx",
    "args": ["-y", "@modelcontextprotocol/server-filesystem@2.4.2", "/Users/me/Documents"],
    "include_tools": ["read_text_file", "list_directory"]
  }
]
```

| Field | Description |
|---|---|
| `name` | Display name, unique (ignoring case). Defaults to `server-<n>`. |
| `url` | Streamable HTTP endpoint (`http://` or `https://`, no user name or password in it). |
| `token` | Bearer token for `url`. |
| `command` | Program that starts a stdio server. |
| `args` | Its arguments, as a list. |
| `cwd` | Working directory; relative paths resolve against the ALP home directory. |
| `env` | Environment variables for the program. |
| `include_tools` / `exclude_tools` | Tool filters; exclusion wins. |

Each entry needs either `url` or `command`. An invalid entry is skipped with a
warning; the others still load. Relative file paths resolve against the
directory of `config.toml` and must stay inside it. Keep the file owner-only
(`chmod 600`) when it holds tokens. `alp add` writes it that way.

Config servers are offered to `alp ask`, `alp chat` and `alp serve`'s chat agent, and
to the managed agents granted them, under the server's own tool names. When two config servers offer a tool with the same name, the
first one wins, and a built-in ALP tool always wins over an MCP tool. `alp ask`,
`alp chat` and `alp serve` also apply an agent's tool list (`--tools`,
`[tools] enabled` or `[agent] tools`) to config-server tools.

## Where servers may run: `[tools.mcp] management`

Starting a program or connecting to a local address is what you want on your
own computer, but not on a server that others can reach. ALP therefore
decides what the MCP Servers page may do:

| `management` | Effect |
|---|---|
| `auto` (default) | `local` when `alp serve` listens on loopback (`127.0.0.1`, the desktop app), `restricted` otherwise. CLI commands are always `local`. |
| `local` | stdio servers and any HTTP(S) endpoint. |
| `restricted` | No stdio servers. HTTPS only, and only to public addresses (no private, loopback, link-local or cloud-metadata addresses). The connection goes to the address that was checked, without a proxy, so a DNS answer that changes to a private address is refused. |
| `off` | No server management; UI-managed servers stay disconnected. |

In restricted mode, `allowed_hosts` lists the hosts managed HTTP servers may
reach (`"mcp.example.com"`, `"*.example.org"`). When it is set, only those hosts
are allowed, and they may also use plain HTTP or internal addresses.

```toml
[tools.mcp]
management = "restricted"
allowed_hosts = ["mcp.internal.example.com"]
```

Servers in `config.toml` are operator configuration and are not limited by
this setting.

## Authentication

ALP supports unauthenticated servers and **bearer tokens** (API keys, personal
access tokens, Home Assistant long-lived tokens). Interactive MCP OAuth
(a browser sign-in started by the server) is not supported: a server that
answers with an OAuth challenge fails its test with the code `oauth_required`
(*requires an OAuth sign-in*), and you need a token-based endpoint or a local stdio version
of the server instead.

Tokens, environment values and URL query strings of UI-managed servers are
stored in `~/.alp/mcp-secrets.json` (owner-only), referenced from `agents.db`.
A query string is treated as a secret because hosted servers often take an API
key there (`https://…/mcp?api_key=…`). These values are never returned by the
API, shown in the UI, written to logs or traces, or given to a model. In edit
forms, a saved value can be kept, replaced or cleared. The URL field shows each
query value as `***`: leave a value as `***` to keep it, or type a new one.

## Security notes

- A stdio server is a program running with your user's rights. Add only
  servers you trust. ALP starts it with an argument list (never a shell) and a
  minimal environment: `PATH`, `HOME`, locale, temp directory, proxy and CA
  bundle variables, plus the variables you configured. Other secrets in ALP's environment are not
  passed on.
- HTTP connections never follow redirects. Responses larger than 8 MB are
  refused.
- Tool names, descriptions and results come from the server and are treated as
  untrusted input. Results larger than 100,000 characters are truncated.
- A tool whose input or output schema ALP cannot check is skipped when the
  tools are listed: a schema whose root is not an object, one that names an
  unknown JSON Schema dialect, one that points to an external document
  (`$ref` to a URL; nothing is ever fetched), or an invalid `x-mcp-header`
  declaration. Arguments a tool declares with `x-mcp-header` are also sent as
  `Mcp-Param-*` headers over HTTP, as the protocol requires.
- When a tool declares an output schema, a successful result must carry
  matching structured content, or the call fails. A result that asks for more
  input (`input_required`: elicitation, sampling or a follow-up request) fails
  the call too; ALP answers none of them.
- Connection settings and credentials are never exposed to models through
  tools or prompts.
- A server's `readOnlyHint` and other annotations are shown on the approval card
  but never trusted: every MCP tool call counts as a write and asks first,
  unless `[security] trusted_read_tools` lists it
  ([Approvals](approvals.md#effects)).

## Package updates

A stdio server started with `npx` or `uvx` runs a package from the npm or PyPI
registry, pinned to an exact version (`@scope/server@1.2.3`,
`mcp-server-fetch@2026.12.5`). ALP recognizes `npx [-y] PACKAGE`,
`npx -p PACKAGE COMMAND`, `uvx PACKAGE`, `uvx --from PACKAGE COMMAND` and
`uv tool run PACKAGE`, also behind `cmd /c` on Windows. These are not checked:

- servers that run another program, a local path or archive (`./server`,
  `server.tgz`, `server-1.0-py3-none-any.whl`), a git or file source, a URL or
  an npm alias (`name@npm:other`);
- servers that use another registry or index: a launcher option
  (`--index-url`) or a variable in the server's environment
  (`NPM_CONFIG_REGISTRY`, `UV_INDEX_URL`, `UV_DEFAULT_INDEX`, `UV_INDEX`,
  `PIP_INDEX_URL` and the matching `EXTRA_INDEX_URL` and `FIND_LINKS`
  variables).

ALP reads only a server's own arguments and environment. If `~/.npmrc`,
`pip.conf` or uv's configuration points `npx` or `uvx` at a private registry,
add that registry variable to the server's environment too, so ALP leaves the
server alone. Otherwise ALP would compare it with the public registry's
releases and could pin a version your registry does not have, or one that
belongs to a different package with the same name.

A release is offered only when it:

- is a final release (no pre-release or development version; PyPI
  post-releases such as `1.2.0.post1` count),
- is not deprecated (npm) or yanked (PyPI),
- was published at least `update_min_age_days` ago (3 by default), so a broken
  or compromised release can be pulled before ALP installs it.

The result for each server is one of:

| Status | Meaning |
|---|---|
| Update available | A newer release in the same major line. |
| Major update | Only a new major version is newer (`1.x` to `2.x`, or `0.3` to `0.4`). It may change the server's tools or options; read its release notes first. Releases within `0.0` (`0.0.86` to `0.0.90`) and date-based versions such as `2026.12.5` never count as major. |
| Up to date | The pinned release is the newest eligible one. |
| Not pinned | The arguments name no exact version. Updating pins one. |
| Error | The lookup failed (unknown package, registry unreachable) or the server is pinned to a pre-release; change that one by hand. |

Where to update:

- **UI-managed servers:** **Check for Updates** on the MCP Servers page, then
  **Update to …** on the server. The update is an edit of the server, so it
  needs the operator session: it reconnects with the new version, and fails if
  someone changed the server in the meantime (check again, then retry).
- **Config servers:** `alp add --update` (add `--major` for a major update;
  the MCP Servers page shows the command). It rewrites the servers file and
  keeps every other argument, and it skips a server whose arguments changed
  since the check. Restart `alp serve` to start the new version. Servers
  listed inline in `config.toml` are not rewritten.

An update in `alp serve` (from the page or automatic) restarts that server. A
tool call it is running at that moment fails with an error, and the agent can
call it again.

### Automatic updates

With `auto_update = true` under `[tools.mcp]`, `alp serve` checks two minutes
after it starts and then once a day. It applies only updates in the same major
line to pinned packages, for both UI-managed servers and the servers file, and
logs each change. Major updates are logged for you to apply by hand. Unpinned
servers and pre-release pins are left alone, and so is a servers file that
`config.toml` does not name in `[tools.mcp] servers`. UI-managed command
servers are updated only where the `management` mode allows them (`local`).
It is off by default.

```toml
[tools.mcp]
auto_update = true
update_min_age_days = 3   # 0 to 365
```

Checks and automatic updates contact `registry.npmjs.org` and `pypi.org` and
send only the package names (see [Privacy](../telemetry.md)).

## Directory search

ALP can look up servers to add in the public directory at
[mcpservers.org](https://mcpservers.org). It is off by default:

```toml
[tools.mcp]
directory_search = true
```

Only the operator searches, in one of two ways:

- `GET /v1/mcp/directory/search?query=n8n` with an operator session;
- the `mcp_directory_search` tool, which is offered only in the operator's
  chats. The model is told to try the installed servers first. Every search it
  suggests waits for your approval, and the approval shows the destination and
  the exact search term.

A search sends one HTTPS request to `https://mcpservers.org/search?query=<term>`
with the term and nothing else: no cookie, no referrer, a generic
`User-Agent`. Use a short product or capability term (`n8n`, `calendar`), not
a sentence. ALP asks no other site, follows no redirect to another site and
takes no browser check. Each search waits at most 5 seconds, at most two run
at once, and answers are kept in memory for 15 minutes (64 searches at most).

The answer lists at most five candidates. Each has a name, its directory
listing, the publisher or GitHub repository, and the transport (remote,
stdio), authentication (OAuth, API key, none) and access scope when the
listing states them, plus a short description. Every candidate is
**unverified**: the listing and its badges are the publisher's claims.
Sponsored entries, scripts and links that leave the directory are dropped.
Nothing is installed or configured from a candidate, which carries no command,
arguments or environment. Check the server's repository and documentation,
then add it yourself with **Add server** or `alp add`.

| Outcome | Meaning |
|---|---|
| `ok` | Candidates found. |
| `no_match` | The directory lists no server for the term. |
| `unreadable` | The page could not be read: an unexpected answer or page, a redirect to another site, or a browser check. |
| `throttled` | The directory asked ALP to wait (`retry_after` seconds), or two searches are already running. |
| `offline` | The directory could not be reached in time. |
| `disabled` | `directory_search` is off; nothing was sent. |
| `invalid_query` | The term is empty, longer than 120 characters or has control characters. |

Every answer carries `manual_search_url`, the same search to open in your
browser, and every answer but `ok` a hint to add a server by hand in Settings.
When a new search fails but an earlier answer for the same term
is kept, that answer comes back with `cached: true` and its `cached_at` time.
The audit log records each search's source, outcome and number of results,
never the term or the listings.

## Connection behavior

- ALP connects config servers when a command starts and UI-managed servers the
  first time an agent granted them runs (or when you test or refresh them).
- Discovery (`server/discover`, `tools/list`) times out after 30 seconds and a
  tool call after 10 minutes. A tool call that times out is cancelled: over
  stdio ALP sends `notifications/cancelled`, over HTTP it closes the
  request's connection. It is never sent again.
- A server that fails is marked *error* and retried at most every 30 seconds;
  **Refresh tools** or **Test connection** retries at once.
- Tool lists refresh on their own. Each `tools/list` answer says how long it
  stays fresh (`ttlMs`); ALP keeps a list for that long, but at least 5
  seconds and at most 5 minutes. The next time an agent uses a server whose
  list is older, ALP lists its tools again in the background, and agents use
  the new list from their next step. ALP opens no subscription stream, so
  change announcements are not used. If listing again fails while the server
  still runs, agents keep the previous list and ALP tries again after 30
  seconds; if the server is gone, it is marked *error*.
- There are no MCP sessions: every request carries the protocol revision and
  ALP's identity (`alp`, its version, website and icon) in `_meta`, and ALP
  ignores any session id a server sends.
- Connections close when ALP shuts down.

## Troubleshooting

| Symptom | What to check |
|---|---|
| *spawn_failed* | The program is not installed or not on `PATH`. Use the full path, or install Node.js / uv. |
| *process_exited* | The program started and exited. Run the command in a terminal to see its error. |
| *timeout* | The first `npx` or `uvx` start may still be downloading the package; test again. A server that predates MCP 2026-07-28 may also never answer `server/discover`. |
| *unsupported_protocol* | The server does not support MCP 2026-07-28 (it answered `server/discover` with an error, or listed only other revisions). Update the server to a release that supports 2026-07-28, then test it again. |
| An update check shows *Error* | The package name is unknown to the registry, the registry could not be reached (check your proxy settings), or the server is pinned to a pre-release. |
| A new release is not offered | It is younger than `update_min_age_days`, deprecated or yanked, a pre-release, or a major update (use `--major` or the confirmation in the UI). |
| *auth_required* / *auth_rejected* | Add or replace the bearer token. |
| *oauth_required* | The server needs an interactive sign-in, which ALP does not support. |
| *redirect* | Enter the final URL; ALP does not follow redirects. |
| *stdio_unavailable*, *https_required*, *destination_not_allowed* | The deployment's `management` mode forbids it. |
| No tools on an agent | The agent isn't granted the server: grant it on the agent's MCP Servers tab or with `alp agents grant`. Otherwise the tab's effective state names the reason: off for this agent, server inactive, filtered out, no tools selected, `mcp_tools = false`, or an agent type without tools. |

# Use ALP from another MCP client

`alp mcp serve` runs ALP as a [Model Context Protocol](https://modelcontextprotocol.io/)
server, so another MCP client (a coding agent, an editor, a desktop assistant) can call
ALP's tools. This is the inbound direction. The opposite direction, ALP's agents using
other servers' tools, is [External MCP Servers](mcp-external-servers.md). The two are
independent, and neither depends on `alp serve` (the REST API and web UI).

ALP speaks exactly one protocol revision, **MCP 2026-07-28**, in both directions. It has
no `initialize` handshake, no sessions and no fallback to an earlier revision. A client
that only speaks an earlier revision gets a clear error that names 2026-07-28 (see
[Errors](#errors)); update the client.

## Start the server

Use the full path of the `alp` you installed. Another program called `alp` may come
first on your `PATH` (some network tools install one in `/usr/local/bin`), and an MCP
host may start ALP with a different `PATH` than your shell. Find the path with
`command -v alp` in the environment where you installed ALP, for example
`~/.local/bin/alp` or `<your venv>/bin/alp`, and check it with `/path/to/alp --version`.

```bash
# stdio: the client starts ALP and talks to it over stdin/stdout (the default)
/path/to/alp mcp serve

# Streamable HTTP on this computer only: http://127.0.0.1:8765/mcp
/path/to/alp mcp serve --transport streamable-http
```

| Option | Default | Meaning |
|---|---|---|
| `--transport` | `stdio` | `stdio` or `streamable-http`. There is no SSE or WebSocket transport. |
| `--tool NAME` | `calculator`, `think` | A tool to serve. Repeat it for more. See [Which tools are served](#which-tools-are-served). |
| `--host` | `127.0.0.1` | HTTP only. A loopback address (`127.0.0.1`, `::1`, `localhost`); any other address is refused. |
| `--port` | `8765` | HTTP only. `0` picks a free port. |
| `--path` | `/mcp` | HTTP only. The endpoint path. |
| `--allow-origin ORIGIN` | none | HTTP only. A browser `Origin` allowed to call the endpoint. Repeat it for more. |

The server uses your normal ALP configuration (`config.toml`, `[security]`), so the same
rate limits, capability policy and filesystem limits apply as for ALP's own agents. It
makes no network call of its own and skips ALP's update check.

## Which tools are served

By default ALP serves `calculator` and `think`: local, read-only tools that need nothing.
`--tool` names others. ALP serves a named tool only when all of these hold:

- it is one of ALP's own built-in tools;
- its effect is a read ([Approvals](approvals.md#effects)) and it needs no approval. An MCP
  request has nobody to approve it, so anything that would ask is refused up front;
- it is not an operator control tool, a tool of an external MCP server (no re-export), a
  skill, a connector tool, or a tool that runs other tools;
- it cannot change data on a remote system. `http_request`, `browser_click` and
  `browser_type` are refused for that reason, although ALP classifies them as reads
  (they change nothing on this computer);
- over Streamable HTTP, it also needs no capability at all. The HTTP endpoint has no
  authentication (see [Security](#security)), so tools that read files, memory, the
  network or your connected accounts (`file_read`, `memory_search`, `web_search`, ...) are
  served over stdio only.

A refused tool is reported on stderr with the reason, for example
`Not serving file_write: its effect is write; only read-only tools are served.` If none
of the named tools can be served, the command exits with an error.

Every call still goes through ALP's tool executor: the rate limiter, the capability
policy, taint tracking and the approval check run as they do for an agent, in a fresh run
per request. Audit records name the caller `mcp:stdio` or `mcp:http`. Arguments are
checked against the tool's input schema first; a mismatch comes back as a tool result
with `isError: true`, not as a protocol error. If a tool fails inside, the client gets a
fixed message (`'<tool>' failed with an internal error.`) and the details stay in ALP's
log.

## What the server implements

| Method | Answer |
|---|---|
| `server/discover` | `supportedVersions: ["2026-07-28"]`, `capabilities: {"tools": {}}`, cache hints |
| `tools/list` | Every served tool on one page, with `readOnlyHint: true` |
| `tools/call` | One text content block and `isError` |

Every result carries `resultType: "complete"` and ALP's identity in
`_meta["io.modelcontextprotocol/serverInfo"]`: name `alp`, title `ALP Tool Server`, the
installed version, description, website and icon. `tools/list` and `server/discover` are
cacheable for five minutes (`ttlMs: 300000`, `cacheScope: "private"`).

Resources, prompts, completions, logging, sampling, elicitation, tasks and subscriptions
are not offered. ALP never sends a request to the client and never asks for more input.

## Errors

| Request | Error |
|---|---|
| `initialize` (an earlier revision's handshake) | `-32022` Unsupported protocol version, with `data.supported: ["2026-07-28"]` |
| Any request without `_meta` protocol version and client capabilities | `-32602` Invalid params |
| A protocol version other than 2026-07-28 | `-32022`, naming the supported version |
| HTTP: `MCP-Protocol-Version`, `Mcp-Method` or `Mcp-Name` missing or different from the body | `-32020` Header mismatch |
| `ping` or any other method | `-32601` Method not found |
| `tools/call` for a tool that is not served | `-32602` Unknown tool |

Over HTTP, every error above is answered with status 400, except an unknown method (404).

## Streamable HTTP

- **Loopback only.** The server listens on a loopback address and refuses any other.
  Serving MCP to other computers needs an OAuth authorization server, which ALP does not
  provide.
- **Host and Origin checks.** A request whose `Host` header is not the address and port
  the server listens on gets 403 (this stops DNS-rebinding attacks from web pages). A
  request with an `Origin` header gets 403 unless you allowed that origin with
  `--allow-origin`.
- **One POST per request.** `GET` and `DELETE` get 405. The body must be a single
  JSON-RPC request (no batches, notifications or responses) of at most 1 MiB, sent with
  `Content-Type: application/json` and an `Accept` header that lists both
  `application/json` and `text/event-stream`.
- **No sessions.** `Mcp-Session-Id` and `Last-Event-ID` are ignored, and the server never
  sends a session id. Answers are `application/json` with `Cache-Control: no-store`.
- **Limits.** At most 16 requests run at once; more get 503. Closing the connection
  cancels the request: a call that has not started does not start, and no answer is sent.
- The ready message (`ALP MCP server ... at http://127.0.0.1:8765/mcp`) and the list of
  served tools go to stderr. Stop the server with Ctrl+C.

## stdio

- stdout carries only MCP messages, one JSON object per line. Everything else ALP or a
  tool prints goes to stderr, which hosts usually show in their MCP log.
- A line longer than 4 MiB, invalid UTF-8 or invalid JSON gets an error without an id,
  and the server keeps reading.
- `notifications/cancelled` cancels a request; a cancelled request gets no answer.
- Closing stdin shuts the server down. Calls that are still running get up to 10 seconds
  to finish.

## Connect a client

Replace `/path/to/alp` with the full path from [Start the server](#start-the-server). The
commands below come from each host's own documentation as of 2026-12-14; ALP's test suite
does not run these hosts, so check your host's current documentation if a command fails.
"Supports 2026-07-28" means the host's documentation or source says it negotiates that
revision; ALP cannot work with a host that only speaks earlier revisions.

### Claude Code

Supports 2026-07-28: yes, by default since Claude Code 2.1.292 for stdio servers and
2.1.274 for HTTP servers ([Claude Code MCP documentation](https://code.claude.com/docs/en/mcp)).

```bash
claude mcp add --transport stdio alp -- /path/to/alp mcp serve
```

```bash
claude mcp add --transport http alp http://127.0.0.1:8765/mcp
```

For a project, the same server goes in `.mcp.json`:

```json
{
  "mcpServers": {
    "alp": { "type": "stdio", "command": "/path/to/alp", "args": ["mcp", "serve"] }
  }
}
```

Run `/path/to/alp mcp serve` once in a terminal before you add it, and stop it with
Ctrl+D. Claude Code's documentation says that a server which exits or fails within three
seconds of its first probe is pinned to the legacy protocol for seven days, and ALP
rejects the legacy protocol. Do not set `MCP_PROTOCOL_NEGOTIATION=legacy` or
`MCP_SDK_GENERATION=v1`: both make Claude Code use an earlier revision.

### Codex CLI

Supports 2026-07-28: yes over stdio (Codex CLI 0.177.4). Over HTTP, only with the
`mcp_2026_07_28` feature flag, which Codex marks as under development
([Codex MCP documentation](https://developers.openai.com/codex/mcp)).

```bash
codex mcp add alp -- /path/to/alp mcp serve
```

For HTTP, turn the feature on in `~/.codex/config.toml`, then add the URL:

```toml
[features]
mcp_2026_07_28 = true
```

```bash
codex mcp add alp --url http://127.0.0.1:8765/mcp
```

Both commands write `[mcp_servers.alp]` in `~/.codex/config.toml` (`command` and `args`,
or `url`).

### Antigravity CLI

Supports 2026-07-28: not established. Antigravity CLI 1.5.30's documentation does not say
which revision it speaks ([Antigravity CLI MCP documentation](https://antigravity.google/docs/cli/mcp)).
If it starts with `initialize`, ALP answers with the unsupported-version error above.

```bash
agy mcp add alp -- /path/to/alp mcp serve
```

```bash
agy mcp add --type http alp http://127.0.0.1:8765/mcp
```

The servers are stored under `mcpServers` in `~/.gemini/config/mcp_config.json`, or in
`<workspace>/.agents/mcp_config.json` for one workspace (`serverUrl` for HTTP).

### DeepSeek Harness Desktop

Supports 2026-07-28: expected, not verified. Only pre-releases exist
(`dsh-v0.3.0-rc.2`); their shared MCP client negotiates the revision automatically and
supports 2026-07-28, but the Desktop build itself has not been checked.

Add the server in **Settings → MCP**: transport **stdio** with command `/path/to/alp` and
arguments `mcp serve`, or transport **streamable-http** with
`http://127.0.0.1:8765/mcp`. The app starts a stdio server twice when you add it (a probe,
then the real connection); that is expected.

### Other clients

| Client | Supports 2026-07-28 | Notes |
|---|---|---|
| Claude Desktop (chat) | Not established | |
| ChatGPT | Not usable | Needs a public HTTPS endpoint; ALP serves loopback only. |
| Cursor | Not established | |
| VS Code (built-in MCP, 1.150) | No | Starts with the 2025-11-25 `initialize` handshake. |
| Windsurf / Devin | Not established | |
| Gemini CLI 0.73.0 | No | Uses an MCP SDK that predates 2026-07-28. |

Any other client works if it speaks MCP 2026-07-28 over stdio or Streamable HTTP.

## Security

- **stdio** runs ALP as a child of the client, with your user's rights. Only the client
  that started it can talk to it.
- **Streamable HTTP has no authentication.** Any program on this computer can call the
  endpoint, which is why it serves only tools that need no capability, and why it refuses
  non-loopback addresses and foreign `Host` and `Origin` headers. Do not put it behind a
  reverse proxy or tunnel that makes it reachable from elsewhere.
- Requests from the client are untrusted input: ALP validates them and never treats a
  client's `clientInfo` as an identity.
- The served tools' output goes to the client's model. Serve only tools whose data you
  are willing to give to that client.

## Registry descriptor

The repository's `server.json` describes ALP for MCP registries
([format](https://static.modelcontextprotocol.io/schemas/2025-12-11/server.schema.json)):
name `io.github.devsolux/alp`, title, description, version, website, icon and repository.
It lists no package or remote endpoint, because ALP publishes no MCP package and runs no
hosted server. It has not been published to a registry.

## Troubleshooting

| Symptom | What to check |
|---|---|
| The client reports error `-32022` | The client speaks an earlier revision. Update it, or for Claude Code remove the legacy override (see [Claude Code](#claude-code)). |
| The client cannot start ALP | Use the full path to `alp`; run the same command in a terminal to see the error on stderr. |
| `Not serving <tool>: ...` on stderr | The tool does not meet the rules in [Which tools are served](#which-tools-are-served). |
| HTTP 403 | The client sent a `Host` other than the listening address and port, or an `Origin` you did not allow with `--allow-origin`. |
| HTTP 405 | The client opened a `GET` event stream or sent `DELETE`: it uses an earlier revision's HTTP transport. |
| HTTP 406 or 415 | The client's `Accept` or `Content-Type` header does not meet the requirements above. |
| `Could not listen on 127.0.0.1:8765` | Another program uses the port; pick another with `--port`. |

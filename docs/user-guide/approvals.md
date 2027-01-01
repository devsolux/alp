# Approvals and the operator session

Some tool calls reach beyond the conversation: they send a message, change a record in a
connected service, run a command on this machine or change ALP itself. ALP runs such a
*guarded* call only after you approve it. This page explains which calls are guarded, who can
approve them, and what happens when nobody can.

## One guarded path

Every tool call goes through the same checks, whoever makes it: a chat, a managed agent, a
team member, a skill's pipeline step, or a tool found with `find_tools` and run with
`call_tool`. In that last case the checks apply to the tool `call_tool` names, not to
`call_tool` itself. The checks run in this order:

1. rate limit;
2. the run's cancellation and deadline, and whether the run may use a
   [control tool](#control-tools);
3. the arguments, against the tool's schema;
4. the outbound data check, for tools that leave this machine;
5. the [capability policy](security.md#capability-policies-and-runtime-identities);
6. the agent's live grant, for MCP and connector tools ([grants](agents.md#grants-what-a-managed-agent-may-use));
7. the taint check, which stops data that earlier results in the run marked as secret or
   personal from leaving through this call. A secret blocks web requests, opening pages and
   typing in the browser, channel messages, image prompts, code, shell commands, and files and
   patches written by tools. Personal data blocks web requests and searches. This also holds
   with `--yes`;
8. the call's effect and, when the effect needs it, your approval.

A call is asked about only after the checks before it passed, so you never approve a call
that would be refused anyway.

## Effects

Each call has one effect. ALP decides it from what the tool is, not from what the tool's
provider says about it.

| Effect | Meaning | Examples |
|---|---|---|
| `read` | Reads data and changes nothing. | `file_read`, `web_search`, connector tools marked **Reads**, an agent tool's `list` action |
| `write` | Changes data: a local store, a file, or a record in a connected service. | `file_write`, `apply_patch`, `memory_store`, `git_commit`, connector tools marked **Changes data**, MCP tools |
| `send` | Sends something to other people or systems. | `channel_send`, `mcp_directory_search` |
| `admin` | Changes ALP itself: agents, grants, skills, teams. | the changing actions of `agent_manage`, `skill_manage`, `team_manage` |
| `privileged` | Runs code or commands on this machine. | `shell_exec`, `repl`, `code_interpreter`, `docker_shell_exec`, `db_query` |

How the effect is decided:

- **Built-in tools** have a fixed effect, or one derived from the capabilities they require
  (`code:execute` is privileged, `system:admin` admin, `channel:send` send, `file:write`,
  `memory:write` and `schedule:create` write).
- **Connector tools** are reads or writes, as the connector declares each tool. The
  Connectors page marks them **Reads** or **Changes data**.
- **MCP tools** are writes, whatever the server's annotations say. A server's `readOnlyHint`
  is shown, but never trusted. To trust an MCP tool as a read, list it in
  [`[security] trusted_read_tools`](../getting-started/configuration.md#security-security-guardrails)
  as `mcp:<server>/<tool>`, with the tool's own name on that server. `<server>` is a
  managed server's ID, or `config:<name>` for a `[tools.mcp] servers` entry, for example
  `mcp:config:github/search_issues`. The `target` of the tool's approval request (in the
  stream event and in `GET /v1/approvals/pending`) is exactly that name.
- **Management tools** with an `action` argument decide per call: listing and reading are
  reads, every change is an admin action.
- A tool from outside ALP that declares no capability counts as a write.

## When a call asks

A call made by a model needs approval when any of these hold:

- its effect is `send`, `admin` or `privileged`;
- it is a write by a connector tool or an MCP tool;
- the tool is marked as requiring confirmation (`shell_exec` and `git_commit` are) and
  `[security] enforce_tool_confirmation` is on, which is the default.

Every other call runs without asking. That includes local writes such as `file_write`,
`apply_patch` and `memory_store`: limit those with `[tools] enabled`, `[security]
allowed_dirs` and the capability policy (see [System Access](system-access.md)).

Two kinds of call skip the approval step, and only that step:

- calls ALP makes on its own rather than a model, such as the proactive agent's
  notification to the destination you configured;
- `execute_pending_actions`, which runs only proactive actions you already approved in the
  **Approval Bell**.

## Interactive and non-interactive runs

Every call belongs to a *run*: a chat request, a managed agent's turn, a scheduled tick or a
team task. Whether a call can ask depends on whether its run has someone to ask.

| The run starts from | It can ask | You answer |
|---|---|---|
| A chat in the web UI or the desktop app, signed in as the operator | Yes | On the approval card in the chat, or in the **Approval Bell** |
| A streamed `POST /v1/chat/completions` (through the server's agent) or `POST /v1/managed-agents/{id}/messages` with `stream: true`, sent with an operator session | Yes | With `POST /v1/approvals/{id}/approve` or `/deny` |
| A streamed team run with an operator session | Yes | As above; see [Teams](teams.md#approvals-and-review) |
| `alp ask`, `alp chat`, `alp agents ask` or `alp team run` on a terminal | Yes | `y` or `N` at the prompt |
| `alp ask --yes`, `alp agents ask --yes`, `alp team run --yes` | Approved up front | Nothing; each call is still recorded |
| A non-streamed request, a request without an operator session, a managed agent's run started with **Run** or `POST /v1/managed-agents/{id}/run`, a schedule, a background team run, `alp agents run`, a CLI command without a terminal, or Python code that sets no approver | No | Nobody can |

A run that can't ask never waits. A guarded call in it does nothing and returns
`approval_required`, and the model is told to ask you to run the request again from an
interactive chat or a terminal. A team run ends `review_needed`.

A run started from another run, such as an agent turn started from your chat or a team
member's task, asks the same person as the run that started it.

## The operator session

An API key identifies a client: chat clients, scripts and channel bridges hold it too. It
doesn't make the client the operator, so it can't approve a run's guarded calls or change
what agents can do. Those take an *operator session*, which a client gets in exchange for
the server's operator credential:

- **The desktop app** is the operator of the server it starts and signs in on its own. See
  [Using the app](app.md#the-operator-session-in-the-desktop-app).
- **`alp serve` on a loopback address** without `ALP_OPERATOR_TOKEN` creates a credential at
  each start, writes it to `~/.alp/operator-token` (readable only by you), prints that path
  and deletes the file when it stops. In the web UI, open **Settings → Operator**, paste the
  token and choose **Sign In**.
- **A launcher** can set `ALP_OPERATOR_TOKEN` (at least 24 characters) instead. The server
  removes it from its environment once read, so no program it starts (a shell tool, an MCP
  server) inherits it.
- **A server reachable from the network** without `ALP_OPERATOR_TOKEN` has no operator
  session. Nobody can approve there, so its guarded calls return `approval_required`.

A session lasts 8 hours and lives in the server's memory. A wrong credential is refused, but
it never locks the right one out, so no other client can keep you from signing in. After 10
wrong credentials within a minute the server logs a warning. The credential is a long random
value, so guessing it is not practical. If you set `ALP_OPERATOR_TOKEN` yourself, make it
random too, for example `openssl rand -hex 32`. **Settings →
Operator** shows whether you are signed in, whether the server is in local mode and whether
control tools are on.

| Request | What it does |
|---|---|
| `GET /v1/operator/session` | Whether this server offers operator sessions (`available`), is in local mode (`local`), offers control tools, and whether this request carries a session (`active`). |
| `POST /v1/operator/session` | Body `{"token": "<credential>"}`. Returns `session` (send it in the `X-ALP-Operator` header), `operator_id`, `expires_at` and `control_tools`. `401` for a wrong credential, `403` when the server offers no sessions. |
| `DELETE /v1/operator/session` | Ends the session in the request's `X-ALP-Operator` header. |

These routes also need the server's API key when one is set.

### What needs the operator session

Besides approving a run's requests, every HTTP change to what an agent can do needs the
operator session, on top of the API key:

| Routes | What needs the session |
|---|---|
| `/v1/skills` | Refreshing catalogs, installing, syncing, writing, editing and removing skills ([Skills](skills.md#managing-skills-from-chat-and-the-web)) |
| `/v1/managed-agents` | Creating an agent (also from a template), editing it, changing its grants, archiving it, granting or revoking its MCP servers under `/v1/managed-agents/{id}/mcp-servers`, and connecting or disconnecting a messaging channel under `/v1/managed-agents/{id}/channels` ([API server](../deployment/api-server.md#v1managed-agents-managed-agents-and-their-grants)) |
| `/v1/teams` | Creating, importing, editing, pausing, resuming and archiving a team ([Teams](teams.md#http-api)) |
| `/v1/mcp/servers` | Adding, editing, activating or deactivating, updating and removing a server in the catalog, because the change reaches every agent the server is granted to ([External MCP Servers](mcp-external-servers.md#the-mcp-servers-page)). A connection test of a draft `stdio` server (it runs the command), or of a draft that names a saved server, needs the session too; a saved server's secrets are only reused for its own command or URL. Other tests, refreshes and the update check need only the API key. |
| `/v1/mcp/directory/search` | Searching the MCP server directory |
| `/v1/tools/{tool}/credentials` | Saving and removing a tool's key, such as a web search provider's ([API server](../deployment/api-server.md#v1tools-tools-and-their-keys)) |
| `/v1/memory/index` | Indexing a file or folder into memory, unless `ALP_WORKSPACE` names the folders clients may index (separated by `:`, or `;` on Windows) and the path is inside one of them. ALP's own data directory is never indexed. |
| `/v1/connectors/{id}/connect` | Choosing the folder of a connector that reads one (Obsidian, WhatsApp), with the same exception for `ALP_WORKSPACE` and the same refusal of ALP's own data directory. Connecting a source that reads private data of the server's computer without a credential: iMessage, the Apple apps, Apple Health and iCloud Drive. Any other source, such as Hacker News, RSS or an account you connect with its own credential, needs only the API key. |
| `/v1/cloud/reload` | Replacing the server's cloud API keys (the desktop app does this when you save a key) |

Without a session these requests answer `401` (`This action needs an operator session.`),
and on a server that offers no operator sessions `403`. Nothing is changed. Reads, a
`dry_run` (a preview that writes nothing), runs, messages and tasks need only the API key.
The web UI's **Skills**, **Agents**, **Teams** and **MCP Servers** pages say so and link to
**Settings → Operator** to sign in; a refused channel connection, connector or tool key shows
the same link where you made the change. On the server itself, `alp skill`,
`alp agents`, `alp team` and `alp connect` change the same things without a session, and MCP
servers can be listed in `config.toml`
([`alp add`](mcp-external-servers.md#alp-add-and-config-servers)).

## Approval cards

When a call asks, the chat shows an approval card with the tool, its effect, the service it
reaches, the reason it asks, the arguments, a countdown and **Approve** and **Deny**. For a
change to an agent or a team, the card also shows the planned change (see
[Plans](#plans-bound-to-a-digest)). After your decision the card shows how the call ended.

Arguments are shown redacted. A value whose name suggests a secret (password, token, API
key, cookie, credential) shows as `[redacted]`. A credential in a known format inside a text
shows as `[REDACTED:<format>]`; only the secret is replaced, so the rest of a command stays
readable. A text longer than 4,000 characters is cut, and the preview then says how much is
missing, such as “… (812 more characters)”. Read that as a reason to look closer before you
approve. ALP stores only this preview, a digest of the arguments and the first 500 characters
of the result without known credentials. The arguments themselves stay in the memory of the
waiting run.

The **Approval Bell** lists the same requests, next to the actions the proactive agent
queued. It shows a run's requests only to the operator whose session started the run.

### In a stream

A streamed request carries the events of its own run and of the runs it started, never
another request's:

- `approval_required`: `approval_id`, `tool`, `target`, `effect` (`effect`, `source` and,
  when known, `service` and `advisory`), `reason`, `description`, `preview` (the redacted
  arguments), `plan` (or `null`), `expires_at` and `timeout_seconds`, plus the `run_id` and
  `root_run_id` of the run that asks.
- `approval_decision`: `approval_id`, `tool` and the `status` the request ended with.

Closing the stream cancels the run, and with it any request it waits on.

### `/v1/approvals`

| Request | What it does |
|---|---|
| `GET /v1/approvals/pending` | Pending requests that have not expired, oldest first: the proactive agent's queued actions and, with an operator session, that operator's run requests. |
| `GET /v1/approvals/{id}` | One request. A run's request is found only with the session of the operator who started the run. |
| `GET /v1/approvals/runs/{run_id}` | Every request of a run and of the runs it started. Needs an operator session. |
| `POST /v1/approvals/{id}/approve` | Approves a pending request. |
| `POST /v1/approvals/{id}/deny` | Denies a pending request. |

A run's request can be decided only with the session of the operator who started the run:
`401` without a session, `403` with another one. A request is decided once: deciding one
that is already decided, expired or done answers `409` (`Action is already <status>`).

## Timeouts and limits

- A call waits up to `[security] approval_timeout_seconds` (300 by default, 10 to 3600) for
  your decision, but never past the run's own deadline, such as a team run's
  `run_timeout_seconds`. A run with no time left cancels the call without asking.
- At most `[security] max_approval_waiters` calls (8 by default, 1 to 64) wait at once on a
  server. Another one is refused at once as `busy`.
- On a terminal the prompt waits for your answer, and an answer given after
  `approval_timeout_seconds` (or past the run's deadline) counts as expired.
- When the server restarts, the requests a previous process left pending or approved are
  cancelled, and one that had started running is marked `unknown`.

## When a call didn't run

A guarded call that didn't run changed nothing. Its result fails, and its `status` says why:

| `status` | Why |
|---|---|
| `approval_required` | The run can't ask anyone. |
| `denied` | You denied it. The model is told not to retry it unless you ask. |
| `expired` | Nobody decided in time. |
| `cancelled` | The run ended, was cancelled or ran out of time first. |
| `busy` | Too many calls were waiting for a decision. |
| `conflict` | Something changed while the card was open: the tool (its description, parameters or server), the capability policy, the call's effect, the agent's grant, or the planned change. |
| `control_disabled` | A control tool was called in a run that may not use it. |
| `access_revoked` | The agent's grant for the MCP server or connector is gone. |

The result also carries the request's `approval_id` and the call's `effect`. An approved
call's result carries `approval` with its ID and how it ended: `executed`, `failed`, or
`unknown` when it timed out and may still have finished. Check before you run it again.

The [audit log](security.md#audit-logger) records every step of every request (requested,
decided, claimed, finished, expired, cancelled, recovered after a restart) with the request,
tool, run and actor, never the arguments.

## Control tools

With `[server] control_tools = true`, the operator's chat can manage ALP itself:

| Tool | Reads | Changes |
|---|---|---|
| `agent_manage` | `list`, `get`, `templates` | `create`, `update`, `archive` |
| `agent_skill_manage` | `list` | `assign`, `unassign`, `activate`, `deactivate`, `bind` (a skill's MCP slot to a server) |
| `agent_mcp_manage` | `list` | `grant`, `revoke`, `set_tools`, `activate`, `deactivate` |
| `agent_connector_manage` | `list` | `grant`, `revoke`, `set_tools`, `activate`, `deactivate` |
| `skill_manage` | see [Skills](skills.md) | |
| `team_manage` (while `[teams] enabled`) | see [Teams](teams.md) | |
| `mcp_directory_search` (with `[tools.mcp] directory_search = true`) | | Each search is a `send` ([Directory search](mcp-external-servers.md#directory-search)) |

Reads run directly. Every change is an `admin` action and asks first. The agent tools grant
only what is already set up: a connector must be connected on the Connectors page, and an
MCP server must exist, before it can be granted.

Control tools are offered only when all of these hold:

- `[server] control_tools = true`;
- the server listens on a loopback address;
- the server offers operator sessions;
- an operator session started the run.

Otherwise the model doesn't see them, and a call is refused with `control_disabled`. They
are never offered to managed agents, team members, `alp ask` or `alp chat`, or to a run
that another run started. The agent and team tools also require the `system:admin`
capability.

## Plans bound to a digest

Every approval is bound to the exact arguments (by their digest) and to the tool as it was
when the card appeared. A change to an agent or a team goes further:

1. Before asking, the tool works out the change: it validates it against the current agent
   or team and lists what changes, the warnings and the revision it applies to. An invalid
   change fails at once, without a card, and a change that changes nothing says so and asks
   nothing.
2. The card shows that plan, and the approval is bound to the plan's digest.
3. After you approve, ALP plans the change again. If the agent or team changed meanwhile,
   for example in another window, the digest differs: the call ends `conflict` and nothing
   is applied. Otherwise the tool applies exactly the plan you saw.

The tools apply a change only through this path: called any other way, they refuse to
change anything.

## In Python

Code that runs an agent without a run, such as the Python SDK, has no approver, so guarded
calls return `approval_required`. To ask on a terminal, run the agent inside a run whose
approver asks:

```python
from alp.core.run_context import Actor, RunContext, use_run
from alp.security.approvals import PromptApprover
from alp.tools.approval_store import ApprovalStore

def ask(card: str) -> bool:
    return input(f"{card}\nApprove? [y/N] ").strip().lower() == "y"

approver = PromptApprover(ApprovalStore(), ask, operator_id="me")
run = RunContext(actor=Actor(kind="cli", id="me", operator_id="me"), approver=approver)
with use_run(run):
    result = agent.run("Clean up the build folder")
```

The actor's `operator_id` must match the approver's. Decisions are stored in
`~/.alp/approvals.db` and written to the audit log, like the server's.

# Teams

A team is a lead agent and the member agents it can hand tasks to. You give the team a task;
the lead plans the work, gives parts of it to members with a `delegate` tool, and combines
their results into one answer. Each member works only with the tools its membership names,
and every guarded action a member takes still needs your approval.

Teams are built from [managed agents](agents.md). They add no new way for an agent to reach a
service: a member can use only tools the agent was already granted.

## How a team works

- **Lead.** One managed agent leads the team. It gets its own membership's tools plus
  `delegate`, which lists the members, what each one does and which tools it has.
- **Members.** Each membership names the member's tools (its *tool scope*), a short
  description the lead sees, and whether the member also gets the lead's background context
  (`share_context`). Without it, a member sees only the task.
- **Tool scope.** A member's tools are the names in its scope that the agent holds at the
  moment of the task, through its own grants (skills, MCP servers, connectors). Admin and
  control tools (agent and team management) are never offered to a member. A scope names
  tools one by one: `*` or `all` is refused, and a scope holds at most 128 names.
- **Scope expansion.** When a member can use a tool the lead does not hold, the lead can reach
  it by delegating. Every plan and run preview lists these tools as *beyond the lead*.
- **Linked teams.** A member that leads another team can be linked to it. When the lead
  delegates to that member, the member gets its own `delegate` tool for the linked team, down
  to the depth limit. Links that would make a loop are refused.
- **Busy members.** An agent does one thing at a time. A member already busy with its own
  scheduled work or another task answers `busy` at once; nothing queues, and the lead decides
  what to do.

The lead gets a structured answer for every delegation, including the ones that did not run,
so it can say what happened instead of guessing.

## Create a team

Every change is planned first. The plan lists what changes, warnings, and the run scope: for
each agent, its model and whether that model runs on this machine, its tools and the data it
receives.

=== "App"

    Open **Teams** in the sidebar (web UI and desktop app) and choose **Create Team**. Choose
    the lead and add members; for each member, write what it does, pick the tools it may use
    from the tools its agent holds now, and choose whether it receives the lead's context.
    **Run settings** holds **Allow remote models**, instructions for the lead and the six run
    limits; an empty limit uses the server's. **Review Team** shows the plan, and nothing is
    saved until you choose **Create Team** in it.

    A team's page has **Edit**, **Pause** or **Resume**, **Export** and **Archive**; each
    change shows its plan first. If the team changed elsewhere while the plan was open, the
    page loads the new version and offers **Review Again**.

=== "CLI"

    ```bash
    alp team create Marketing --lead "Marketing Lead" \
      --member "Video Producer" --tools "Video Producer=video_create_draft,video_get_draft" \
      --member "Instagram Editor" --tools "Instagram Editor=instagram_draft_post" \
      --share-context "Video Producer" --description "Launch campaigns"
    ```

    The command prints the plan and asks before it writes; `--yes` skips the question.
    `alp team member add|update|remove`, `alp team edit`, `alp team pause|resume|archive`
    change a team the same way. `alp team show TEAM` prints the team, its run scope, its limits
    and its last runs.

=== "HTTP API"

    ```http
    POST /v1/teams
    {"name": "Marketing", "lead": "Marketing Lead",
     "members": [{"agent": "Video Producer", "tools": ["video_create_draft"],
                  "share_context": true}],
     "dry_run": true}
    ```

    `dry_run: true` returns the plan without writing. Agents and linked teams are named by ID
    or by name.

=== "Chat"

    In a chat started with an operator session, on a server with `[server] control_tools =
    true`, ask the assistant to create or change a team; the empty chat box then suggests one,
    such as “Create a team to plan our next campaign”. The `team_manage` tool shows the plan
    in an approval card and applies exactly that plan once you approve it. If the team changed
    while the card was open, nothing is applied.

A team keeps a revision number. Changes sent with `expected_revision` are refused (`409
revision_conflict`) when the team changed since you read it. Each change is logged with who
made it: `GET /v1/teams/{id}` returns the log under `revisions`, and the members a change
removed under `history`.

Archiving a team is permanent: links from other teams into it are removed, and it no longer
runs. An agent that leads an active team cannot be archived until the team has another lead
or is archived itself.

## Run a team

```bash
alp team run Marketing "Plan the spring launch of the X1 headphones"
```

The CLI prints each delegation as it starts and ends, indented by depth, then the result and
the delegation tree. `Ctrl+C` cancels the run.

In the app, a team's **Run** tab takes the task. **Run** shows the delegation tree as it grows,
with an approval card for each guarded action in the task of the member that asked (the
lead's own cards sit above the tree), and **Stop** cancels the run. The run is tied
to the page: leaving the page or closing the window cancels it. **Run in Background** starts
a background run instead (nobody can approve in it), and the page checks on it every few
seconds while it stays open. Approval cards need the operator session; without it the tab
says that guarded actions end the run `review_needed`. The **Runs** tab lists recent runs;
opening one shows its task, result, reason, token budget, delegation tree and trace IDs. Each
start sends a new `Idempotency-Key`, so a retried request returns the same run.

Over HTTP, `POST /v1/teams/{id}/runs` with `{"task": "..."}` starts a run:

- **`"stream": true`** streams the run as server-sent events and ends with `done` (the run
  and its delegation tree). When an operator session started the request, a member's guarded
  action shows an approval card in the stream, exactly as in chat. Closing the stream
  cancels the run.
- **Otherwise** the run starts in the background and the response is `202` with the run
  record. Read it later with `GET /v1/teams/runs/{run_id}`.

A team run started from chat (`team_manage` with `action: "run"`) first shows which agents
take part, their models and where those run, the tools each may use and the data each
receives. The run then happens inside the chat, so members ask you for approvals there.

### Approvals and review

A member's guarded actions (writes in a connected service, sends, shell and code runs) go
through the same [approval](approvals.md) flow as everywhere else:

- In an interactive run (the CLI on a terminal, a streamed request with an operator session,
  or chat), you approve or deny each action as it comes up. A denied action is not done; the
  member is told, and the run goes on. `alp team run --yes` approves every action without
  asking, as `alp ask --yes` does; each one is still recorded in the audit log.
- Nobody can approve in a background, API or scheduled run. A guarded action is not done, the
  delegation ends `review_needed`, and the run ends `review_needed` with the tools that need
  approval. Run the task again interactively to approve them.

### Idempotent starts

Send an `Idempotency-Key` header (or `idempotency_key`) to make a retried request safe: the
same key with the same team and task returns the run it already started (`200`, `"existing":
true`). The same key with a different team or task is refused with `409
idempotency_conflict`. Keys are kept per caller.

### Run and delegation statuses

| Run status | Meaning |
|------------|---------|
| `running` | The run is working. |
| `completed` | The lead finished. |
| `review_needed` | The lead finished, but guarded actions were not done because nobody could approve them. |
| `failed` | The lead could not finish (the error is in `reason`). |
| `cancelled` | Someone cancelled the run, or the stream that started it closed. |
| `timeout` | The run's time ran out. |
| `interrupted` | The process running it stopped. ALP marks such runs when it starts again. |

Each delegation ends `ok`, `review_needed`, `busy`, `refused` (a limit or budget stopped it),
`unavailable` (the member cannot take tasks now, with the reason), `failed`, `cancelled` or
`timeout`.

`POST /v1/teams/runs/{run_id}/cancel` cancels a run of the server that runs it; any other
answer is `409 not_running`. Pausing or archiving a team stops its running runs from
dispatching new delegations; work already started finishes.

## Limits and budgets

Every delegation of one run, at every depth, shares the run's limits:

| Limit | Default | What it bounds |
|-------|---------|----------------|
| `max_members` | 8 | Agents on a team, the lead included. |
| `max_depth` | 2 | Delegation depth: lead → member → member of a linked team. |
| `max_delegations` | 12 | Delegations per run. One that never ran (busy, unavailable) does not count. |
| `max_active_delegations` | 3 | Member tasks running at once in one run; one more answers `busy`. |
| `max_root_runs` | 2 | Team runs at once on this server; one more is refused with `429 busy`. |
| `run_timeout_seconds` | 600 | Wall-clock time of a run, approvals included. |
| `run_token_budget` | 40 000 | Tokens all members of a run may use. |
| `delegation_token_reservation` | 4 000 | Tokens reserved for each delegation, and the most one member reply may use. |

Each delegation reserves `delegation_token_reservation` tokens before it starts and gives back
what the member did not use. When the budget cannot cover another reservation, delegations
are refused. When a member's usage cannot be measured, the run dispatches nothing more, so a
budget is never exceeded unseen. The lead's own tokens count toward the run's total. A
member with its own lifetime budget (`max_total_tokens`) needs the reservation left in it.

The instance limits come from [`[teams]`](../getting-started/configuration.md#teams-agent-teams).
A team's settings can lower the six run limits (`max_depth`, `max_delegations`,
`max_active_delegations`, `run_timeout_seconds`, `run_token_budget`,
`delegation_token_reservation`) but never raise them above the instance's.

Other team settings:

| Setting | Default | Description |
|---------|---------|-------------|
| `allow_remote_models` | `false` | Let members whose model runs at a cloud provider take tasks. |
| `instructions` | `""` | Extra instructions for the lead (up to 4 000 characters). |

### Remote models

Delegated tasks, and the context of members that receive it, go to the model of the member
that runs them. When that model runs at a cloud provider, the text leaves this machine, so a
team must allow it with `allow_remote_models = true`. Without it, such a member answers
`unavailable`, and a team whose lead runs on a cloud model does not start. Plans and run
previews name every provider a run would reach.

## Schedules

A team can run a task on its own:

```bash
alp team edit Marketing --schedule interval --schedule-value 86400 \
  --schedule-task "Draft this week's post"
```

`interval` takes seconds (at least 60) and counts from the team's last scheduled run, or from
its creation before the first one. A run that came due while ALP was off starts once when ALP
is back, however many intervals passed. A schedule that you change while ALP is running counts
from the change; other edits don't move the next run.

`cron` takes a five-field expression evaluated in `[system_prompt] timezone`. A time that
passed while ALP was off is skipped. When the clocks go back, a time in the repeated hour runs
once; a schedule that runs every hour runs in both.

A scheduled run has the same limits as any run and nobody to ask for approvals, so guarded
actions end it `review_needed`. A schedule is skipped while the team's previous scheduled run is
still running, and paused or archived teams don't run.
Scheduled runs happen while `alp serve` (or the desktop app) is running.

## Templates

A template is a TOML file that describes a team with names and portable references, never
install-specific IDs or credentials. Export a team, share the file, and import it elsewhere:

```bash
alp team export Marketing -o marketing.toml
alp team import marketing.toml --map lead="Campaign Lead"
alp team templates            # templates that ship with ALP
alp team import marketing     # import a built-in template by name
```

In the app, **Import Template** on the Teams page starts from a built-in template or from a
file you choose or paste (at most 256 KiB). **Check Template** shows the agent chosen for each
member key, which you can change; the skills and services those agents lack, each with a link
to the agent's tab on the Agents page; and the plan. **Export** on a team's page saves
`<team name>.toml`: the browser downloads it, and the desktop app asks where to save it.

Importing maps each member key to an agent on this install, by the template's suggested name
or by `--map KEY=AGENT`. A missing agent stops the import; create it or map the key. Skills
(`local:video-brief`) and services (`mcp:<server name>`, `connector:<id>`) a member's agent
lacks are listed so you can grant them afterwards. An import never grants anything. Over
HTTP, `POST /v1/teams/import` takes `text` or `template`, an optional `mapping` and `name`,
and is a dry run unless you send `"dry_run": false`.

```toml
format = "alp-team"
version = 1

[team]
name = "Marketing"
description = "Plans a campaign and drafts its posts."
lead = "lead"                     # a member key

[team.settings]
max_delegations = 6
instructions = "Ask the editor for the post draft."

[[members]]
key = "lead"
name = "Marketing Lead"           # suggested agent name

[[members]]
key = "instagram"
name = "Instagram Editor"
agent_type = "monitor_operative"
description = "Writes captions and prepares Instagram posts."
tools = ["instagram_draft_post", "instagram_publish_post"]
share_context = true
skills = ["local:instagram-caption"]
services = ["mcp:instagram"]
```

A template is at most 256 KiB. Unknown keys are refused, and `team.schedule` takes the same
`type`, `value` and `task` as a team.

The built-in **Marketing** template has a lead, a video producer, an Instagram editor and an
automation member that prepares n8n workflows. Publishing a post and activating a workflow
are writes, so they always wait for your approval.

## Traces, audit and data

- Each delegated task is recorded as a trace when
  [`[traces]`](../getting-started/configuration.md#traces-trace-recording) is on; the
  delegation's `trace_id` links to it.
- Each finished run is written to the security audit log with its IDs, trigger, status,
  delegation and token counts. The audit entry never holds the task text.
- Teams, runs and delegations are stored in `~/.alp/agents.db` with the managed agents. Run
  records keep the task, the shared context and each member's result (bounded to 16 000
  characters), so treat the file as sensitive.

## HTTP API

Every route needs the server's API key, like `/v1/managed-agents`. Changing a team also
needs the [operator session](approvals.md#what-needs-the-operator-session): without it a
change answers `401`, and `403` on a server that offers no operator sessions. A `dry_run`
needs only the API key. Errors answer `{"detail": {"code", "message", "details"}}`.

| Method and path | What it does | Needs an operator session |
|-----------------|--------------|---------------------------|
| `GET /v1/teams` | Teams (`include_archived=true` for archived ones), agent names and the instance limits | No |
| `POST /v1/teams` | Create a team (`dry_run` for the plan only) | Yes, except a `dry_run` |
| `GET /v1/teams/{id}` | The team, its agents' names, run scope, effective limits, member history and revision log | No |
| `PATCH /v1/teams/{id}` | Change name, description, lead, members, settings (merged; `null` removes one) or schedule | Yes, except a `dry_run` |
| `POST /v1/teams/{id}/status` | `active`, `paused` or `archived` | Yes, except a `dry_run` |
| `DELETE /v1/teams/{id}` | Archive the team | Yes, except a `dry_run` |
| `GET /v1/teams/{id}/export` | The team as a template (`application/toml`) | No |
| `GET /v1/teams/templates` | Built-in templates | No |
| `POST /v1/teams/import` | Preview a template, or import it with `"dry_run": false` | To import |
| `GET /v1/teams/tool-options/{agent_id}` | The tools an agent holds now, to choose a scope from | No |
| `POST /v1/teams/{id}/runs` | Start a run (`stream`, `idempotency_key`; `Idempotency-Key` header) | No; approvals in a streamed run need it |
| `GET /v1/teams/{id}/runs` | The team's recent runs | No |
| `GET /v1/teams/runs/{run_id}` | A run with its delegation tree and, while it runs, its budget | No |
| `POST /v1/teams/runs/{run_id}/cancel` | Cancel a running run | No |

A streamed run sends `team_run` (the record), then `team_run_start`, `delegation_start`,
`delegation_end`, `tool_call_start`, `tool_call_end`, `approval_required`,
`approval_decision` and `team_run_end` as they happen, and ends with `done` or `error`.

Every event carries the `run_id` of the run that emitted it, with `root_run_id` and
`parent_run_id`. The lead and each member work in runs of their own:

- `delegation_start` and `delegation_end` come from the run that handed the task out. They
  carry `delegation_id`, `parent_delegation_id`, `team_run_id`, `team_id`, `from_agent_id`,
  `agent_id`, `agent_name`, `depth` and `member_run_id`. The start adds `task`; the end adds
  `status`, `reason` and `tokens`, plus `duration`, `trace_id` and `result` for a task that
  ran.
- `member_run_id` is the run the member works in. The member's own `tool_call_*`,
  `approval_required` and `approval_decision` events carry it as their `run_id`, so a client
  can show each approval request under its delegation. A refused delegation starts no run,
  and its `member_run_id` is empty.
- An event whose `run_id` matches no `member_run_id`, such as the lead's own approval
  request, belongs to the run as a whole.

`[teams] enabled = false` turns teams off: the routes answer `404`, `alp team` refuses, chat
has no `team_manage` tool, and no schedule runs.

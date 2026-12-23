# Task Scheduler

The task scheduler lets you run agent queries automatically on a schedule -- once at a future time, on a recurring interval, or via a cron expression. Scheduled tasks are persisted in SQLite so they survive process restarts, and execution is handled by a background daemon thread that polls for due tasks every 60 seconds.

!!! note "Optional component"
    No command runs scheduled tasks on its own, `alp serve` included. Tasks run while `alp scheduler start` runs, or while a program that you wrote runs the scheduler through the [Python API](#python-api).

---

## Schedule Types

| `schedule_type` | `schedule_value` format            | Example                     | Meaning                             |
|-----------------|------------------------------------|-----------------------------|-------------------------------------|
| `once`          | ISO 8601 datetime; without an offset it is UTC, with one it is converted to UTC | `"2026-03-01T09:00:00Z"`    | Run once at that timestamp          |
| `interval`      | Seconds as a string, a positive finite number | `"3600"`                    | Run every hour, the first time an hour from now |
| `cron`          | Standard 5-field cron expression   | `"0 9 * * 1-5"`             | 09:00 UTC, Monday–Friday            |

An invalid `once` value or an `interval` that is zero, negative, `nan` or `inf` is rejected when the task is created.

!!! tip "Cron support"
    `croniter`, which is installed with ALP, reads the cron expressions. Ranges, lists and step values all work.

Cron times are UTC unless the task's `metadata` names an IANA zone, for example
`{"timezone": "Europe/Berlin"}` (Python API). In a zone with daylight saving time:

- When the clocks go back, one hour of local time happens twice. A task with a fixed hour, such as
  `30 1 * * *`, runs in the first one only. A task that runs every hour (`*` as the hour) runs in both.
- When the clocks go forward, a task whose local time is skipped runs at the end of the gap.

---

## CLI Commands

The `alp scheduler` subcommand group manages tasks and the daemon from the terminal.

### Start the daemon

```bash
alp scheduler start
```

Runs due tasks in the foreground until interrupted (++ctrl+c++ or `SIGTERM`). It needs a running inference engine: without one it prints the reason and exits with code 1, and no task is touched. `--poll-interval SECONDS` overrides `[scheduler] poll_interval`. In production, run it under systemd or launchd (see [Deployment](../deployment/systemd.md)).

On shutdown the scheduler starts no more tasks and waits up to 10 seconds for the running one. A run that takes longer is logged as interrupted.

### Create a task

```bash
# Run once at a specific time
alp scheduler create "Generate the weekly summary report" \
  --type once \
  --value "2026-03-01T09:00:00Z"

# Run every hour
alp scheduler create "Check for new emails and summarize" \
  --type interval \
  --value "3600" \
  --agent orchestrator \
  --tools retrieval,think

# Run on a cron schedule
alp scheduler create "Summarize overnight logs" \
  --type cron \
  --value "0 8 * * 1-5"
```

### List tasks

```bash
# All tasks
alp scheduler list

# Active tasks only
alp scheduler list --status active

# Paused tasks
alp scheduler list --status paused

# Tasks that ended with an error
alp scheduler list --status failed
```

### Pause and resume tasks

```bash
# Pause a running task
alp scheduler pause a3f9b12c4d8e

# Resume -- next_run is recomputed from the current time
alp scheduler resume a3f9b12c4d8e
```

Resuming a `once` task that ended runs it again. `pause`, `resume` and `cancel` exit with code 1 when no task has the ID.

### Cancel a task

```bash
# Permanently cancel (status -> "cancelled", next_run cleared)
alp scheduler cancel a3f9b12c4d8e
```

### View run logs

```bash
# Last 10 executions for a task
alp scheduler logs a3f9b12c4d8e
```

Each run shows when it started and finished, whether it succeeded, and its result or error. A run that is still going, or whose process died, shows as `unfinished`.

### Run a task now

```bash
# Run the active task of an agent once, outside its schedule
alp scheduler run-task orchestrator
```

The run is logged like a scheduled one, and the command exits with code 1 if it fails.

---

## What Happens During a Run

**Nobody can approve anything.** A scheduled run has nobody to ask, so a tool call that needs [approval](approvals.md) is refused and the agent is told so. The capability policy and the rate limits apply as in any other run. Give a task only tools that work without approval.

**A run is never repeated on its own.** The scheduler moves a task's next run on before it starts the task, so several schedulers can share one database and each due task still runs once. If the process dies or is stopped during a run, that run is lost rather than repeated, because it may already have sent a message or changed a file:

- A recurring task goes on with its next run.
- A `once` task ends as `failed`. After a crash this takes up to 15 minutes and a running scheduler, because another scheduler could still be running the task.

The log shows such a run as failed with "The scheduler stopped during this run." To run a `once` task again, resume it.

**An error does not end a recurring task.** The run is logged as failed, and the next one starts on schedule. A `once` task whose run fails ends as `failed`.

**A task whose next run cannot be computed ends as `failed`.** Examples are a cron expression whose last date has passed and a time zone that does not exist. The log of its last run says why.

---

## Python API

```python title="scheduler_example.py"
from alp.system import SystemBuilder

system = SystemBuilder().scheduler(True).build()  # (1)!
scheduler = system.scheduler  # (2)!

# Create tasks
daily_summary = scheduler.create_task(
    prompt="Summarize the latest news headlines",
    schedule_type="cron",
    schedule_value="0 8 * * *",
    agent="simple",
)
print(f"Created task {daily_summary.id}, next run: {daily_summary.next_run}")

# List active tasks
for task in scheduler.list_tasks(status="active"):
    print(f"  {task.id}: {task.prompt} @ {task.next_run}")

# Manage task state
scheduler.pause_task(daily_summary.id)
scheduler.resume_task(daily_summary.id)   # next_run recomputed from now
scheduler.cancel_task(daily_summary.id)  # permanent

# Start the background thread
scheduler.start()   # (3)!

# ... application runs ...

system.close()   # (4)!
```

1. Reads `[scheduler]` in `config.toml` for the database path and the polling interval.
2. A `TaskScheduler`. When a task is due it calls `system.ask(task.prompt, agent=task.agent, tools=...)`.
3. Starts a daemon thread named `"alp-scheduler"`. Daemon threads exit when the main process exits.
4. Stops the scheduler too. `scheduler.stop()` stops only the scheduler; it returns `False` when a run did not end within 10 seconds.

To manage tasks without running them, `TaskScheduler(SchedulerStore(path))` needs no system. Its `start()` raises `RuntimeError`.

---

## ScheduledTask Fields

Every task is represented as a `ScheduledTask` dataclass.

| Field            | Type              | Default       | Description                                       |
|------------------|-------------------|---------------|---------------------------------------------------|
| `id`             | `str`             | auto (16 hex) | Unique task identifier                            |
| `prompt`         | `str`             | --            | Query sent to the agent on execution              |
| `schedule_type`  | `str`             | --            | `"cron"`, `"interval"`, or `"once"`              |
| `schedule_value` | `str`             | --            | Cron expression, interval seconds, or ISO datetime|
| `context_mode`   | `str`             | `"isolated"`  | Execution context mode                            |
| `status`         | `str`             | `"active"`    | `"active"`, `"paused"`, `"completed"`, `"cancelled"`, `"failed"` |
| `next_run`       | `str` or `None`   | computed      | ISO 8601 UTC datetime of the next execution       |
| `last_run`       | `str` or `None`   | `None`        | ISO 8601 UTC datetime of the last execution       |
| `agent`          | `str`             | `"simple"`    | Agent registry key to use for execution           |
| `tools`          | `str`             | `""`          | Comma-separated tool names for the agent          |
| `metadata`       | `dict`            | `{}`          | Arbitrary metadata for the task                   |

---

## Using Scheduler Tools with Agents

The five scheduler MCP tools (`schedule_task`, `list_scheduled_tasks`, `pause_scheduled_task`, `resume_scheduled_task`, `cancel_scheduled_task`) can be passed to any `ToolUsingAgent`, allowing an agent to schedule follow-up tasks autonomously.

```bash
# Let the orchestrator schedule its own follow-up
alp ask --agent orchestrator \
  --tools schedule_task,list_scheduled_tasks \
  "Research transformer architectures and schedule a daily summary at 8am"
```

```python
from alp import ALP

j = ALP()
response = j.ask(
    "Schedule a weekly digest of research papers every Monday at 9am",
    agent="orchestrator",
    tools=["schedule_task"],
)
print(response)
```

The tasks go into the same database as those from `alp scheduler create`, and run while `alp scheduler start` runs. Nobody can approve anything in a scheduled run, so calls that need approval are refused.

See [Scheduler Tools](tools.md#scheduler-tools) for full parameter reference.

---

## Configuration

Scheduler settings live in the `[scheduler]` section of `~/.alp/config.toml`.

```toml title="~/.alp/config.toml"
[scheduler]
enabled = false
db_path = "/home/me/tasks/scheduler.db"
poll_interval = 60
```

| Key              | Type   | Default                          | Description                                |
|------------------|--------|----------------------------------|--------------------------------------------|
| `enabled`        | `bool` | `false`                          | Give every `ALPSystem` a `scheduler`, as `SystemBuilder.scheduler(True)` does. It does not start it |
| `db_path`        | `str`  | `~/.alp/scheduler.db`     | SQLite database path, written out in full: `~` is not expanded |
| `poll_interval`  | `int`  | `60`                             | Seconds between polling cycles             |

---

## See Also

- [Scheduler Tools reference](tools.md#scheduler-tools) -- MCP tool parameter details
- [Architecture: Agentic Logic](../architecture/agents.md) -- how the scheduler integrates with agents
- [Deployment: systemd](../deployment/systemd.md) -- running the scheduler as a system service

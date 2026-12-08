"""Teams: a lead agent that delegates tasks to member agents.

* :mod:`alp.teams.store` — teams, memberships, runs and delegations in
  ``agents.db``;
* :mod:`alp.teams.service` — validated changes (plans) and run previews;
* :mod:`alp.teams.runner` — runs, the ``delegate`` tool and shared limits;
* :mod:`alp.teams.scheduler` — scheduled team runs;
* :mod:`alp.teams.portable` — versioned TOML templates (export and import).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from alp.teams.limits import TeamLimits
from alp.teams.runner import TeamRunError, TeamRunner
from alp.teams.scheduler import TeamScheduler
from alp.teams.service import TeamService, TeamServiceError
from alp.teams.store import TeamStore


@dataclass(slots=True)
class TeamRuntime:
    """The service, runner and scheduler of one process."""

    service: TeamService
    runner: TeamRunner
    scheduler: TeamScheduler


def build_team_runtime(
    manager: Any,
    executor: Any,
    config: Any = None,
    *,
    audit: Any = None,
) -> TeamRuntime:
    """Wire a team runtime over the agent store and a managed-agent executor.

    The scheduler is created but not started.
    """
    limits = TeamLimits.from_config(config)
    teams_config = getattr(config, "teams", None)
    service = TeamService(
        TeamStore(manager),
        limits,
        availability=executor.task_availability,
        model_for=executor.task_model,
    )
    runner = TeamRunner(service, executor, audit=audit)
    timezone_name = getattr(getattr(config, "system_prompt", None), "timezone", "")
    scheduler = TeamScheduler(
        runner,
        poll_seconds=float(getattr(teams_config, "schedule_poll_seconds", 5.0) or 5.0),
        timezone_name=timezone_name or None,
    )
    service.attach_scheduler(scheduler)
    return TeamRuntime(service=service, runner=runner, scheduler=scheduler)


__all__ = [
    "TeamLimits",
    "TeamRunError",
    "TeamRunner",
    "TeamRuntime",
    "TeamScheduler",
    "TeamService",
    "TeamServiceError",
    "TeamStore",
    "build_team_runtime",
]

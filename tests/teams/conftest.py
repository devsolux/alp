"""Fixtures for team tests: a real agent store and executor, a fake engine."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import pytest

from alp.agents.executor import AgentExecutor
from alp.agents.manager import AgentManager
from alp.core.events import EventBus
from alp.teams.limits import TeamLimits
from alp.teams.runner import TeamRunner
from alp.teams.service import TeamService
from alp.teams.store import TeamStore
from alp.tools.approval_store import ApprovalStore
from tests.teams.fake_services import TeamSystem
from tests.teams.team_engine import TeamEngine


@dataclass
class TeamWorld:
    manager: AgentManager
    executor: AgentExecutor
    service: TeamService
    runner: TeamRunner
    engine: TeamEngine
    limits: TeamLimits
    system: TeamSystem

    def agent(self, name: str, **config: Any) -> dict[str, Any]:
        return self.manager.create_agent(
            name,
            agent_type="monitor_operative",
            config={"model": "fake-model", "instruction": f"{name} works", **config},
        )

    def script(self, **scripts: Any) -> None:
        """Set agents' scripts; each starts again from its first step."""
        for name, steps in scripts.items():
            self.engine._scripts[name] = list(steps)
            self.engine._steps.pop(name, None)

    def with_limits(self, **changes: Any) -> TeamWorld:
        limits = TeamLimits(**{**self.limits.to_json(), **changes})
        service = TeamService(
            self.service.store,
            limits,
            availability=self.executor.task_availability,
            model_for=self.executor.task_model,
        )
        self.service = service
        self.limits = limits
        self.runner = TeamRunner(service, self.executor)
        return self


@pytest.fixture
def world(tmp_path, builtin_agent_types):  # noqa: ARG001
    manager = AgentManager(db_path=str(tmp_path / "agents.db"))
    engine = TeamEngine({})
    executor = AgentExecutor(manager=manager, event_bus=EventBus())
    system = TeamSystem(engine)
    executor.set_system(system)
    limits = TeamLimits()
    service = TeamService(
        TeamStore(manager),
        limits,
        availability=executor.task_availability,
        model_for=executor.task_model,
    )
    runner = TeamRunner(service, executor)
    yield TeamWorld(manager, executor, service, runner, engine, limits, system)
    manager.close()


@pytest.fixture
def approvals(tmp_path):
    store = ApprovalStore(str(tmp_path / "approvals.db"))
    yield store
    store.close()

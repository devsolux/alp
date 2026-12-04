"""Bundle dataclasses that group cohesive subsystems of ALPSystem."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from alp.agents._stubs import BaseAgent
    from alp.agents.executor import AgentExecutor
    from alp.agents.manager import AgentManager
    from alp.agents.scheduler import AgentScheduler
    from alp.scheduler.scheduler import TaskScheduler
    from alp.scheduler.store import SchedulerStore
    from alp.security.audit import AuditLogger
    from alp.security.boundary import BoundaryGuard
    from alp.security.capabilities import CapabilityPolicy
    from alp.telemetry.gpu_monitor import GpuMonitor
    from alp.telemetry.store import TelemetryStore
    from alp.traces.collector import TraceCollector
    from alp.traces.store import TraceStore


@dataclass
class SecurityContext:
    """Security policy, audit, and boundary enforcement."""

    capability_policy: CapabilityPolicy | None = None
    audit_logger: AuditLogger | None = None
    boundary_guard: BoundaryGuard | None = None
    rate_limiter: Any | None = None


@dataclass
class Observability:
    """Telemetry, traces, and hardware monitoring."""

    telemetry_store: TelemetryStore | None = None
    trace_store: TraceStore | None = None
    trace_collector: TraceCollector | None = None
    gpu_monitor: GpuMonitor | None = None


@dataclass
class AgentRuntime:
    """Active agent and agent lifecycle managers."""

    agent: BaseAgent | None = None
    agent_name: str = ""
    manager: AgentManager | None = None
    scheduler: AgentScheduler | None = None
    executor: AgentExecutor | None = None


@dataclass
class Scheduling:
    """Task scheduler and its persistent store."""

    store: SchedulerStore | None = None
    runner: TaskScheduler | None = None

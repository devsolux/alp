"""Structural protocols for substituting fakes in place of ALPSystem."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from alp.core.config import ALPConfig
    from alp.core.events import EventBus
    from alp.engine._stubs import InferenceEngine
    from alp.security.capabilities import CapabilityPolicy
    from alp.sessions.session import SessionStore
    from alp.tools._stubs import BaseTool
    from alp.tools.storage._stubs import MemoryBackend
    from alp.traces.collector import TraceCollector
    from alp.traces.store import TraceStore


class OrchestratorDeps(Protocol):
    """Minimum surface of ALPSystem that QueryOrchestrator depends on.

    Tests can satisfy this with a lightweight class — no need to construct
    the full ALPSystem dataclass or materialize every subsystem.
    """

    config: ALPConfig
    bus: EventBus
    engine: InferenceEngine
    engine_key: str
    model: str
    agent_name: str
    tools: list[BaseTool]
    memory_backend: MemoryBackend | None
    capability_policy: CapabilityPolicy | None
    rate_limiter: Any | None
    session_store: SessionStore | None
    trace_store: TraceStore | None
    trace_collector: TraceCollector | None  # written by _run_agent

    # Optional attribute (getattr with default) — declared for type clarity.
    _skill_few_shot_examples: Any

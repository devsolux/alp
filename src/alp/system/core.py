"""ALPSystem — the fully wired system dataclass."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from alp.core.config import ALPConfig
from alp.core.events import EventBus
from alp.core.types import Message, Role
from alp.engine._stubs import InferenceEngine
from alp.system.bundles import (
    AgentRuntime,
    Observability,
    Scheduling,
    SecurityContext,
)
from alp.tools._stubs import BaseTool, ToolExecutor

if TYPE_CHECKING:
    from alp.agents._stubs import BaseAgent
    from alp.agents.executor import AgentExecutor
    from alp.agents.manager import AgentManager
    from alp.agents.scheduler import AgentScheduler
    from alp.channels._stubs import BaseChannel
    from alp.learning._stubs import RouterPolicy
    from alp.learning.learning_orchestrator import LearningOrchestrator
    from alp.mcp.runtime import McpRuntime
    from alp.operators.manager import OperatorManager
    from alp.sandbox.runner import ContainerRunner
    from alp.scheduler.scheduler import TaskScheduler
    from alp.scheduler.store import SchedulerStore
    from alp.security.audit import AuditLogger
    from alp.security.boundary import BoundaryGuard
    from alp.security.capabilities import CapabilityPolicy
    from alp.sessions.session import SessionStore
    from alp.skills.manager import SkillManager
    from alp.speech._stubs import SpeechBackend
    from alp.system.orchestrator import QueryOrchestrator
    from alp.telemetry.gpu_monitor import GpuMonitor
    from alp.telemetry.store import TelemetryStore
    from alp.tools.storage._stubs import MemoryBackend
    from alp.traces.collector import TraceCollector
    from alp.traces.store import TraceStore
    from alp.workflow.engine import WorkflowEngine

logger = logging.getLogger(__name__)


@dataclass
class ALPSystem:
    """Fully wired system -- the single source of truth for primitive composition."""

    config: ALPConfig
    bus: EventBus
    engine: InferenceEngine
    engine_key: str
    model: str
    agent: BaseAgent | None = None
    agent_name: str = ""
    tools: list[BaseTool] = field(default_factory=list)
    tool_executor: ToolExecutor | None = None
    memory_backend: MemoryBackend | None = None
    channel_backend: BaseChannel | None = None
    router: RouterPolicy | None = None
    telemetry_store: TelemetryStore | None = None
    trace_store: TraceStore | None = None
    trace_collector: TraceCollector | None = None
    gpu_monitor: GpuMonitor | None = None
    scheduler_store: SchedulerStore | None = None
    scheduler: TaskScheduler | None = None
    container_runner: ContainerRunner | None = None
    workflow_engine: WorkflowEngine | None = None
    session_store: SessionStore | None = None
    capability_policy: CapabilityPolicy | None = None
    audit_logger: AuditLogger | None = None
    boundary_guard: BoundaryGuard | None = None
    operator_manager: OperatorManager | None = None
    agent_manager: AgentManager | None = None
    agent_scheduler: AgentScheduler | None = None
    agent_executor: AgentExecutor | None = None
    speech_backend: SpeechBackend | None = None
    skill_manager: SkillManager | None = None
    _learning_orchestrator: LearningOrchestrator | None = None
    # Owns this process's MCP connections (config and managed servers).
    mcp_runtime: McpRuntime | None = None
    # Keep newly added fields after every pre-existing positional field so
    # older positional ALPSystem(...) calls retain their original meaning.
    mcp_tools: list[BaseTool] = field(default_factory=list)
    rate_limiter: Any | None = None

    @property
    def security(self) -> SecurityContext:
        return SecurityContext(
            capability_policy=self.capability_policy,
            audit_logger=self.audit_logger,
            boundary_guard=self.boundary_guard,
            rate_limiter=self.rate_limiter,
        )

    @property
    def observability(self) -> Observability:
        return Observability(
            telemetry_store=self.telemetry_store,
            trace_store=self.trace_store,
            trace_collector=self.trace_collector,
            gpu_monitor=self.gpu_monitor,
        )

    @property
    def agents(self) -> AgentRuntime:
        return AgentRuntime(
            agent=self.agent,
            agent_name=self.agent_name,
            manager=self.agent_manager,
            scheduler=self.agent_scheduler,
            executor=self.agent_executor,
        )

    @property
    def scheduling(self) -> Scheduling:
        return Scheduling(
            store=self.scheduler_store,
            runner=self.scheduler,
        )

    def _get_orchestrator(self) -> QueryOrchestrator:
        orch = self.__dict__.get("_orchestrator")
        if orch is None:
            from alp.system.orchestrator import QueryOrchestrator

            orch = QueryOrchestrator(self)
            self.__dict__["_orchestrator"] = orch
        return orch

    def ask(
        self,
        query: str,
        *,
        context: bool = True,
        temperature: float | None = None,
        max_tokens: int | None = None,
        agent: str | None = None,
        tools: list[str] | None = None,
        system_prompt: str | None = None,
        operator_id: str | None = None,
        prior_messages: list[Message] | None = None,
    ) -> dict[str, Any]:
        return self._get_orchestrator().ask(
            query,
            context=context,
            temperature=temperature,
            max_tokens=max_tokens,
            agent=agent,
            tools=tools,
            system_prompt=system_prompt,
            operator_id=operator_id,
            prior_messages=prior_messages,
        )

    def _detect_agent_intent(self, query: str) -> str | None:
        return self._get_orchestrator()._detect_agent_intent(query)

    def _build_tools(self, tool_names: list[str]) -> list[BaseTool]:
        return self._get_orchestrator()._build_tools(tool_names)

    def _run_agent(
        self,
        query,
        messages,
        agent_name,
        tool_names,
        temperature,
        max_tokens,
        *,
        system_prompt=None,
        operator_id=None,
        prior_messages=None,
    ) -> dict[str, Any]:
        return self._get_orchestrator()._run_agent(
            query,
            messages,
            agent_name,
            tool_names,
            temperature,
            max_tokens,
            system_prompt=system_prompt,
            operator_id=operator_id,
            prior_messages=prior_messages,
        )

    def answer_channel_message(self, cm: Any) -> str:
        """Run one inbound channel message through this system; return the reply.

        Sessions are isolated per ``"<channel>:<conversation_id>"`` key, so
        each chat keeps its own history. The caller must already have
        checked the sender with :func:`alp.channels.allowlist.check_sender`.
        """
        from alp.core.types import Message

        if self.session_store is None:
            from pathlib import Path

            from alp.sessions.session import SessionStore

            self.session_store = SessionStore(
                db_path=Path(self.config.sessions.db_path).expanduser(),
                max_age_hours=self.config.sessions.max_age_hours,
                consolidation_threshold=self.config.sessions.consolidation_threshold,
            )
        session_store = self.session_store

        session = session_store.get_or_create(
            f"{cm.channel}:{cm.conversation_id}",
            channel=cm.channel,
            channel_user_id=cm.sender,
        )

        prior_msgs: list[Message] = []
        for sm in session.messages:
            try:
                role = Role(sm.role)
            except ValueError:
                role = Role.USER
            prior_msgs.append(Message(role=role, content=sm.content))

        try:
            if self.agent_name and self.agent_name != "none":
                result = self.ask(
                    cm.content,
                    context=False,
                    agent=self.agent_name,
                    prior_messages=prior_msgs,
                )
            else:
                result = self.ask(
                    cm.content,
                    context=False,
                    prior_messages=prior_msgs,
                )
            reply = result.get("content", "")
        except Exception:
            logger.exception("Channel message handler error")
            reply = "Sorry, I encountered an error processing your message."

        try:
            session_store.save_message(
                session.session_id,
                "user",
                cm.content,
                channel=cm.channel,
            )
            session_store.save_message(
                session.session_id,
                "assistant",
                reply,
                channel=cm.channel,
            )
        except Exception:
            logger.debug("Session save error", exc_info=True)
        return reply

    def wire_channel(self, channel_bridge: Any) -> None:
        """Answer every message *channel_bridge* receives through this system.

        Each message first passes the sender check
        (``[channel.<name>] allowed_senders``); a rejected one gets no reply.
        The rest go through :meth:`answer_channel_message` and the reply is
        sent back on the same channel.

        Parameters
        ----------
        channel_bridge:
            A connected :class:`~alp.channels._stubs.BaseChannel`
            instance whose ``on_message`` method accepts a callable.
        """
        from alp.channels.allowlist import check_sender

        _system = self  # capture for closure

        def _on_channel_message(cm) -> None:
            if not check_sender(_system.config.channel, cm.channel, cm.sender):
                return
            reply = _system.answer_channel_message(cm)
            if reply:
                try:
                    # Canonical channel send contract (see BaseChannel.send):
                    # the first positional arg is the DESTINATION id, and the
                    # `conversation_id=` kwarg is the inbound message id used as
                    # a reply/thread reference.  ``cm.conversation_id`` holds the
                    # real per-adapter destination (Discord/Slack channel id,
                    # Telegram chat id, ...) while ``cm.channel`` is only the
                    # channel TYPE label ("discord", "telegram", ...).  Passing
                    # the type label as the destination produced HTTP 400s
                    # (#515) and using the channel id as a reply reference
                    # produced MESSAGE_REFERENCE_UNKNOWN_MESSAGE (#516).
                    channel_bridge.send(
                        cm.conversation_id,
                        reply,
                        conversation_id=getattr(cm, "message_id", ""),
                    )
                except Exception:
                    logger.exception("Channel send error")

        channel_bridge.on_message(_on_channel_message)

    def get_managed_agent_mcp_tools(self, agent: dict[str, Any]) -> list[BaseTool]:
        """Return exactly the MCP tools the managed *agent* may use."""
        # Grants live in the runtime's agent store; without it there is
        # nothing to check, so the agent gets no MCP tools.
        if self.mcp_runtime is not None:
            return self.mcp_runtime.agent_tools(agent)
        return []

    def _close_mcp_clients(self) -> None:
        """Close the MCP runtime and its connections."""
        if self.mcp_runtime is not None:
            try:
                self.mcp_runtime.close()
            except Exception:
                logger.debug("Error closing MCP runtime", exc_info=True)

    def close(self) -> None:
        """Release resources."""
        # Ticks in progress still use the engine and the stores.
        if self.agent_scheduler is not None:
            self.agent_scheduler.stop()
        if self.scheduler and hasattr(self.scheduler, "stop"):
            self.scheduler.stop()
        for resource in (
            self.scheduler_store,
            self.engine,
            self.gpu_monitor,
            self.telemetry_store,
            self.trace_store,
            self.memory_backend,
            self.session_store,
            self.channel_backend,
            self.workflow_engine,
            self.container_runner,
        ):
            if resource and hasattr(resource, "close"):
                resource.close()
        if self.agent_manager is not None:
            self.agent_manager.close()
        self._close_mcp_clients()

    def __enter__(self) -> ALPSystem:
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()


__all__ = ["ALPSystem"]

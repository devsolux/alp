"""TraceCollector — wraps any BaseAgent to record interaction traces."""

from __future__ import annotations

import logging
import threading
import time
from typing import Any

from alp.agents._stubs import AgentContext, AgentResult, BaseAgent
from alp.core.events import Event, EventBus, EventType, published_in
from alp.core.run_context import RunContext, current_run, use_run
from alp.core.types import StepType, Trace, TraceStep
from alp.traces.store import TraceStore

logger = logging.getLogger(__name__)


class TraceCollector:
    """Wraps a ``BaseAgent`` and records a :class:`Trace` for every ``run()``.

    The collector subscribes to the ``EventBus`` to capture inference, tool,
    and memory events emitted during agent execution, converting them into
    ``TraceStep`` objects.  Only events of this run and the runs it starts
    count, because the bus is shared with every other run.  When the agent
    finishes, the complete ``Trace`` is persisted to the ``TraceStore`` and
    published on the bus.

    Enhanced to capture full model response content, tool call arguments and
    results, and the complete conversation message history.

    Usage::

        agent = OrchestratorAgent(engine, model, tools=tools, bus=bus)
        collector = TraceCollector(agent, store=trace_store, bus=bus)
        result = collector.run("What is 2+2?")
        trace = collector.last_trace  # Rich trace with steps + messages
    """

    def __init__(
        self,
        agent: BaseAgent,
        *,
        store: TraceStore | None = None,
        bus: EventBus | None = None,
    ) -> None:
        self._agent = agent
        self._store = store
        self._bus = bus
        self._current_steps: list[TraceStep] = []
        self._current_model: str = ""
        self._current_engine: str = ""
        self._run: RunContext | None = None
        # The start events without an end yet, per event type and thread.
        self._started: dict[tuple[EventType, int], list[Event]] = {}
        self._last_trace: Trace | None = None

    def run(
        self,
        input: str,
        context: AgentContext | None = None,
        **kwargs: Any,
    ) -> AgentResult:
        """Execute the wrapped agent and record a trace."""
        self._current_steps = []
        self._current_model = ""
        self._current_engine = ""
        self._started = {}
        self._run = current_run() or RunContext()

        # Subscribe to events for trace collection
        unsubs = self._subscribe()

        started_at = time.time()
        try:
            with use_run(self._run):
                result = self._agent.run(input, context=context, **kwargs)
        finally:
            self._unsubscribe(unsubs)

        ended_at = time.time()

        # Add final respond step
        self._current_steps.append(
            TraceStep(
                step_type=StepType.RESPOND,
                timestamp=ended_at,
                duration_seconds=0.0,
                output={"content": result.content, "turns": result.turns},
            )
        )

        # Extract messages from agent result metadata
        messages: list[dict[str, Any]] = result.metadata.get("messages", [])

        # Build and persist the trace
        trace = Trace(
            query=input,
            agent=getattr(self._agent, "agent_id", "unknown"),
            model=self._current_model,
            engine=self._current_engine,
            steps=list(self._current_steps),
            result=result.content,
            messages=messages,
            started_at=started_at,
            ended_at=ended_at,
        )
        # Recompute totals from steps
        for step in trace.steps:
            trace.total_latency_seconds += step.duration_seconds
            trace.total_tokens += step.output.get("tokens", 0)

        self._last_trace = trace

        if self._store is not None:
            try:
                self._store.save(trace)
            except Exception:
                # The answer exists. A full disk or a locked database must not
                # take it away from the person who asked.
                logger.warning("Could not save the trace of a run", exc_info=True)

        if self._bus is not None:
            self._bus.publish(EventType.TRACE_COMPLETE, {"trace": trace})

        return result

    @property
    def last_trace(self) -> Trace | None:
        """Return the trace from the most recent ``run()``."""
        return self._last_trace

    # -- event handlers --------------------------------------------------------

    def _subscribe(self) -> list[tuple]:
        if self._bus is None:
            return []
        run = self._run

        def of_this_run(handler: Any) -> Any:
            def handle(event: Event) -> None:
                if run is not None and published_in(run):
                    handler(event)

            return handle

        handlers = [
            (EventType.INFERENCE_START, of_this_run(self._on_inference_start)),
            (EventType.INFERENCE_END, of_this_run(self._on_inference_end)),
            (EventType.TOOL_CALL_START, of_this_run(self._on_start)),
            (EventType.TOOL_CALL_END, of_this_run(self._on_tool_end)),
            (EventType.MEMORY_RETRIEVE, of_this_run(self._on_memory_retrieve)),
        ]
        for evt_type, handler in handlers:
            self._bus.subscribe(evt_type, handler)
        return handlers

    def _unsubscribe(self, handlers: list[tuple]) -> None:
        if self._bus is None:
            return
        for evt_type, handler in handlers:
            self._bus.unsubscribe(evt_type, handler)

    def _on_start(self, event: Event) -> None:
        key = (event.event_type, threading.get_ident())
        self._started.setdefault(key, []).append(event)

    def _start_of(self, event: Event, start_type: EventType) -> Event:
        """The start that belongs to the end *event*, or *event* without one.

        A call starts and ends on one thread, so parallel calls that end in
        another order still find their own start. The latest one counts: a call
        inside a call ends first, and a failed model call never ends.
        """
        started = self._started.get((start_type, threading.get_ident()))
        return started.pop() if started else event

    def _on_inference_start(self, event: Event) -> None:
        self._current_model = event.data.get("model", self._current_model)
        self._current_engine = event.data.get("engine", self._current_engine)
        self._on_start(event)

    def _on_inference_end(self, event: Event) -> None:
        started = self._start_of(event, EventType.INFERENCE_START)
        start = started.timestamp
        data = event.data
        usage = data.get("usage", {})
        self._current_steps.append(
            TraceStep(
                step_type=StepType.GENERATE,
                timestamp=start,
                duration_seconds=event.timestamp - start,
                input={"model": started.data.get("model", self._current_model)},
                output={
                    "prompt_tokens": usage.get("prompt_tokens", 0),
                    "completion_tokens": usage.get("completion_tokens", 0),
                    "total_tokens": usage.get("total_tokens", 0),
                    "tokens": usage.get(
                        "total_tokens",
                        data.get("total_tokens", 0),
                    ),
                    "content": data.get("content", ""),
                    "tool_calls": data.get("tool_calls", []),
                    "tool_results": data.get("tool_results", []),
                    "content_blocks": data.get("content_blocks", []),
                    "finish_reason": data.get("finish_reason", ""),
                },
                metadata={
                    "engine": started.data.get("engine", self._current_engine),
                    "ttft": data.get("ttft", 0.0),
                    "energy_joules": data.get("energy_joules", 0.0),
                    "power_watts": data.get("power_watts", 0.0),
                    "gpu_utilization_pct": data.get(
                        "gpu_utilization_pct",
                        0.0,
                    ),
                    "throughput_tok_per_sec": data.get(
                        "throughput_tok_per_sec",
                        0.0,
                    ),
                },
            )
        )

    def _on_tool_end(self, event: Event) -> None:
        started = self._start_of(event, EventType.TOOL_CALL_START)
        start = started.timestamp
        # Pull through any metadata the tool attached to its ToolResult
        # (e.g. SkillTool's skill/skill_source/skill_kind tags) so the
        # SkillOptimizer can bucket traces by skill name.
        result_metadata = event.data.get("metadata") or {}
        self._current_steps.append(
            TraceStep(
                step_type=StepType.TOOL_CALL,
                timestamp=start,
                duration_seconds=event.data.get(
                    "latency",
                    event.timestamp - start,
                ),
                input={
                    "tool": event.data.get("tool", ""),
                    "arguments": started.data.get("arguments", {}),
                },
                output={
                    "success": event.data.get("success", False),
                    "result": event.data.get("result", ""),
                },
                metadata=dict(result_metadata),
            )
        )

    def _on_memory_retrieve(self, event: Event) -> None:
        self._current_steps.append(
            TraceStep(
                step_type=StepType.RETRIEVE,
                timestamp=event.timestamp,
                duration_seconds=event.data.get("latency", 0.0),
                input={"query": event.data.get("query", "")},
                output={
                    "num_results": event.data.get("num_results", 0),
                },
            )
        )


def record_response_trace(
    store: TraceStore | None,
    *,
    query: str,
    result: str,
    model: str = "",
    engine: str = "",
    agent: str = "server",
    started_at: float,
    ended_at: float,
) -> Trace | None:
    """Persist a minimal single-step ``Trace`` for a non-agent response.

    The streaming SSE and WebSocket chat paths stream straight from the
    engine, bypassing the agent (and therefore ``TraceCollector``). They call
    this so those interactions still land in ``traces.db`` — otherwise streamed
    chats, which are the desktop GUI's main path, would never produce traces.

    Best-effort: returns the saved ``Trace`` or ``None`` (when *store* is
    ``None`` or persistence raised), and never propagates an exception into the
    caller's response path.
    """
    if store is None:
        return None
    try:
        duration = max(0.0, ended_at - started_at)
        trace = Trace(
            query=query,
            agent=agent,
            model=model,
            engine=engine,
            result=result,
            started_at=started_at,
            ended_at=ended_at,
            steps=[
                TraceStep(
                    step_type=StepType.RESPOND,
                    timestamp=ended_at,
                    duration_seconds=duration,
                    output={"content": result},
                )
            ],
        )
        trace.total_latency_seconds = duration
        store.save(trace)
        return trace
    except Exception:
        import logging

        logging.getLogger("alp.traces").debug(
            "record_response_trace failed", exc_info=True
        )
        return None


__all__ = ["TraceCollector", "record_response_trace"]

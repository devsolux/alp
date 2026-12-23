"""AgentExecutor — runs a single agent tick."""

from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any

from alp.agents._stubs import AgentResult
from alp.agents.errors import (
    AgentTickError,
    EscalateError,
    FatalError,
    InterruptedTickError,
    classify_error,
    retry_delay,
)
from alp.agents.grants import StoreConflict
from alp.agents.tasks import AgentTask, TaskResult
from alp.agents.tool_resolver import ResolvedAgentTools, resolve_agent_tools
from alp.core.events import EventBus, EventType
from alp.core.run_context import (
    ACTOR_SCHEDULER,
    Actor,
    RunContext,
    current_run,
    use_run,
)

if TYPE_CHECKING:
    from alp.agents.manager import AgentManager

logger = logging.getLogger(__name__)

_MAX_RETRIES = 3

# What counts as a sign of life for stall detection.
_ACTIVITY_EVENTS = (
    EventType.TOOL_CALL_START,
    EventType.TOOL_CALL_END,
    EventType.INFERENCE_START,
    EventType.INFERENCE_END,
)

# Default model for monitor_operative / long-horizon agent ticks. Small Qwen
# models emit tool_calls but, when given the full MonitorOperative system prompt
# alongside a `think` no-op tool, reliably picks `think` instead of the real
# action tools — producing tickless prose from training-data memory.
# gemma4:31b follows the function-calling protocol with the same prompt and
# actually invokes web_search / memory_retrieve. Explicit ``config["model"]``
# on an agent still wins.
_AGENT_TICK_DEFAULT_MODEL = "gemma4:31b"


def _should_retry_empty_result(result: AgentResult) -> bool:
    """Retry only a genuinely empty turn with no completed tool effects."""

    return not (result.content or "").strip() and not result.tool_results


def _resolve_tick_model(config: dict[str, Any], system: Any) -> str:
    """Resolve a managed tick model without hiding the system default."""

    return (
        config.get("model")
        or (getattr(system, "model", "") if system is not None else "")
        or _AGENT_TICK_DEFAULT_MODEL
    )


def _available_tick_models(engine: Any, resolved_model: str) -> list[str]:
    """Return every model the active engine can actually route to.

    Keep the resolved default first when the engine confirms it is available,
    preserving the existing fallback behavior. Some remote engines cannot list
    models, so retain the resolved model as a last-resort singleton when model
    discovery fails or returns no usable identifiers.
    """

    try:
        listed = engine.list_models()
    except Exception as exc:
        logger.warning("Could not list models for managed-agent routing: %s", exc)
        return [resolved_model] if resolved_model else []

    candidates = [listed] if isinstance(listed, str) else listed or []
    available: list[str] = []
    for candidate in candidates:
        normalized = candidate.strip() if isinstance(candidate, str) else ""
        if normalized and normalized not in available:
            available.append(normalized)

    if not available:
        return [resolved_model] if resolved_model else []
    if resolved_model in available:
        available.remove(resolved_model)
        available.insert(0, resolved_model)
    return available


def _tool_calls_for_storage(result: AgentResult) -> list[dict[str, Any]] | None:
    """Convert executor tool results to the managed-message storage contract."""

    calls: list[dict[str, Any]] = []
    for tool_result in result.tool_results:
        metadata = getattr(tool_result, "metadata", {}) or {}
        arguments = metadata.get("arguments", "")
        if not isinstance(arguments, str):
            try:
                arguments = json.dumps(arguments, sort_keys=True)
            except (TypeError, ValueError):
                arguments = json.dumps(str(arguments))
        calls.append(
            {
                "tool": getattr(tool_result, "tool_name", ""),
                "arguments": arguments,
                "result": getattr(tool_result, "content", "") or "",
                "success": bool(getattr(tool_result, "success", False)),
                # SSE and the frontend persist/display latency in milliseconds.
                "latency": float(getattr(tool_result, "latency_seconds", 0.0) or 0.0)
                * 1000.0,
            }
        )
    return calls or None


class AgentExecutor:
    """Executes a single tick for a managed agent.

    Constructor receives a ALPSystem reference for access to engine,
    tools, config, memory backends, and all other primitives.
    """

    def __init__(
        self,
        manager: AgentManager,
        event_bus: EventBus,
        system: Any = None,
        trace_store: Any = None,
    ) -> None:
        self._system = system
        self._manager = manager
        self._bus = event_bus
        self._trace_store = trace_store
        self._toolkit_local = threading.local()

    def set_system(self, system: Any) -> None:
        """Deferred system injection — called after ALPSystem is constructed."""
        self._system = system

    def _set_activity(self, agent_id: str, activity: str) -> None:
        """Update the agent's current_activity for progress visibility."""
        try:
            self._manager.update_agent(agent_id, current_activity=activity)
        except Exception:
            pass  # Non-critical

    def run_ephemeral(
        self,
        agent_type: str,
        system_prompt: str,
        input_text: str,
        tools: list[str] | None = None,
    ) -> Any:
        """Run a one-shot agent turn with no lifecycle tracking."""
        from alp.core.registry import AgentRegistry

        agent_cls = AgentRegistry.get(agent_type)
        engine = (
            getattr(self._system, "engine", None)
            if self._system is not None
            else getattr(self._manager, "_engine", None)
        )
        if not tools:
            agent = agent_cls(
                engine=engine,
                system_prompt=system_prompt,
                bus=self._bus,
            )
            return agent.run(input_text)

        # Session-expiry persistence asks a simple agent to use memory/skill
        # tools. A SimpleAgent cannot call them, so resolve the requested tools
        # and use the standard secured function-calling agent for this
        # ephemeral turn instead of silently ignoring ``tools``.
        import alp.tools  # noqa: F401
        from alp.agents.orchestrator import OrchestratorAgent
        from alp.core.registry import ToolRegistry
        from alp.tools._stubs import BaseTool

        instances = []
        from alp.tools._stubs import is_control_tool

        for name in tools:
            if not ToolRegistry.contains(name):
                continue
            registered = ToolRegistry.get(name)
            if is_control_tool(registered):
                continue
            if isinstance(registered, BaseTool):
                instances.append(registered)
            elif isinstance(registered, type) and issubclass(registered, BaseTool):
                from alp.tools._paths import file_tool_kwargs

                instances.append(
                    registered(
                        **file_tool_kwargs(name, getattr(self._system, "config", None))
                    )
                )

        execution_cls = (
            agent_cls
            if getattr(agent_cls, "accepts_tools", False)
            else OrchestratorAgent
        )
        system = self._system
        agent = execution_cls(
            engine=engine,
            model=getattr(system, "model", "") or _AGENT_TICK_DEFAULT_MODEL,
            system_prompt=system_prompt,
            tools=instances,
            bus=self._bus,
            capability_policy=getattr(system, "capability_policy", None),
            rate_limiter=getattr(system, "rate_limiter", None),
            agent_id=f"ephemeral:{agent_type}",
        )
        return agent.run(input_text)

    def execute_tick(self, agent_id: str, *, lock_already_held: bool = False) -> None:
        """Run one tick for the given agent.

        1. Acquire concurrency guard (start_tick)
        2. Invoke agent with retry logic
        3. Update stats
        4. Release guard (end_tick)

        ``lock_already_held`` is set by callers that took the start_tick()
        lock themselves before spawning the worker (e.g. the HTTP /run route
        guards against concurrent POSTs by acquiring before threading).
        Without this flag, the executor would re-acquire and trip its own
        guard — bailing out with no end_tick(), leaving the agent stuck in
        ``status='running'`` forever.
        """
        if lock_already_held:
            self._set_activity(agent_id, "Preparing tick...")
        else:
            try:
                self._manager.start_tick(agent_id)
                self._set_activity(agent_id, "Preparing tick...")
            except ValueError:
                logger.warning("Agent %s already running, skipping tick", agent_id)
                return
            except StoreConflict:
                logger.warning("Agent %s is archived, skipping tick", agent_id)
                return

        agent = self._manager.get_agent(agent_id)
        if agent is None:
            logger.error("Agent %s not found", agent_id)
            return

        self._bus.publish(
            EventType.AGENT_TICK_START,
            {
                "agent_id": agent_id,
                "agent_name": agent["name"],
            },
        )

        # Trace recording: collect tool call steps
        trace_steps: list[dict[str, Any]] = []
        # A call starts and ends on one thread, so parallel calls that finish
        # in another order still get their own result.
        open_steps: dict[int, list[dict[str, Any]]] = {}

        def _on_tool_start(event: Any) -> None:
            if event.data.get("agent") == agent_id:
                step = {
                    "type": "tool_call",
                    "input": {
                        "tool": event.data.get("tool"),
                        "arguments": event.data.get("arguments"),
                    },
                    "start_time": event.timestamp,
                }
                trace_steps.append(step)
                open_steps.setdefault(threading.get_ident(), []).append(step)

        def _on_tool_end(event: Any) -> None:
            started = open_steps.get(threading.get_ident())
            if event.data.get("agent") == agent_id and started:
                step = started.pop()
                step["output"] = {
                    "result": str(event.data.get("result", ""))[:4096],
                    "success": bool(event.data.get("success")),
                }
                step["duration"] = event.data.get("latency", 0)

        if self._trace_store:
            self._bus.subscribe(EventType.TOOL_CALL_START, _on_tool_start)
            self._bus.subscribe(EventType.TOOL_CALL_END, _on_tool_end)

        tick_start = time.time()
        result = None
        error_info = None
        run = self._tick_run(agent_id)

        try:
            # One set of messages for every attempt. A message that arrives
            # while the tick runs waits for the next one.
            pending = self._manager.get_pending_messages(agent_id)
            with use_run(run), self._activity_of(agent_id, run):
                result = self._run_with_retries(agent, pending)
            for message in pending:
                self._manager.mark_message_delivered(message["id"])
        except AgentTickError as e:
            error_info = e
        except BaseException as e:
            # Ctrl-C or a failure outside the agent: no attempt succeeded.
            error_info = InterruptedTickError(str(e) or type(e).__name__)
            raise
        finally:
            if self._trace_store:
                self._bus.unsubscribe(EventType.TOOL_CALL_START, _on_tool_start)
                self._bus.unsubscribe(EventType.TOOL_CALL_END, _on_tool_end)

            tick_duration = time.time() - tick_start
            self._finalize_tick(agent_id, result, error_info, tick_duration)

            if self._trace_store:
                self._save_trace(
                    agent_id,
                    agent,
                    result,
                    error_info,
                    tick_start,
                    tick_duration,
                    trace_steps,
                )

    @contextmanager
    def _activity_of(self, agent_id: str, run: RunContext) -> Iterator[None]:
        """Stamp ``last_activity_at`` while *run* works (see stall detection).

        Tool calls and model calls count, also those of a teammate or a
        sub-agent that the run waits for.
        """

        def _on_activity(event: Any) -> None:
            source = current_run()
            while source is not None and source is not run:
                source = source.parent
            if source is run or event.data.get("agent") == agent_id:
                self._manager.update_agent(agent_id, last_activity_at=time.time())

        for event_type in _ACTIVITY_EVENTS:
            self._bus.subscribe(event_type, _on_activity)
        try:
            yield
        finally:
            for event_type in _ACTIVITY_EVENTS:
                self._bus.unsubscribe(event_type, _on_activity)

    # ── One-shot tasks (team delegation) ─────────────────────────

    def task_availability(self, agent: dict) -> str | None:
        """Why *agent* cannot take a delegated task now, or ``None``."""
        from alp.agents.tool_resolver import agent_supports_tools
        from alp.server.model_capabilities import is_embed_only_model

        status = agent.get("status")
        if status == "archived":
            return "The agent is archived."
        if status not in {"idle", "running", "error"}:
            return f"The agent is {status}."
        if not agent_supports_tools(agent.get("agent_type", "")):
            return (
                f"Agent type {agent.get('agent_type')!r} cannot call tools, so it "
                "cannot follow the team's tool policy."
            )
        if self._system is None or getattr(self._system, "engine", None) is None:
            return "No engine is available to run the agent."
        model = _resolve_tick_model(agent.get("config") or {}, self._system)
        if not model:
            return "No model is configured for the agent."
        if is_embed_only_model(model):
            return f"Model {model!r} cannot run with tools."
        return None

    def task_model(self, agent: dict) -> str:
        """The model a task or tick of *agent* runs on."""
        return _resolve_tick_model(agent.get("config") or {}, self._system)

    def run_task(
        self, agent_id: str, task: AgentTask, *, run: RunContext | None = None
    ) -> TaskResult:
        """Run a one-shot *task* for a managed agent (see :mod:`alp.agents.tasks`).

        It shares the tick's per-agent lock: an agent that is already busy
        returns ``busy`` at once, with no queue and no retry. Its tokens count
        toward the agent's usage and budget; its pending messages, summary
        memory and conversation are not touched. The task runs in *run*, by
        default a child of the current run, so the approver, cancellation and
        the deadline carry over.
        """
        from alp.agents.tasks import (
            TASK_BUSY,
            TASK_CANCELLED,
            TASK_FAILED,
            TASK_OK,
            TASK_TIMEOUT,
            TASK_UNAVAILABLE,
        )

        agent = self._manager.get_agent(agent_id)
        if agent is None:
            return TaskResult(TASK_UNAVAILABLE, reason="The agent does not exist.")
        problem = self.task_availability(agent)
        if problem:
            return TaskResult(TASK_UNAVAILABLE, reason=problem)
        if run is None:
            parent = current_run()
            run = (
                parent.child(agent_id=agent_id)
                if parent is not None
                else RunContext(agent_id=agent_id)
            )

        def stopped() -> TaskResult | None:
            if not run.cancelled:
                return None
            if run.cancel_reason == "deadline":
                return TaskResult(TASK_TIMEOUT, reason="The run's time ran out.")
            return TaskResult(TASK_CANCELLED, reason=run.cancel_reason)

        early = stopped()
        if early is not None:
            return early
        try:
            self._manager.start_tick(agent_id)
        except ValueError:
            return TaskResult(TASK_BUSY, reason="The agent is busy with other work.")
        except StoreConflict:
            return TaskResult(TASK_UNAVAILABLE, reason="The agent is archived.")

        started = time.time()
        result: AgentResult | None = None
        error: Exception | None = None
        try:
            self._set_activity(agent_id, "Working on a delegated task...")
            with use_run(run), self._activity_of(agent_id, run):
                result = self._invoke_agent(agent, task=task)
        except Exception as exc:
            error = exc
            logger.warning("Agent %s: delegated task failed: %s", agent_id, exc)
        finally:
            self._manager.end_tick(agent_id)
            tokens = self._account_task(agent_id, result)

        outcome = TaskResult(
            TASK_OK,
            content=(result.content or "") if result is not None else "",
            tokens=tokens,
            duration=time.time() - started,
            tool_calls=(_tool_calls_for_storage(result) or []) if result else [],
            trace_id=run.run_id,
        )
        late = stopped()
        if late is not None:
            outcome.status, outcome.reason = late.status, late.reason
        elif error is not None:
            outcome.status = TASK_FAILED
            outcome.reason = str(error)[:500] or type(error).__name__
        self._save_task_trace(agent, task, run, outcome, started)
        return outcome

    def _save_task_trace(
        self,
        agent: dict,
        task: AgentTask,
        run: RunContext,
        outcome: TaskResult,
        started: float,
    ) -> None:
        """Record a delegated task in the local trace store (when on)."""
        if self._trace_store is None:
            return
        from alp.core.types import StepType, Trace, TraceStep

        steps = [
            TraceStep(
                step_type=StepType.TOOL_CALL,
                input={
                    "tool": call.get("tool", ""),
                    "arguments": call.get("arguments"),
                },
                output={
                    "result": str(call.get("result", ""))[:500],
                    "success": bool(call.get("success")),
                },
                timestamp=started,
            )
            for call in outcome.tool_calls
            if isinstance(call, dict)
        ]
        trace = Trace(
            trace_id=run.run_id,
            agent=str(agent.get("id") or ""),
            query=task.task[:200],
            result=outcome.content[:200],
            model=self.task_model(agent),
            outcome="success" if outcome.ok else "failure",
            steps=steps,
            started_at=started,
            ended_at=started + outcome.duration,
            total_tokens=outcome.tokens or 0,
            total_latency_seconds=outcome.duration,
            metadata={
                "kind": "delegated_task",
                "status": outcome.status,
                "reason": outcome.reason,
                "root_run_id": run.root_run_id,
                "parent_run_id": run.parent_run_id,
            },
        )
        try:
            self._trace_store.save(trace)
        except Exception:
            logger.warning(
                "Failed to save the trace of a delegated task", exc_info=True
            )

    def _account_task(self, agent_id: str, result: AgentResult | None) -> int | None:
        """Add a task's usage to the agent; return its tokens (``None``: unknown)."""
        if result is None:
            return 0
        metadata = result.metadata or {}
        tokens = next(
            (
                value
                for value in (metadata.get("total_tokens"), metadata.get("tokens_used"))
                if isinstance(value, int) and not isinstance(value, bool)
            ),
            None,
        )
        usage: dict[str, Any] = {}
        if isinstance(tokens, int) and tokens > 0:
            usage["total_tokens_increment"] = tokens
        for key, field_name in (
            ("prompt_tokens", "input_tokens_increment"),
            ("completion_tokens", "output_tokens_increment"),
        ):
            value = metadata.get(key)
            if isinstance(value, int) and value > 0:
                usage[field_name] = value
        if usage:
            self._manager.update_agent(agent_id, **usage)
            self._check_token_budget(agent_id)
        return None if tokens is None else max(0, tokens)

    def _check_token_budget(self, agent_id: str) -> None:
        """Mark the agent ``budget_exceeded`` once it is over its lifetime budget."""
        agent_data = self._manager.get_agent(agent_id)
        if not agent_data:
            return
        config = agent_data.get("config", {})
        # Lifetime token budget. Deliberately not "max_tokens": that key is
        # the per-response generation limit.
        max_total_tokens = config.get("max_total_tokens", 0)
        if max_total_tokens > 0 and agent_data["total_tokens"] > max_total_tokens:
            self._manager.update_agent(agent_id, status="budget_exceeded")
            self._bus.publish(
                EventType.AGENT_BUDGET_EXCEEDED,
                {
                    "agent_id": agent_id,
                    "total_tokens": agent_data["total_tokens"],
                    "max_total_tokens": max_total_tokens,
                },
            )

    @staticmethod
    def _tick_run(agent_id: str) -> RunContext:
        """The run of one tick.

        A tick started from an interactive run (``alp agent ask`` on a TTY, a
        chat message) is a child of that run and can ask its approver. A
        scheduled tick is a run of its own with no approver: a guarded call
        returns ``approval_required`` and changes nothing.
        """
        parent = current_run()
        if parent is not None:
            return parent.child(agent_id=agent_id)
        return RunContext(
            actor=Actor(kind=ACTOR_SCHEDULER, id=f"scheduler:{agent_id}"),
            agent_id=agent_id,
        )

    def _run_with_retries(
        self, agent: dict, pending: Sequence[dict[str, Any]] = ()
    ) -> AgentResult:
        """Invoke the agent, retrying on RetryableError up to _MAX_RETRIES.

        Every attempt gets the same *pending* messages.
        """
        last_error: AgentTickError | None = None

        for attempt in range(_MAX_RETRIES):
            try:
                return self._invoke_agent(agent, pending=pending)
            except AgentTickError as e:
                if not e.retryable or attempt == _MAX_RETRIES - 1:
                    raise
                last_error = e
                delay = retry_delay(attempt)
                logger.info(
                    "Agent %s tick retry %d/%d in %ds: %s",
                    agent["id"],
                    attempt + 1,
                    _MAX_RETRIES,
                    delay,
                    e,
                )
                time.sleep(delay)
            except Exception as e:
                classified = classify_error(e)
                if not classified.retryable or attempt == _MAX_RETRIES - 1:
                    raise classified from e
                delay = retry_delay(attempt)
                logger.info(
                    "Agent %s tick retry %d/%d in %ds: %s",
                    agent["id"],
                    attempt + 1,
                    _MAX_RETRIES,
                    delay,
                    e,
                )
                time.sleep(delay)

        # Should not reach here, but just in case
        raise last_error or FatalError("max retries exhausted")

    def _resolve_toolkit(
        self,
        agent: dict,
        *,
        engine: Any,
        model: str,
        with_tools: bool,
        task: AgentTask | None = None,
    ) -> ResolvedAgentTools:
        """The agent's live toolkit: its own tools plus its granted MCP
        servers, connectors and skills (scoped by *task*, if any)."""
        config = agent.get("config", {})
        # The system decides the agent's MCP grant (config servers plus its
        # active attachments). There is deliberately no fallback to other
        # MCP tools the system happens to hold: that could hand the agent a
        # server it was never attached to, or one that was just revoked.
        mcp_tools: list[Any] = []
        if (
            config.get("mcp_tools", True) is not False
            and self._system is not None
            and with_tools
        ):
            provider = getattr(self._system, "get_managed_agent_mcp_tools", None)
            if callable(provider):
                try:
                    mcp_tools = list(provider(agent))
                except Exception as exc:
                    logger.warning("Managed-agent MCP discovery failed: %s", exc)

        # The connectors this agent is granted, unless it opted out.
        connector_tools: list[Any] = []
        if config.get("connector_tools", True) is not False and (with_tools):
            from alp.connectors.agent_tools import agent_connector_tools

            connector_tools = agent_connector_tools(
                agent,
                self._manager,
                knowledge_db_path=getattr(self._system, "knowledge_db_path", None),
            )

        assigned_skills: list[Any] = []
        if with_tools:
            from alp.agents.skill_access import (
                load_assigned_skills,
                skill_packages_for,
            )

            try:
                assigned_skills = load_assigned_skills(
                    self._manager,
                    str(agent.get("id") or ""),
                    skill_packages_for(
                        self._system, getattr(self._system, "config", None)
                    ),
                )
            except Exception as exc:
                logger.warning("Could not load the agent's skills: %s", exc)

        return resolve_agent_tools(
            agent,
            engine=engine,
            model=model,
            memory_backend=getattr(self._system, "memory_backend", None),
            channel_backend=getattr(self._system, "channel_backend", None),
            mcp_tools=mcp_tools,
            connector_tools=connector_tools,
            knowledge_db_path=getattr(self._system, "knowledge_db_path", None),
            app_config=getattr(self._system, "config", None),
            skills=assigned_skills,
            bus=self._bus,
            tool_scope=task.tool_scope if task is not None else None,
            extra_tools=task.extra_tools if task is not None else (),
            capability_policy=getattr(self._system, "capability_policy", None),
            rate_limiter=getattr(self._system, "rate_limiter", None),
        )

    def toolkit_tools(self, agent_id: str) -> list[dict[str, Any]]:
        """Name, description and admin flag of each tool the agent has now.

        Team memberships name the tools a delegated task may use; this is the
        list to choose them from. The toolkit is resolved as for a tick
        (connecting to granted MCP servers) and closed again.
        """
        from alp.agents.tool_resolver import agent_supports_tools, is_admin_tool
        from alp.core.registry import AgentRegistry

        agent = self._manager.get_agent(agent_id)
        if agent is None:
            raise ValueError("The agent does not exist.")
        agent_cls = AgentRegistry.get(agent.get("agent_type", ""))
        with_tools = agent_supports_tools(agent.get("agent_type", "")) or bool(
            getattr(agent_cls, "supports_managed_tool_fallback", False)
        )
        engine = self._system.engine if self._system else None
        model = _resolve_tick_model(agent.get("config") or {}, self._system)
        toolkit = self._resolve_toolkit(
            agent, engine=engine, model=model, with_tools=with_tools
        )
        from alp.agents.tool_catalog import CallToolTool, FindToolsTool

        tools: list[Any] = []
        for tool in toolkit.instances:
            if isinstance(tool, FindToolsTool):
                tools.extend(tool.catalog)  # deferred: still nameable
            elif not isinstance(tool, CallToolTool):
                tools.append(tool)
        try:
            out = []
            for tool in tools:
                spec = getattr(tool, "spec", None)
                out.append(
                    {
                        "name": str(getattr(spec, "name", "") or ""),
                        "description": str(getattr(spec, "description", "") or "")[
                            :300
                        ],
                        "admin": is_admin_tool(tool),
                    }
                )
            return [t for t in out if t["name"]]
        finally:
            toolkit.close()

    def _invoke_agent(
        self,
        agent: dict,
        *,
        task: AgentTask | None = None,
        pending: Sequence[dict[str, Any]] = (),
    ) -> AgentResult:
        """Invoke one agent while owning every resource its resolver opens."""

        previous = getattr(self._toolkit_local, "current", None)
        self._toolkit_local.current = None
        try:
            return self._invoke_agent_impl(agent, task, pending)
        finally:
            current = getattr(self._toolkit_local, "current", None)
            if current is not None:
                current.close()
            self._toolkit_local.current = previous

    def _invoke_agent_impl(
        self,
        agent: dict,
        task: AgentTask | None,
        pending: Sequence[dict[str, Any]],
    ) -> AgentResult:
        """Implementation split out so the wrapper owns resolver lifetime.

        Without *task* this is a tick: the input is the standing instruction
        and the *pending* messages. With *task* the input is the task alone
        and the toolkit is limited to ``task.tool_scope``.
        """
        from alp.agents._stubs import AgentContext
        from alp.agents.construction import (
            generation_kwargs,
            names_parameter,
            place_system_prompt,
            sampler_params,
            supported_kwargs,
        )
        from alp.core.registry import AgentRegistry

        agent_type = agent.get("agent_type", "monitor_operative")
        agent_cls = AgentRegistry.get(agent_type)
        if agent_cls is None:
            raise FatalError(f"Unknown agent type: {agent_type}")

        config = agent.get("config", {})
        agent_accepts_tools = bool(getattr(agent_cls, "accepts_tools", False))
        supports_tool_fallback = bool(
            getattr(agent_cls, "supports_managed_tool_fallback", False)
        )

        # Resolve engine + model from ALPSystem
        engine = self._system.engine if self._system else None
        if engine is None:
            raise FatalError("No engine available in ALPSystem")
        model = _resolve_tick_model(config, self._system)
        if not model:
            raise FatalError("No model configured for agent")

        logger.info(
            "Agent %s [%s]: using model=%s, engine=%s",
            agent["name"],
            agent["id"],
            model,
            type(engine).__name__,
        )
        self._set_activity(agent["id"], f"Loading model {model}...")

        # Optionally override model via router policy
        router_policy_key = config.get("router_policy")
        if router_policy_key and self._system:
            try:
                from alp.core.registry import RouterPolicyRegistry
                from alp.learning.routing.router import (
                    build_routing_context,
                )

                policy = RouterPolicyRegistry.create(
                    router_policy_key,
                    available_models=_available_tick_models(engine, model),
                )
                instruction = config.get("instruction", "")
                ctx = build_routing_context(instruction)
                selected = policy.select_model(ctx)
                if selected:
                    model = selected
            except Exception:
                pass  # Fall back to configured model

        resolved_toolkit = self._resolve_toolkit(
            agent,
            engine=engine,
            model=model,
            with_tools=agent_accepts_tools or supports_tool_fallback,
            task=task,
        )
        self._toolkit_local.current = resolved_toolkit
        tool_instances = resolved_toolkit.instances
        logger.info(
            "Agent %s: resolved %d tools (%s)",
            agent["name"],
            len(tool_instances),
            ", ".join(resolved_toolkit.by_name) or "none",
        )

        execution_agent_cls = agent_cls
        if tool_instances and not agent_accepts_tools and supports_tool_fallback:
            # Managed SSE already runs configured tools through a native
            # function-calling loop regardless of the selected class. Use the
            # same capability for immediate/scheduled ticks instead of
            # silently discarding the resolved toolkit for SimpleAgent and
            # other explicitly compatible non-tool classes.
            from alp.agents.orchestrator import OrchestratorAgent

            execution_agent_cls = OrchestratorAgent
            logger.info(
                "Agent %s: %s does not accept tools; using %s for this "
                "tool-enabled tick",
                agent["name"],
                agent_cls.__name__,
                execution_agent_cls.__name__,
            )

        # Construct agent instance
        agent_ctx = AgentContext()
        agent_kwargs = generation_kwargs(execution_agent_cls, config)
        if task is not None and task.max_tokens:
            # A task may lower the agent's own limit, not raise it.
            agent_kwargs["max_tokens"] = min(
                task.max_tokens, agent_kwargs.get("max_tokens", task.max_tokens)
            )
        if getattr(execution_agent_cls, "accepts_tools", False) and tool_instances:
            agent_kwargs["tools"] = tool_instances
        # Hand the agent our EventBus so its ToolExecutor can publish
        # TOOL_CALL_START/END — without this, ToolExecutor's ``self._bus``
        # is None, every tool call executes silently and traces report
        # "0 steps" even when the model invokes web_search/memory_*/etc.
        if self._bus is not None:
            agent_kwargs["bus"] = self._bus
        # Wire RBAC/rate-limiting from the system's SecurityContext into the
        # agent's own ToolExecutor. Without this, every managed-agent tick
        # would go through ToolUsingAgent's default capability_policy=None /
        # rate_limiter=None, leaving tool calls ungated even when the config
        # enables capabilities/rate-limiting.
        cap_policy = getattr(self._system, "capability_policy", None)
        if cap_policy is not None:
            agent_kwargs["capability_policy"] = cap_policy
        rate_limiter = getattr(self._system, "rate_limiter", None)
        if rate_limiter is not None:
            agent_kwargs["rate_limiter"] = rate_limiter
        agent_kwargs["agent_id"] = agent["id"]
        # Wire cross-tick state plumbing into agent classes that accept it.
        # Without this, MonitorOperative/Operative agents have no working
        # session_store or memory_backend and silently no-op their state
        # recall / persistence paths.
        agent_kwargs["operator_id"] = agent["id"]
        agent_kwargs["session_store"] = getattr(self._system, "session_store", None)
        agent_kwargs["memory_backend"] = getattr(self._system, "memory_backend", None)
        # Filter by the selected class's signature, so an unsupported kwarg
        # never costs the agent the others.
        agent_kwargs = supported_kwargs(execution_agent_cls, agent_kwargs)

        # Wire SOUL.md / MEMORY.md / USER.md persona files into persistent
        # agents, mirroring the one-shot `alp ask` path so they no
        # longer apply to CLI calls only (#376).
        sys_prompt = config.get("system_prompt")
        cfg = getattr(self._system, "config", None)
        if names_parameter(execution_agent_cls, "prompt_builder") and (
            cfg is not None or sys_prompt is not None
        ):
            from alp.prompt.builder import SystemPromptBuilder

            agent_kwargs["prompt_builder"] = SystemPromptBuilder(
                agent_template=(
                    sys_prompt
                    if sys_prompt is not None
                    else getattr(
                        getattr(cfg, "agent", None),
                        "default_system_prompt",
                        "",
                    )
                    or ""
                ),
                memory_files_config=getattr(cfg, "memory_files", None),
                system_prompt_config=getattr(cfg, "system_prompt", None),
            )
        if sys_prompt is not None:
            place_system_prompt(
                execution_agent_cls, sys_prompt, agent_kwargs, agent_ctx
            )

        try:
            agent_instance = execution_agent_cls(engine, model, **agent_kwargs)
        except Exception:
            resolved_toolkit.close()
            raise
        agent_instance._sampler_params = sampler_params(config)

        # Re-apply runtime security for classes that take none of it, and inject
        # the managed UUID into both direct-operation agents and ToolExecutors.
        # The trace subscriber also relies on this identity.
        from alp.security.runtime import wire_agent_security

        wire_agent_security(
            agent_instance,
            bus=self._bus,
            capability_policy=getattr(self._system, "capability_policy", None),
            rate_limiter=getattr(self._system, "rate_limiter", None),
            agent_id=agent["id"],
        )

        logger.info(
            "Agent %s: tool wiring — %d tools resolved (%s), agent class %s",
            agent["name"],
            len(tool_instances),
            ", ".join(t.spec.name for t in tool_instances) or "none",
            execution_agent_cls.__name__,
        )

        if task is not None:
            return self._run_agent_instance(
                agent, agent_instance, task.prompt(), agent_ctx, resolved_toolkit
            )

        # Build input from instruction + summary_memory + pending messages.
        # NB: we deliberately do NOT inject the full previous response back
        # in as "Previous context" — that caused the model to parrot its
        # own prior output verbatim. Cross-tick continuity now lives in the
        # agent's session_store / memory_backend; here we only surface a
        # short tick-boundary marker so the model knows time has passed.
        import datetime
        import re

        today = datetime.date.today().strftime("%A, %B %d, %Y")
        instruction = config.get("instruction", "")
        memory = (agent.get("summary_memory") or "").strip()
        last_run_at = agent.get("last_run_at")

        tick_note = ""
        if memory:
            first_sentence = re.split(r"(?<=[.!?])\s+", memory, maxsplit=1)[0]
            first_sentence = first_sentence.strip()[:200]
            if last_run_at:
                ts = datetime.datetime.fromtimestamp(last_run_at).strftime(
                    "%Y-%m-%d %H:%M"
                )
                tick_note = f"Last tick at {ts}: {first_sentence}"
            else:
                tick_note = f"Previous tick: {first_sentence}"

        if instruction:
            input_text = f"Current date: {today}\n\nStanding instruction: {instruction}"
            if tick_note:
                input_text += f"\n\n{tick_note}"
        else:
            base = tick_note or "Continue your assigned task."
            input_text = f"Current date: {today}\n\n{base}"
        if pending:
            user_msgs = "\n".join(f"User: {m['content']}" for m in pending)
            input_text = f"{input_text}\n\nNew instructions:\n{user_msgs}"
            logger.info(
                "Agent %s: delivering %d pending message(s)",
                agent["name"],
                len(pending),
            )
            self._set_activity(
                agent["id"],
                f"Delivering {len(pending)} message(s)...",
            )
        else:
            logger.info(
                "Agent %s: no pending messages, running with instruction only",
                agent["name"],
            )

        # Build AgentContext with memory results from FTS5 backend
        memory_results = []

        if (
            self._system
            and getattr(self._system, "memory_backend", None)
            and getattr(self._system, "config", None)
            and self._system.config.agent.context_from_memory
        ):
            try:
                from alp.tools.storage.context import (
                    ContextConfig,
                    format_context,
                )

                sys_cfg = self._system.config
                ctx_cfg = ContextConfig(
                    top_k=sys_cfg.tools.storage.context_top_k,
                    min_score=sys_cfg.tools.storage.context_min_score,
                    max_context_tokens=sys_cfg.tools.storage.context_max_tokens,
                )
                # Use pending user messages as query, fall back to instruction
                query = ""
                if pending:
                    query = " ".join(m["content"] for m in pending)
                elif instruction:
                    query = instruction

                if query:
                    results = self._system.memory_backend.retrieve(
                        query,
                        top_k=ctx_cfg.top_k,
                    )
                    memory_results = [
                        r for r in results if r.score >= ctx_cfg.min_score
                    ]
                    if memory_results:
                        # Prepend retrieved context to input for agents
                        # that don't inspect AgentContext.memory_results
                        retrieved = format_context(memory_results)
                        input_text = (
                            f"Retrieved context from knowledge base:\n"
                            f"{retrieved}\n\n{input_text}"
                        )
            except Exception:
                pass  # Don't break agent tick if memory retrieval fails

        agent_ctx.memory_results = memory_results
        return self._run_agent_instance(
            agent, agent_instance, input_text, agent_ctx, resolved_toolkit
        )

    def _run_agent_instance(
        self,
        agent: dict,
        agent_instance: Any,
        input_text: str,
        agent_ctx: Any,
        resolved_toolkit: Any,
    ) -> AgentResult:
        """Run the constructed agent once (retrying an empty answer once)."""
        self._set_activity(agent["id"], "Generating response...")
        logger.info(
            "Agent %s: calling agent.run() with %d chars input",
            agent["name"],
            len(input_text),
        )
        _t0 = time.time()
        try:
            result = agent_instance.run(input_text, context=agent_ctx)

            # Retry once if the model returned empty content (common with
            # Qwen3.5 thinking mode consuming all tokens).
            if _should_retry_empty_result(result):
                self._set_activity(
                    agent["id"],
                    "Retrying (empty response)...",
                )
                logger.warning(
                    "Agent %s: empty content, retrying once",
                    agent["name"],
                )
                result = agent_instance.run(input_text, context=agent_ctx)
        finally:
            resolved_toolkit.close()

        _elapsed = time.time() - _t0
        logger.info(
            "Agent %s: agent.run() completed in %.1fs, "
            "content_len=%d, turns=%d, tokens=%s",
            agent["name"],
            _elapsed,
            len(result.content or ""),
            result.turns,
            result.metadata.get("total_tokens", "?"),
        )
        return result

    def _build_error_detail(self, error: AgentTickError) -> dict[str, Any]:
        """Build structured error detail for trace metadata."""
        import traceback

        from alp.agents.errors import (
            EscalateError,
            FatalError,
            suggest_action,
        )

        if isinstance(error, EscalateError):
            error_type = "escalate"
        elif isinstance(error, FatalError):
            error_type = "fatal"
        elif isinstance(error, InterruptedTickError):
            error_type = "interrupted"
        else:
            error_type = "retryable"

        return {
            "error_type": error_type,
            "error_message": str(error)[:2000],
            "suggested_action": suggest_action(error),
            "stack_trace_summary": "".join(
                traceback.format_exception(type(error), error, error.__traceback__)[-3:]
            )[:1000]
            if error.__traceback__
            else "",
        }

    def _finalize_tick(
        self,
        agent_id: str,
        result: AgentResult | None,
        error: AgentTickError | None,
        duration: float,
    ) -> None:
        """Update agent state after tick completion or failure."""
        self._set_activity(agent_id, "Finalizing...")
        if error is None:
            # Success
            logger.info(
                "Tick succeeded for agent %s in %.1fs, response_len=%d",
                agent_id,
                duration,
                len(result.content or "") if result else 0,
            )
            self._manager.end_tick(agent_id)
            self._manager.update_agent(agent_id, total_runs_increment=1)

            # Accumulate budget metrics from AgentResult metadata
            if result:
                tokens = (
                    result.metadata.get("total_tokens")
                    or result.metadata.get("tokens_used")
                    or 0
                )
                in_tokens = result.metadata.get("prompt_tokens", 0)
                out_tokens = result.metadata.get(
                    "completion_tokens",
                    0,
                )
                budget_kwargs: dict[str, Any] = {"stall_retries": 0}
                if tokens > 0:
                    budget_kwargs["total_tokens_increment"] = tokens
                if in_tokens > 0:
                    budget_kwargs["input_tokens_increment"] = in_tokens
                if out_tokens > 0:
                    budget_kwargs["output_tokens_increment"] = out_tokens
                self._manager.update_agent(agent_id, **budget_kwargs)

                # Store the full response. update_summary_memory enforces the
                # rolling-summary cap (_SUMMARY_MAX) itself, and the chat
                # message keeps the complete report. The old [:2000] slices
                # double-truncated and cut findings off mid-sentence.
                self._manager.update_summary_memory(agent_id, result.content)
                self._manager.store_agent_response(
                    agent_id,
                    result.content,
                    tool_calls=_tool_calls_for_storage(result),
                )

            self._check_token_budget(agent_id)
            self._bus.publish(
                EventType.AGENT_TICK_END,
                {
                    "agent_id": agent_id,
                    "duration": duration,
                    "status": "ok",
                },
            )
        elif isinstance(error, InterruptedTickError):
            # Neither a run nor a failure of the agent: release it as it was.
            logger.warning(
                "Tick interrupted for agent %s after %.1fs: %s",
                agent_id,
                duration,
                error,
            )
            self._manager.end_tick(agent_id)
            self._bus.publish(
                EventType.AGENT_TICK_ERROR,
                {
                    "agent_id": agent_id,
                    "error": str(error),
                    "error_type": "interrupted",
                    "duration": duration,
                },
            )
        elif isinstance(error, EscalateError):
            logger.warning(
                "Tick escalated for agent %s after %.1fs: %s",
                agent_id,
                duration,
                error,
            )
            self._manager.end_tick(agent_id)
            self._manager.update_agent(agent_id, status="needs_attention")
            self._bus.publish(
                EventType.AGENT_TICK_ERROR,
                {
                    "agent_id": agent_id,
                    "error": str(error),
                    "error_type": "escalate",
                    "duration": duration,
                },
            )
        else:
            logger.error(
                "Tick failed for agent %s after %.1fs: %s",
                agent_id,
                duration,
                error,
                exc_info=error,
            )
            self._manager.end_tick(agent_id)
            self._manager.update_agent(agent_id, status="error")
            # Write error detail to summary_memory so frontend can display it
            error_msg = str(error)[:2000]
            self._manager.update_summary_memory(agent_id, f"ERROR: {error_msg}")
            self._bus.publish(
                EventType.AGENT_TICK_ERROR,
                {
                    "agent_id": agent_id,
                    "error": str(error),
                    "error_type": (
                        "fatal"
                        if isinstance(error, FatalError)
                        else "retryable_exhausted"
                    ),
                    "duration": duration,
                },
            )

    def _save_trace(
        self,
        agent_id: str,
        agent: dict,
        result: AgentResult | None,
        error: AgentTickError | None,
        tick_start: float,
        tick_duration: float,
        trace_steps: list[dict[str, Any]],
    ) -> None:
        """Persist an execution trace to the trace store."""
        from alp.core.types import StepType, Trace, TraceStep

        steps = []
        for s in trace_steps:
            steps.append(
                TraceStep(
                    step_type=(
                        StepType.TOOL_CALL
                        if s["type"] == "tool_call"
                        else StepType.GENERATE
                    ),
                    input=s.get("input", {}),
                    output=s.get("output", {}),
                    duration_seconds=s.get("duration", 0),
                    timestamp=s.get("start_time", tick_start),
                )
            )

        metadata: dict[str, Any] = {}
        if error is not None:
            metadata["error_detail"] = self._build_error_detail(error)

        outcome = "success" if error is None else "error"
        trace = Trace(
            agent=agent_id,
            query=agent.get("summary_memory", "")[:200],
            result=result.content[:200] if result else "",
            model=agent.get("config", {}).get("model", ""),
            outcome=outcome,
            steps=steps,
            started_at=tick_start,
            ended_at=tick_start + tick_duration,
            total_latency_seconds=tick_duration,
            metadata=metadata,
        )
        try:
            self._trace_store.save(trace)
        except Exception:
            logger.warning(
                "Failed to save trace for agent %s",
                agent_id,
                exc_info=True,
            )

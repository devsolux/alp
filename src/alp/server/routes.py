"""Route handlers for the OpenAI-compatible API server."""

from __future__ import annotations

import asyncio
import logging
import threading
import time
import uuid
from collections.abc import AsyncIterator, Callable, Sequence
from dataclasses import replace
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse

from alp.core.run_context import RunContext, current_run, use_run
from alp.core.types import Message, Role, ToolCall
from alp.engine._stubs import ModelListUnavailable, StreamChunk
from alp.server.model_capabilities import is_embed_only_model
from alp.server.models import (
    ChannelSendRequest,
    ChatCompletionChunk,
    ChatCompletionRequest,
    ChatCompletionResponse,
    Choice,
    ChoiceMessage,
    ComplexityInfo,
    DeltaMessage,
    ModelListResponse,
    ModelObject,
    ModelRequest,
    StreamChoice,
    UsageInfo,
)
from alp.server.runs import RunEventStream, StreamDone, request_run

router = APIRouter()


def _to_messages(chat_messages) -> list[Message]:
    """Convert Pydantic ChatMessage objects to core Message objects."""
    messages = []
    for m in chat_messages:
        role = Role(m.role) if m.role in {r.value for r in Role} else Role.USER
        messages.append(
            Message(
                role=role,
                content=m.content or "",
                name=m.name,
                tool_calls=[
                    ToolCall(
                        id=tool_call.get("id", ""),
                        name=tool_call.get("function", {}).get("name", ""),
                        arguments=tool_call.get("function", {}).get("arguments", "{}"),
                    )
                    for tool_call in (m.tool_calls or [])
                ]
                or None,
                tool_call_id=m.tool_call_id,
            )
        )
    return messages


def _ensure_identity_prompt(messages: list[Message], app_config) -> list[Message]:
    """Return one leading system message, adding identity when needed.

    The desktop UI's chat backend posts only user/assistant turns to
    ``/v1/chat/completions`` (see ``frontend/.../Chat/InputArea.tsx``), so
    nothing grounds the model's identity. Without a system prompt the model
    answers from its training identity (e.g. "I'm Claude", "I am Qwen"),
    which is what #540 reported. The CLI paths inject this via
    ``SystemPromptBuilder`` / ``BaseAgent``; the engine-direct server paths
    did not. This mirrors the agent fallback in ``agents/_stubs.py``.

    If any caller-supplied message already carries a system role, the caller
    has supplied their own grounding and we do not add the server identity.
    All system messages are still folded into one leading entry because some
    chat templates reject multiple or mid-history system roles. Internally
    tagged memory context does not count as caller grounding.

    Resolution of the identity text: the config comes from ``app.state`` when
    wired, otherwise ``load_config()``; the prompt itself is assembled by
    ``SystemPromptBuilder`` from ``agent.default_system_prompt`` plus the
    persona files (SOUL.md/MEMORY.md/USER.md), matching
    ``_build_managed_system_prompt`` in ``agent_manager_routes.py``. Config
    resolution is wrapped so a broken/missing config degrades to "no
    injection" rather than crashing the endpoint, but the failure is logged
    (per REVIEW.md — never silently swallow).
    """

    def _is_caller_system_prompt(m: Message) -> bool:
        return m.role == Role.SYSTEM and not m.metadata.get("memory_context")

    system_messages = [message for message in messages if message.role == Role.SYSTEM]
    caller_supplied_system = any(
        _is_caller_system_prompt(message) for message in system_messages
    )
    identity_already_applied = any(
        message.metadata.get("alp_identity_prompt") for message in system_messages
    )

    prompt = ""
    if not caller_supplied_system and not identity_already_applied:
        try:
            cfg = app_config
            if cfg is None:
                from alp.core.config import load_config

                cfg = load_config()

            from alp.prompt.builder import SystemPromptBuilder

            builder = SystemPromptBuilder(
                agent_template=cfg.agent.default_system_prompt or "",
                memory_files_config=getattr(cfg, "memory_files", None),
                system_prompt_config=getattr(cfg, "system_prompt", None),
            )
            prompt = builder.build()
        except Exception:
            logging.getLogger("alp.server").debug(
                "Identity system prompt resolution failed; "
                "serving request without identity grounding",
                exc_info=True,
            )

    system_parts = []
    if prompt:
        system_parts.append(prompt)
    system_parts.extend(message.text for message in system_messages if message.text)
    non_system_messages = [
        message for message in messages if message.role != Role.SYSTEM
    ]

    if not system_parts:
        return non_system_messages

    if system_messages:
        first_system = system_messages[0]
        metadata = dict(first_system.metadata)
        if prompt:
            # Preserve the first system message's metadata while tagging the
            # server-built identity so BaseAgent does not build it a second
            # time if this normalized conversation later reaches agent code.
            metadata["alp_identity_prompt"] = True
        combined_system = replace(
            first_system,
            content="\n\n".join(system_parts),
            metadata=metadata,
        )
    else:
        combined_system = Message(
            role=Role.SYSTEM,
            content=prompt,
            metadata={"alp_identity_prompt": True},
        )

    return [combined_system, *non_system_messages]


@router.post("/v1/chat/completions")
async def chat_completions(request_body: ChatCompletionRequest, request: Request):
    """Handle chat completion requests (streaming and non-streaming)."""
    engine = request.app.state.engine
    agent = getattr(request.app.state, "agent", None)
    model = request_body.model
    use_server_agent = (
        agent is not None
        and not request_body.tools
        and (not request_body.stream or bool(getattr(agent, "_tools", None)))
    )

    # Inject memory context into messages before dispatching
    config = getattr(request.app.state, "config", None)
    memory_backend = getattr(request.app.state, "memory_backend", None)
    if (
        config is not None
        and config.agent.context_from_memory
        and request_body.messages
    ):
        try:
            from alp.tools.storage.context import ContextConfig, inject_context

            memory_service = getattr(request.app.state, "memory_service", None)
            facts = (
                await asyncio.to_thread(memory_service.list_facts)
                if memory_service is not None
                else []
            )

            # Extract query from the last user message
            query_text = ""
            for m in reversed(request_body.messages):
                if m.role == "user" and m.content:
                    query_text = m.content
                    break

            if query_text:
                messages = _to_messages(request_body.messages)
                # Direct engine paths need the server identity folded into
                # memory here so adapters receive one leading system message.
                # Agent paths build that same identity in BaseAgent; injecting
                # it at both layers duplicates the prompt around memory.
                if not use_server_agent:
                    messages = _ensure_identity_prompt(messages, config)
                ctx_cfg = ContextConfig(
                    top_k=config.tools.storage.context_top_k,
                    min_score=config.tools.storage.context_min_score,
                    max_context_tokens=config.tools.storage.context_max_tokens,
                )
                enriched = await asyncio.to_thread(
                    inject_context,
                    query_text,
                    messages,
                    memory_backend,
                    config=ctx_cfg,
                    facts=facts,
                )
                # Rebuild after identity/context merging so downstream engine
                # adapters always receive exactly one system message.
                from alp.server.models import ChatMessage

                new_msgs = []
                for msg in enriched:
                    new_msgs.append(
                        ChatMessage(
                            role=msg.role.value,
                            content=msg.content,
                            name=msg.name,
                            tool_calls=[
                                {
                                    "id": tool_call.id,
                                    "type": "function",
                                    "function": {
                                        "name": tool_call.name,
                                        "arguments": tool_call.arguments,
                                    },
                                }
                                for tool_call in (msg.tool_calls or [])
                            ]
                            or None,
                            tool_call_id=getattr(msg, "tool_call_id", None),
                        )
                    )
                request_body.messages = new_msgs
        except Exception:
            logging.getLogger("alp.server").debug(
                "Memory context injection failed",
                exc_info=True,
            )

    # Run complexity analysis on the last user message
    complexity_info = None
    query_text_for_complexity = ""
    for m in reversed(request_body.messages):
        if m.role == "user" and m.content:
            query_text_for_complexity = m.content
            break
    if query_text_for_complexity:
        try:
            from alp.learning.routing.complexity import (
                adjust_tokens_for_model,
                score_complexity,
            )

            cr = score_complexity(query_text_for_complexity)
            suggested = adjust_tokens_for_model(
                cr.suggested_max_tokens,
                model,
            )
            complexity_info = ComplexityInfo(
                score=cr.score,
                tier=cr.tier,
                suggested_max_tokens=suggested,
            )
            # Bump max_tokens when complexity suggests more than what
            # the client requested — never reduce below the request value.
            if suggested > request_body.max_tokens:
                request_body.max_tokens = suggested
        except Exception:
            logging.getLogger("alp.server").debug(
                "Complexity analysis failed",
                exc_info=True,
            )

    if request_body.stream:
        # When the client passes `tools`, stream the model's raw
        # OpenAI-compat function-calling decision directly from the engine
        # (bypassing the agent) — the streaming mirror of the non-streaming
        # #454 fix. Routing client-supplied tools through a server-side agent
        # would execute the agent's different tool set and drop the raw tool
        # call the caller expects (#414).
        #
        # Without client-supplied tools, keep streaming requests on the
        # configured server agent so its server-side tool loop is available
        # to the desktop UI and other stream:true clients (#735). Fall back to
        # direct token streaming when no tool-bearing agent is configured.
        if request_body.tools:
            return await _handle_stream_tools(
                engine,
                model,
                request_body,
                complexity_info,
                app_config=config,
                bus=getattr(request.app.state, "bus", None),
                memory_service=getattr(request.app.state, "memory_service", None),
            )
        if use_server_agent:
            _refuse_blocked_input(engine, _to_messages(request_body.messages))
            return await _handle_agent_stream(
                agent,
                model,
                request_body,
                complexity_info,
                run=request_run(request, model=model, interactive=True),
                trace_store=getattr(request.app.state, "trace_store", None),
                bus=getattr(request.app.state, "bus", None),
                memory_service=getattr(request.app.state, "memory_service", None),
            )
        return await _handle_stream(
            engine,
            model,
            request_body,
            complexity_info,
            trace_store=getattr(request.app.state, "trace_store", None),
            app_config=config,
            bus=getattr(request.app.state, "bus", None),
            memory_service=getattr(request.app.state, "memory_service", None),
        )

    # Non-streaming: use agent if available, otherwise direct engine call.
    #
    # EXCEPTION: when the client explicitly passed `tools`, they're asking
    # for raw OpenAI-compat function-calling — return the model's
    # tool_call decision verbatim. Routing through `_handle_agent` would
    # call `agent.run(input_text)`, which IGNORES `request_body.tools`,
    # runs the agent's own internal tool loop with its own (different)
    # tool spec, and returns only `result.content` — so the model's
    # tool_calls vanish and the user sees a generic acknowledgement
    # (e.g. "Understood. If you have another request...") that the
    # agent's re-prompted LLM produced. See #414.
    #
    # If a future caller needs agent orchestration WITH client-supplied
    # tools (e.g. injecting MCP tools through this endpoint and wanting
    # the agent to execute them), add an explicit opt-in header rather
    # than removing this guard — silent re-routing is what produced #414.
    # ``_handle_agent`` (sync ``agent.run()``) and ``_handle_direct`` (sync
    # ``engine.generate()``) both make blocking upstream calls; run them in a
    # worker thread so a slow/wedged non-streaming request can't stall the
    # event loop and every other concurrent request with it.
    if use_server_agent:
        # A non-streaming client cannot show an approval card, so this run
        # has no approver: a guarded call returns ``approval_required``.
        response = await asyncio.to_thread(
            _handle_agent,
            agent,
            model,
            request_body,
            complexity_info,
            run=request_run(request, model=model),
            trace_store=getattr(request.app.state, "trace_store", None),
            bus=getattr(request.app.state, "bus", None),
        )
    else:
        bus = getattr(request.app.state, "bus", None)
        response = await asyncio.to_thread(
            _handle_direct,
            engine,
            model,
            request_body,
            bus=bus,
            complexity_info=complexity_info,
            app_config=config,
        )

    # Hand the completed exchange to the background memory service.
    _remember_exchange(
        getattr(request.app.state, "memory_service", None),
        query_text_for_complexity,
        response,
        bus=getattr(request.app.state, "bus", None),
        source="server.chat",
    )
    return response


def _response_content(response) -> str:
    """Extract assistant text from an OpenAI-compatible response object."""
    content = ""
    choices = getattr(response, "choices", None)
    if choices:
        content = getattr(choices[0].message, "content", "") or ""
    return content


def _record_completed_exchange(
    memory_service,
    user_text: str,
    assistant_text: str,
    *,
    bus=None,
    source: str = "server.chat",
) -> None:
    """Publish or submit a completed exchange without blocking a reply."""
    if not user_text:
        return
    try:
        if bus is not None:
            from alp.memory import publish_completed_exchange

            publish_completed_exchange(
                bus,
                user_text,
                assistant_text,
                source=source,
            )
        elif memory_service is not None:
            memory_service.submit(user_text, assistant_text)
    except Exception:  # noqa: BLE001 — memory is best-effort, never fail a reply
        logging.getLogger("alp.server").debug(
            "Memory submit failed",
            exc_info=True,
        )


def _remember_exchange(
    memory_service,
    user_text: str,
    response,
    *,
    bus=None,
    source: str = "server.chat",
) -> None:
    """Record a completed non-streaming exchange."""
    _record_completed_exchange(
        memory_service,
        user_text,
        _response_content(response),
        bus=bus,
        source=source,
    )


def engine_layers(engine: Any) -> list[Any]:
    """Return *engine* and what its telemetry and guard wrappers hold.

    The last entry is the engine itself, or the ``MultiEngine`` that routes
    between several.
    """
    from alp.security.guardrails import GuardrailsEngine
    from alp.telemetry.instrumented_engine import InstrumentedEngine

    layers = [engine]
    while True:
        if isinstance(layers[-1], InstrumentedEngine):
            layers.append(layers[-1]._inner)
        elif isinstance(layers[-1], GuardrailsEngine):
            layers.append(layers[-1]._engine)
        else:
            return layers


def _engine_key_for_model(engine: Any, model: str) -> str | None:
    """Resolve the engine that advertised *model* through wrapper layers."""
    from alp.engine.multi import MultiEngine

    current = engine_layers(engine)[-1]
    if isinstance(current, MultiEngine):
        return current.engine_key_for(model)
    engine_id = getattr(current, "engine_id", None)
    return engine_id if isinstance(engine_id, str) else None


def _serving_engine(engine: Any, model: str) -> Any | None:
    """Return the concrete engine behind *engine* that serves *model*.

    Unwraps telemetry and guardrail layers and follows a MultiEngine to the
    engine that advertised the model. Returns None when a MultiEngine has no
    owner for it.
    """
    from alp.engine.multi import MultiEngine

    current = engine_layers(engine)[-1]
    while isinstance(current, MultiEngine):
        key = current.engine_key_for(model)
        owner = next((eng for k, eng in current._engines if k == key), None)
        if owner is None:
            return None
        current = engine_layers(owner)[-1]
    return current


def _ollama_engine(engine: Any) -> Any:
    """Return the Ollama engine behind *engine*, which owns the model store.

    Pulling and deleting go to the host that engine is configured with, also
    when it is one of several engines. Raises a 501 when there is none.
    """
    from alp.engine.multi import MultiEngine

    current = engine_layers(engine)[-1]
    parts = (
        [eng for _key, eng in current._engines]
        if isinstance(current, MultiEngine)
        else [current]
    )
    for part in parts:
        candidate = engine_layers(part)[-1]
        if getattr(candidate, "engine_id", None) == "ollama":
            return candidate
    raise HTTPException(status_code=501, detail="Only supported with an Ollama engine")


def _refuse_blocked_input(engine: Any, messages: list[Message]) -> None:
    """Raise ``SecurityBlockError`` before a stream starts.

    Once the response headers are out, a refused prompt could only be reported
    inside a 200 stream.
    """
    from alp.security.guardrails import find_guard

    guard = find_guard(engine)
    if guard is not None:
        guard.check_input(messages)


def _guarded_stream(
    engine: Any,
    messages: list[Message],
    source: Callable[[Sequence[Message]], AsyncIterator[StreamChunk]],
) -> AsyncIterator[StreamChunk]:
    """Stream from *source* under the policy that guards *engine*.

    For streams that go straight to a provider instead of through *engine*.
    """
    from alp.security.guardrails import find_guard

    guard = find_guard(engine)
    return source(messages) if guard is None else guard.guard_stream(messages, source)


def _model_location(engine: Any, model: str) -> Literal["local", "cloud"]:
    """Where *model* runs, as reported in ``/v1/models``.

    Follows the serving engine's ``is_cloud`` flag, the same boundary the
    engine fallback and the data-boundary audit use. NIM sets it from its base
    URL: a loopback or private-network host is local, anything else (such as
    NVIDIA's hosted ``integrate.api.nvidia.com``) is cloud.
    """
    serving = _serving_engine(engine, model)
    return "cloud" if getattr(serving, "is_cloud", False) is True else "local"


def _local_engine_advertises(
    engine: Any, model: str, *, known_models: set[str] | None = None
) -> bool:
    """Whether a non-cloud engine behind *engine* lists *model* verbatim.

    Local OpenAI-compatible servers such as LM Studio advertise
    ``publisher/model`` IDs (e.g. ``qwen/qwen3-4b-2507``) that look like
    OpenRouter IDs to :func:`~alp.server.cloud_router.is_cloud_model`.
    When a local engine lists the exact ID, it owns the model.
    """
    from alp.engine.multi import MultiEngine

    serving = _serving_engine(engine, model)
    if serving is None or getattr(serving, "is_cloud", False) is True:
        return False
    if isinstance(engine_layers(engine)[-1], MultiEngine):
        return True
    if known_models is not None:
        return model in known_models
    try:
        models = serving.list_models()
    except Exception:
        models = ModelListUnavailable()
    if isinstance(models, ModelListUnavailable):
        # The engine is down or restarting: an ID that may be its own must
        # fail here rather than leave the machine.
        logging.getLogger("alp.server").debug(
            "Local model discovery failed; keeping ambiguous provider IDs local"
        )
        return "/" in model
    return model in models


def _uses_direct_cloud_router(engine: Any, model: str) -> bool:
    """Whether *model* should bypass the configured engine for direct cloud."""
    from alp.server.cloud_router import get_provider, is_cloud_model

    if not is_cloud_model(model):
        return False
    engine_key = _engine_key_for_model(engine, model)
    if engine_key == "litellm":
        return False
    if engine_key == "nim":
        # Bare org/model IDs belong to the configured NIM backend. Explicit
        # cloud-provider namespaces and native cloud IDs retain their route.
        # Do not make a blocking model-list HTTP request on every chat turn.
        provider = get_provider(model)
        return "/" not in model or model.startswith(f"{provider}/")
    provider = get_provider(model)
    if model.startswith(f"{provider}/"):
        return True
    return not _local_engine_advertises(engine, model)


def _stream_route(engine: Any, model: str) -> tuple[bool, str]:
    """Whether a stream of *model* bypasses *engine*, and the engine to record.

    Blocking: a model the server has not seen yet makes it ask every engine.
    """
    if _uses_direct_cloud_router(engine, model):
        return True, "cloud"
    return False, _engine_key_for_model(engine, model) or "ollama"


# The finish reasons an OpenAI client knows.
_CLIENT_FINISH_REASONS = frozenset({"stop", "length", "tool_calls", "content_filter"})


def _client_finish_reason(reason: Any) -> str:
    """Return an engine's finish *reason* as an OpenAI client understands it.

    There is no value for ALP's "error", an answer that is not usable. It
    becomes "stop": the others would make a client ask for the rest of the
    answer, look for tool calls or report a content filter.
    """
    return reason if reason in _CLIENT_FINISH_REASONS else "stop"


def _sampling_options(req: ChatCompletionRequest, app_config: Any) -> dict[str, Any]:
    """The sampling options of a direct call: the request's, else the configured."""
    from alp.engine import configured_sampling
    from alp.engine._sampling import SAMPLING_OPTIONS

    options = {} if app_config is None else configured_sampling(app_config.intelligence)
    for option in SAMPLING_OPTIONS:
        value = getattr(req, option)
        if value is not None:
            options[option] = [value] if isinstance(value, str) else value
    return options


def _handle_direct(
    engine,
    model: str,
    req: ChatCompletionRequest,
    bus=None,
    complexity_info=None,
    app_config=None,
) -> ChatCompletionResponse:
    """Direct engine call without agent."""
    messages = _to_messages(req.messages)
    messages = _ensure_identity_prompt(messages, app_config)
    kwargs = _sampling_options(req, app_config)
    if req.tools:
        kwargs["tools"] = req.tools
    if bus:
        from alp.telemetry.instrumented_engine import InstrumentedEngine
        from alp.telemetry.wrapper import instrumented_generate

        # `app.state.engine` may already contain an InstrumentedEngine (the
        # common case when telemetry is wired in). If we then wrap it
        # with `instrumented_generate`, BOTH layers fire a
        # TELEMETRY_RECORD per call:
        #
        #   - InstrumentedEngine.generate() publishes a FULL record
        #     (energy_joules, GPU stats, ITL, ...).
        #   - instrumented_generate() publishes a BARE record (timing +
        #     tokens only; no energy meter).
        #
        # Counting both would double every request, and a bare record
        # would stand in for the full one. So when the engine already has
        # an InstrumentedEngine layer, call `generate` directly: it
        # publishes the full record itself. Only engines that aren't
        # instrumented go through the wrapper.
        if any(isinstance(e, InstrumentedEngine) for e in engine_layers(engine)):
            result = engine.generate(
                messages,
                model=model,
                temperature=req.temperature,
                max_tokens=req.max_tokens,
                **kwargs,
            )
        else:
            result = instrumented_generate(
                engine,
                messages,
                model=model,
                bus=bus,
                temperature=req.temperature,
                max_tokens=req.max_tokens,
                **kwargs,
            )
    else:
        result = engine.generate(
            messages,
            model=model,
            temperature=req.temperature,
            max_tokens=req.max_tokens,
            **kwargs,
        )
    content = result.get("content", "")
    usage = result.get("usage", {})

    choice_msg = ChoiceMessage(role="assistant", content=content)
    # Include tool calls if present
    tool_calls = result.get("tool_calls")
    if tool_calls:
        choice_msg.tool_calls = [
            {
                "id": tc.get("id", ""),
                "type": "function",
                "function": {
                    "name": tc.get("name", ""),
                    "arguments": tc.get("arguments", "{}"),
                },
            }
            for tc in tool_calls
        ]

    return ChatCompletionResponse(
        model=model,
        choices=[
            Choice(
                message=choice_msg,
                finish_reason=_client_finish_reason(result.get("finish_reason")),
            )
        ],
        usage=UsageInfo(
            prompt_tokens=usage.get("prompt_tokens", 0),
            completion_tokens=usage.get("completion_tokens", 0),
            total_tokens=usage.get("total_tokens", 0),
        ),
        complexity=complexity_info,
    )


def _handle_agent(
    agent,
    model: str,
    req: ChatCompletionRequest,
    complexity_info=None,
    *,
    run: RunContext | None = None,
    trace_store=None,
    bus=None,
) -> ChatCompletionResponse:
    """Run one request through a fork of the configured agent.

    Concurrent requests share the configured agent, so each one runs its
    own :meth:`~alp.agents._stubs.BaseAgent.fork` (with the requested model)
    inside its own *run*: no request sees another's model, taint, loop
    counts, events or approvals.

    When *trace_store* is set, the agent run is wrapped in a
    ``TraceCollector`` (mirroring ``system/orchestrator.py``) so every
    completion records a ``Trace`` to ``traces.db``. spec_search's cold-start
    gate (``check_readiness``, min 20 traces) opens on these traces.
    """
    if run is not None and current_run() is not run:
        with use_run(run):
            return _handle_agent(
                agent,
                model,
                req,
                complexity_info,
                run=run,
                trace_store=trace_store,
                bus=bus,
            )
    from alp.agents._stubs import AgentContext

    # Build context from prior messages
    ctx = AgentContext()
    if len(req.messages) > 1:
        prior = _to_messages(req.messages[:-1])
        for m in prior:
            ctx.conversation.add(m)

    # Last message is the input
    input_text = (req.messages[-1].content or "") if req.messages else ""

    worker = agent.fork(model=model)
    if trace_store is not None:
        from alp.traces.collector import TraceCollector

        collector = TraceCollector(worker, store=trace_store, bus=bus)
        result = collector.run(input_text, context=ctx)
    else:
        result = worker.run(input_text, context=ctx)

    usage = UsageInfo(
        prompt_tokens=result.metadata.get("prompt_tokens", 0),
        completion_tokens=result.metadata.get("completion_tokens", 0),
        total_tokens=result.metadata.get("total_tokens", 0),
    )

    # Include audio metadata if the agent produced audio (e.g. morning digest)
    audio_meta = None
    audio_path = result.metadata.get("audio_path", "")
    if audio_path:
        from pathlib import Path

        from alp.server.models import AudioMeta

        if Path(audio_path).exists():
            audio_meta = AudioMeta(url="/api/digest/audio")

    # The agent runs its tools itself, so the client gets no calls to answer.
    finish_reason = _client_finish_reason(result.metadata.get("finish_reason"))
    if finish_reason == "tool_calls":
        finish_reason = "stop"

    return ChatCompletionResponse(
        model=model,
        choices=[
            Choice(
                message=ChoiceMessage(
                    role="assistant",
                    content=result.content,
                    audio=audio_meta,
                ),
                finish_reason=finish_reason,
            )
        ],
        usage=usage,
        complexity=complexity_info,
    )


async def _handle_agent_stream(
    agent,
    model: str,
    req: ChatCompletionRequest,
    complexity_info=None,
    *,
    run: RunContext,
    trace_store=None,
    bus=None,
    memory_service=None,
):
    """Run the configured agent and stream its tool calls, approvals and answer.

    The agent's tool loop is synchronous, so it runs on a worker thread
    inside *run*. Meanwhile the stream carries that run's own events as
    named SSE events (``tool_call_start``, ``tool_call_end``,
    ``approval_required``, ``approval_decision``), then the answer as
    OpenAI-style chunks. A client that disconnects cancels the run, which
    also closes an approval it is waiting on.

    Requests that explicitly supply OpenAI ``tools`` continue to use
    ``_handle_stream_tools`` so their raw tool-call deltas are preserved.
    """
    chunk_id = f"chatcmpl-{uuid.uuid4().hex[:12]}"
    query_text = ""
    for message in reversed(req.messages):
        if message.role == "user" and message.content:
            query_text = message.content
            break

    def _work() -> ChatCompletionResponse:
        return _handle_agent(
            agent,
            model,
            req,
            complexity_info,
            run=run,
            trace_store=trace_store,
            bus=bus,
        )

    async def generate():
        first_chunk = ChatCompletionChunk(
            id=chunk_id,
            model=model,
            choices=[StreamChoice(delta=DeltaMessage(role="assistant"))],
        )
        yield f"data: {first_chunk.model_dump_json()}\n\n"

        response: ChatCompletionResponse | None = None
        failure: BaseException | None = None
        async for item in RunEventStream(run).run(_work):
            if isinstance(item, StreamDone):
                response, failure = item.value, item.error
            else:
                yield item

        if failure is not None or response is None:
            logging.getLogger("alp.server").error(
                "Agent stream error: %s",
                failure,
                exc_info=failure,
            )
            error_chunk = ChatCompletionChunk(
                id=chunk_id,
                model=model,
                choices=[
                    StreamChoice(
                        delta=DeltaMessage(
                            content=f"Sorry, an error occurred: {failure}",
                        ),
                        finish_reason="stop",
                    )
                ],
            )
            yield f"data: {error_chunk.model_dump_json()}\n\n"
            yield "data: [DONE]\n\n"
            return

        content = _response_content(response)
        if content:
            content_chunk = ChatCompletionChunk(
                id=chunk_id,
                model=model,
                choices=[StreamChoice(delta=DeltaMessage(content=content))],
            )
            yield f"data: {content_chunk.model_dump_json()}\n\n"

        import json as _json

        finish_chunk = ChatCompletionChunk(
            id=chunk_id,
            model=model,
            choices=[
                StreamChoice(
                    delta=DeltaMessage(),
                    finish_reason=response.choices[0].finish_reason,
                ),
            ],
        )
        finish_data = _json.loads(finish_chunk.model_dump_json())
        finish_data["usage"] = response.usage.model_dump()
        finish_data["run_id"] = run.run_id
        if complexity_info is not None:
            finish_data["complexity"] = complexity_info.model_dump()
        # ``_handle_agent`` already decided whether THIS run produced audio.
        # Carry that per-response answer here, like usage and complexity, so
        # clients can tell a digest reply from any other. /api/digest only
        # says a digest exists, not that this answer is one.
        audio_meta = response.choices[0].message.audio if response.choices else None
        if audio_meta is not None:
            finish_data["audio"] = audio_meta.model_dump()
        yield f"data: {_json.dumps(finish_data)}\n\n"

        _record_completed_exchange(
            memory_service,
            query_text,
            content,
            bus=bus,
            source="server.chat.stream",
        )
        yield "data: [DONE]\n\n"

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "Connection": "keep-alive"},
    )


async def _handle_stream_tools(
    engine,
    model: str,
    req: ChatCompletionRequest,
    complexity_info=None,
    *,
    app_config=None,
    bus=None,
    memory_service=None,
):
    """Stream a raw OpenAI-compat function-calling response via SSE.

    Used when the client passes `tools` together with `stream:true`.  Sources
    tool_calls from ``engine.stream_full()`` (which forwards the tools to the
    backend and parses tool_calls out of the streamed response) and emits them
    as SSE deltas, bypassing the agent entirely.  This is the streaming mirror
    of the non-streaming ``_handle_direct`` tool path.

    Engines without a tool-aware ``stream_full`` override fall back to the
    base-class default (content tokens + a ``stop`` finish_reason, no
    tool_calls) — identical to the prior plain-stream behaviour, so this never
    regresses non-tool-capable engines.
    """
    messages = _to_messages(req.messages)
    messages = _ensure_identity_prompt(messages, app_config)
    _refuse_blocked_input(engine, messages)
    sampling = _sampling_options(req, app_config)
    chunk_id = f"chatcmpl-{uuid.uuid4().hex[:12]}"
    use_cloud, telemetry_engine = await asyncio.to_thread(_stream_route, engine, model)
    query_text = ""
    for _m in reversed(req.messages):
        if _m.role == "user" and _m.content:
            query_text = _m.content
            break

    async def generate():
        full_content = ""
        # Send the role chunk first (OpenAI convention).
        first_chunk = ChatCompletionChunk(
            id=chunk_id,
            model=model,
            choices=[StreamChoice(delta=DeltaMessage(role="assistant"))],
        )
        yield f"data: {first_chunk.model_dump_json()}\n\n"

        finish_reason = "stop"
        try:
            async for sc in engine.stream_full(
                messages,
                model=model,
                temperature=req.temperature,
                max_tokens=req.max_tokens,
                tools=req.tools,
                **sampling,
            ):
                if sc.content:
                    full_content += sc.content
                    content_chunk = ChatCompletionChunk(
                        id=chunk_id,
                        model=model,
                        choices=[StreamChoice(delta=DeltaMessage(content=sc.content))],
                    )
                    yield f"data: {content_chunk.model_dump_json()}\n\n"
                if sc.tool_calls:
                    tc_chunk = ChatCompletionChunk(
                        id=chunk_id,
                        model=model,
                        choices=[
                            StreamChoice(delta=DeltaMessage(tool_calls=sc.tool_calls))
                        ],
                    )
                    yield f"data: {tc_chunk.model_dump_json()}\n\n"
                if sc.finish_reason:
                    finish_reason = _client_finish_reason(sc.finish_reason)
        except Exception as exc:
            import logging

            logging.getLogger("alp.server").error(
                "Tool stream error: %s",
                exc,
                exc_info=True,
            )
            error_chunk = ChatCompletionChunk(
                id=chunk_id,
                model=model,
                choices=[
                    StreamChoice(
                        delta=DeltaMessage(
                            content=f"\n\nError during generation: {exc}",
                        ),
                        finish_reason="stop",
                    )
                ],
            )
            yield f"data: {error_chunk.model_dump_json()}\n\n"
            yield "data: [DONE]\n\n"
            return

        import json as _json

        finish_data = ChatCompletionChunk(
            id=chunk_id,
            model=model,
            choices=[StreamChoice(delta=DeltaMessage(), finish_reason=finish_reason)],
        )
        finish_dict = _json.loads(finish_data.model_dump_json())
        # Tag the finish chunk with the engine label, matching _handle_stream
        # so UI/telemetry consumers see the same field on the tools path.
        finish_dict.setdefault("telemetry", {})
        finish_dict["telemetry"]["engine"] = telemetry_engine
        if complexity_info is not None:
            finish_dict["complexity"] = complexity_info.model_dump()
        yield f"data: {_json.dumps(finish_dict)}\n\n"
        if full_content:
            _record_completed_exchange(
                memory_service,
                query_text,
                full_content,
                bus=bus,
                source="server.chat.stream",
            )
        yield "data: [DONE]\n\n"

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "Connection": "keep-alive"},
    )


async def _handle_stream(
    engine,
    model: str,
    req: ChatCompletionRequest,
    complexity_info=None,
    *,
    trace_store=None,
    app_config=None,
    bus=None,
    memory_service=None,
):
    """Stream response using SSE format.

    This no-agent fallback streams straight from the engine, bypassing the
    ``TraceCollector``. When *trace_store* is set we accumulate the streamed
    tokens and record a minimal ``Trace`` once the stream completes
    successfully.
    """
    from alp.engine.multi import MultiEngine
    from alp.server.cloud_router import stream_cloud, stream_local

    messages = _to_messages(req.messages)
    messages = _ensure_identity_prompt(messages, app_config)
    _refuse_blocked_input(engine, messages)
    sampling = _sampling_options(req, app_config)
    chunk_id = f"chatcmpl-{uuid.uuid4().hex[:12]}"

    # Last user message — recorded as the trace query.
    query_text = ""
    for _m in reversed(req.messages):
        if _m.role == "user" and _m.content:
            query_text = _m.content
            break

    # Route directly to the right backend — bypasses engine routing entirely
    # so broken MultiEngine state can never misdirect requests.
    use_cloud, telemetry_engine = await asyncio.to_thread(_stream_route, engine, model)

    async def generate():
        started_at = time.time()
        full_content = ""
        finish_reason = "stop"
        # Start with the configured route, then correct it below if the
        # MultiEngine safety path deliberately bypasses that route.
        actual_telemetry_engine = telemetry_engine
        # Send role chunk first
        first_chunk = ChatCompletionChunk(
            id=chunk_id,
            model=model,
            choices=[
                StreamChoice(
                    delta=DeltaMessage(role="assistant"),
                )
            ],
        )
        yield f"data: {first_chunk.model_dump_json()}\n\n"

        try:
            # Cloud models go straight to the provider's API, and a local model
            # that a MultiEngine would send to its cloud engine goes straight
            # to Ollama. Neither passes through the engine, so the guard that
            # wraps the engine is applied here.
            composite = engine_layers(engine)[-1]
            if use_cloud:
                answer = _guarded_stream(
                    engine,
                    messages,
                    lambda prepared: stream_cloud(
                        model, prepared, req.temperature, req.max_tokens, **sampling
                    ),
                )
            elif (
                isinstance(composite, MultiEngine)
                and composite.served_by(model) == "cloud"
            ):
                actual_telemetry_engine = "ollama"
                answer = _guarded_stream(
                    engine,
                    messages,
                    lambda prepared: stream_local(
                        model, prepared, req.temperature, req.max_tokens, **sampling
                    ),
                )
            else:
                answer = engine.stream_full(
                    messages,
                    model=model,
                    temperature=req.temperature,
                    max_tokens=req.max_tokens,
                    **sampling,
                )
            async for part in answer:
                if part.finish_reason:
                    finish_reason = _client_finish_reason(part.finish_reason)
                if not part.content:
                    continue
                full_content += part.content
                chunk = ChatCompletionChunk(
                    id=chunk_id,
                    model=model,
                    choices=[
                        StreamChoice(
                            delta=DeltaMessage(content=part.content),
                        )
                    ],
                )
                yield f"data: {chunk.model_dump_json()}\n\n"
        except Exception as exc:
            # Surface errors as a content chunk so the frontend can
            # display them instead of silently failing.
            import logging

            logging.getLogger("alp.server").error(
                "Stream error: %s",
                exc,
                exc_info=True,
            )
            error_chunk = ChatCompletionChunk(
                id=chunk_id,
                model=model,
                choices=[
                    StreamChoice(
                        delta=DeltaMessage(
                            content=f"\n\nError during generation: {exc}",
                        ),
                        finish_reason="stop",
                    )
                ],
            )
            yield f"data: {error_chunk.model_dump_json()}\n\n"
            yield "data: [DONE]\n\n"
            return

        # Record a trace for the completed stream (best-effort; never breaks
        # the response). Mirrors the agent path so streamed chats also
        # populate traces.db.
        if trace_store is not None and full_content:
            from alp.traces.collector import record_response_trace

            record_response_trace(
                trace_store,
                query=query_text,
                result=full_content,
                model=model,
                engine=actual_telemetry_engine,
                started_at=started_at,
                ended_at=time.time(),
            )

        if full_content:
            _record_completed_exchange(
                memory_service,
                query_text,
                full_content,
                bus=bus,
                source="server.chat.stream",
            )

        # Send finish chunk with usage data if available
        import json as _json

        finish_data = ChatCompletionChunk(
            id=chunk_id,
            model=model,
            choices=[
                StreamChoice(
                    delta=DeltaMessage(),
                    finish_reason=finish_reason,
                )
            ],
        )
        finish_dict = _json.loads(finish_data.model_dump_json())

        # Tag the finish chunk with the backend that actually yielded tokens,
        # including the explicit local fallback around a stale MultiEngine map.
        finish_dict.setdefault("telemetry", {})
        finish_dict["telemetry"]["engine"] = actual_telemetry_engine

        if complexity_info is not None:
            finish_dict["complexity"] = complexity_info.model_dump()

        yield f"data: {_json.dumps(finish_dict)}\n\n"
        yield "data: [DONE]\n\n"

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "Connection": "keep-alive"},
    )


@router.get("/v1/models")
async def list_models(request: Request) -> ModelListResponse:
    """List selectable engine models for the installed-model picker.

    Direct cloud models live in the Cloud Models tab. Models advertised by a
    configured LiteLLM engine remain here because LiteLLM owns their routing
    and may use provider-qualified IDs that resemble OpenRouter IDs.
    """
    from alp.server.cloud_router import is_cloud_model, list_local_models

    # Prefer engine.list_models() so mock engines work in tests.
    # Filter out direct-cloud model IDs that may appear via MultiEngine, but
    # retain provider-qualified IDs owned by configured engines like LiteLLM or NIM.
    # Fall back to direct Ollama query only when the engine returns nothing.
    engine = request.app.state.engine
    all_ids = await asyncio.to_thread(engine.list_models)
    known_models = set(all_ids)
    model_ids = [
        m
        for m in all_ids
        if not is_cloud_model(m)
        or _engine_key_for_model(engine, m) in ("litellm", "nim")
        or _local_engine_advertises(engine, m, known_models=known_models)
    ]
    if not model_ids:
        model_ids = await list_local_models()

    # Keep embed-only models out of the chat model picker. They still work for
    # memory/retrieval via the embedder path; putting them in /v1/models made
    # the UI auto-select nomic-embed-text and fail every generation with 400.
    model_ids = [m for m in model_ids if not is_embed_only_model(m)]

    # Put the server's configured model first. The web UI auto-selects
    # chatModels[0] when it has no stored preference, so without this the
    # picker lands on whatever the engine happens to list first (e.g. a 1B
    # model) instead of [intelligence] default_model. A direct cloud model
    # stays listed when it is the one the server was started for (`alp serve
    # --engine cloud --model claude-...`, the desktop's cloud setup); otherwise
    # the UI would drop its only model.
    active_model = getattr(request.app.state, "model", "")
    if (
        active_model
        and active_model in known_models
        and not is_embed_only_model(active_model)
    ):
        model_ids = [active_model] + [m for m in model_ids if m != active_model]

    def _model_object(mid: str) -> ModelObject:
        engine_key = _engine_key_for_model(engine, mid)
        return ModelObject(
            id=mid,
            owned_by=engine_key if engine_key in ("litellm", "nim") else "alp",
            location=_model_location(engine, mid),
            engine=engine_key,
        )

    # Looking up the engine of a model that none of them listed asks them again.
    return ModelListResponse(
        data=await asyncio.to_thread(lambda: [_model_object(m) for m in model_ids])
    )


@router.get("/v1/cloud/models")
async def list_cloud_models(request: Request, refresh: bool = False) -> dict[str, Any]:
    """Each cloud provider's models for the model picker.

    A provider with a configured key gets its own live list, kept for ten
    minutes (``refresh=true`` asks again, at most every 30 seconds). Without a
    key, or when the provider cannot be reached, its built-in list stands in;
    ``source`` says which one the picker shows.
    """
    from alp.engine.cloud_models import CloudModelCatalog

    catalog = getattr(request.app.state, "cloud_model_catalog", None)
    if catalog is None:
        catalog = CloudModelCatalog()
        request.app.state.cloud_model_catalog = catalog
    providers = await catalog.all_providers(refresh=refresh)
    return {"providers": [provider.as_dict() for provider in providers]}


@router.post("/v1/models/pull")
async def pull_model(body: ModelRequest, request: Request):
    """Pull / download a model from the Ollama registry."""
    model_name = body.model.strip()
    if not model_name:
        raise HTTPException(status_code=400, detail="'model' field is required")

    host = _ollama_engine(request.app.state.engine)._host

    import httpx as _httpx

    try:
        async with _httpx.AsyncClient(base_url=host, timeout=600.0) as client:
            resp = await client.post(
                "/api/pull",
                json={"name": model_name, "stream": False},
            )
        resp.raise_for_status()
    except (_httpx.ConnectError, _httpx.TimeoutException) as exc:
        raise HTTPException(status_code=502, detail=f"Ollama unreachable: {exc}")
    except _httpx.HTTPStatusError as exc:
        raise HTTPException(
            status_code=exc.response.status_code,
            detail=f"Ollama error: {exc.response.text[:300]}",
        )

    return {"status": "ok", "model": model_name}


@router.post("/v1/models/load")
async def load_model(body: ModelRequest, request: Request):
    """Load a model into memory ahead of the first message.

    Only an Ollama engine needs this. The server, not the UI, decides: it
    finds the engine that serves the model and warms it on that engine's
    Ollama host. Every other engine (cloud providers, NIM, LM Studio and the
    rest) answers ``skipped`` without a network call.
    """
    model_name = body.model.strip()
    if not model_name:
        raise HTTPException(status_code=400, detail="'model' field is required")

    engine = request.app.state.engine
    # Follow the chat route: a model it sends straight to a cloud provider
    # never reaches the configured engine, even when that engine is Ollama.
    if await asyncio.to_thread(_uses_direct_cloud_router, engine, model_name):
        return {"status": "skipped", "model": model_name}
    serving = await asyncio.to_thread(_serving_engine, engine, model_name)
    if getattr(serving, "engine_id", None) != "ollama":
        return {"status": "skipped", "model": model_name}

    import httpx as _httpx

    host = getattr(serving, "_host", "http://localhost:11434")
    try:
        async with _httpx.AsyncClient(base_url=host, timeout=120.0) as client:
            # An empty prompt makes Ollama load the model without generating.
            resp = await client.post(
                "/api/generate",
                json={"model": model_name, "prompt": "", "keep_alive": "5m"},
            )
        resp.raise_for_status()
    except _httpx.TimeoutException as exc:
        raise HTTPException(
            status_code=504, detail=f"Ollama took too long to load {model_name}"
        ) from exc
    except _httpx.ConnectError as exc:
        raise HTTPException(
            status_code=502, detail=f"Ollama unreachable: {exc}"
        ) from exc
    except _httpx.HTTPStatusError as exc:
        raise HTTPException(
            status_code=exc.response.status_code,
            detail=f"Ollama error: {exc.response.text[:300]}",
        ) from exc

    return {"status": "loaded", "model": model_name}


@router.delete("/v1/models/{model_name:path}")
async def delete_model(model_name: str, request: Request):
    """Delete a model from Ollama."""
    host = _ollama_engine(request.app.state.engine)._host

    import httpx as _httpx

    try:
        async with _httpx.AsyncClient(base_url=host, timeout=30.0) as client:
            resp = await client.request(
                "DELETE",
                "/api/delete",
                json={"name": model_name},
            )
        resp.raise_for_status()
    except (_httpx.ConnectError, _httpx.TimeoutException) as exc:
        raise HTTPException(status_code=502, detail=f"Ollama unreachable: {exc}")
    except _httpx.HTTPStatusError as exc:
        raise HTTPException(
            status_code=exc.response.status_code,
            detail=f"Ollama error: {exc.response.text[:300]}",
        )

    return {"status": "deleted", "model": model_name}


_CLOUD_RELOAD_LOCK = threading.Lock()


def _swap_cloud_engine(app_state: Any, cloud: Any | None) -> None:
    """Make *cloud* the server's cloud engine; ``None`` removes the current one.

    The change happens inside the telemetry and guard layers, so the new
    engine is scanned and recorded like the others, and everything that holds
    the outer engine (agents, the scheduler, memory) follows it.
    """
    from alp.engine.multi import MultiEngine
    from alp.telemetry.instrumented_engine import InstrumentedEngine

    layers = engine_layers(getattr(app_state, "engine", None))
    current = layers[-1]
    replacement = current
    detached: list[Any] = []
    if isinstance(current, MultiEngine):
        detached = current.replace_engine("cloud", cloud)
    elif getattr(current, "engine_id", None) == "cloud":
        # The cloud engine is the only one. Without a key there is nothing to
        # put in its place: it stays, closed, and reports itself unhealthy.
        detached = [current]
        replacement = cloud or current
    elif cloud is not None and current is not None:
        engine_name = getattr(app_state, "engine_name", "") or "local"
        replacement = MultiEngine([(engine_name, current), ("cloud", cloud)])
        app_state.engine_name = "multi"

    if replacement is not current:
        if len(layers) == 1:
            app_state.engine = replacement
        elif isinstance(layers[-2], InstrumentedEngine):
            layers[-2]._inner = replacement
        else:
            layers[-2]._engine = replacement
    if cloud is None:
        for engine in detached:
            engine.close()
    app_state.health_probe = HealthProbe()


def _reload_cloud(app_state: Any) -> dict[str, str]:
    """Build a cloud engine from the current keys and swap it in."""
    from alp.engine.cloud import CloudEngine

    with _CLOUD_RELOAD_LOCK:
        try:
            cloud = CloudEngine()
            if cloud.health():
                _swap_cloud_engine(app_state, cloud)
                return {"status": "ok", "message": "Cloud engine reloaded"}
        except Exception as exc:
            _swap_cloud_engine(app_state, None)
            return {"status": "error", "message": str(exc)}
        # The last key is gone: stop using the engine that still holds it.
        _swap_cloud_engine(app_state, None)
        return {
            "status": "no_cloud",
            "message": "No cloud models available (check API keys)",
        }


@router.post("/v1/cloud/reload")
async def reload_cloud_engine(request: Request):
    """Hot-reload cloud API keys and (re-)initialize the cloud engine.

    Called by the desktop app immediately after the user saves a cloud API
    key so that cloud models become available without a full app restart.
    The body's ``keys`` map (``*_API_KEY`` names only) updates the process
    environment; without it the engine is rebuilt from the current
    environment as-is. Only the operator may do this: the API key alone would
    let any client swap the cloud accounts behind the operator's chats.
    """
    import os

    from alp.server.operator import require_operator

    require_operator(request)

    submitted_keys: dict[str, str] | None = None
    try:
        body = await request.json()
        raw_keys = body.get("keys") if isinstance(body, dict) else None
        if isinstance(raw_keys, dict):
            submitted_keys = {
                str(k): str(v)
                for k, v in raw_keys.items()
                if str(k).endswith("_API_KEY")
            }
    except Exception:
        submitted_keys = None

    if submitted_keys is not None:
        for key, value in submitted_keys.items():
            if value:
                os.environ[key] = value
            else:
                os.environ.pop(key, None)

    return await asyncio.to_thread(_reload_cloud, request.app.state)


@router.get("/v1/usage")
def usage(request: Request):
    """Return the session's local token usage and the cloud reference comparison.

    Only includes telemetry from the current server session so that
    counters start at zero each time a new model + agent is launched.
    Token counts only: ALP never estimates prices.
    """
    from alp.server.storage_paths import telemetry_db_path
    from alp.server.usage import compute_usage, usage_to_dict
    from alp.telemetry.aggregator import TelemetryAggregator

    db_path = telemetry_db_path(getattr(request.app.state, "config", None))
    if not db_path.exists():
        return usage_to_dict(compute_usage(0, 0, 0))

    session_start = getattr(request.app.state, "session_start", None)

    agg = TelemetryAggregator(db_path)
    try:
        summary = agg.summary(since=session_start)
        # Count local inference only: the energy and FLOPs comparison asks
        # what these tokens would have taken on a cloud model.
        from alp.engine.cloud_models import is_cloud_model

        local_models = [m for m in summary.per_model if not is_cloud_model(m.model_id)]
        result = compute_usage(
            prompt_tokens=sum(m.prompt_tokens for m in local_models),
            completion_tokens=sum(m.completion_tokens for m in local_models),
            total_calls=sum(m.call_count for m in local_models),
            session_start=session_start if session_start else 0.0,
            prompt_tokens_evaluated=sum(
                m.prompt_tokens_evaluated for m in local_models
            ),
        )
        return usage_to_dict(result)
    finally:
        agg.close()


@router.post("/v1/telemetry/reset")
def reset_telemetry(request: Request):
    """Clear all stored telemetry records."""
    from alp.server.storage_paths import telemetry_db_path
    from alp.telemetry.aggregator import TelemetryAggregator

    db_path = telemetry_db_path(getattr(request.app.state, "config", None))
    if not db_path.exists():
        return {"status": "ok", "records_cleared": 0}

    agg = TelemetryAggregator(db_path)
    try:
        count = agg.clear()
    finally:
        agg.close()
    return {"status": "ok", "records_cleared": count}


@router.get("/v1/info")
async def server_info(request: Request):
    """Return server configuration: model, agent, engine."""
    agent = getattr(request.app.state, "agent", None)
    agent_id = getattr(agent, "agent_id", None) if agent else None
    # Fall back to configured agent name if agent didn't instantiate
    if agent_id is None:
        agent_id = getattr(request.app.state, "agent_name", None)
    return {
        "model": getattr(request.app.state, "model", ""),
        "agent": agent_id,
        "engine": getattr(request.app.state, "engine_name", ""),
    }


class HealthProbe:
    """Shares one engine health check between the clients that poll for it.

    A check asks every configured engine over the network and can take seconds
    when one is down. It runs on a worker thread, one at a time, and its answer
    counts for ``TTL_SECONDS``.
    """

    TTL_SECONDS = 2.0

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._healthy = False
        self._expires = 0.0

    async def check(self, engine: Any) -> bool:
        async with self._lock:
            if time.monotonic() >= self._expires:
                self._healthy = await asyncio.to_thread(engine.health)
                self._expires = time.monotonic() + self.TTL_SECONDS
            return self._healthy


@router.get("/health")
async def health(request: Request):
    """Health check endpoint."""
    state = request.app.state
    if not await state.health_probe.check(state.engine):
        raise HTTPException(status_code=503, detail="Engine unhealthy")
    return {"status": "ok"}


# ---------------------------------------------------------------------------
# Channel endpoints
# ---------------------------------------------------------------------------


@router.get("/v1/channels")
async def list_channels(request: Request):
    """List available messaging channels."""
    bridge = getattr(request.app.state, "channel_bridge", None)
    if bridge is None:
        return {"channels": [], "message": "Channel bridge not configured"}
    channels = bridge.list_channels()
    return {"channels": channels, "status": bridge.status().value}


# Not ``async``: an adapter's network call would stop every other request.
@router.post("/v1/channels/send")
def channel_send(body: ChannelSendRequest, request: Request):
    """Send a message to a channel."""
    bridge = getattr(request.app.state, "channel_bridge", None)
    if bridge is None:
        raise HTTPException(status_code=503, detail="Channel bridge not configured")
    if not body.channel or not body.content:
        raise HTTPException(
            status_code=400,
            detail="'channel' and 'content' are required",
        )

    try:
        ok = bridge.send(
            body.channel, body.content, conversation_id=body.conversation_id
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not ok:
        raise HTTPException(status_code=502, detail="Failed to send message")
    return {"status": "sent", "channel": body.channel}


@router.get("/v1/channels/status")
async def channel_status(request: Request):
    """Return channel bridge connection status."""
    bridge = getattr(request.app.state, "channel_bridge", None)
    if bridge is None:
        return {"status": "not_configured"}
    return {"status": bridge.status().value}


# ---------------------------------------------------------------------------
# Security scan endpoint
# ---------------------------------------------------------------------------


@router.get("/v1/security/scan")
async def security_scan():
    """Run a read-only security environment audit and return findings."""
    from alp.cli.scan_cmd import PrivacyScanner

    scanner = PrivacyScanner()
    results = await asyncio.to_thread(scanner.run_all)
    return {
        "has_warnings": any(r.status == "warn" for r in results),
        "has_failures": any(r.status == "fail" for r in results),
        "findings": [
            {
                "name": r.name,
                "status": r.status,
                "message": r.message,
                "platform": r.platform,
            }
            for r in results
        ],
    }


__all__ = ["router"]

"""FastAPI routes for the Agent Manager."""

from __future__ import annotations

import contextvars
import logging
import re as _re
import threading
from collections.abc import Callable
from contextlib import AbstractContextManager, closing, nullcontext
from typing import Any

from alp.agents._stubs import cancelled_message
from alp.agents.manager import AgentManager
from alp.agents.tool_resolver import (
    BROWSER_SUB_TOOLS as _BROWSER_SUB_TOOLS,
)
from alp.agents.tool_resolver import (
    agent_supports_tools,
    build_deep_research_tools,
    resolve_agent_tools,
)
from alp.agents.tool_resolver import (
    ensure_registries_populated as _ensure_registries_populated,
)
from alp.channels._bindings import public_binding
from alp.core.run_context import RunContext, use_run
from alp.server.model_capabilities import is_embed_only_model
from alp.server.runs import RunEventStream, StreamDone, request_run, sse_event

try:
    from fastapi import APIRouter, HTTPException, Request
    from fastapi.responses import StreamingResponse
    from pydantic import BaseModel, field_validator
    from starlette.concurrency import run_in_threadpool
except ImportError:
    raise ImportError("fastapi and pydantic are required for server routes")

logger = logging.getLogger("alp.server.agent_manager")
_MEMORY_BACKEND_LOCK_SETUP = threading.Lock()

# How long a deep research run may send nothing before the stream gives up.
_RESEARCH_SILENCE_TIMEOUT = 600.0


def _get_runtime_event_bus(runtime: Any = None) -> Any:
    """Return the server-owned event bus, falling back outside app runtimes."""

    from alp.core.events import get_event_bus

    bus = getattr(runtime, "bus", None)
    return bus if bus is not None else get_event_bus()


def _start_managed_worker(app_state: Any, target: Any, *, name: str) -> Any:
    """Start a tracked worker with an isolated copy of the caller's context."""

    lock = getattr(app_state, "_managed_worker_lock", None)
    if lock is None:
        lock = threading.Lock()
        app_state._managed_worker_lock = lock
    workers = getattr(app_state, "_managed_workers", None)
    if workers is None:
        workers = set()
        app_state._managed_workers = workers

    thread: threading.Thread
    context = contextvars.copy_context()

    def _run() -> None:
        try:
            context.run(target)
        finally:
            with lock:
                workers.discard(thread)

    with lock:
        if getattr(app_state, "_managed_runtime_stopping", False):
            raise RuntimeError("managed-agent runtime is shutting down")
        thread = threading.Thread(target=_run, daemon=True, name=name)
        workers.add(thread)
        try:
            # Shutdown must never snapshot an added-but-not-started thread,
            # because joining such a thread raises instead of draining it.
            thread.start()
        except Exception:
            workers.discard(thread)
            raise
    return thread


def _check_token_budget(config: dict[str, Any] | None) -> dict[str, Any] | None:
    """An agent's budget is ``config.max_total_tokens``: whole tokens, 0 = none."""
    if config and "max_total_tokens" in config:
        value = config["max_total_tokens"]
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError(
                "config.max_total_tokens must be a whole number of tokens, 0 or more"
            )
    return config


class CreateAgentRequest(BaseModel):
    name: str
    agent_type: str = "monitor_operative"
    config: dict[str, Any] | None = None
    template_id: str | None = None
    # Grants to create with the agent, in one transaction: ``{"skills": [...],
    # "mcp": [...], "config_mcp": [...], "connectors": [...]}``.
    grants: dict[str, Any] | None = None
    # Validate and return the plan without creating anything.
    dry_run: bool = False

    @field_validator("config")
    @classmethod
    def _token_budget(cls, value: dict[str, Any] | None) -> dict[str, Any] | None:
        return _check_token_budget(value)


class UpdateAgentRequest(BaseModel):
    name: str | None = None
    agent_type: str | None = None
    # A PATCH of public config fields: named fields change, null clears a
    # clearable field, every other setting is kept.
    config: dict[str, Any] | None = None
    grants: dict[str, Any] | None = None
    # The revision the edit was prepared against; a newer one refuses it.
    expected_revision: int | None = None
    dry_run: bool = False

    @field_validator("config")
    @classmethod
    def _token_budget(cls, value: dict[str, Any] | None) -> dict[str, Any] | None:
        return _check_token_budget(value)


class GrantsRequest(BaseModel):
    grants: dict[str, Any]
    expected_revision: int | None = None
    dry_run: bool = False


def agent_service(app_state: Any, manager: AgentManager) -> Any:
    """The :class:`~alp.agents.service.AgentService` for this app."""
    from alp.agents.service import AgentService
    from alp.server.mcp_routes import get_mcp_runtime

    def config_servers() -> list[str]:
        try:
            runtime = get_mcp_runtime(app_state)
        except Exception:
            runtime = None
        if runtime is None:
            return []
        return [server.spec.name for server in runtime.config_servers()]

    packages = getattr(app_state, "skill_packages", None)
    return AgentService(
        manager,
        skill_lookup=getattr(packages, "get", None),
        config_servers=config_servers,
        scheduler=getattr(app_state, "agent_scheduler", None),
    )


def request_actor(request: Request) -> str:
    """Who made a change, for the agent's revision log."""
    from alp.server.operator import request_operator

    session = request_operator(request)
    return f"operator:{session.operator_id}" if session is not None else "api"


def require_change(request: Request, *, dry_run: bool = False) -> None:
    """A change to what an agent can do needs the operator session (401/403).

    That covers agents, teams, channel bindings and tool credentials. A dry
    run writes nothing and returns only the plan, which the reads show too, so
    previews keep working with the API key alone.
    """
    from alp.server.operator import require_operator

    if not dry_run:
        require_operator(request)


def _service_error(exc: Exception) -> HTTPException:
    from alp.agents.service import AgentServiceError

    if isinstance(exc, AgentServiceError):
        return HTTPException(status_code=exc.status_code, detail=exc.to_json())
    raise exc


class CreateTaskRequest(BaseModel):
    description: str


class UpdateTaskRequest(BaseModel):
    description: str | None = None
    status: str | None = None
    progress: dict[str, Any] | None = None
    findings: list[Any] | None = None


class BindChannelRequest(BaseModel):
    channel_type: str
    config: dict[str, Any] | None = None
    routing_mode: str = "dedicated"


def _saved_sendblue_binding(
    manager: AgentManager, api_key_id: str, from_number: str, *agent_ids: str
) -> dict[str, Any] | None:
    """The SendBlue binding with this key id and number, of any agent or *agent_ids*."""
    for agent_id in agent_ids or [agent["id"] for agent in manager.list_agents()]:
        for binding in manager.list_channel_bindings(agent_id):
            config = binding["config"]
            if (
                binding["channel_type"] == "sendblue"
                and config.get("api_secret_key")
                and config.get("api_key_id", "") == api_key_id
                and config.get("from_number", "") == from_number
            ):
                return binding
    return None


def _disconnect_sendblue(
    app_state: Any, manager: AgentManager, config: dict[str, Any]
) -> None:
    """Stop answering texts for the removed SendBlue binding with *config*.

    The server has one SendBlue channel. It keeps running when it belongs to
    another connection, or when another agent is bound to the same one.
    """
    channel = getattr(app_state, "sendblue_channel", None)
    api_key_id = config.get("api_key_id", "")
    from_number = config.get("from_number", "")
    if (
        channel is None
        or channel._api_key_id != api_key_id
        or from_number not in ("", channel._from_number)
        or _saved_sendblue_binding(manager, api_key_id, from_number) is not None
    ):
        return
    app_state.sendblue_channel = None
    bridge = getattr(app_state, "channel_bridge", None)
    if hasattr(bridge, "remove_channel") and bridge.adapter("sendblue") is channel:
        bridge.remove_channel("sendblue")
    channel.disconnect()


class SendBlueCredentials(BaseModel):
    api_key_id: str = ""
    api_secret_key: str = ""


class SendBlueWebhookRequest(SendBlueCredentials):
    webhook_url: str = ""


class SendBlueTestRequest(SendBlueCredentials):
    from_number: str = ""
    to_number: str = ""


class SendMessageRequest(BaseModel):
    content: str
    mode: str = "queued"
    stream: bool = False  # SSE streaming mode


class FeedbackRequest(BaseModel):
    score: float
    reason: str | None = None


def _resolve_memory_backend(config: Any) -> Any:
    """Instantiate the configured memory backend, or None if unavailable.

    Memory storage is a tool dependency, independent of whether retrieved
    context is injected into prompts.  ``context_from_memory`` controls only
    that prompt enrichment; explicitly configured ``memory_*`` tools still
    need a backend when it is false.
    """
    if config is None:
        return None
    try:
        from alp.tools.storage.factory import create_memory_backend

        return create_memory_backend(config)
    except Exception:
        logger.debug("Lightweight system: memory backend init failed", exc_info=True)
    return None


def _memory_backend_lock(app_state: Any) -> threading.Lock:
    """Return the per-runtime lock, creating it safely for lightweight tests."""

    lock = getattr(app_state, "_memory_backend_lock", None)
    if lock is not None:
        return lock
    with _MEMORY_BACKEND_LOCK_SETUP:
        lock = getattr(app_state, "_memory_backend_lock", None)
        if lock is None:
            lock = threading.Lock()
            app_state._memory_backend_lock = lock
    return lock


def _get_or_create_memory_backend(app_state: Any, config: Any = None) -> Any:
    """Return one runtime-owned memory backend, even under concurrent ticks."""

    if app_state is None:
        return None
    backend = getattr(app_state, "memory_backend", None)
    if backend is not None:
        return backend

    lock = _memory_backend_lock(app_state)
    with lock:
        backend = getattr(app_state, "memory_backend", None)
        if backend is not None:
            return backend
        if getattr(app_state, "_managed_runtime_stopping", False):
            return None
        backend = _resolve_memory_backend(
            config if config is not None else getattr(app_state, "config", None)
        )
        if backend is not None:
            app_state.memory_backend = backend
            app_state._owns_memory_backend = True
        return backend


class _LightweightSystem:
    """Minimal system facade for the executor — avoids rebuilding the
    full ALPSystem (which picks a random model from Ollama)."""

    def __init__(
        self,
        engine: Any,
        model: str,
        config: Any = None,
        runtime: Any = None,
    ):
        self.engine = engine
        self.model = model
        self.config = config
        self._runtime = runtime
        self.capability_policy = getattr(runtime, "capability_policy", None)
        self.rate_limiter = getattr(runtime, "rate_limiter", None)
        # Wire the configured memory backend so an agent's memory_store /
        # memory_retrieve tools work when the tick runs through the server.
        # The executor injects system.memory_backend into those tools; left
        # None, they report "No memory backend configured" even though the
        # backend is configured and active.
        self.memory_backend = _get_or_create_memory_backend(runtime, config)
        self.channel_backend = None
        self.knowledge_db_path = None
        if runtime is not None:
            self.channel_backend = getattr(runtime, "channel_backend", None) or getattr(
                runtime, "channel_bridge", None
            )
            self.knowledge_db_path = getattr(runtime, "knowledge_db_path", None)

    def get_managed_agent_mcp_tools(self, agent: dict[str, Any]) -> list[Any]:
        """Return exactly the MCP tools *agent* may use (see McpRuntime)."""

        if self._runtime is None:
            return []
        from alp.server.mcp_routes import get_mcp_runtime

        mcp_runtime = get_mcp_runtime(self._runtime)
        if mcp_runtime is None:
            return []
        return mcp_runtime.agent_tools(agent)


def _make_lightweight_system(
    engine: Any,
    model: str,
    config: Any = None,
    runtime: Any = None,
) -> _LightweightSystem:
    """Build a minimal system with a fresh inference engine.

    The server's ``app.state.engine`` is heavily wrapped
    (MultiEngine -> InstrumentedEngine -> GuardrailsEngine) and can
    return empty content from background threads. Create a fresh
    engine directly (no health checks or model discovery that
    could interfere with in-flight requests).
    """
    try:
        from alp.engine._discovery import get_engine

        cfg = config
        if cfg is None:
            from alp.core.config import load_config

            cfg = load_config()

        pref = cfg.intelligence.preferred_engine
        key = pref or cfg.engine.default
        resolved = get_engine(cfg, key)

        if resolved is not None:
            plain_engine = resolved[1]
        else:
            from alp.engine.ollama import OllamaEngine

            host = cfg.engine.ollama.host if cfg else ""
            plain_engine = OllamaEngine(host=host) if host else OllamaEngine()

        # The scanners that guard the server's engine guard this one too.
        # Telemetry goes around them, so it only sees the redacted text.
        from alp.security import guard_engine

        plain_engine = guard_engine(cfg, plain_engine, _get_runtime_event_bus(runtime))

        # Wrap with InstrumentedEngine so agent ticks are recorded
        # in telemetry (tokens, FLOPs, energy).
        try:
            from alp.telemetry.instrumented_engine import (
                InstrumentedEngine,
            )

            plain_engine = InstrumentedEngine(
                plain_engine,
                _get_runtime_event_bus(runtime),
            )
        except Exception:
            pass  # telemetry is optional
        return _LightweightSystem(plain_engine, model, cfg, runtime)
    except Exception:
        pass
    return _LightweightSystem(engine, model, config, runtime)


def _parse_param_count(model_name: str) -> float:
    """Extract parameter count in billions from model name.

    Examples: 'qwen3.5:9b' -> 9.0, 'qwen3.5:0.8b' -> 0.8
    """
    m = _re.search(r":(\d+(?:\.\d+)?)b", model_name.lower())
    return float(m.group(1)) if m else 0.0


def _pick_recommended_model(
    model_ids: list[str],
    configured: str = "",
) -> dict[str, str]:
    """Pick the model a fresh UI session should start with.

    The server's configured model (``alp serve --model`` / ``[intelligence]
    default_model``) wins whenever the engine actually lists it: it is what
    the user chose, and ``/v1/models`` already lists it first (#1315).
    Otherwise pick the second-largest local *chat* model.

    Embedding-only models (nomic-embed-text, etc.) are excluded — they return
    HTTP 400 "does not support chat" when used as the generation model.
    """
    from alp.engine.cloud_models import is_cloud_model

    if configured and configured in model_ids and not is_embed_only_model(configured):
        return {"model": configured, "reason": "Configured default model"}
    local = [
        m for m in model_ids if not is_cloud_model(m) and not is_embed_only_model(m)
    ]
    if not local:
        # Fall back to any non-cloud model, still skipping embedders.
        local = [m for m in model_ids if not is_embed_only_model(m)]
    if not local:
        # Never recommend an embed-only model — chat would 400.
        return {
            "model": "",
            "reason": "No local chat model available",
        }
    sized = sorted(local, key=_parse_param_count, reverse=True)
    if len(sized) == 1:
        return {"model": sized[0], "reason": "Only local chat model available"}
    pick = sized[1]  # second-largest
    params = _parse_param_count(pick)
    return {
        "model": pick,
        "reason": f"Second-largest local model ({params}B parameters)",
    }


def build_tools_list() -> list[dict[str, Any]]:
    """Build unified tools list from ToolRegistry + ChannelRegistry."""
    import os

    from alp.core.credentials import TOOL_CREDENTIALS
    from alp.core.registry import ChannelRegistry, ToolRegistry

    _ensure_registries_populated()

    items: list[dict[str, Any]] = []

    from alp.tools._stubs import is_control_tool

    for name, tool_cls in ToolRegistry.items():
        if name in _BROWSER_SUB_TOOLS or is_control_tool(tool_cls):
            continue
        # `spec` is an instance @property on BaseTool subclasses, so
        # we have to instantiate the tool to read it. The earlier
        # implementation used getattr(tool_cls, 'spec') which returns
        # the property descriptor and crashed on spec.description,
        # silently dropping every real tool from the picker.
        try:
            tool_instance = tool_cls()
            spec = tool_instance.spec
        except Exception as exc:
            logger.debug("Could not instantiate tool %s: %s", name, exc)
            spec = None
        cred_keys = TOOL_CREDENTIALS.get(name, [])
        has_fallback = bool(spec and spec.metadata.get("fallback"))
        credentials_configured = (
            spec.metadata.get("credentials_configured") if spec else None
        )
        items.append(
            {
                "name": name,
                "description": spec.description if spec else "",
                "category": spec.category if spec else "",
                "source": "tool",
                "requires_credentials": len(cred_keys) > 0 and not has_fallback,
                "credential_keys": cred_keys,
                "configured": (
                    has_fallback
                    or (
                        bool(credentials_configured)
                        if credentials_configured is not None
                        else all(bool(os.environ.get(k)) for k in cred_keys)
                    )
                    if cred_keys
                    else True
                ),
            }
        )

    try:
        if any(ToolRegistry.contains(n) for n in _BROWSER_SUB_TOOLS):
            items.append(
                {
                    "name": "browser",
                    "description": (
                        "Web browser automation"
                        " (navigate, click, type, screenshot, extract)"
                    ),
                    "category": "browser",
                    "source": "tool",
                    "requires_credentials": False,
                    "credential_keys": [],
                    "configured": True,
                }
            )
    except Exception:
        pass

    try:
        for name, _cls in ChannelRegistry.items():
            cred_keys = TOOL_CREDENTIALS.get(name, [])
            items.append(
                {
                    "name": name,
                    "description": (
                        f"{name.replace('_', ' ').title()} messaging channel"
                    ),
                    "category": "communication",
                    "source": "channel",
                    "requires_credentials": len(cred_keys) > 0,
                    "credential_keys": cred_keys,
                    "configured": (
                        all(bool(os.environ.get(k)) for k in cred_keys)
                        if cred_keys
                        else True
                    ),
                }
            )
    except Exception:
        pass

    return items


# Per-agent sampler params forwarded to the engine when present in config.
# The OpenAI-compat engine passes **kwargs straight through to the upstream
# payload, so these reach local servers (vLLM / mlx_lm / etc.) that support
# them. Only forwarded when explicitly set, so default agents send nothing
# extra and engines that don't support a key never receive it. (#386)
_SAMPLER_PARAM_KEYS = (
    "top_p",
    "top_k",
    "min_p",
    "repetition_penalty",
    "frequency_penalty",
    "presence_penalty",
    "stop",
)


def _build_managed_system_prompt(system_prompt: str, app_config: Any) -> str:
    """Build the streaming managed-agent system prompt via SystemPromptBuilder.

    Routes the agent's own ``system_prompt`` through the same builder the
    CLI/ask path uses, so SOUL.md / MEMORY.md / USER.md persona files are
    injected for streaming chat too (#431). Returns the assembled prompt
    (caller decides whether to append a SYSTEM message); an agent with
    neither persona nor template yields an empty string, preserving the
    prior no-SYSTEM-message behavior.
    """
    from alp.prompt.builder import SystemPromptBuilder

    builder = SystemPromptBuilder(
        agent_template=system_prompt or "",
        memory_files_config=getattr(app_config, "memory_files", None),
        system_prompt_config=getattr(app_config, "system_prompt", None),
    )
    return builder.build()


def _sampler_kwargs(config: dict[str, Any]) -> dict[str, Any]:
    """Extract per-agent sampler params from a managed agent's config (#386)."""
    out: dict[str, Any] = {}
    for key in _SAMPLER_PARAM_KEYS:
        val = config.get(key)
        if val is not None:
            out[key] = val
    return out


def _replay_history_messages(
    history: list[dict[str, Any]],
    exclude_id: str,
) -> list[Any]:
    """Rebuild prior-turn LLM messages from stored managed-agent history.

    When a stored assistant turn recorded ``tool_calls``, replay them as an
    assistant tool-use message followed by the corresponding tool-result
    messages — so the model sees its own prior tool pattern instead of
    regressing to fabricated tool output on later turns. Without this, only
    the assistant's text is replayed and the tool-use signal is lost (#382).
    """
    from alp.core.types import Message, Role, ToolCall

    messages: list[Any] = []
    for m in reversed(history):
        if m.get("id") == exclude_id:
            continue
        direction = m.get("direction")
        if direction == "user_to_agent":
            messages.append(Message(role=Role.USER, content=m.get("content") or ""))
        elif direction == "agent_to_user":
            stored = m.get("tool_calls")
            if stored:
                calls = []
                results = []
                for i, tc in enumerate(stored):
                    call_id = f"hist-{m.get('id', '')}-{i}"
                    calls.append(
                        ToolCall(
                            id=call_id,
                            name=tc.get("tool", ""),
                            arguments=tc.get("arguments") or "",
                        )
                    )
                    results.append(
                        Message(
                            role=Role.TOOL,
                            content=str(tc.get("result", "")),
                            tool_call_id=call_id,
                            name=tc.get("tool", ""),
                        )
                    )
                messages.append(
                    Message(
                        role=Role.ASSISTANT,
                        content=m.get("content") or None,
                        tool_calls=calls,
                    )
                )
                messages.extend(results)
            else:
                messages.append(
                    Message(role=Role.ASSISTANT, content=m.get("content") or "")
                )
    return messages


def _merge_tool_call_fragments(
    accumulated: dict[int, dict[str, Any]],
    fragments: list[dict[str, Any]],
) -> None:
    """Merge incremental tool_call delta fragments into accumulated state.

    OpenAI-compatible APIs send tool_calls as incremental fragments keyed
    by ``index``. Each fragment may contain partial ``function.name`` and/or
    ``function.arguments`` strings that must be concatenated.
    """
    for frag in fragments:
        idx = frag.get("index", 0)
        if idx not in accumulated:
            accumulated[idx] = {
                "id": frag.get("id", ""),
                "type": "function",
                "function": {"name": "", "arguments": ""},
            }
        entry = accumulated[idx]
        if frag.get("id"):
            entry["id"] = frag["id"]
        fn = frag.get("function", {})
        if fn.get("name"):
            entry["function"]["name"] += fn["name"]
        if fn.get("arguments"):
            entry["function"]["arguments"] += fn["arguments"]


def _sse_chunk(chunk_id: str, model: str, content: str) -> str:
    """Build a single SSE content chunk."""
    import json as _json

    data = {
        "id": chunk_id,
        "object": "chat.completion.chunk",
        "model": model,
        "choices": [
            {
                "index": 0,
                "delta": {"content": content},
                "finish_reason": None,
            }
        ],
    }
    return f"data: {_json.dumps(data)}\n\n"


def _tool_progress_label(tool_name: str, args: str) -> str:
    """Human-readable label for a tool call in progress."""
    labels = {
        "knowledge_search": "Searching your knowledge base",
        "knowledge_sql": "Querying data with SQL",
        "scan_chunks": "Scanning documents for semantic matches",
        "think": "Planning next step",
    }
    label = labels.get(tool_name, f"Using {tool_name}")
    if args and tool_name != "think":
        # Try to extract the query/question from args JSON
        try:
            import json as _json

            parsed = _json.loads(args)
            q = parsed.get("query") or parsed.get("question") or ""
            if q:
                label += f' — "{q[:50]}"'
        except Exception:
            pass
    return label


_APPROVAL_EVENTS = frozenset({"approval_required", "approval_decision"})


def _preview_tool_args(raw: str) -> str:
    """The redacted preview of a tool call's JSON arguments, for the stream."""
    import json

    from alp.security.approvals import preview_arguments

    try:
        parsed = json.loads(raw) if raw else {}
    except (TypeError, ValueError):
        parsed = {"input": raw}
    if not isinstance(parsed, dict):
        parsed = {"input": parsed}
    return json.dumps(preview_arguments(parsed), default=str)


async def _stream_managed_agent(
    *,
    manager: AgentManager,
    agent_record: dict[str, Any],
    user_content: str,
    message_id: str,
    engine: Any,
    bus: Any,
    app_state: Any = None,
    on_complete: Callable[[], None] | None = None,
    keep_alive: Callable[[], AbstractContextManager[None]] = nullcontext,
    run: RunContext | None = None,
) -> StreamingResponse:
    """Run a managed agent with real LLM token streaming via SSE.

    Uses ``engine.stream_full()`` to yield tokens as they arrive from the
    LLM. Supports multi-turn tool-calling: when the model emits tool_calls,
    they are executed and the results fed back for the next turn. When
    ``on_complete`` is provided, it runs after either streaming branch has
    finished its response-local cleanup. ``keep_alive`` is held for as long as
    the branch works, which may be longer than the client stays.

    Tool calls run on worker threads inside *run* (the request's run, see
    :func:`alp.server.runs.request_run`). A guarded call made by an operator
    run streams an ``approval_required`` event and waits for the decision;
    without an approver it returns ``approval_required`` to the model.
    """
    import json
    import uuid

    from starlette.background import BackgroundTask

    from alp.core.types import Message, Role

    agent_id = agent_record["id"]
    if run is None:
        run = RunContext(agent_id=agent_id)
    else:
        run.agent_id = run.agent_id or agent_id

    completion_lock = threading.Lock()
    completion_called = False

    def _complete_stream() -> None:
        nonlocal completion_called
        with completion_lock:
            if completion_called or on_complete is None:
                return
            completion_called = True
        try:
            on_complete()
        except Exception:
            logger.warning("Managed agent stream cleanup failed", exc_info=True)

    config = agent_record.get("config", {})
    # Resolve the model: prefer the agent's own config, then the server's
    # resolved model (app.state.model — what the engine was booted with).
    # Engines take the model per call and do not record a default, so an
    # unresolved model would reach the engine as "" (Ollama 400s on that).
    model = config.get("model") or getattr(app_state, "model", None) or ""
    system_prompt = config.get("system_prompt")
    temperature = config.get("temperature", 0.7)
    max_tokens = config.get("max_tokens", 1024)
    max_turns = config.get("max_turns", 10)

    # Build conversation messages from history + current input
    llm_messages: list[Message] = []

    # Wire the SystemPromptBuilder to inject SOUL.md / MEMORY.md / USER.md
    # persona files (parity with the CLI/ask path) — see #431.
    app_config = getattr(app_state, "config", None)
    if app_config is None:
        from alp.core.config import load_config

        app_config = load_config()

    final_system_prompt = _build_managed_system_prompt(system_prompt or "", app_config)

    if final_system_prompt and final_system_prompt.strip():
        llm_messages.append(
            Message(role=Role.SYSTEM, content=final_system_prompt.strip())
        )

    # Resolve one live toolkit for every managed-agent path.  The same
    # instances are advertised to the model and used for execution below.
    agent_type = agent_record.get("agent_type", "")
    mcp_tools: list[Any] = []
    if (
        app_state is not None
        and config.get("mcp_tools", True) is not False
        and agent_supports_tools(agent_type)
    ):
        try:
            import asyncio

            from alp.server.mcp_routes import get_mcp_runtime

            mcp_runtime = get_mcp_runtime(app_state)
            if mcp_runtime is not None:
                # Connecting may spawn a process or wait on the network.
                mcp_tools = await asyncio.to_thread(
                    mcp_runtime.agent_tools, agent_record
                )
        except Exception as exc:
            logger.warning(
                "Failed to get MCP tools for managed agent: %s",
                exc,
                exc_info=True,
            )

    # The connectors this agent is granted (Gmail, Reminders, Notion, ...).
    connector_tools: list[Any] = []
    if config.get("connector_tools", True) is not False and agent_supports_tools(
        agent_type
    ):
        try:
            import asyncio

            from alp.connectors.agent_tools import agent_connector_tools

            # Listing may read local stores or contact Google once (cached).
            connector_tools = await asyncio.to_thread(
                agent_connector_tools,
                agent_record,
                manager,
                knowledge_db_path=getattr(app_state, "knowledge_db_path", None),
            )
        except Exception as exc:
            logger.warning(
                "Failed to get connector tools for managed agent: %s",
                exc,
                exc_info=True,
            )

    memory_backend = _get_or_create_memory_backend(app_state, app_config)
    channel_backend = getattr(app_state, "channel_backend", None) or getattr(
        app_state, "channel_bridge", None
    )
    assigned_skills: list[Any] = []
    if agent_supports_tools(agent_type):
        from alp.agents.skill_access import load_assigned_skills, skill_packages_for

        try:
            assigned_skills = load_assigned_skills(
                manager, agent_id, skill_packages_for(app_state, app_config)
            )
        except Exception as exc:
            logger.warning("Could not load the agent's skills: %s", exc)
    resolved_toolkit = resolve_agent_tools(
        agent_record,
        engine=engine,
        model=model,
        memory_backend=memory_backend,
        channel_backend=channel_backend,
        mcp_tools=mcp_tools,
        connector_tools=connector_tools,
        knowledge_db_path=getattr(app_state, "knowledge_db_path", None),
        app_config=app_config,
        skills=assigned_skills,
        bus=getattr(app_state, "bus", None),
        capability_policy=getattr(app_state, "capability_policy", None),
        rate_limiter=getattr(app_state, "rate_limiter", None),
    )

    # Load prior conversation context (DESC order, reverse for chronological).
    # Replaying recorded tool_calls (assistant tool-use + tool results) keeps
    # multi-turn tool behaviour from regressing to fabricated output (#382).
    history = manager.list_messages(agent_id, limit=50)
    llm_messages.extend(_replay_history_messages(history, message_id))

    # Append the current user message
    llm_messages.append(Message(role=Role.USER, content=user_content))

    # Mark the user message as delivered
    manager.mark_message_delivered(message_id)

    chunk_id = f"chatcmpl-{uuid.uuid4().hex[:12]}"

    # For deep_research agents: run the full agent loop, not raw streaming
    if agent_type == "deep_research":
        dr_tools = resolved_toolkit.instances
        if dr_tools:
            worker_owns_tick = threading.Event()

            def _complete_research_response() -> None:
                # A disconnected/timed-out response cannot release a tick
                # while its synchronous research worker is still executing.
                if not worker_owns_tick.is_set():
                    try:
                        resolved_toolkit.close()
                    finally:
                        _complete_stream()

            async def generate_deep_research():
                """Run DeepResearchAgent in thread, stream progress + result."""
                import asyncio
                import queue
                import time as _dr_time

                from alp.agents.deep_research import DeepResearchAgent

                progress_q: queue.Queue = queue.Queue()
                dr_tool_calls: list[dict[str, Any]] = []

                # Log query start
                _dr_start = _dr_time.time()
                try:
                    manager.add_learning_log(
                        agent_id,
                        "query_start",
                        f"Query: {user_content[:100]}",
                        {"full_query": user_content},
                    )
                except Exception as _log_exc:
                    logger.warning(
                        "Failed to log query_start: %s",
                        _log_exc,
                    )

                # Patch the agent's tool executor to emit progress
                dr_agent = DeepResearchAgent(
                    engine=engine,
                    model=model,
                    tools=dr_tools,
                    bus=getattr(app_state, "bus", None),
                    capability_policy=getattr(app_state, "capability_policy", None),
                    rate_limiter=getattr(app_state, "rate_limiter", None),
                    agent_id=agent_id,
                    max_turns=int(config.get("max_turns", 8)),
                    temperature=float(config.get("temperature", 0.3)),
                )

                # Wrap the executor to capture tool calls
                original_execute = dr_agent._executor.execute

                def _tracked_execute(tc):
                    tool_name = tc.name
                    full_args = tc.arguments or ""
                    args_str = full_args[:80]
                    # Log tool call start
                    try:
                        manager.add_learning_log(
                            agent_id,
                            "tool_call",
                            f"Calling {tool_name}: {args_str}",
                            {"tool": tool_name, "arguments": full_args},
                        )
                    except Exception as _tc_exc:
                        logger.warning("Log tool_call failed: %s", _tc_exc)

                    progress_q.put(
                        {
                            "type": "tool_start",
                            "tool": tool_name,
                            "args": args_str,
                            "full_args": full_args,
                        }
                    )
                    _tool_start = _dr_time.monotonic()
                    result = original_execute(tc)
                    _tool_latency_ms = (_dr_time.monotonic() - _tool_start) * 1000

                    # Log tool result
                    try:
                        _ok = "succeeded" if result.success else "failed"
                        _clen = len(result.content) if result.content else 0
                        manager.add_learning_log(
                            agent_id,
                            "tool_result",
                            f"{tool_name} {_ok} ({_clen} chars)",
                            {
                                "tool": tool_name,
                                "success": result.success,
                                "output_length": _clen,
                            },
                        )
                    except Exception as _tr_exc:
                        logger.warning("Log tool_result failed: %s", _tr_exc)

                    call = {
                        "tool": tool_name,
                        "arguments": full_args,
                        "result": result.content or "",
                        "success": bool(result.success),
                        "latency": _tool_latency_ms,
                    }
                    dr_tool_calls.append(call)
                    progress_q.put({"type": "tool_end", **call})
                    return result

                dr_agent._executor.execute = _tracked_execute

                def _run_agent():
                    agent_metadata = {}
                    try:
                        result = dr_agent.run(user_content)
                        content = result.content or "No results found."
                        agent_metadata = result.metadata or {}
                    except Exception as exc:
                        content = f"Error: {exc}"
                    finally:
                        resolved_toolkit.close()

                    elapsed = _dr_time.time() - _dr_start

                    # Saved here and not by the stream: the run goes on when
                    # the client leaves, and its answer must not get lost.
                    try:
                        manager.store_agent_response(
                            agent_id, content, tool_calls=dr_tool_calls or None
                        )
                    except Exception as _store_exc:
                        logger.error(
                            "Failed to store agent response: %s",
                            _store_exc,
                            exc_info=True,
                        )

                    # Log BEFORE queue put (put triggers SSE end)
                    try:
                        is_err = content.startswith("Error:")
                        manager.add_learning_log(
                            agent_id,
                            "query_error" if is_err else "query_complete",
                            f"{'Error' if is_err else 'Response'}: "
                            f"{len(content)} chars in {elapsed:.1f}s",
                            {
                                "response_length": len(content),
                                "elapsed_seconds": round(elapsed, 2),
                            },
                        )
                    except Exception as _qc_exc:
                        logger.warning(
                            "Log failed: %s",
                            _qc_exc,
                        )

                    progress_q.put(
                        {
                            "type": "error" if content.startswith("Error:") else "done",
                            "content": content,
                            "metadata": agent_metadata,
                            "elapsed": elapsed,
                        }
                    )

                def _forward_run_event(name: str, data: dict[str, Any]) -> None:
                    if name in _APPROVAL_EVENTS:
                        progress_q.put(
                            {"type": "run_event", "name": name, "data": data}
                        )

                def _run_with_tick_cleanup():
                    run.add_sink(_forward_run_event)
                    try:
                        with keep_alive(), use_run(run):
                            _run_agent()
                    finally:
                        run.remove_sink(_forward_run_event)
                        _complete_stream()

                worker_owns_tick.set()
                try:
                    _start_managed_worker(
                        app_state,
                        _run_with_tick_cleanup,
                        name=f"managed-agent-deep-research-{agent_id}",
                    )
                except Exception as exc:
                    worker_owns_tick.clear()
                    _complete_research_response()
                    progress_q.put(
                        {
                            "type": "error",
                            "content": f"Error: {exc}",
                            "metadata": {},
                            "elapsed": _dr_time.time() - _dr_start,
                        }
                    )

                # Stream progress events and final content
                while True:
                    try:
                        event = await asyncio.to_thread(
                            progress_q.get, timeout=_RESEARCH_SILENCE_TIMEOUT
                        )
                    except queue.Empty:
                        run.cancel("timeout")
                        yield _sse_chunk(chunk_id, model, "Agent timed out.")
                        break

                    if event["type"] == "tool_start":
                        tool = event["tool"]
                        args = event.get("args", "")
                        full_args = event.get("full_args", "")
                        # Structured event so the UI can render a tool_call
                        # message card (same shape as the non-DR path).
                        _start_payload = json.dumps(
                            {"tool": tool, "arguments": _preview_tool_args(full_args)}
                        )
                        yield f"event: tool_call_start\ndata: {_start_payload}\n\n"
                        # Keep the human-readable progress label for the
                        # thinking-bubble fallback.
                        label = _tool_progress_label(tool, args)
                        progress_data = {
                            "id": chunk_id,
                            "object": "chat.completion.chunk",
                            "model": model,
                            "choices": [
                                {
                                    "index": 0,
                                    "delta": {},
                                    "finish_reason": None,
                                    "tool_progress": label,
                                }
                            ],
                        }
                        yield f"data: {json.dumps(progress_data)}\n\n"

                    elif event["type"] == "tool_end":
                        _end_payload = json.dumps(
                            {
                                key: event[key]
                                for key in ("tool", "success", "latency", "result")
                            }
                        )
                        yield f"event: tool_call_end\ndata: {_end_payload}\n\n"

                    elif event["type"] == "run_event":
                        yield sse_event(event["name"], event["data"])

                    elif event["type"] in ("done", "error"):
                        content = event["content"]
                        meta = event.get("metadata", {})
                        elapsed_s = event.get("elapsed", 0)

                        # Stream content word-by-word
                        words = content.split(" ")
                        for i, word in enumerate(words):
                            token = word if i == 0 else " " + word
                            yield _sse_chunk(chunk_id, model, token)

                        # Build usage + telemetry
                        prompt_tok = meta.get("prompt_tokens", 0)
                        comp_tok = meta.get("completion_tokens", 0)
                        total_tok = meta.get("total_tokens", 0)
                        word_count = len(words)
                        speed = round(word_count / elapsed_s) if elapsed_s > 0 else 0

                        # Final chunk with usage + telemetry
                        finish_data = {
                            "id": chunk_id,
                            "object": "chat.completion.chunk",
                            "model": model,
                            "choices": [
                                {
                                    "index": 0,
                                    "delta": {},
                                    "finish_reason": "stop",
                                }
                            ],
                            "usage": {
                                "prompt_tokens": prompt_tok,
                                "completion_tokens": comp_tok,
                                "total_tokens": total_tok or (prompt_tok + comp_tok),
                            },
                            "telemetry": {
                                "engine": "ollama",
                                "model_id": model,
                                "total_ms": round(elapsed_s * 1000),
                                "tokens_per_sec": speed,
                                "tool_calls": len(meta.get("sources", [])),
                            },
                        }
                        yield f"data: {json.dumps(finish_data)}\n\n"
                        yield "data: [DONE]\n\n"
                        break

            async def guarded_deep_research():
                finished = False
                try:
                    async for chunk in generate_deep_research():
                        yield chunk
                    finished = True
                finally:
                    if not finished:
                        # The client went away: stop new tool calls and close
                        # any approval the research run is waiting on.
                        run.cancel("disconnected")
                    _complete_research_response()

            return StreamingResponse(
                guarded_deep_research(),
                media_type="text/event-stream",
                headers={
                    "Cache-Control": "no-cache",
                    "Connection": "keep-alive",
                },
                background=BackgroundTask(_complete_research_response),
            )

    # The canonical resolver exposes the same live instances as OpenAI specs
    # for engines that run the generic streaming loop.
    stream_kwargs: dict[str, Any] = {}
    if resolved_toolkit.openai_specs:
        stream_kwargs["tools"] = resolved_toolkit.openai_specs

    from alp.tools._stubs import ToolExecutor

    resolved_by_name = resolved_toolkit.by_name
    # This is the live SSE chat path for managed agents (what Tailscale/remote
    # exposure hits), so the executor carries the capability policy, rate
    # limiter and agent id: tool calls made here are RBAC-gated and limited.
    stream_tool_executor = ToolExecutor(
        tools=resolved_toolkit.instances,
        bus=bus,
        capability_policy=getattr(app_state, "capability_policy", None),
        rate_limiter=getattr(app_state, "rate_limiter", None),
        agent_id=agent_id,
    )
    # The executor is request-local, but the conversation is not: seed taint
    # from replayed history so data returned by a tool in an earlier request
    # remains protected in this turn.
    stream_tool_executor.begin_session(
        [message.text for message in llm_messages if message.text], run=run
    )

    # Forward any per-agent sampler params (repetition_penalty, top_p, …) so
    # locally-hosted models can be tuned per agent (#386).
    stream_kwargs.update(_sampler_kwargs(config))

    # Shared state between the generator and the BackgroundTask that
    # runs after the SSE response completes (or the client disconnects
    # mid-stream). Starlette guarantees the BackgroundTask runs in both
    # cases, so we use it as the single, reliable persistence point.
    persist_state: dict[str, Any] = {
        "content": "",
        "tool_calls": [],
        "persisted": False,
    }

    def _persist_final() -> None:
        if persist_state["persisted"]:
            return
        persist_state["persisted"] = True
        if persist_state["content"]:
            try:
                manager.store_agent_response(
                    agent_id,
                    persist_state["content"],
                    tool_calls=persist_state["tool_calls"] or None,
                )
            except Exception as store_exc:
                logger.error(
                    "Failed to store agent response: %s",
                    store_exc,
                    exc_info=True,
                )
        try:
            content = persist_state["content"] or ""
            manager.add_learning_log(
                agent_id,
                "query_complete",
                f"Response: {len(content)} chars, "
                f"{len(persist_state['tool_calls'])} tool calls",
                {
                    "response_length": len(content),
                    "tool_calls": len(persist_state["tool_calls"]),
                },
            )
        except Exception as _qc_exc:
            logger.warning("Log query_complete failed: %s", _qc_exc)

    def _finalize_stream() -> None:
        try:
            _persist_final()
        finally:
            try:
                resolved_toolkit.close()
            finally:
                _complete_stream()

    async def generate():
        """Async generator yielding SSE-formatted chunks with real token streaming."""

        collected_content = ""
        collected_tool_calls: list[dict[str, Any]] = []
        messages_for_llm = list(llm_messages)
        turns = 0

        import time as _lgtime

        _query_start_ts = _lgtime.time()
        try:
            manager.add_learning_log(
                agent_id,
                "query_start",
                f"Query: {user_content[:100]}",
                {"full_query": user_content},
            )
        except Exception as _qs_exc:
            logger.warning("Log query_start failed: %s", _qs_exc)

        while turns < max_turns:
            if run.cancelled:
                notice = cancelled_message(run)
                if collected_content:
                    notice = f"\n\n{notice}"
                persist_state["content"] = collected_content + notice
                yield _sse_chunk(chunk_id, model, notice)
                break
            turns += 1
            turn_content = ""
            tool_call_fragments: dict[int, dict[str, Any]] = {}
            current_finish_reason = None

            try:
                async for chunk in engine.stream_full(
                    messages_for_llm,
                    model=model,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    **stream_kwargs,
                ):
                    # Stream content tokens immediately to the client
                    if chunk.content:
                        turn_content += chunk.content
                        # Mirror partial content so a disconnect during
                        # generation still saves what we've produced.
                        persist_state["content"] = collected_content + turn_content
                        chunk_data = {
                            "id": chunk_id,
                            "object": "chat.completion.chunk",
                            "model": model,
                            "choices": [
                                {
                                    "index": 0,
                                    "delta": {"content": chunk.content},
                                    "finish_reason": None,
                                }
                            ],
                        }
                        yield f"data: {json.dumps(chunk_data)}\n\n"

                    # Accumulate tool_call fragments
                    if chunk.tool_calls:
                        _merge_tool_call_fragments(
                            tool_call_fragments,
                            chunk.tool_calls,
                        )

                    if chunk.finish_reason:
                        current_finish_reason = chunk.finish_reason

            except Exception as exc:
                logger.error("Managed agent stream error: %s", exc, exc_info=True)
                notice = f"Error: {exc}"
                if persist_state["content"]:
                    # Saved with the error, so that a cut-off answer does not
                    # look complete later.
                    notice = f"\n\n{notice}"
                    persist_state["content"] += notice
                error_data = {
                    "id": chunk_id,
                    "object": "chat.completion.chunk",
                    "model": model,
                    "choices": [
                        {
                            "index": 0,
                            "delta": {"content": notice},
                            "finish_reason": "stop",
                        }
                    ],
                }
                yield f"data: {json.dumps(error_data)}\n\n"
                yield "data: [DONE]\n\n"
                return

            # Handle tool calls: execute tools and loop for next turn
            if tool_call_fragments and current_finish_reason == "tool_calls":
                # Build the assistant message with tool_calls
                sorted_tcs = [
                    tool_call_fragments[i] for i in sorted(tool_call_fragments.keys())
                ]

                # Add assistant message with tool_calls to conversation
                from alp.core.types import ToolCall as MsgToolCall

                assistant_msg = Message(
                    role=Role.ASSISTANT,
                    content=turn_content or None,
                    tool_calls=[
                        MsgToolCall(
                            id=tc["id"],
                            name=tc["function"]["name"],
                            arguments=tc["function"]["arguments"],
                        )
                        for tc in sorted_tcs
                    ],
                )
                messages_for_llm.append(assistant_msg)

                # Execute each tool call and append results. Emit
                # tool_call_start/tool_call_end around each call so the UI
                # can render them live (the same events as the main chat;
                # call_id pairs a call's start and end).
                import time as _time

                for tc in sorted_tcs:
                    tool_name = tc["function"]["name"]
                    tool_args = tc["function"]["arguments"]
                    tool_result_content = f"Tool '{tool_name}' not available"
                    tool_succeeded = False

                    _start_payload = json.dumps(
                        {
                            "tool": tool_name,
                            "call_id": tc.get("id", ""),
                            "arguments": _preview_tool_args(tool_args),
                        }
                    )
                    yield f"event: tool_call_start\ndata: {_start_payload}\n\n"
                    try:
                        manager.add_learning_log(
                            agent_id,
                            "tool_call",
                            f"Calling {tool_name}: {tool_args[:80]}",
                            {"tool": tool_name, "arguments": tool_args or ""},
                        )
                    except Exception as _tc_exc:
                        logger.warning("Log tool_call failed: %s", _tc_exc)
                    tool_start_ms = _time.monotonic() * 1000

                    try:
                        if tool_name in resolved_by_name:
                            call = MsgToolCall(
                                id=tc["id"], name=tool_name, arguments=tool_args
                            )
                            result = None
                            events = RunEventStream(run, _APPROVAL_EVENTS)
                            async for item in events.run(
                                lambda call=call: stream_tool_executor.execute(
                                    call, run=run
                                )
                            ):
                                if not isinstance(item, StreamDone):
                                    yield item
                                elif item.error is not None:
                                    raise item.error
                                else:
                                    result = item.value
                            tool_result_content = result.content
                            tool_succeeded = bool(result.success)
                        else:
                            logger.warning(
                                "Tool '%s' was not included in the resolved toolkit",
                                tool_name,
                            )
                    except Exception as tool_exc:
                        logger.error(
                            "Tool execution error for %s: %s",
                            tool_name,
                            tool_exc,
                            exc_info=True,
                        )
                        tool_result_content = f"Error executing {tool_name}: {tool_exc}"

                    tool_latency_ms = (_time.monotonic() * 1000) - tool_start_ms
                    collected_tool_calls.append(
                        {
                            "tool": tool_name,
                            "arguments": tool_args,
                            "result": tool_result_content,
                            "success": tool_succeeded,
                            "latency": tool_latency_ms,
                        }
                    )
                    # Update the shared persist state so mid-stream
                    # disconnects still capture already-executed tools.
                    persist_state["tool_calls"] = list(collected_tool_calls)
                    try:
                        _ok = "succeeded" if tool_succeeded else "failed"
                        _clen = len(tool_result_content) if tool_result_content else 0
                        manager.add_learning_log(
                            agent_id,
                            "tool_result",
                            f"{tool_name} {_ok} ({_clen} chars)",
                            {
                                "tool": tool_name,
                                "success": tool_succeeded,
                                "output_length": _clen,
                            },
                        )
                    except Exception as _tr_exc:
                        logger.warning("Log tool_result failed: %s", _tr_exc)
                    _end_payload = json.dumps(
                        {
                            "tool": tool_name,
                            "call_id": tc.get("id", ""),
                            "success": tool_succeeded,
                            "latency": tool_latency_ms,
                            "result": tool_result_content,
                        }
                    )
                    yield f"event: tool_call_end\ndata: {_end_payload}\n\n"

                    # Add tool result message to conversation
                    messages_for_llm.append(
                        Message(
                            role=Role.TOOL,
                            content=tool_result_content,
                            tool_call_id=tc["id"],
                            name=tool_name,
                        )
                    )

                # Continue to next turn (loop back to stream_full)
                collected_content += turn_content
                # Mirror to shared state so BackgroundTask can persist
                # even if the client disconnects mid-stream.
                persist_state["content"] = collected_content
                persist_state["tool_calls"] = list(collected_tool_calls)
                continue

            # No tool calls — this is the final response
            collected_content += turn_content
            persist_state["content"] = collected_content
            persist_state["tool_calls"] = list(collected_tool_calls)
            break

        # Final chunk with finish_reason
        final_data = {
            "id": chunk_id,
            "object": "chat.completion.chunk",
            "model": model,
            "choices": [
                {
                    "index": 0,
                    "delta": {},
                    "finish_reason": "stop",
                }
            ],
        }
        yield f"data: {json.dumps(final_data)}\n\n"
        yield "data: [DONE]\n\n"

    async def guarded_generate():
        try:
            with keep_alive():
                async for chunk in generate():
                    yield chunk
        except Exception:
            # The background task below runs after a disconnect, but not when
            # the stream itself fails.
            await run_in_threadpool(_finalize_stream)
            raise

    return StreamingResponse(
        guarded_generate(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "Connection": "keep-alive"},
        background=BackgroundTask(_finalize_stream),
    )


def create_agent_manager_router(
    manager: AgentManager,
) -> tuple[APIRouter, APIRouter, APIRouter, APIRouter, APIRouter]:
    """Create FastAPI routers with agent management endpoints.

    Returns a 5-tuple:
    ``(agents_router, templates_router, global_router, tools_router, sendblue_router)``.
    """
    agents_router = APIRouter(prefix="/v1/managed-agents", tags=["managed-agents"])
    templates_router = APIRouter(prefix="/v1/templates", tags=["templates"])

    # ── Agent lifecycle ──────────────────────────────────────

    @agents_router.get("")
    async def list_agents():
        return {"agents": manager.list_agents()}

    @agents_router.post("")
    def create_agent(req: CreateAgentRequest, request: Request):
        from alp.agents.service import AgentServiceError, GrantRequest

        require_change(request, dry_run=req.dry_run)
        service = agent_service(request.app.state, manager)
        try:
            plan = service.plan_create(
                name=req.name,
                agent_type=req.agent_type,
                config=req.config,
                template_id=req.template_id,
                grants=GrantRequest.from_json(req.grants),
            )
            if req.dry_run:
                return {"plan": plan.to_json()}
            agent = service.apply(plan, actor=request_actor(request))
        except AgentServiceError as exc:
            raise _service_error(exc) from None
        return {**agent, "plan": plan.to_json()}

    @agents_router.get("/access/ungranted")
    def ungranted_agents():
        """Live agents with no MCP, connector or skill grant (to re-grant)."""
        return {"agents": manager.agents_without_grants()}

    @agents_router.get("/{agent_id}")
    async def get_agent(agent_id: str):
        agent = manager.get_agent(agent_id)
        if not agent:
            raise HTTPException(status_code=404, detail="Agent not found")
        return agent

    @agents_router.get("/{agent_id}/access")
    def get_access(agent_id: str, request: Request):
        """The agent's grants, revision history and skill readiness."""
        from alp.agents.service import AgentServiceError
        from alp.agents.skill_access import describe_skills

        service = agent_service(request.app.state, manager)
        try:
            described = service.describe(agent_id)
        except AgentServiceError as exc:
            raise _service_error(exc) from None
        described["skills"] = describe_skills(
            manager,
            described["agent"],
            packages=getattr(request.app.state, "skill_packages", None),
            app_state=request.app.state,
        )
        return described

    @agents_router.patch("/{agent_id}")
    def update_agent(agent_id: str, req: UpdateAgentRequest, request: Request):
        from alp.agents.service import AgentServiceError, GrantRequest

        require_change(request, dry_run=req.dry_run)
        service = agent_service(request.app.state, manager)
        try:
            plan = service.plan_update(
                agent_id,
                expected_revision=req.expected_revision,
                name=req.name,
                agent_type=req.agent_type,
                config=req.config,
                grants=GrantRequest.from_json(req.grants),
            )
            if req.dry_run:
                return {"plan": plan.to_json()}
            agent = (
                service.get(agent_id)
                if plan.is_empty()
                else service.apply(plan, actor=request_actor(request))
            )
        except AgentServiceError as exc:
            raise _service_error(exc) from None
        return {**agent, "plan": plan.to_json()}

    @agents_router.post("/{agent_id}/grants")
    def change_grants(agent_id: str, req: GrantsRequest, request: Request):
        """Grant, update or revoke skills, MCP servers and connectors at once."""
        from alp.agents.service import AgentServiceError, GrantRequest

        require_change(request, dry_run=req.dry_run)
        service = agent_service(request.app.state, manager)
        try:
            plan = service.plan_update(
                agent_id,
                expected_revision=req.expected_revision,
                grants=GrantRequest.from_json(req.grants),
            )
            if req.dry_run:
                return {"plan": plan.to_json()}
            agent = service.apply(plan, actor=request_actor(request))
        except AgentServiceError as exc:
            raise _service_error(exc) from None
        return {
            "agent": agent,
            "grants": manager.grants(agent_id).to_json(),
            "plan": plan.to_json(),
        }

    @agents_router.delete("/{agent_id}")
    def delete_agent(
        agent_id: str,
        request: Request,
        expected_revision: int | None = None,
        dry_run: bool = False,
    ):
        from alp.agents.service import AgentServiceError

        require_change(request, dry_run=dry_run)
        service = agent_service(request.app.state, manager)
        try:
            plan = service.plan_archive(agent_id, expected_revision=expected_revision)
            if dry_run:
                return {"plan": plan.to_json()}
            service.apply(plan, actor=request_actor(request))
        except AgentServiceError as exc:
            raise _service_error(exc) from None
        return {"status": "archived", "plan": plan.to_json()}

    def _store_call(call: Any, agent_id: str) -> Any:
        from alp.agents.grants import AgentStoreError
        from alp.agents.service import AgentServiceError

        if not manager.get_agent(agent_id):
            raise HTTPException(status_code=404, detail="Agent not found")
        try:
            return call(agent_id)
        except AgentStoreError as exc:
            raise _service_error(AgentServiceError.from_store(exc)) from None

    # While a tick runs, both answer ``running``: a pause then waits for the end
    # of the tick (``pause_pending``), and a resume takes such a pause back.
    @agents_router.post("/{agent_id}/pause")
    async def pause_agent(agent_id: str):
        agent = _store_call(manager.pause_agent, agent_id)
        return {"status": agent["status"], "pause_pending": agent["pause_pending"]}

    @agents_router.post("/{agent_id}/resume")
    async def resume_agent(agent_id: str):
        agent = _store_call(manager.resume_agent, agent_id)
        return {"status": agent["status"], "pause_pending": agent["pause_pending"]}

    @agents_router.post("/{agent_id}/run")
    async def run_agent(agent_id: str, request: Request):
        agent = manager.get_agent(agent_id)
        if not agent:
            raise HTTPException(status_code=404, detail="Agent not found")
        if agent["status"] == "archived":
            raise HTTPException(status_code=400, detail="Agent is archived")

        # Auto-recover from error/needs_attention state
        if agent["status"] in ("error", "needs_attention"):
            manager.update_agent(agent_id, status="idle")

        # Acquire tick BEFORE spawning thread — prevents race
        try:
            tick_token = _store_call(manager.start_tick, agent_id)
        except ValueError:
            raise HTTPException(status_code=409, detail="Agent is already running")

        # Re-use the server's engine + model so we don't pick a
        # random model from Ollama's list.
        app_state = request.app.state
        server_engine = getattr(app_state, "engine", None)
        server_model = getattr(app_state, "model", "")
        server_config = getattr(app_state, "config", None)
        server_bus = _get_runtime_event_bus(app_state)

        def _run_tick():
            try:
                from alp.agents.executor import AgentExecutor

                _ts = getattr(app_state, "trace_store", None)
                executor = AgentExecutor(
                    manager=manager,
                    event_bus=server_bus,
                    trace_store=_ts,
                )
                system = _make_lightweight_system(
                    server_engine,
                    server_model,
                    server_config,
                    app_state,
                )
                executor.set_system(system)
                # The route handler above already called start_tick() to
                # serialize concurrent POSTs; hand over its token, otherwise
                # the executor bails on its own guard and the tick never runs.
                executor.execute_tick(agent_id, tick_token=tick_token)
            except Exception as exc:
                logger.error(
                    "Run-tick failed for agent %s: %s",
                    agent_id,
                    exc,
                    exc_info=True,
                )
                try:
                    manager.end_tick(agent_id, tick_token)
                except Exception:
                    pass
                manager.update_agent(agent_id, status="error")
                manager.update_summary_memory(
                    agent_id,
                    f"ERROR: {exc}",
                )

        try:
            _start_managed_worker(
                app_state,
                _run_tick,
                name=f"managed-agent-run-{agent_id}",
            )
        except RuntimeError as exc:
            try:
                manager.end_tick(agent_id, tick_token)
            except Exception:
                pass
            raise HTTPException(status_code=503, detail=str(exc))
        return {"status": "running", "agent_id": agent_id}

    # ── Recover ──────────────────────────────────────────────

    @agents_router.post("/{agent_id}/recover")
    def recover_agent(agent_id: str):
        checkpoint = _store_call(manager.recover_agent, agent_id)
        return {"recovered": True, "checkpoint": checkpoint}

    # ── Tasks ────────────────────────────────────────────────

    def agent_task(agent_id: str, task_id: str) -> dict[str, Any]:
        """The task, or a 404 when this agent has no such task."""
        task = manager._get_task(task_id)
        if not task or task["agent_id"] != agent_id:
            raise HTTPException(status_code=404, detail="Task not found")
        return task

    @agents_router.get("/{agent_id}/tasks")
    async def list_tasks(agent_id: str, status: str | None = None):
        return {"tasks": manager.list_tasks(agent_id, status=status)}

    @agents_router.post("/{agent_id}/tasks")
    async def create_task(agent_id: str, req: CreateTaskRequest):
        if not manager.get_agent(agent_id):
            raise HTTPException(status_code=404, detail="Agent not found")
        return manager.create_task(agent_id, description=req.description)

    @agents_router.get("/{agent_id}/tasks/{task_id}")
    async def get_task(agent_id: str, task_id: str):
        return agent_task(agent_id, task_id)

    @agents_router.patch("/{agent_id}/tasks/{task_id}")
    async def update_task(agent_id: str, task_id: str, req: UpdateTaskRequest):
        agent_task(agent_id, task_id)
        kwargs: dict[str, Any] = {}
        if req.description is not None:
            kwargs["description"] = req.description
        if req.status is not None:
            kwargs["status"] = req.status
        if req.progress is not None:
            kwargs["progress"] = req.progress
        if req.findings is not None:
            kwargs["findings"] = req.findings
        return manager.update_task(task_id, **kwargs)

    @agents_router.delete("/{agent_id}/tasks/{task_id}")
    async def delete_task(agent_id: str, task_id: str):
        agent_task(agent_id, task_id)
        manager.delete_task(task_id)
        return {"status": "deleted"}

    # ── Channel bindings ─────────────────────────────────────

    @agents_router.get("/{agent_id}/channels")
    async def list_channels(agent_id: str):
        bindings = manager.list_channel_bindings(agent_id)
        return {"bindings": [public_binding(b) for b in bindings]}

    @agents_router.post("/{agent_id}/channels")
    async def bind_channel(
        agent_id: str,
        req: BindChannelRequest,
        request: Request,
    ):
        require_change(request)
        if not manager.get_agent(agent_id):
            raise HTTPException(status_code=404, detail="Agent not found")
        config = req.config or {}
        api_key_id = config.get("api_key_id", "")
        if (
            req.channel_type == "sendblue"
            and api_key_id
            and not config.get("api_secret_key")
        ):
            # Clients never see the saved secret, so a request without it
            # connects this agent's saved binding again.
            binding = _saved_sendblue_binding(
                manager, api_key_id, config.get("from_number", ""), agent_id
            )
            if binding is None:
                raise HTTPException(
                    status_code=400,
                    detail="api_secret_key is required: this agent has no saved "
                    "SendBlue connection with this key and number",
                )
            config = binding["config"]
        else:
            binding = manager.bind_channel(
                agent_id,
                channel_type=req.channel_type,
                config=config,
                routing_mode=req.routing_mode,
            )

        # Start iMessage daemon if binding iMessage
        if req.channel_type == "imessage":
            identifier = config.get("identifier", "")
            if identifier:
                try:
                    from alp.channels.imessage_daemon import (
                        is_running,
                        start_in_process,
                    )

                    if not is_running():
                        engine = getattr(request.app.state, "engine", None)
                        if engine:
                            tools = build_deep_research_tools(engine=engine, model="")
                            if tools:
                                from alp.agents.deep_research import (
                                    DeepResearchAgent,
                                )

                                agent_inst = DeepResearchAgent(
                                    engine=engine,
                                    model=getattr(request.app.state, "model", "") or "",
                                    tools=tools,
                                    bus=getattr(request.app.state, "bus", None),
                                    capability_policy=getattr(
                                        request.app.state,
                                        "capability_policy",
                                        None,
                                    ),
                                    rate_limiter=getattr(
                                        request.app.state, "rate_limiter", None
                                    ),
                                    agent_id=agent_id,
                                )

                                def handler(text: str) -> str:
                                    result = agent_inst.run(text)
                                    return result.content or "No results."

                                start_in_process(
                                    chat_identifier=identifier, handler=handler
                                )
                except Exception as exc:
                    logger.warning("Failed to start iMessage daemon: %s", exc)

        # Initialize SendBlue channel if binding sendblue
        if req.channel_type == "sendblue":
            api_secret_key = config.get("api_secret_key", "")
            from_number = config.get("from_number", "")
            if api_key_id and api_secret_key:
                try:
                    from alp.channels.sendblue import (
                        SendBlueChannel,
                    )

                    channel_config = getattr(
                        getattr(request.app.state, "config", None), "channel", None
                    )
                    sb_channel = SendBlueChannel(
                        api_key_id=api_key_id,
                        api_secret_key=api_secret_key,
                        from_number=from_number,
                        webhook_secret=getattr(
                            getattr(channel_config, "sendblue", None),
                            "webhook_secret",
                            "",
                        ),
                    )
                    sb_channel.connect()
                    # Store on app state so webhook route can use it
                    request.app.state.sendblue_channel = sb_channel

                    # Create or update the channel bridge
                    bridge = getattr(request.app.state, "channel_bridge", None)
                    if hasattr(bridge, "add_channel"):
                        bridge.add_channel("sendblue", sb_channel)
                    else:
                        # Create a new ChannelBridge with DeepResearch
                        from alp.server.channel_bridge import (
                            ChannelBridge,
                        )
                        from alp.server.session_store import (
                            SessionStore,
                        )

                        session_store = SessionStore()
                        engine = getattr(request.app.state, "engine", None)
                        dr_agent = None
                        if engine:
                            tools = build_deep_research_tools(engine=engine, model="")
                            if tools:
                                from alp.agents.deep_research import (
                                    DeepResearchAgent,
                                )

                                model_name = (
                                    getattr(request.app.state, "model", "") or ""
                                )
                                dr_agent = DeepResearchAgent(
                                    engine=engine,
                                    model=model_name,
                                    tools=tools,
                                    bus=getattr(request.app.state, "bus", None),
                                    capability_policy=getattr(
                                        request.app.state,
                                        "capability_policy",
                                        None,
                                    ),
                                    rate_limiter=getattr(
                                        request.app.state, "rate_limiter", None
                                    ),
                                    agent_id=agent_id,
                                )
                        bus = getattr(request.app.state, "bus", None)
                        if bus is None:
                            from alp.core.events import EventBus

                            bus = EventBus()
                        bridge = ChannelBridge(
                            channels={"sendblue": sb_channel},
                            session_store=session_store,
                            bus=bus,
                            channel_config=channel_config,
                            agent_manager=manager,
                            deep_research_agent=dr_agent,
                        )
                        request.app.state.channel_bridge = bridge

                    logger.info(
                        "SendBlue channel connected: %s",
                        from_number,
                    )
                except Exception as exc:
                    logger.warning("Failed to init SendBlue channel: %s", exc)

        # Start Slack via slack-bolt Socket Mode
        if req.channel_type == "slack":
            bot_token = config.get("bot_token", "")
            app_token = config.get("app_token", "")
            if bot_token and app_token:
                try:
                    from alp.channels.slack_daemon import (
                        start_slack_daemon,
                    )
                    from alp.channels.slack_daemon import (
                        stop_daemon as stop_slack,
                    )

                    # Stop any existing daemon first
                    stop_slack()

                    # Spawn as subprocess (reliable)
                    srv_model = getattr(request.app.state, "model", "") or "qwen3.5:9b"
                    pid = start_slack_daemon(
                        bot_token=bot_token,
                        app_token=app_token,
                        model=srv_model,
                    )
                    logger.info(
                        "Slack daemon started (PID %d)",
                        pid,
                    )
                except Exception as exc:
                    logger.warning(
                        "Failed to start Slack: %s",
                        exc,
                    )

        return public_binding(binding)

    @agents_router.delete("/{agent_id}/channels/{binding_id}")
    async def unbind_channel(
        agent_id: str,
        binding_id: str,
        request: Request,
    ):
        require_change(request)
        binding = manager._get_binding(binding_id)
        if not binding or binding["agent_id"] != agent_id:
            raise HTTPException(status_code=404, detail="Channel binding not found")
        manager.unbind_channel(binding_id)
        ch_type = binding["channel_type"]
        try:
            if ch_type == "imessage":
                from alp.channels.imessage_daemon import (
                    stop_daemon,
                )

                stop_daemon(binding["config"].get("identifier", ""))
            elif ch_type == "slack":
                from alp.channels.slack_daemon import (
                    stop_daemon as stop_slack_daemon,
                )

                stop_slack_daemon()
            elif ch_type == "sendblue":
                _disconnect_sendblue(request.app.state, manager, binding["config"])
        except Exception:
            logger.exception("Failed to stop the %s channel", ch_type)
        return {"status": "unbound"}

    # ── Messaging ────────────────────────────────────────────

    @agents_router.get("/{agent_id}/messages")
    def list_messages(agent_id: str):
        return {"messages": manager.list_messages(agent_id)}

    @agents_router.post("/{agent_id}/messages")
    async def send_message(agent_id: str, req: SendMessageRequest, request: Request):
        from alp.agents.service import AgentServiceError

        agent_record = manager.get_agent(agent_id)
        if not agent_record:
            raise HTTPException(status_code=404, detail="Agent not found")
        if agent_record["status"] == "archived":
            raise _service_error(
                AgentServiceError(
                    "agent_archived",
                    "The agent is archived and takes no messages",
                    kind="conflict",
                )
            )

        # Auto-recover error-state agents on immediate messages
        if req.mode == "immediate" and agent_record["status"] in (
            "error",
            "needs_attention",
        ):
            manager.update_agent(agent_id, status="idle")

        stream_tick: str | None = None
        stream_engine = None
        if req.stream:
            stream_engine = getattr(request.app.state, "engine", None)
            if stream_engine is not None:
                # Unlike the queued/immediate paths, streaming runs directly
                # in the request, so it must acquire the same tick guard here.
                try:
                    stream_tick = _store_call(manager.start_tick, agent_id)
                except ValueError:
                    raise HTTPException(
                        status_code=409,
                        detail="Agent is already running",
                    )

        # Store user message in DB (always, regardless of stream mode)
        try:
            msg = manager.send_message(agent_id, req.content, mode=req.mode)
        except Exception:
            if stream_tick is not None:
                manager.end_tick(agent_id, stream_tick)
            raise

        if not req.stream and req.mode != "immediate":
            return msg

        if not req.stream and req.mode == "immediate":
            # Non-streaming immediate: trigger a background tick so the
            # agent processes the message, then return the stored msg.
            # Re-use the server's existing system (correct model/engine).
            import time as _time

            from alp.agents.executor import AgentExecutor

            _app_state = request.app.state
            _srv_engine = getattr(_app_state, "engine", None)
            _srv_model = getattr(_app_state, "model", "")
            _srv_config = getattr(_app_state, "config", None)
            _srv_bus = _get_runtime_event_bus(_app_state)

            def _immediate_tick():
                _start = _time.time()
                logger.info(
                    "Immediate tick starting for agent %s (model=%s)",
                    agent_id,
                    _srv_model,
                )
                try:
                    _ts2 = getattr(_app_state, "trace_store", None)
                    executor = AgentExecutor(
                        manager=manager,
                        event_bus=_srv_bus,
                        trace_store=_ts2,
                    )
                    system = _make_lightweight_system(
                        _srv_engine,
                        _srv_model,
                        _srv_config,
                        _app_state,
                    )
                    executor.set_system(system)
                    logger.info(
                        "Immediate tick: system ready in %.1fs, "
                        "executing tick for agent %s",
                        _time.time() - _start,
                        agent_id,
                    )
                    executor.execute_tick(agent_id)
                    logger.info(
                        "Immediate tick completed for agent %s in %.1fs",
                        agent_id,
                        _time.time() - _start,
                    )
                except Exception as exc:
                    logger.error(
                        "Immediate tick failed for agent %s: %s",
                        agent_id,
                        exc,
                        exc_info=True,
                    )
                    # execute_tick() released its own lock.
                    manager.update_agent(agent_id, status="error")
                    manager.update_summary_memory(
                        agent_id,
                        f"ERROR: {exc}",
                    )

            try:
                _start_managed_worker(
                    _app_state,
                    _immediate_tick,
                    name=f"managed-agent-immediate-{agent_id}",
                )
            except RuntimeError as exc:
                raise HTTPException(status_code=503, detail=str(exc))
            return msg

        # --- Streaming mode: run agent and return SSE response ---
        engine = stream_engine
        bus = getattr(request.app.state, "bus", None)
        if engine is None or stream_tick is None:
            raise HTTPException(
                status_code=503,
                detail="Engine not available for streaming",
            )

        try:
            return await _stream_managed_agent(
                manager=manager,
                agent_record=agent_record,
                user_content=req.content,
                message_id=msg["id"],
                engine=engine,
                bus=bus,
                app_state=request.app.state,
                on_complete=lambda: manager.end_tick(agent_id, stream_tick),
                keep_alive=lambda: manager.keep_tick_alive(agent_id, stream_tick),
                run=request_run(
                    request,
                    model=str(agent_record.get("config", {}).get("model", "") or ""),
                    agent_id=agent_id,
                    interactive=True,
                ),
            )
        except Exception:
            manager.end_tick(agent_id, stream_tick)
            raise

    # ── State inspection ─────────────────────────────────────

    @agents_router.get("/{agent_id}/state")
    def get_agent_state(agent_id: str):
        agent = manager.get_agent(agent_id)
        if agent is None:
            raise HTTPException(status_code=404, detail="Agent not found")
        return {
            "agent": agent,
            "tasks": manager.list_tasks(agent_id),
            "channels": [
                public_binding(b) for b in manager.list_channel_bindings(agent_id)
            ],
            "messages": manager.list_messages(agent_id),
            "checkpoint": manager.get_latest_checkpoint(agent_id),
        }

    # ── Learning ─────────────────────────────────────────────

    @agents_router.get("/{agent_id}/learning")
    def get_learning_log(agent_id: str):
        if not manager.get_agent(agent_id):
            raise HTTPException(status_code=404, detail="Agent not found")
        return {"learning_log": manager.list_learning_log(agent_id)}

    @agents_router.post("/{agent_id}/learning/run")
    def trigger_learning(agent_id: str, request: Request):
        if not manager.get_agent(agent_id):
            raise HTTPException(status_code=404, detail="Agent not found")
        from alp.core.events import EventType

        bus = _get_runtime_event_bus(request.app.state)
        bus.publish(EventType.AGENT_LEARNING_STARTED, {"agent_id": agent_id})
        return {"status": "triggered"}

    # ── Traces ───────────────────────────────────────────────

    @agents_router.get("/{agent_id}/traces")
    def list_traces(agent_id: str, limit: int = 20):
        if not manager.get_agent(agent_id):
            raise HTTPException(status_code=404, detail="Agent not found")
        try:
            from alp.core.config import load_config
            from alp.core.paths import get_config_dir
            from alp.traces.store import TraceStore

            config = load_config()
            db_path = config.traces.db_path or str(get_config_dir() / "traces.db")
            with closing(TraceStore(db_path)) as store:
                traces = store.list_traces(agent=agent_id, limit=limit)
            return {
                "traces": [
                    {
                        "id": t.trace_id,
                        "outcome": t.outcome,
                        "duration": t.total_latency_seconds,
                        "started_at": t.started_at,
                        "steps": len(t.steps),
                        "metadata": t.metadata,
                    }
                    for t in traces
                ]
            }
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc))

    @agents_router.get("/{agent_id}/traces/{trace_id}")
    def get_trace(agent_id: str, trace_id: str):
        try:
            from alp.core.config import load_config
            from alp.core.paths import get_config_dir
            from alp.traces.store import TraceStore

            config = load_config()
            db_path = config.traces.db_path or str(get_config_dir() / "traces.db")
            with closing(TraceStore(db_path)) as store:
                trace = store.get(trace_id)
            if trace is None:
                raise HTTPException(status_code=404, detail="Trace not found")
            return {
                "id": trace.trace_id,
                "agent": trace.agent,
                "outcome": trace.outcome,
                "duration": trace.total_latency_seconds,
                "started_at": trace.started_at,
                "steps": [
                    {
                        "step_type": s.step_type.value,
                        "input": s.input,
                        "output": s.output,
                        "duration": s.duration_seconds,
                        "metadata": s.metadata,
                    }
                    for s in trace.steps
                ],
            }
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc))

    # ── Templates ────────────────────────────────────────────

    @templates_router.get("")
    async def list_templates():
        return {"templates": AgentManager.list_templates()}

    @templates_router.post("/{template_id}/instantiate")
    def instantiate_template(
        template_id: str, req: CreateAgentRequest, request: Request
    ):
        req = req.model_copy(update={"template_id": template_id})
        return create_agent(req, request)

    # ── Global agent endpoints ───────────────────────────────

    global_router = APIRouter(tags=["agents-global"])

    @global_router.get("/v1/agents/errors")
    def list_error_agents():
        all_agents = manager.list_agents()
        error_agents = [
            a
            for a in all_agents
            if a["status"] in ("error", "needs_attention", "stalled", "budget_exceeded")
        ]
        return {"agents": error_agents}

    @global_router.get("/v1/agents/health")
    def agents_health():
        all_agents = manager.list_agents()
        from collections import Counter

        counts = Counter(a["status"] for a in all_agents)
        return {
            "total": len(all_agents),
            "by_status": dict(counts),
        }

    @global_router.get("/v1/recommended-model")
    def recommended_model(request: Request):
        engine = getattr(request.app.state, "engine", None)
        if engine is None:
            return {"model": "", "reason": "No engine available"}
        try:
            models = engine.list_models()
        except Exception:
            models = []
        # Without the configured model, a cloud catalog merged into the list
        # (e.g. NVIDIA NIM ids such as "bigcode/starcoder2-15b", which carry no
        # ":<n>b" size tag) could be picked as the "second-largest local" model.
        configured = getattr(request.app.state, "model", "") or ""
        return _pick_recommended_model(models, configured)

    # ── Tools & credentials ──────────────────────────────────

    tools_router = APIRouter(prefix="/v1/tools", tags=["tools"])

    @tools_router.get("")
    def list_tools(request: Request):
        items = build_tools_list()
        try:
            from alp.server.mcp_routes import get_mcp_runtime

            mcp_runtime = get_mcp_runtime(request.app.state)
            config_tools = mcp_runtime.config_tools() if mcp_runtime else []
            for tool in config_tools:
                items.append(
                    {
                        "name": tool.spec.name,
                        "description": tool.spec.description,
                        "category": "mcp",
                        "source": "mcp",
                        "requires_credentials": False,
                        "credential_keys": [],
                        "configured": True,
                    }
                )
        except Exception:
            pass
        return {"tools": items}

    @tools_router.post("/{tool_name}/credentials")
    async def save_tool_credentials(tool_name: str, request: Request):
        from alp.core.credentials import TOOL_CREDENTIALS, save_credential

        require_change(request)
        try:
            body = await request.json()
        except ValueError:
            raise HTTPException(status_code=400, detail="Body must be JSON")
        # Validate every entry before writing any, so one bad key cannot leave
        # the earlier keys persisted behind a 500.
        if not isinstance(body, dict):
            raise HTTPException(
                status_code=400, detail="Body must be an object of KEY: value"
            )
        allowed = TOOL_CREDENTIALS.get(tool_name, [])
        for key, value in body.items():
            if key not in allowed:
                raise HTTPException(
                    status_code=400,
                    detail=f"Unknown credential key '{key}' for tool '{tool_name}'",
                )
            if not isinstance(value, str) or not value.strip():
                raise HTTPException(
                    status_code=400,
                    detail=f"Credential '{key}' must be a non-empty string",
                )
        for key, value in body.items():
            save_credential(tool_name, key, value)
        return {"saved": list(body)}

    @tools_router.delete("/{tool_name}/credentials/{key}")
    def remove_tool_credential(tool_name: str, key: str, request: Request):
        from alp.core.credentials import delete_credential

        require_change(request)
        try:
            delete_credential(tool_name, key)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        return {"deleted": key}

    @tools_router.get("/{tool_name}/credentials/status")
    def credential_status(tool_name: str):
        from alp.core.credentials import get_credential_status

        return get_credential_status(tool_name)

    # ── SendBlue auto-setup helpers ─────────────────────────

    sendblue_router = APIRouter(prefix="/v1/channels/sendblue", tags=["sendblue"])

    @sendblue_router.post("/verify")
    async def sendblue_verify(req: SendBlueCredentials):
        """Verify SendBlue credentials and return assigned phone lines."""
        api_key_id = req.api_key_id
        api_secret_key = req.api_secret_key
        if not api_key_id or not api_secret_key:
            raise HTTPException(
                status_code=400,
                detail="api_key_id and api_secret_key are required",
            )

        import httpx

        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await client.get(
                    "https://api.sendblue.com/api/lines",
                    headers={
                        "sb-api-key-id": api_key_id,
                        "sb-api-secret-key": api_secret_key,
                    },
                )
            if resp.status_code == 401:
                raise HTTPException(
                    status_code=401,
                    detail="Invalid SendBlue credentials",
                )
            if resp.status_code >= 400:
                raise HTTPException(
                    status_code=resp.status_code,
                    detail=f"SendBlue API error: {resp.text[:200]}",
                )
            data = resp.json()
            # data might be a list of lines or {"lines": [...]}
            lines = (
                data
                if isinstance(data, list)
                else data.get("lines", data.get("data", []))
            )
            numbers = []
            for line in lines:
                if isinstance(line, str):
                    num = line
                elif isinstance(line, dict):
                    num = (
                        line.get("number")
                        or line.get("phone_number")
                        or line.get("from_number")
                    )
                else:
                    num = None
                if num:
                    numbers.append(num)
            return {
                "valid": True,
                "numbers": numbers,
                "raw": data,
            }
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(
                status_code=502,
                detail=f"Failed to reach SendBlue: {exc}",
            )

    @sendblue_router.post("/register-webhook")
    async def sendblue_register_webhook(req: SendBlueWebhookRequest, request: Request):
        """Auto-register the /webhooks/sendblue endpoint with SendBlue.

        The webhook carries the configured secret, which SendBlue sends back
        with every message and ``/webhooks/sendblue`` requires. It goes to the
        account that the caller names, so the API key alone is not enough.
        """
        require_change(request)
        from alp.channels.sendblue import resolve_webhook_secret

        webhook_url = req.webhook_url
        if not webhook_url:
            raise HTTPException(
                status_code=400,
                detail="webhook_url is required",
            )
        channel_config = getattr(
            getattr(request.app.state, "config", None), "channel", None
        )
        webhook_secret = resolve_webhook_secret(
            getattr(getattr(channel_config, "sendblue", None), "webhook_secret", "")
        )
        if not webhook_secret:
            raise HTTPException(
                status_code=400,
                detail=(
                    "Set [channel.sendblue] webhook_secret (or the "
                    "SENDBLUE_WEBHOOK_SECRET env var) and restart the server "
                    "before registering the webhook"
                ),
            )

        import httpx

        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await client.post(
                    "https://api.sendblue.com/api/account/webhooks",
                    headers={
                        "sb-api-key-id": req.api_key_id,
                        "sb-api-secret-key": req.api_secret_key,
                        "Content-Type": "application/json",
                    },
                    # https://docs.sendblue.com/getting-started/webhooks
                    json={
                        "webhooks": [{"url": webhook_url, "secret": webhook_secret}],
                        "type": "receive",
                    },
                )
            return {
                "registered": resp.status_code < 300,
                "status": resp.status_code,
                "response": resp.json() if resp.status_code < 300 else resp.text[:200],
            }
        except Exception as exc:
            raise HTTPException(
                status_code=502,
                detail=f"Failed to register webhook: {exc}",
            )

    @sendblue_router.post("/test")
    async def sendblue_test(req: SendBlueTestRequest, request: Request):
        """Send a test message via SendBlue to verify the setup works.

        Without ``api_secret_key`` it uses the saved binding with this key id
        and number, which needs the operator session: the API key alone must
        not send texts from a connected number.
        """
        api_secret_key = req.api_secret_key
        from_number = req.from_number
        to_number = req.to_number
        if not to_number:
            raise HTTPException(
                status_code=400,
                detail="to_number is required",
            )
        if not api_secret_key:
            require_change(request)
            saved = _saved_sendblue_binding(manager, req.api_key_id, from_number)
            if saved is None:
                raise HTTPException(
                    status_code=400,
                    detail="api_secret_key is required: there is no saved SendBlue "
                    "connection with this key and number",
                )
            api_secret_key = saved["config"]["api_secret_key"]

        import httpx

        try:
            payload: dict[str, str] = {
                "number": to_number,
                "content": (
                    "Hello from your ALP agent! "
                    "Text this number anytime to search your "
                    "personal data. Reply with any question to try it."
                ),
            }
            if from_number:
                payload["from_number"] = from_number

            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await client.post(
                    "https://api.sendblue.com/api/send-message",
                    headers={
                        "sb-api-key-id": req.api_key_id,
                        "sb-api-secret-key": api_secret_key,
                        "Content-Type": "application/json",
                    },
                    json=payload,
                )
            return {
                "sent": resp.status_code < 300,
                "status": resp.status_code,
                "response": resp.json() if resp.status_code < 300 else resp.text[:200],
            }
        except Exception as exc:
            raise HTTPException(
                status_code=502,
                detail=f"Failed to send test message: {exc}",
            )

    @sendblue_router.get("/health")
    async def sendblue_health(request: Request):
        """Check if the SendBlue channel bridge is wired and ready."""
        sb = getattr(request.app.state, "sendblue_channel", None)
        bridge = getattr(request.app.state, "channel_bridge", None)
        has_bridge = (
            hasattr(bridge, "adapter") and bridge.adapter("sendblue") is not None
        )
        return {
            "channel_connected": sb is not None,
            "bridge_wired": has_bridge,
            "ready": sb is not None and has_bridge,
        }

    return (
        agents_router,
        templates_router,
        global_router,
        tools_router,
        sendblue_router,
    )

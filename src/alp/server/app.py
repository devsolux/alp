"""FastAPI application factory for the ALP API server."""

from __future__ import annotations

import asyncio
import logging
import os
import pathlib
import threading
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from alp import __version__
from alp.server.api_routes import include_all_routes
from alp.server.connectors_router import create_connectors_router
from alp.server.dashboard import dashboard_router
from alp.server.digest_routes import create_digest_router
from alp.server.research_router import router as research_router
from alp.server.routes import HealthProbe, router
from alp.server.upload_router import router as upload_router

logger = logging.getLogger(__name__)
_MANAGED_SHUTDOWN_GRACE_SECONDS = 0.25
_MANAGED_SHUTDOWN_DRAIN_SECONDS = 10.0


def _restore_sendblue_bindings(app: FastAPI) -> None:
    """Restore SendBlue channel bindings from the database on startup.

    If a SendBlue binding was created via the Messaging tab and the server
    restarts, this ensures the ChannelBridge + DeepResearchAgent are wired
    up so incoming webhooks continue to work.
    """
    try:
        mgr = getattr(app.state, "agent_manager", None)
        if mgr is None:
            return

        # Check all agents for sendblue bindings
        for agent in mgr.list_agents():
            agent_id = agent.get("id", agent.get("agent_id", ""))
            bindings = mgr.list_channel_bindings(agent_id)
            for b in bindings:
                if b.get("channel_type") != "sendblue":
                    continue
                config = b.get("config", {})
                api_key_id = config.get("api_key_id", "")
                api_secret_key = config.get("api_secret_key", "")
                from_number = config.get("from_number", "")
                if not api_key_id or not api_secret_key:
                    continue

                from alp.channels.sendblue import SendBlueChannel

                channel_config = getattr(
                    getattr(app.state, "config", None), "channel", None
                )
                sb = SendBlueChannel(
                    api_key_id=api_key_id,
                    api_secret_key=api_secret_key,
                    from_number=from_number,
                    webhook_secret=getattr(
                        getattr(channel_config, "sendblue", None),
                        "webhook_secret",
                        "",
                    ),
                )
                sb.connect()
                app.state.sendblue_channel = sb

                # Create ChannelBridge if none exists
                bridge = getattr(app.state, "channel_bridge", None)
                if hasattr(bridge, "add_channel"):
                    bridge.add_channel("sendblue", sb)
                else:
                    from alp.server.channel_bridge import ChannelBridge
                    from alp.server.session_store import SessionStore

                    session_store = SessionStore()
                    engine = getattr(app.state, "engine", None)
                    dr_agent = None
                    if engine:
                        from alp.agents.tool_resolver import (
                            build_deep_research_tools,
                        )

                        tools = build_deep_research_tools(engine=engine, model="")
                        if tools:
                            from alp.agents.deep_research import (
                                DeepResearchAgent,
                            )

                            model_name = getattr(app.state, "model", "") or ""
                            dr_agent = DeepResearchAgent(
                                engine=engine,
                                model=model_name,
                                tools=tools,
                                bus=getattr(app.state, "bus", None),
                                capability_policy=getattr(
                                    app.state, "capability_policy", None
                                ),
                                rate_limiter=getattr(app.state, "rate_limiter", None),
                                agent_id=agent_id,
                            )

                    bus = getattr(app.state, "bus", None)
                    if bus is None:
                        from alp.core.events import EventBus

                        bus = EventBus()

                    app.state.channel_bridge = ChannelBridge(
                        channels={"sendblue": sb},
                        session_store=session_store,
                        bus=bus,
                        channel_config=channel_config,
                        agent_manager=mgr,
                        deep_research_agent=dr_agent,
                    )

                logger.info(
                    "Restored SendBlue channel binding: %s",
                    from_number,
                )
                return  # Only need one SendBlue binding
    except Exception as exc:
        logger.debug("SendBlue binding restore skipped: %s", exc)


# No-cache headers applied to static file responses
_NO_CACHE_HEADERS = {
    "Cache-Control": "no-cache, no-store, must-revalidate",
    "Pragma": "no-cache",
    "Expires": "0",
}


class _NoCacheStaticFiles(StaticFiles):
    """StaticFiles subclass that adds no-cache headers to every response."""

    async def __call__(self, scope, receive, send):
        async def _send_with_headers(message):
            if message["type"] == "http.response.start":
                extra = [(k.encode(), v.encode()) for k, v in _NO_CACHE_HEADERS.items()]
                # Remove etag and last-modified
                existing = [
                    (k, v)
                    for k, v in message.get("headers", [])
                    if k.lower() not in (b"etag", b"last-modified")
                ]
                message = {**message, "headers": existing + extra}
            await send(message)

        await super().__call__(scope, receive, _send_with_headers)


def _start_mcp_auto_update(app: FastAPI):
    """Start the daily MCP package update when ``[tools.mcp] auto_update`` is on."""
    config = getattr(app.state, "config", None)
    mcp_cfg = getattr(getattr(config, "tools", None), "mcp", None)
    if mcp_cfg is None or not mcp_cfg.enabled or not mcp_cfg.auto_update:
        return None
    from alp.mcp.updates import McpAutoUpdater
    from alp.server.mcp_routes import get_mcp_runtime

    runtime = get_mcp_runtime(app.state)
    if runtime is None:
        return None
    updater = McpAutoUpdater(runtime, config)
    updater.start()
    logger.info("MCP package auto-update is on (checks once a day)")
    return updater


def _wire_approvals(
    app: FastAPI,
    *,
    config,
    audit_logger,
    operator_authority,
    approval_broker,
    shutdown_hooks: list[Callable[[], Awaitable[None]]],
) -> None:
    """Attach the operator authority and the approval broker to *app*.

    Interactive approvals left by a previous process cannot be answered any
    more: ``recover()`` cancels the unclaimed ones and marks claimed ones
    ``unknown`` before the first request arrives.
    """
    from alp.security.approvals import ApprovalBroker
    from alp.security.effects import ExecutionPolicy
    from alp.server.operator import OperatorAuthority
    from alp.tools.approval_store import ApprovalStore

    if operator_authority is None:
        operator_authority = OperatorAuthority(bootstrap=None, local=False)
    if approval_broker is None:
        policy = ExecutionPolicy.from_config(config)
        approval_broker = ApprovalBroker(
            ApprovalStore(),
            max_waiters=policy.max_approval_waiters,
            default_timeout=policy.approval_timeout_seconds,
            audit_logger=audit_logger,
        )
    try:
        approval_broker.recover()
    except Exception:
        logger.warning("Could not recover interrupted approvals", exc_info=True)
    app.state.operator_authority = operator_authority
    app.state.approval_broker = approval_broker

    async def _shutdown_approvals() -> None:
        operator_authority.remove_token_file()
        approval_broker.deliver_audit()

    shutdown_hooks.append(_shutdown_approvals)


def create_app(
    engine,
    model: str,
    *,
    agent=None,
    bus=None,
    engine_name: str = "",
    agent_name: str = "",
    channel_bridge=None,
    config=None,
    memory_backend=None,
    own_memory_backend: bool = False,
    memory_service=None,
    speech_backend=None,
    agent_manager=None,
    agent_scheduler=None,
    mcp_runtime=None,
    bind_host: str | None = None,
    capability_policy=None,
    rate_limiter=None,
    audit_logger=None,
    api_key: str = "",
    webhook_config: dict | None = None,
    cors_origins: list[str] | None = None,
    operator_authority=None,
    approval_broker=None,
) -> FastAPI:
    """Create and configure the FastAPI application.

    Parameters
    ----------
    engine:
        The inference engine to use for completions.
    model:
        Default model name.
    agent:
        Optional agent instance for agent-mode completions.
    bus:
        Optional event bus for telemetry.
    channel_bridge:
        Optional channel bridge for multi-platform messaging.
    config:
        Optional ALPConfig for other settings.
    operator_authority:
        Issues operator sessions (:mod:`alp.server.operator`). ``alp serve``
        passes one built from its bind address; without it no request is
        ever the operator, so guarded calls never wait for an approval.
    approval_broker:
        Records and waits for the approvals of guarded tool calls. Defaults
        to one over ``~/.alp/approvals.db``.
    """
    original_engine = engine
    security_enabled = config is not None and getattr(
        getattr(config, "security", None), "enabled", False
    )
    if security_enabled:
        if bus is None:
            from alp.core.events import EventBus

            bus = EventBus(record_history=False)
        if (
            audit_logger is None
            or (capability_policy is None and config.security.capabilities.enabled)
            or (rate_limiter is None and config.security.rate_limit_enabled)
        ):
            # Programmatic factory callers must receive the same config-driven
            # enforcement as ``alp serve``. Explicitly injected primitives
            # remain authoritative; only missing pieces are derived. A policy
            # or limiter that the config leaves off is not missing.
            from alp.security import setup_security

            derived_security = setup_security(config, engine, bus)
            engine = derived_security.engine
            if capability_policy is None:
                capability_policy = derived_security.capability_policy
            if rate_limiter is None:
                rate_limiter = derived_security.rate_limiter
            if audit_logger is None:
                audit_logger = derived_security.audit_logger
        else:
            from alp.security import guard_engine

            engine = guard_engine(config, engine, bus)

    # A pre-built tool-using agent is part of the factory's remote execution
    # surface too. Fill only missing executor fields so explicit per-agent
    # wiring remains authoritative.
    if agent is not None and getattr(agent, "_engine", None) is original_engine:
        agent._engine = engine
    from alp.security.runtime import wire_agent_security

    wire_agent_security(
        agent,
        bus=bus,
        capability_policy=capability_policy,
        rate_limiter=rate_limiter,
        agent_id=(
            agent_name
            or getattr(agent, "_runtime_agent_id", "")
            or getattr(agent, "agent_id", "")
        ),
        overwrite=False,
        synchronize_runtime_cache=True,
    )

    # Shutdown hooks registered below run in registration order when the
    # app's lifespan ends, including when it ends with an error.
    shutdown_hooks: list[Callable[[], Awaitable[None]]] = []

    @asynccontextmanager
    async def _lifespan(_app: FastAPI) -> AsyncIterator[None]:
        updater = _start_mcp_auto_update(_app)
        from alp.server.teams_routes import start_team_scheduler

        await asyncio.to_thread(start_team_scheduler, _app.state)
        try:
            yield
        finally:
            if updater is not None:
                # Stop it before the hooks close the MCP runtime it uses.
                await asyncio.to_thread(updater.stop)
            for hook in shutdown_hooks:
                await hook()

    app = FastAPI(
        title="ALP API",
        description="OpenAI-compatible API server for ALP",
        version=__version__,
        lifespan=_lifespan,
    )

    from fastapi.middleware.cors import CORSMiddleware

    # Allow deployments to pin the exact browser origins via
    # ALP_CORS_ORIGINS (comma-separated). On an exposed server this
    # should be set to your real frontend origin(s) only — never "*", which
    # combined with allow_credentials=True would let any website call the API
    # in the user's authenticated context.
    _env_origins = os.environ.get("ALP_CORS_ORIGINS", "").strip()
    if cors_origins is not None:
        _origins = cors_origins
    elif _env_origins:
        _origins = [o.strip() for o in _env_origins.split(",") if o.strip()]
    else:
        _origins = [
            "http://localhost:5173",
            "http://127.0.0.1:5173",
            "http://localhost:5174",
            "http://127.0.0.1:5174",
            # Tauri 2 production webview origins:
            #   macOS / Linux / iOS  -> tauri://localhost
            #   Windows / Android    -> http://tauri.localhost (default),
            #                           https://tauri.localhost when
            #                           windows.useHttpsScheme is enabled
            "tauri://localhost",
            "http://tauri.localhost",
            "https://tauri.localhost",
        ]
    # Defense in depth: a literal "*" with credentials is unsafe. Refuse it.
    _origins = [o for o in _origins if o != "*"]
    # Store dependencies in app state
    app.state.engine = engine
    app.state.model = model
    app.state.agent = agent
    app.state.bus = bus
    app.state.engine_name = engine_name
    app.state.health_probe = HealthProbe()
    app.state.agent_name = agent_name or (
        getattr(agent, "agent_id", None) if agent else None
    )
    app.state.channel_bridge = channel_bridge
    app.state.config = config
    app.state._memory_backend_lock = threading.Lock()
    app.state.memory_backend = memory_backend
    app.state._owns_memory_backend = bool(own_memory_backend)
    app.state.memory_service = memory_service
    app.state.speech_backend = speech_backend
    app.state.agent_manager = agent_manager
    app.state.agent_scheduler = agent_scheduler
    # Security primitives for the managed-agent HTTP/SSE routes
    # (agent_manager_routes.py). Without them every managed agent reached over
    # the network would run with no RBAC gate, rate limit or audit trail.
    app.state.capability_policy = capability_policy
    app.state.rate_limiter = rate_limiter
    app.state.audit_logger = audit_logger
    # One MCP runtime owns every external MCP connection of this process
    # (config-defined and UI-managed servers). ``bind_host`` selects the
    # management policy when the runtime is created lazily; ``None`` means the
    # bind address is unknown and is treated as network-reachable.
    app.state.mcp_runtime = mcp_runtime
    app.state.mcp_bind_host = bind_host
    app.state._mcp_runtime_lock = threading.Lock()
    app.state._managed_worker_lock = threading.Lock()
    app.state._managed_workers: set[threading.Thread] = set()
    app.state._managed_runtime_stopping = False
    app.state.session_start = time.time()
    # Exposed so WebSocket handlers can authenticate the handshake (the HTTP
    # AuthMiddleware never sees WS upgrade requests). Empty = auth disabled.
    app.state.api_key = api_key
    _wire_approvals(
        app,
        config=config,
        audit_logger=audit_logger,
        operator_authority=operator_authority,
        approval_broker=approval_broker,
        shutdown_hooks=shutdown_hooks,
    )

    async def _shutdown_managed_runtime() -> None:
        # Quiesce every producer before touching the shared MCP pool. Route
        # workers are registered under this lock, so none can slip in after
        # the snapshot. The scheduler has a two-phase stop because closing an
        # MCP transport may be what releases an in-flight tick.
        with app.state._managed_worker_lock:
            app.state._managed_runtime_stopping = True
            managed_workers = list(app.state._managed_workers)

        # Stop external listener threads before draining ticks or closing the
        # shared MCP pool. Channel callbacks are wired to that same pool by
        # ``serve`` and otherwise could race teardown or survive app restart.
        channel_bridge = getattr(app.state, "channel_bridge", None)
        disconnect_channels = getattr(channel_bridge, "disconnect", None)
        if callable(disconnect_channels):
            try:
                disconnect_channels()
            except Exception:
                logger.debug("Channel bridge shutdown failed", exc_info=True)

        def _join_workers(timeout: float) -> None:
            deadline = time.monotonic() + timeout
            for thread in managed_workers:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                thread.join(timeout=remaining)

        # Team runs dispatch to managed agents: stop them first.
        try:
            from alp.server.teams_routes import stop_teams

            await asyncio.to_thread(
                stop_teams, app.state, _MANAGED_SHUTDOWN_DRAIN_SECONDS
            )
        except Exception:
            logger.debug("Team runtime shutdown failed", exc_info=True)

        scheduler = getattr(app.state, "agent_scheduler", None)
        scheduler_wait = None
        scheduler_drained = True
        if scheduler is not None:
            try:
                request_stop = getattr(scheduler, "request_stop", None)
                wait_stopped = getattr(scheduler, "wait_stopped", None)
                if callable(request_stop) and callable(wait_stopped):
                    request_stop()
                    scheduler_wait = wait_stopped
                    scheduler_drained = bool(
                        wait_stopped(timeout=_MANAGED_SHUTDOWN_GRACE_SECONDS)
                    )
                else:
                    scheduler.stop()
                    scheduler_drained = not bool(
                        getattr(scheduler, "is_running", False)
                    )
            except Exception:
                scheduler_drained = False
                logger.debug("Agent scheduler shutdown failed", exc_info=True)

        # Give normal work a brief chance to finish before cancellation.
        _join_workers(timeout=_MANAGED_SHUTDOWN_GRACE_SECONDS)
        with app.state._mcp_runtime_lock:
            runtime_to_close = app.state.mcp_runtime
        if runtime_to_close is not None:
            try:
                runtime_to_close.close()
            except Exception:
                logger.debug("MCP runtime shutdown failed", exc_info=True)

        # Transport closure interrupts blocked MCP reads. Drain the workers a
        # second time so shutdown does not return while they still own runtime
        # state. Stragglers cannot issue transport requests because MCPClient
        # marks itself closed before closing its transport.
        if scheduler_wait is not None:
            try:
                scheduler_drained = bool(
                    scheduler_wait(timeout=_MANAGED_SHUTDOWN_DRAIN_SECONDS)
                )
            except Exception:
                scheduler_drained = False
                logger.debug("Agent scheduler drain failed", exc_info=True)
        _join_workers(timeout=_MANAGED_SHUTDOWN_DRAIN_SECONDS)
        alive = [thread.name for thread in managed_workers if thread.is_alive()]
        if alive:
            logger.warning("Managed workers did not stop during shutdown: %s", alive)

        # A backend created by ``serve`` or lazily by a managed route belongs
        # to this app process. Close it only after every tracked consumer has
        # been drained; injected/borrowed backends remain the caller's concern.
        owned_memory_backend = None
        runtime_drained = scheduler_drained and not alive
        if runtime_drained:
            with app.state._memory_backend_lock:
                if app.state._owns_memory_backend:
                    owned_memory_backend = app.state.memory_backend
                    app.state.memory_backend = None
                    app.state._owns_memory_backend = False
        else:
            # A live worker may itself hold _memory_backend_lock while opening
            # the backend. Respect the bounded shutdown deadline: do not wait
            # on that lock or mutate ownership until every consumer is gone.
            logger.warning(
                "Skipping memory backend cleanup because managed runtime "
                "consumers did not stop"
            )
        close_memory = getattr(owned_memory_backend, "close", None)
        if callable(close_memory):
            try:
                close_memory()
            except Exception:
                logger.debug("Memory backend shutdown failed", exc_info=True)

    shutdown_hooks.append(_shutdown_managed_runtime)

    # Wire up trace store if traces are enabled.
    #
    # We deliberately do NOT subscribe the trace store to the bus. The chat
    # endpoints persist through a TraceCollector that calls store.save()
    # directly (mirroring system/orchestrator.py), and the collector ALSO
    # publishes TRACE_COMPLETE. A store subscribed to that same bus would
    # therefore save every agent trace twice — the second INSERT hitting the
    # UNIQUE constraint on trace_id (a 500 on every completion). Keeping the
    # collector the single writer is what makes the dual code path safe; only
    # the telemetry store is bus-subscribed (see system/builder.py).
    app.state.trace_store = None
    try:
        from alp.core.config import load_config
        from alp.traces.store import TraceStore

        cfg = config if config is not None else load_config()
        if cfg.traces.enabled:
            app.state.trace_store = TraceStore(db_path=cfg.traces.db_path)
    except Exception:
        pass  # traces are optional; don't block server startup

    # Stop the background memory service cleanly when the server shuts down.
    if memory_service is not None:

        async def _shutdown_memory_service() -> None:
            svc = getattr(app.state, "memory_service", None)
            if svc is not None:
                try:
                    svc.stop()
                except Exception:
                    pass

        shutdown_hooks.append(_shutdown_memory_service)

    @app.exception_handler(RequestValidationError)
    async def _invalid_request(_request: Request, exc: RequestValidationError):
        # FastAPI's own answer repeats the input. That may be a secret, and an
        # infinite number in it, which JSON cannot carry, would make it a 500.
        detail = [{key: e[key] for key in ("type", "loc", "msg")} for e in exc.errors()]
        return JSONResponse(status_code=422, content={"detail": detail})

    from alp.security.guardrails import SecurityBlockError

    @app.exception_handler(SecurityBlockError)
    async def _security_block(_request: Request, exc: SecurityBlockError):
        # Refusing the text is the configured behaviour, not a server error.
        return JSONResponse(
            status_code=400,
            content={
                "detail": f'{exc}. [security] mode = "block" refuses text that '
                "contains secrets or personal data."
            },
        )

    app.include_router(router)
    app.include_router(dashboard_router)
    app.include_router(create_connectors_router())
    app.include_router(create_digest_router())
    app.include_router(upload_router)
    app.include_router(research_router)
    include_all_routes(app)

    # Restore SendBlue channel bindings from database on startup
    _restore_sendblue_bindings(app)

    # Add security headers middleware
    try:
        from alp.server.middleware import create_security_middleware

        middleware_cls = create_security_middleware()
        if middleware_cls is not None:
            app.add_middleware(middleware_cls)
    except Exception as exc:
        logger.debug("Security middleware init skipped: %s", exc)

    # Per-request user time zone for prompts (X-ALP-Timezone)
    from alp.server.timezone_middleware import TimezoneMiddleware

    app.add_middleware(TimezoneMiddleware)

    # API key authentication middleware
    if api_key:
        try:
            from alp.server.auth_middleware import AuthMiddleware

            app.add_middleware(AuthMiddleware, api_key=api_key)
        except Exception as exc:
            logger.debug("Auth middleware init skipped: %s", exc)

    # Register CORS last so it is the outermost middleware. In addition to
    # handling preflights, this ensures browser clients can read 401 responses
    # produced directly by AuthMiddleware instead of seeing an opaque CORS
    # network error.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # Keyless mode serves loopback only, but the user's browser can still
    # reach it: cross-site "simple" requests and WebSockets skip CORS, and DNS
    # rebinding makes a hostile page same-origin. Registered after CORS so it
    # runs first and nothing reaches a route for a non-local Host or Origin.
    if not api_key:
        from alp.server.local_guard import LocalRequestGuard

        app.add_middleware(LocalRequestGuard, trusted_origins=_origins)

    # Mount webhook routes (always — SendBlue may be configured dynamically)
    if webhook_config:
        try:
            from alp.server.webhook_routes import (
                create_webhook_router,
            )

            webhook_router = create_webhook_router(
                bridge=channel_bridge,
                twilio_auth_token=webhook_config.get("twilio_auth_token", ""),
                bluebubbles_password=webhook_config.get("bluebubbles_password", ""),
                whatsapp_verify_token=webhook_config.get("whatsapp_verify_token", ""),
                whatsapp_app_secret=webhook_config.get("whatsapp_app_secret", ""),
            )
            app.include_router(webhook_router)
        except Exception as exc:
            logger.debug("Webhook routes init skipped: %s", exc)

    # Serve static frontend assets if the static/ directory exists
    static_dir = pathlib.Path(__file__).parent / "static"
    if static_dir.is_dir():
        assets_dir = static_dir / "assets"
        if assets_dir.is_dir():
            app.mount(
                "/assets",
                _NoCacheStaticFiles(directory=assets_dir),
                name="static-assets",
            )

        @app.get("/{full_path:path}")
        async def spa_catch_all(full_path: str):
            """Serve static files directly, fall back to index.html for SPA routes."""
            if full_path:
                candidate = (static_dir / full_path).resolve()
                # Path traversal prevention
                resolved_root = static_dir.resolve()
                if candidate.is_relative_to(resolved_root) and candidate.is_file():
                    return FileResponse(candidate, headers=_NO_CACHE_HEADERS)
            return FileResponse(
                static_dir / "index.html",
                headers=_NO_CACHE_HEADERS,
            )

    return app


__all__ = ["create_app"]

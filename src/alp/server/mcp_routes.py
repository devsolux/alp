"""HTTP API for external MCP servers and their per-agent attachments.

``/v1/mcp`` manages the server catalog (the MCP Servers page) and lists the
read-only servers from ``[tools.mcp] servers``. ``/v1/managed-agents/{id}/
mcp-servers`` manages one agent's attachments. Every route is behind the
app's normal authentication (API key or the local request guard), and every
write or connection test is also checked against the deployment's MCP
policy (:mod:`alp.mcp.policy`).

Changes that alter what an agent can run also need the operator session
(:func:`alp.server.operator.require_operator`): adding, editing, switching on
or off, deleting or updating a catalog server (an edit reaches every agent the
server is granted to), and granting, changing or revoking an attachment.
Connection tests, refreshes and the update check stay on the API key: they
save no settings. Two kinds of connection test do need the operator session:
a draft stdio server (the test starts its command) and a draft that names a
saved ``server_id`` to reuse that server's secrets. Saved secrets are only
reused for the saved command, or the saved URL's scheme, host, port and path.

Secrets are write-only: responses say whether a token or an environment
variable is set, never its value. Inputs use ``keep`` / ``replace`` /
``clear`` so an edit form can leave a saved secret untouched.

Handlers are plain functions so FastAPI runs them in its thread pool: they
touch SQLite, the secret file and possibly the network.
"""

from __future__ import annotations

import dataclasses
import logging
import threading
import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from alp.agents import grants as agent_store
from alp.mcp.policy import McpPolicy, PolicyError
from alp.mcp.runtime import McpRuntime, ServerStatus, ServerUnavailableError
from alp.mcp.specs import (
    MAX_ARG_LENGTH,
    MAX_ARGS,
    MAX_COMMAND_LENGTH,
    MAX_ENV_VARS,
    MAX_FILTER_NAMES,
    MAX_NAME_LENGTH,
    MAX_TOKEN_LENGTH,
    MAX_URL_LENGTH,
    ServerSecrets,
    ServerSpec,
    ServerSpecError,
    build_spec,
    display_url,
    join_url_query,
    merge_url_query,
    split_url_query,
    validate_env,
    validate_token,
    validate_url,
)
from alp.server.operator import require_operator

logger = logging.getLogger("alp.server.mcp")

_RUNTIME_SETUP_LOCK = threading.Lock()
_UNKNOWN_BIND_HOST = "0.0.0.0"


# ── Runtime access ────────────────────────────────────────────────


def get_mcp_runtime(app_state: Any) -> McpRuntime | None:
    """Return the app's MCP runtime, creating it on first use.

    ``alp serve`` passes a runtime to ``create_app``. Apps created without
    one (embedding, tests) get a runtime built from the loaded config; an
    unknown bind address is treated as network-reachable.
    """
    runtime = getattr(app_state, "mcp_runtime", None)
    if runtime is not None:
        return runtime
    lock = getattr(app_state, "_mcp_runtime_lock", None) or _RUNTIME_SETUP_LOCK
    with lock:
        runtime = getattr(app_state, "mcp_runtime", None)
        if runtime is not None:
            return runtime
        if getattr(app_state, "_managed_runtime_stopping", False):
            return None
        from alp.mcp.loader import create_mcp_runtime

        config = getattr(app_state, "config", None)
        if config is None:
            from alp.core.config import load_config

            config = load_config()
        runtime = create_mcp_runtime(
            config,
            manager=getattr(app_state, "agent_manager", None),
            bind_host=getattr(app_state, "mcp_bind_host", None) or _UNKNOWN_BIND_HOST,
        )
        app_state.mcp_runtime = runtime
        return runtime


def _runtime(request: Request) -> McpRuntime:
    runtime = get_mcp_runtime(request.app.state)
    if runtime is None:
        raise _error(503, "shutting_down", "The server is shutting down")
    return runtime


def _manager(request: Request) -> Any:
    manager = getattr(request.app.state, "agent_manager", None)
    if manager is None:
        raise _error(
            503,
            "agent_manager_disabled",
            "Managed MCP servers need the agent manager ([agent_manager] enabled)",
        )
    return manager


def _secret_store(runtime: McpRuntime) -> Any:
    store = runtime.secret_store
    if store is None:
        raise _error(503, "secrets_unavailable", "This process has no MCP secret store")
    return store


# ── Errors ────────────────────────────────────────────────────────


def _error(
    status: int, code: str, message: str, *, field: str | None = None
) -> HTTPException:
    detail: dict[str, Any] = {"code": code, "message": message}
    if field:
        detail["field"] = field
    return HTTPException(status_code=status, detail=detail)


def _map_error(exc: Exception) -> HTTPException:
    # Catalog errors are looked up on the module at call time so a reloaded
    # module (tests reload alp.agents.*) still maps to the right status.
    if isinstance(exc, HTTPException):
        return exc
    if isinstance(exc, PolicyError):
        return _error(403, exc.code, exc.message)
    if isinstance(exc, ServerSpecError):
        return _error(422, "invalid", exc.message, field=exc.field)
    if isinstance(exc, agent_store.StoreNotFound):
        return _error(404, exc.code, exc.message)
    if isinstance(exc, agent_store.StoreConflict):
        return _error(409, exc.code, exc.message)
    if isinstance(exc, agent_store.AgentStoreError):
        return _error(400, exc.code, exc.message)
    logger.exception("MCP management request failed")
    return _error(500, "internal_error", "The request failed; see the server log")


def _server_not_found() -> Exception:
    return agent_store.StoreNotFound("server_not_found", "MCP server not found")


# ── Request models ────────────────────────────────────────────────


class SecretInput(BaseModel):
    """A write-only secret: keep the saved value, replace it or clear it."""

    model_config = ConfigDict(extra="forbid")

    action: Literal["keep", "replace", "clear"] = "keep"
    value: Annotated[str, Field(max_length=MAX_TOKEN_LENGTH)] | None = None


class EnvVarInput(BaseModel):
    """One environment variable; ``value`` omitted keeps the saved value."""

    model_config = ConfigDict(extra="forbid")

    name: Annotated[str, Field(min_length=1, max_length=128)]
    value: Annotated[str, Field(max_length=32 * 1024)] | None = None


ToolNames = Annotated[
    list[Annotated[str, Field(min_length=1, max_length=128)]],
    Field(max_length=MAX_FILTER_NAMES),
]


class _ServerBase(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Annotated[str, Field(min_length=1, max_length=MAX_NAME_LENGTH)]
    include_tools: ToolNames = []
    exclude_tools: ToolNames = []
    active: bool = True


class StdioServerInput(_ServerBase):
    transport: Literal["stdio"]
    command: Annotated[str, Field(min_length=1, max_length=MAX_COMMAND_LENGTH)]
    args: Annotated[
        list[Annotated[str, Field(max_length=MAX_ARG_LENGTH)]],
        Field(max_length=MAX_ARGS),
    ] = []
    cwd: Annotated[str, Field(max_length=MAX_ARG_LENGTH)] | None = None
    env: Annotated[list[EnvVarInput], Field(max_length=MAX_ENV_VARS)] = []


class HttpServerInput(_ServerBase):
    transport: Literal["streamable_http"]
    url: Annotated[str, Field(min_length=1, max_length=MAX_URL_LENGTH)]
    auth: Literal["none", "bearer"] = "none"
    token: SecretInput | None = None


ServerInput = Annotated[
    StdioServerInput | HttpServerInput, Field(discriminator="transport")
]


class ServerUpdate(BaseModel):
    """Full replacement of a server's definition (``PUT``)."""

    model_config = ConfigDict(extra="forbid")

    server: ServerInput
    expected_revision: int | None = None


class ServerPatch(BaseModel):
    """Rename or (de)activate a server without touching its connection."""

    model_config = ConfigDict(extra="forbid")

    name: Annotated[str, Field(min_length=1, max_length=MAX_NAME_LENGTH)] | None = None
    active: bool | None = None
    expected_revision: int | None = None


class PackageUpdateInput(BaseModel):
    """Pin a managed server's npm or PyPI package to another release."""

    model_config = ConfigDict(extra="forbid")

    version: Annotated[str, Field(min_length=1, max_length=64)]
    expected_revision: int | None = None


class DraftTest(BaseModel):
    """Test unsaved form values; ``server_id`` supplies kept secrets."""

    model_config = ConfigDict(extra="forbid")

    server: ServerInput
    server_id: str | None = None


class ToolGrant(BaseModel):
    """``all`` grants every permitted tool; ``selected`` exactly ``names``."""

    model_config = ConfigDict(extra="forbid")

    mode: Literal["all", "selected"]
    names: ToolNames = []


class AttachmentInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    active: bool | None = None
    tools: ToolGrant | None = None


class CreateAndAttach(BaseModel):
    model_config = ConfigDict(extra="forbid")

    server: ServerInput
    active: bool = True
    tools: ToolGrant | None = None


# ── Conversions ───────────────────────────────────────────────────


def _spec_from_input(body: StdioServerInput | HttpServerInput) -> ServerSpec:
    if isinstance(body, StdioServerInput):
        return build_spec(
            name=body.name,
            transport="stdio",
            command=body.command,
            args=body.args,
            cwd=body.cwd,
            env_keys=[var.name for var in body.env],
            include_tools=body.include_tools,
            exclude_tools=body.exclude_tools,
        )
    spec = build_spec(
        name=body.name,
        transport="streamable_http",
        url=body.url,
        auth=body.auth,
        include_tools=body.include_tools,
        exclude_tools=body.exclude_tools,
    )
    # The query string often carries an API key: it is kept with the secrets.
    base, _ = split_url_query(spec.url)
    return dataclasses.replace(spec, url=base)


def _secrets_from_input(
    body: StdioServerInput | HttpServerInput, saved: ServerSecrets | None
) -> ServerSecrets:
    """Merge write-only secret inputs with the saved secrets."""
    saved = saved or ServerSecrets()
    if isinstance(body, StdioServerInput):
        env: dict[str, str] = {}
        names = [var.name for var in body.env]
        if len(set(names)) != len(names):
            raise ServerSpecError("env", "variable names must be unique")
        for var in body.env:
            if var.value is None:
                if var.name not in saved.env:
                    raise ServerSpecError(
                        f"env.{var.name}", "has no saved value; enter one"
                    )
                env[var.name] = saved.env[var.name]
            else:
                env[var.name] = var.value
        return ServerSecrets(env=validate_env(env))
    _, raw_query = split_url_query(validate_url(body.url))
    query = merge_url_query(raw_query, saved.query) or None
    if body.auth == "none":
        return ServerSecrets(query=query)
    action = body.token.action if body.token else "keep"
    if action == "replace":
        if not body.token or not body.token.value:
            raise ServerSpecError("token", "enter the new token")
        return ServerSecrets(token=validate_token(body.token.value), query=query)
    if action == "clear":
        raise ServerSpecError(
            "token", "a bearer token is required; choose no authentication instead"
        )
    if not saved.token:
        raise ServerSpecError("token", "enter a bearer token")
    return ServerSecrets(token=saved.token, query=query)


def _same_target(draft: ServerSpec, saved: ServerSpec) -> bool:
    """True when *draft* starts the command, or reaches the endpoint, *saved* does.

    A draft test may reuse a saved server's secrets only for that server:
    otherwise a saved bearer token or env value could be sent to any URL or
    command the request names. URLs compare as httpx (the transport) parses
    them; the query string is not compared (it carries secrets, not the
    destination).
    """
    if draft.transport != saved.transport:
        return False
    if draft.transport == "stdio":
        return (draft.command, draft.args, draft.cwd) == (
            saved.command,
            saved.args,
            saved.cwd,
        )
    import httpx

    try:
        new, old = httpx.URL(draft.url), httpx.URL(saved.url)
    except httpx.InvalidURL:
        return False
    return (new.scheme, new.host, new.port, new.path) == (
        old.scheme,
        old.host,
        old.port,
        old.path,
    )


def _check_policy(runtime: McpRuntime, spec: ServerSpec) -> dict[str, str] | None:
    try:
        runtime.policy.check_spec(spec)
    except PolicyError as exc:
        return {"code": exc.code, "message": exc.message}
    return None


def _status_json(status: ServerStatus, *, active: bool) -> dict[str, Any]:
    data = status.to_json()
    if not active:
        data["state"] = "inactive"
    return data


def _agent_refs(
    manager: Any, server_id: str, *, config_name: str | None = None
) -> list[dict[str, Any]]:
    """The tool-using agents granted a server (active or turned off).

    *config_name* names a ``[tools.mcp] servers`` entry instead of a
    UI-managed server.
    """
    from alp.agents.tool_resolver import agent_supports_tools

    agents = {agent["id"]: agent for agent in manager.list_agents()}
    grants = (
        manager.config_mcp_grantees(config_name)
        if config_name is not None
        else manager.list_mcp_bindings(server_id=server_id)
    )
    refs: list[dict[str, Any]] = []
    for binding in grants:
        agent = agents.get(binding["agent_id"])
        if agent is None or not agent_supports_tools(agent.get("agent_type", "")):
            continue
        refs.append(
            {"id": agent["id"], "name": agent["name"], "active": binding["active"]}
        )
    return sorted(refs, key=lambda ref: ref["name"].lower())


def _actor(request: Request) -> str:
    """Who made a change, for the agent's revision log."""
    from alp.server.operator import request_operator

    session = request_operator(request)
    return f"operator:{session.operator_id}" if session is not None else "api"


def _managed_server_json(
    runtime: McpRuntime, manager: Any, row: dict[str, Any], *, with_agents: bool = True
) -> dict[str, Any]:
    try:
        spec = runtime.spec_for_row(row)
    except ServerSpecError:
        spec = None
    secrets = (
        _secret_store(runtime).get(row.get("secret_ref"))
        if row.get("secret_ref")
        else ServerSecrets()
    )
    data: dict[str, Any] = {
        "id": row["id"],
        "name": row["name"],
        "source": "managed",
        "read_only": False,
        "transport": row["transport"],
        "active": row["active"],
        "revision": row["revision"],
        "include_tools": list(spec.include_tools) if spec else [],
        "exclude_tools": list(spec.exclude_tools) if spec else [],
        "status": _status_json(runtime.status(row["id"]), active=row["active"]),
        "policy_error": _check_policy(runtime, spec) if spec else None,
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }
    if spec is not None and spec.transport == "stdio":
        data.update(
            command=spec.command,
            args=list(spec.args),
            cwd=spec.cwd,
            env=[
                {"name": key, "has_value": key in secrets.env} for key in spec.env_keys
            ],
        )
    elif spec is not None:
        data.update(
            url=display_url(join_url_query(spec.url, secrets.query)),
            auth=spec.auth,
            has_token=bool(secrets.token),
        )
    if with_agents:
        data["agents"] = _agent_refs(manager, row["id"])
    return data


def _config_server_json(
    runtime: McpRuntime, key: str, manager: Any = None
) -> dict[str, Any]:
    server = runtime.config_server(key)
    assert server is not None
    spec = server.spec
    data: dict[str, Any] = {
        "id": key,
        "name": spec.name,
        "source": "config",
        "read_only": True,
        "transport": spec.transport,
        "active": True,
        "revision": None,
        "include_tools": list(spec.include_tools),
        "exclude_tools": list(spec.exclude_tools),
        "status": _status_json(runtime.status(key), active=True),
        "policy_error": None,
        # Agents granted this entry; None when agent management is off.
        "agents": (
            _agent_refs(manager, key, config_name=spec.name)
            if manager is not None
            else None
        ),
    }
    if spec.transport == "stdio":
        # Arguments of operator-configured servers may hold credentials
        # (connection strings); only the program name is shown.
        data.update(
            command=spec.command.rsplit("/", 1)[-1],
            args=None,
            arg_count=len(spec.args),
            cwd=None,
            env=[{"name": key, "has_value": True} for key in spec.env_keys],
        )
    else:
        data.update(
            url=display_url(spec.url, origin_only=True),
            auth=spec.auth,
            has_token=bool(server.secrets.token),
        )
    return data


# ── Write helpers ─────────────────────────────────────────────────


def _store_new_secrets(
    runtime: McpRuntime, server_id: str, secrets: ServerSecrets
) -> str | None:
    if secrets.is_empty():
        return None
    store = _secret_store(runtime)
    ref = store.new_ref(server_id)
    store.put(ref, secrets)
    return ref


def _create_server(
    runtime: McpRuntime,
    manager: Any,
    body: StdioServerInput | HttpServerInput,
    *,
    attach_agent_id: str | None = None,
    binding_active: bool = True,
    tool_selection: list[str] | None = None,
) -> dict[str, Any]:
    runtime.policy.require_management()
    spec = _spec_from_input(body)
    runtime.policy.check_spec(spec)
    secrets = _secrets_from_input(body, None)
    server_id = uuid.uuid4().hex[:12]
    ref = _store_new_secrets(runtime, server_id, secrets)
    try:
        row = manager.create_mcp_server(
            server_id=server_id,
            name=spec.name,
            transport=spec.transport,
            config=spec.to_config(),
            secret_ref=ref,
            active=body.active,
            attach_agent_id=attach_agent_id,
            binding_active=binding_active,
            tool_selection=tool_selection,
        )
    except BaseException:
        _secret_store(runtime).delete(ref)
        raise
    runtime.invalidate(server_id, state="unchecked" if body.active else "inactive")
    return row


def _grant_selection(grant: ToolGrant | None) -> Any:
    if grant is None:
        return None
    return None if grant.mode == "all" else list(grant.names)


# ── Server routes ─────────────────────────────────────────────────


def create_mcp_router() -> APIRouter:
    router = APIRouter(prefix="/v1/mcp", tags=["mcp"])

    @router.get("/policy")
    def get_policy(request: Request):
        return _runtime(request).policy.describe()

    @router.get("/servers")
    def list_servers(request: Request):
        runtime = _runtime(request)
        manager = getattr(request.app.state, "agent_manager", None)
        servers: list[dict[str, Any]] = []
        if manager is not None:
            servers.extend(
                _managed_server_json(runtime, manager, row)
                for row in manager.list_mcp_servers()
            )
        servers.extend(
            _config_server_json(runtime, server.key, manager)
            for server in runtime.config_servers()
        )
        return {"servers": servers, "policy": runtime.policy.describe()}

    @router.post("/servers", status_code=201)
    def create_server(body: ServerInput, request: Request):
        require_operator(request)
        runtime = _runtime(request)
        manager = _manager(request)
        try:
            row = _create_server(runtime, manager, body)
            return _managed_server_json(runtime, manager, row)
        except Exception as exc:
            raise _map_error(exc) from None

    @router.post("/servers/test")
    def test_draft(body: DraftTest, request: Request):
        # Testing a stdio draft runs its command, and a server_id hands the
        # draft a saved server's secrets: both need the operator, as saving
        # the same draft would.
        if isinstance(body.server, StdioServerInput) or body.server_id:
            require_operator(request)
        runtime = _runtime(request)
        try:
            runtime.policy.require_management()
            spec = _spec_from_input(body.server)
            saved = None
            elsewhere = False
            if body.server_id:
                manager = _manager(request)
                row = manager.get_mcp_server(body.server_id)
                if row is None:
                    raise _server_not_found()
                elsewhere = not _same_target(spec, runtime.spec_for_row(row))
                if not elsewhere:
                    saved = _secret_store(runtime).get(row.get("secret_ref"))
            try:
                secrets = _secrets_from_input(body.server, saved)
            except ServerSpecError as exc:
                if elsewhere:
                    raise ServerSpecError(
                        exc.field,
                        f"{exc.message} (saved secrets are only reused for the "
                        "saved server's command or URL)",
                    ) from None
                raise
            runtime.policy.check_spec(spec)
        except Exception as exc:
            raise _map_error(exc) from None
        return runtime.test(spec, secrets)

    @router.get("/servers/{server_id}")
    def get_server(server_id: str, request: Request):
        runtime = _runtime(request)
        if runtime.config_server(server_id) is not None:
            return _config_server_json(
                runtime,
                server_id,
                getattr(request.app.state, "agent_manager", None),
            )
        manager = _manager(request)
        row = manager.get_mcp_server(server_id)
        if row is None:
            raise _error(404, "server_not_found", "MCP server not found")
        return _managed_server_json(runtime, manager, row)

    def _require_managed(runtime: McpRuntime, server_id: str) -> None:
        if runtime.config_server(server_id) is not None:
            raise _error(
                409,
                "read_only",
                "This server is defined in config.toml; edit it there",
            )

    @router.put("/servers/{server_id}")
    def replace_server(server_id: str, body: ServerUpdate, request: Request):
        require_operator(request)
        runtime = _runtime(request)
        manager = _manager(request)
        _require_managed(runtime, server_id)
        store = _secret_store(runtime)
        new_ref: str | None = None
        try:
            runtime.policy.require_management()
            row = manager.get_mcp_server(server_id)
            if row is None:
                raise _server_not_found()
            spec = _spec_from_input(body.server)
            runtime.policy.check_spec(spec)
            saved = store.get(row.get("secret_ref"))
            secrets = _secrets_from_input(body.server, saved)
            secret_ref: str | None = row.get("secret_ref")
            if secrets != saved:
                new_ref = _store_new_secrets(runtime, server_id, secrets)
                secret_ref = new_ref
            updated, replaced = manager.update_mcp_server(
                server_id,
                expected_revision=body.expected_revision,
                name=spec.name,
                config=spec.to_config(),
                secret_ref=secret_ref,
                active=body.server.active,
            )
        except Exception as exc:
            store.delete(new_ref)
            raise _map_error(exc) from None
        store.delete(replaced)
        if updated["revision"] != row["revision"]:
            runtime.invalidate(
                server_id, state="unchecked" if updated["active"] else "inactive"
            )
        return _managed_server_json(runtime, manager, updated)

    @router.patch("/servers/{server_id}")
    def patch_server(server_id: str, body: ServerPatch, request: Request):
        require_operator(request)
        runtime = _runtime(request)
        manager = _manager(request)
        _require_managed(runtime, server_id)
        try:
            runtime.policy.require_management()
            row = manager.get_mcp_server(server_id)
            if row is None:
                raise _server_not_found()
            name = None
            if body.name is not None:
                from alp.mcp.specs import validate_name

                name = validate_name(body.name)
            if body.active:
                runtime.policy.check_spec(runtime.spec_for_row(row))
            updated, _ = manager.update_mcp_server(
                server_id,
                expected_revision=body.expected_revision,
                name=name,
                active=body.active,
            )
        except Exception as exc:
            raise _map_error(exc) from None
        if updated["revision"] != row["revision"]:
            runtime.invalidate(
                server_id, state="unchecked" if updated["active"] else "inactive"
            )
        return _managed_server_json(runtime, manager, updated)

    @router.delete("/servers/{server_id}")
    def delete_server(server_id: str, request: Request):
        require_operator(request)
        runtime = _runtime(request)
        manager = _manager(request)
        _require_managed(runtime, server_id)
        try:
            agents = _agent_refs(manager, server_id)
            removed, _agent_ids = manager.delete_mcp_server(
                server_id, actor=_actor(request)
            )
        except Exception as exc:
            raise _map_error(exc) from None
        runtime.forget(server_id)
        try:
            _secret_store(runtime).delete(removed.get("secret_ref"))
        except Exception:
            # The catalog row is gone; the orphaned secret is removed by the
            # next startup's cleanup.
            logger.warning("Failed to delete MCP server secret", exc_info=True)
        return {
            "deleted": server_id,
            "detached_agents": [ref for ref in agents if ref["active"]],
        }

    @router.post("/servers/{server_id}/test")
    def test_server(server_id: str, request: Request):
        runtime = _runtime(request)
        config_server = runtime.config_server(server_id)
        if config_server is not None:
            report = runtime.test(
                config_server.spec, config_server.secrets, enforce_policy=False
            )
            runtime.record_test(server_id, None, report)
            return report
        manager = _manager(request)
        row = manager.get_mcp_server(server_id)
        if row is None:
            raise _error(404, "server_not_found", "MCP server not found")
        try:
            runtime.policy.require_management()
            spec = runtime.spec_for_row(row)
        except Exception as exc:
            raise _map_error(exc) from None
        secrets = _secret_store(runtime).get(row.get("secret_ref"))
        report = runtime.test(spec, secrets)
        runtime.record_test(server_id, row["revision"], report)
        return report

    @router.post("/servers/{server_id}/refresh")
    def refresh_server(server_id: str, request: Request):
        runtime = _runtime(request)
        if runtime.config_server(server_id) is not None:
            runtime.refresh(server_id)
            return _config_server_json(
                runtime,
                server_id,
                getattr(request.app.state, "agent_manager", None),
            )
        manager = _manager(request)
        try:
            runtime.policy.require_management()
            runtime.refresh(server_id)
        except KeyError:
            raise _error(404, "server_not_found", "MCP server not found") from None
        except ServerUnavailableError as exc:
            raise _error(409, "server_inactive", str(exc)) from None
        except Exception as exc:
            raise _map_error(exc) from None
        row = manager.get_mcp_server(server_id)
        if row is None:
            raise _error(404, "server_not_found", "MCP server not found")
        return _managed_server_json(runtime, manager, row)

    @router.post("/updates/check")
    def check_updates(request: Request):
        """Look up every server package's newest eligible release.

        Asks the public npm and PyPI registries, so it runs only when
        someone asks (docs/telemetry.md). Nothing is changed.
        """
        from datetime import UTC, datetime

        from alp.mcp.updates import (
            check_servers,
            managed_packages,
            min_age_days,
            runtime_config_packages,
        )

        runtime = _runtime(request)
        try:
            runtime.policy.require_management()
        except PolicyError as exc:
            raise _map_error(exc) from None
        config = getattr(request.app.state, "config", None)
        mcp_cfg = getattr(getattr(config, "tools", None), "mcp", None)
        days = min_age_days(mcp_cfg)
        manager = getattr(request.app.state, "agent_manager", None)
        servers = managed_packages(manager) if manager is not None else []
        servers.extend(runtime_config_packages(runtime))
        statuses = check_servers(servers, min_age_days=days)
        return {
            "checked_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "auto_update": bool(getattr(mcp_cfg, "auto_update", False)),
            "min_age_days": days,
            "servers": [status.to_json() for status in statuses],
        }

    @router.post("/servers/{server_id}/update")
    def update_server_package(
        server_id: str, body: PackageUpdateInput, request: Request
    ):
        """Pin a managed server's package to ``version`` (a catalog edit)."""
        from alp.mcp.updates import UpdateError, update_managed_server

        require_operator(request)
        runtime = _runtime(request)
        manager = _manager(request)
        _require_managed(runtime, server_id)
        try:
            updated = update_managed_server(
                runtime,
                server_id,
                body.version,
                expected_revision=body.expected_revision,
            )
        except UpdateError as exc:
            raise _error(
                422 if exc.field else 400, exc.code, exc.message, field=exc.field
            ) from None
        except Exception as exc:
            raise _map_error(exc) from None
        return _managed_server_json(runtime, manager, updated)

    return router


# ── Agent attachment routes ───────────────────────────────────────


def _effective(
    *,
    supports_tools: bool,
    opted_out: bool,
    policy: McpPolicy,
    binding: dict[str, Any],
    row: dict[str, Any],
    policy_error: dict[str, str] | None,
    status: ServerStatus,
    granted_count: int | None,
) -> tuple[str, str | None]:
    """Return ``(state, reason)`` for one attachment, most important first."""
    if not supports_tools:
        return "unsupported", "This agent type does not use tools"
    if opted_out:
        return "opted_out", "The agent's config sets mcp_tools = false"
    if not policy.management_enabled:
        return "management_off", "MCP server management is turned off"
    if not binding["active"]:
        return "attachment_inactive", None
    if not row["active"]:
        return "server_inactive", None
    if policy_error:
        return "blocked", policy_error["message"]
    if status.state == "error":
        return "unavailable", status.error
    if binding["tool_selection"] is not None and not binding["tool_selection"]:
        return "no_tools", "No tools are selected for this agent"
    if granted_count == 0:
        return "no_tools", "The server's filters leave no tools for this agent"
    if status.state in ("unchecked", "connecting", "inactive"):
        return "unchecked", None
    return "active", None


def _attachment_json(
    runtime: McpRuntime,
    manager: Any,
    agent: dict[str, Any],
    binding: dict[str, Any],
    *,
    supports_tools: bool,
) -> dict[str, Any] | None:
    row = manager.get_mcp_server(binding["server_id"])
    if row is None:
        return None
    try:
        spec = runtime.spec_for_row(row)
    except ServerSpecError:
        spec = None
    policy_error = _check_policy(runtime, spec) if spec else None
    status = runtime.status(row["id"])
    selection = binding["tool_selection"]
    tools: list[dict[str, Any]] | None = None
    granted_count: int | None = None
    if status.tools is not None and spec is not None:
        tools = []
        known = set()
        for tool in status.tools:
            name = tool["name"]
            known.add(name)
            permitted = spec.permits(name)
            tools.append(
                {
                    **tool,
                    "permitted_by_server": permitted,
                    "granted": permitted and (selection is None or name in selection),
                    "available": True,
                }
            )
        for name in selection or []:
            if name not in known:
                tools.append(
                    {
                        "name": name,
                        "title": "",
                        "description": "",
                        "permitted_by_server": spec.permits(name),
                        "granted": False,
                        "available": False,
                    }
                )
        granted_count = sum(1 for tool in tools if tool["granted"])
    state, reason = _effective(
        supports_tools=supports_tools,
        opted_out=(agent.get("config") or {}).get("mcp_tools", True) is False,
        policy=runtime.policy,
        binding=binding,
        row=row,
        policy_error=policy_error,
        status=status,
        granted_count=granted_count,
    )
    return {
        "server_id": row["id"],
        "server_name": row["name"],
        "transport": row["transport"],
        "server_active": row["active"],
        "server_status": _status_json(status, active=row["active"]),
        "active": binding["active"],
        "tools_mode": "all" if selection is None else "selected",
        "selected_tools": selection,
        "tools": tools,
        "effective_state": state,
        "effective_reason": reason,
        "shared_with": [
            ref
            for ref in _agent_refs(manager, row["id"])
            if ref["id"] != agent["id"] and ref["active"]
        ],
        "created_at": binding["created_at"],
        "updated_at": binding["updated_at"],
    }


def create_agent_mcp_router() -> APIRouter:
    router = APIRouter(
        prefix="/v1/managed-agents/{agent_id}/mcp-servers", tags=["managed-agents"]
    )

    def _agent(manager: Any, agent_id: str) -> dict[str, Any]:
        agent = manager.get_agent(agent_id)
        if agent is None:
            raise _error(404, "agent_not_found", "Agent not found")
        return agent

    def _view(
        runtime: McpRuntime, manager: Any, agent: dict[str, Any]
    ) -> dict[str, Any]:
        from alp.agents.tool_resolver import agent_supports_tools

        supports_tools = agent_supports_tools(agent.get("agent_type", ""))
        # Access is explicit: attachments are the agent's grants; every other
        # server is listed as available to attach.
        bindings = {
            binding["server_id"]: binding
            for binding in manager.list_mcp_bindings(agent_id=agent["id"])
        }
        attachments: list[dict[str, Any]] = []
        available: list[dict[str, Any]] = []
        for row in manager.list_mcp_servers():
            binding = bindings.get(row["id"])
            if binding is None:
                available.append(
                    {
                        "server_id": row["id"],
                        "server_name": row["name"],
                        "transport": row["transport"],
                        "server_active": row["active"],
                    }
                )
                continue
            item = _attachment_json(
                runtime, manager, agent, binding, supports_tools=supports_tools
            )
            if item is not None:
                attachments.append(item)
        config_grants = {
            grant["server_name"]: grant
            for grant in manager.grants(agent["id"]).config_mcp
        }
        config_servers = []
        for server in runtime.config_servers():
            data = _config_server_json(runtime, server.key)
            grant = config_grants.get(server.spec.name.strip().lower())
            data["grant"] = (
                None
                if grant is None
                else {
                    "active": grant["active"],
                    "tools_mode": "all"
                    if grant["tool_selection"] is None
                    else "selected",
                    "selected_tools": grant["tool_selection"],
                }
            )
            config_servers.append(data)
        config = agent.get("config") or {}
        return {
            "agent_id": agent["id"],
            "revision": agent["revision"],
            "archived": agent["status"] == "archived",
            "supports_tools": supports_tools,
            "mcp_opt_out": config.get("mcp_tools", True) is False,
            "policy": runtime.policy.describe(),
            "attachments": attachments,
            "available_servers": available,
            "config_servers": config_servers,
        }

    @router.get("")
    def list_attachments(agent_id: str, request: Request):
        runtime = _runtime(request)
        manager = _manager(request)
        return _view(runtime, manager, _agent(manager, agent_id))

    @router.post("", status_code=201)
    def create_and_attach(agent_id: str, body: CreateAndAttach, request: Request):
        require_operator(request)
        runtime = _runtime(request)
        manager = _manager(request)
        _agent(manager, agent_id)
        try:
            row = _create_server(
                runtime,
                manager,
                body.server,
                attach_agent_id=agent_id,
                binding_active=body.active,
                tool_selection=_grant_selection(body.tools),
            )
        except Exception as exc:
            raise _map_error(exc) from None
        agent = _agent(manager, agent_id)
        binding = manager.get_mcp_binding(agent_id, row["id"])
        from alp.agents.tool_resolver import agent_supports_tools

        return _attachment_json(
            runtime,
            manager,
            agent,
            binding,
            supports_tools=agent_supports_tools(agent.get("agent_type", "")),
        )

    @router.put("/{server_id}")
    def attach(
        agent_id: str,
        server_id: str,
        body: AttachmentInput,
        request: Request,
        response: Response,
    ):
        require_operator(request)
        runtime = _runtime(request)
        manager = _manager(request)
        try:
            runtime.policy.require_management()
            kwargs: dict[str, Any] = {}
            if body.active is not None:
                kwargs["active"] = body.active
            if body.tools is not None:
                kwargs["tool_selection"] = _grant_selection(body.tools)
            binding, created = manager.upsert_mcp_binding(
                agent_id, server_id, actor=_actor(request), **kwargs
            )
        except Exception as exc:
            raise _map_error(exc) from None
        response.status_code = 201 if created else 200
        agent = _agent(manager, agent_id)
        from alp.agents.tool_resolver import agent_supports_tools

        return _attachment_json(
            runtime,
            manager,
            agent,
            binding,
            supports_tools=agent_supports_tools(agent.get("agent_type", "")),
        )

    @router.delete("/{server_id}")
    def detach(agent_id: str, server_id: str, request: Request):
        require_operator(request)
        manager = _manager(request)
        _agent(manager, agent_id)
        # Revokes the grant: the agent loses the server's tools at once.
        try:
            detached = manager.delete_mcp_binding(
                agent_id, server_id, actor=_actor(request)
            )
        except Exception as exc:
            raise _map_error(exc) from None
        if not detached:
            raise _error(
                404, "attachment_not_found", "This agent is not granted the server"
            )
        return {"detached": server_id, "agent_id": agent_id}

    @router.put("/config/{server_name}")
    def grant_config_server(
        agent_id: str,
        server_name: str,
        body: AttachmentInput,
        request: Request,
    ):
        """Grant a ``[tools.mcp] servers`` entry, by name, or update the grant."""
        from alp.agents.grants import KEEP, AgentChanges, ConfigMcpChange

        require_operator(request)
        runtime = _runtime(request)
        manager = _manager(request)
        _agent(manager, agent_id)
        if runtime.config_server_key(server_name) is None:
            raise _error(404, "server_not_found", "No configured server by that name")
        change = ConfigMcpChange(
            server_name,
            active=body.active,
            tool_selection=KEEP if body.tools is None else _grant_selection(body.tools),
        )
        try:
            manager.apply_changes(
                agent_id,
                AgentChanges(config_mcp=(change,)),
                expected_revision=None,
                actor=_actor(request),
            )
        except Exception as exc:
            raise _map_error(exc) from None
        return _view(runtime, manager, _agent(manager, agent_id))

    @router.delete("/config/{server_name}")
    def revoke_config_server(agent_id: str, server_name: str, request: Request):
        from alp.agents.grants import AgentChanges, ConfigMcpChange

        require_operator(request)
        runtime = _runtime(request)
        manager = _manager(request)
        _agent(manager, agent_id)
        wanted = server_name.strip().lower()
        if not any(
            g["server_name"] == wanted for g in manager.grants(agent_id).config_mcp
        ):
            raise _error(
                404, "attachment_not_found", "This agent is not granted the server"
            )
        try:
            manager.apply_changes(
                agent_id,
                AgentChanges(config_mcp=(ConfigMcpChange(wanted, remove=True),)),
                expected_revision=None,
                actor=_actor(request),
            )
        except Exception as exc:
            raise _map_error(exc) from None
        return _view(runtime, manager, _agent(manager, agent_id))

    return router


__all__ = ["create_agent_mcp_router", "create_mcp_router", "get_mcp_runtime"]

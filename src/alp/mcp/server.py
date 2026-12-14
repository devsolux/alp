"""ALP's inbound MCP server: native ALP tools for external MCP clients.

:class:`MCPServer` is the transport-independent core shared by both wire
bindings, :mod:`alp.mcp.stdio_server` and :mod:`alp.mcp.http_server`. It
speaks only :data:`~alp.mcp.protocol.PROTOCOL_VERSION`:

* every request must carry ``_meta`` with that protocol version and the
  client's capabilities; nothing depends on an earlier request;
* ``server/discover``, ``tools/list`` and ``tools/call`` are implemented;
  ``initialize`` is answered with an UnsupportedProtocolVersion error naming
  the supported revision, and every other method (``ping`` included) with
  ``Method not found``;
* every result carries ALP's identity in
  ``_meta["io.modelcontextprotocol/serverInfo"]`` (:mod:`alp.mcp.identity`).

Which tools are served is decided by :func:`select_tools`, from an explicit
list of names and ALP's existing effect classification and capability
floors. A tool call runs through :class:`~alp.tools._stubs.ToolExecutor`
with the same rate limit, capability policy, taint and approval checks as an
agent's call, in a fresh :class:`~alp.core.run_context.RunContext` per
request. That run has no approver: a call that would need the operator's
approval fails closed, which is why :func:`select_tools` only admits tools
that need none.
"""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from alp.core.events import EventBus
from alp.core.run_context import ACTOR_API, Actor, RunContext
from alp.core.types import ToolCall
from alp.mcp import identity
from alp.mcp.protocol import (
    INTERNAL_ERROR,
    INVALID_PARAMS,
    INVALID_REQUEST,
    LEGACY_HANDSHAKE_METHODS,
    META_SERVER_INFO,
    METHOD_NOT_FOUND,
    PROTOCOL_VERSION,
    RESULT_COMPLETE,
    MCPResponse,
    check_request_meta,
    is_request_id,
    response_kind,
    unsupported_version_error,
)
from alp.mcp.schema import check_schema, validate
from alp.tools._stubs import BaseTool, ToolExecutor, is_control_tool

logger = logging.getLogger(__name__)

# Tools served when the operator names none: pure, local and read-only.
DEFAULT_EXPOSED_TOOLS: tuple[str, ...] = ("calculator", "think")
# Cache hints for ``server/discover`` and ``tools/list``. The tool set is
# fixed for the process's lifetime, but restarting with other options changes
# it, so clients re-read it every five minutes. ``private``: a shared cache
# must not hand one caller's list to another.
LIST_TTL_MS = 300_000
CACHE_SCOPE = "private"
# Upper bound for the text one tool result returns.
MAX_RESULT_CHARS = 1_000_000

SERVER_METHODS = frozenset({"server/discover", "tools/list", "tools/call"})
_MCP_TOOL_IDS = frozenset({"mcp_adapter", "mcp_config", "mcp_managed"})
# Tools ALP classifies as reads (they change nothing on this machine) that can
# still act on a remote system: an HTTP POST, a click or typing in a page.
_REMOTE_ACTION_TOOLS = frozenset({"http_request", "browser_click", "browser_type"})


@dataclass(frozen=True)
class Rejection:
    """A request refused before dispatch, with the HTTP status to use."""

    response: MCPResponse
    http_status: int


# ── Exposure policy ─────────────────────────────────────────────────


def _in_tree(tool: BaseTool) -> bool:
    module = type(tool).__module__
    return module == "alp" or module.startswith("alp.")


def exposure_problem(
    tool: BaseTool,
    *,
    execution_policy: Any = None,
    unauthenticated_network: bool = False,
) -> str | None:
    """Why *tool* may not be served over MCP, or ``None`` when it may.

    Served tools are ALP's own read-only tools that need no operator approval
    (an MCP request has nobody to ask). Over an unauthenticated network
    binding, a tool must also need no capability at all, so it cannot read
    files, memory or the network on the caller's behalf.
    """
    from alp.security.capabilities import canonical_tool_capabilities
    from alp.security.effects import Effect, approval_reason, classify_effect

    if not _in_tree(tool):
        return "only ALP's own tools can be served"
    if is_control_tool(tool):
        return "operator control tools are never served"
    if getattr(tool, "tool_id", "") in _MCP_TOOL_IDS:
        return "tools of external MCP servers are not re-exported"
    if type(tool).__module__.startswith("alp.skills."):
        return "skills are not served"
    if (tool.spec.metadata or {}).get("connector_id"):
        return "connector tools are not served"
    if callable(getattr(tool, "resolve_call", None)):
        return "tools that run other tools are not served"
    if callable(getattr(tool, "effect_for", None)):
        return "tools whose effect depends on the call are not served"
    if tool.spec.name in _REMOTE_ACTION_TOOLS:
        return "it can change data on remote systems"
    info = classify_effect(tool, {}, execution_policy)
    if info.effect is not Effect.READ:
        return f"its effect is {info.effect.value}; only read-only tools are served"
    if approval_reason(tool, info, execution_policy):
        return "it needs the operator's approval"
    if unauthenticated_network:
        needed = sorted(
            {
                str(getattr(cap, "value", cap))
                for cap in [
                    *tool.spec.required_capabilities,
                    *canonical_tool_capabilities(tool),
                ]
            }
        )
        if needed:
            return (
                f"it needs {', '.join(needed)}, which an unauthenticated HTTP "
                "client may not use"
            )
    problem = check_schema(tool.spec.parameters)
    if problem:
        return f"its input schema is not usable ({problem})"
    return None


def select_tools(
    catalog: Iterable[BaseTool],
    names: Sequence[str],
    *,
    execution_policy: Any = None,
    unauthenticated_network: bool = False,
) -> tuple[list[BaseTool], dict[str, str]]:
    """Pick the tools named in *names* that may be served.

    Returns the tools (in name order) and, for every refused name, why.
    """
    by_name = {tool.spec.name: tool for tool in catalog}
    chosen: dict[str, BaseTool] = {}
    refused: dict[str, str] = {}
    for name in names:
        tool = by_name.get(name)
        if tool is None:
            refused[name] = "no such tool"
            continue
        problem = exposure_problem(
            tool,
            execution_policy=execution_policy,
            unauthenticated_network=unauthenticated_network,
        )
        if problem:
            refused[name] = problem
        else:
            chosen[name] = tool
    return [chosen[name] for name in sorted(chosen)], refused


# ── Server core ─────────────────────────────────────────────────────


class MCPServer:
    """The protocol core of ALP's MCP server. See the module docstring.

    *tools* are served as given; build them with :func:`select_tools`.
    *binding* names the wire binding (``stdio``, ``http``) in the executor's
    agent id and the run's actor, so audit records show where a call came
    from. The JSON-RPC id and any client-supplied ``clientInfo`` are not an
    identity and are never used as one.
    """

    def __init__(
        self,
        tools: Sequence[BaseTool],
        *,
        binding: str = "stdio",
        bus: EventBus | None = None,
        capability_policy: Any | None = None,
        rate_limiter: Any | None = None,
        execution_policy: Any | None = None,
    ) -> None:
        self._binding = binding
        self._agent_id = f"mcp:{binding}"
        self._actor = Actor(kind=ACTOR_API, id=self._agent_id)
        self._tools: dict[str, BaseTool] = {}
        for tool in sorted(tools, key=lambda t: t.spec.name):
            problem = check_schema(tool.spec.parameters)
            if problem:
                logger.warning(
                    "Not serving %s over MCP: its input schema is not usable (%s)",
                    tool.spec.name,
                    problem,
                )
                continue
            self._tools[tool.spec.name] = tool
        self._executor = ToolExecutor(
            list(self._tools.values()),
            bus,
            capability_policy=capability_policy,
            rate_limiter=rate_limiter,
            agent_id=self._agent_id,
            execution_policy=execution_policy,
        )
        self._tool_list = [self._describe(tool) for tool in self._tools.values()]

    @property
    def tool_names(self) -> list[str]:
        return list(self._tools)

    @staticmethod
    def _describe(tool: BaseTool) -> dict[str, Any]:
        spec = tool.spec
        return {
            "name": spec.name,
            "description": spec.description,
            "inputSchema": spec.parameters,
            # Served tools are read-only by construction (exposure_problem);
            # the hints describe them and never replace ALP's own checks.
            "annotations": {
                "readOnlyHint": True,
                "openWorldHint": not getattr(tool, "is_local", True),
            },
        }

    @staticmethod
    def _complete(result: dict[str, Any]) -> dict[str, Any]:
        result = {"resultType": RESULT_COMPLETE, **result}
        result["_meta"] = {META_SERVER_INFO: identity.server_info()}
        return result

    # -- validation stages (shared with the HTTP binding) ---------------

    @staticmethod
    def check_request(message: dict[str, Any]) -> Rejection | None:
        """Check a request's metadata and protocol version.

        *message* must be a JSON-RPC request (see
        :func:`~alp.mcp.protocol.response_kind`).
        """
        request_id = message["id"]
        params = message.get("params", {})
        if message["method"] in LEGACY_HANDSHAKE_METHODS:
            requested = (
                params.get("protocolVersion") if isinstance(params, dict) else None
            )
            return Rejection(
                unsupported_version_error(
                    request_id, requested if isinstance(requested, str) else ""
                ),
                400,
            )
        problem = check_request_meta(params)
        if problem:
            return Rejection(
                MCPResponse.error_response(
                    request_id, INVALID_PARAMS, f"Invalid params: {problem}"
                ),
                400,
            )
        version = params["_meta"]["io.modelcontextprotocol/protocolVersion"]
        if version != PROTOCOL_VERSION:
            return Rejection(unsupported_version_error(request_id, version), 400)
        return None

    @staticmethod
    def has_method(method: str) -> bool:
        return method in SERVER_METHODS

    def new_run(self) -> RunContext:
        """A fresh run for one request: no approver, no shared taint."""
        return RunContext(actor=self._actor, agent_id=self._agent_id)

    # -- dispatch -------------------------------------------------------

    def handle(
        self, message: Any, *, run: RunContext | None = None
    ) -> MCPResponse | None:
        """Process one decoded JSON-RPC message; ``None`` means no reply.

        Notifications and stray responses get no reply. The stdio binding
        handles ``notifications/cancelled`` itself before calling this.
        """
        kind = response_kind(message)
        if kind == "invalid":
            request_id = message.get("id") if isinstance(message, dict) else None
            return MCPResponse.error_response(
                request_id if is_request_id(request_id) else None,
                INVALID_REQUEST,
                "Invalid Request",
            )
        if kind != "request":
            return None
        rejection = self.check_request(message)
        if rejection is not None:
            return rejection.response
        return self.dispatch(message, run=run)

    def dispatch(
        self, message: dict[str, Any], *, run: RunContext | None = None
    ) -> MCPResponse:
        """Run a request that passed :meth:`check_request`."""
        request_id = message["id"]
        method = message["method"]
        params = message.get("params") or {}
        try:
            if method == "server/discover":
                return MCPResponse(result=self._discover(), id=request_id)
            if method == "tools/list":
                return self._tools_list(request_id, params)
            if method == "tools/call":
                return self._tools_call(request_id, params, run or self.new_run())
        except Exception:
            logger.exception("MCP %s failed", method)
            return MCPResponse.error_response(
                request_id, INTERNAL_ERROR, "Internal error"
            )
        return MCPResponse.error_response(
            request_id, METHOD_NOT_FOUND, f"Method not found: {method[:100]}"
        )

    def _discover(self) -> dict[str, Any]:
        return self._complete(
            {
                "supportedVersions": [PROTOCOL_VERSION],
                "capabilities": {"tools": {}},
                "ttlMs": LIST_TTL_MS,
                "cacheScope": CACHE_SCOPE,
            }
        )

    def _tools_list(self, request_id: Any, params: dict[str, Any]) -> MCPResponse:
        if params.get("cursor") is not None:
            # Every tool fits on one page, so ALP never issues a cursor.
            return MCPResponse.error_response(
                request_id, INVALID_PARAMS, "Invalid params: unknown cursor"
            )
        return MCPResponse(
            result=self._complete(
                {
                    "tools": [dict(entry) for entry in self._tool_list],
                    "ttlMs": LIST_TTL_MS,
                    "cacheScope": CACHE_SCOPE,
                }
            ),
            id=request_id,
        )

    def _tools_call(
        self, request_id: Any, params: dict[str, Any], run: RunContext
    ) -> MCPResponse:
        name = params.get("name")
        if not isinstance(name, str) or not name:
            return MCPResponse.error_response(
                request_id, INVALID_PARAMS, "Invalid params: name must be a string"
            )
        if "inputResponses" in params or "requestState" in params:
            return MCPResponse.error_response(
                request_id,
                INVALID_PARAMS,
                "Invalid params: this server never asks for input",
            )
        arguments = params.get("arguments", {})
        if arguments is None:
            arguments = {}
        if not isinstance(arguments, dict):
            return MCPResponse.error_response(
                request_id,
                INVALID_PARAMS,
                "Invalid params: arguments must be an object",
            )
        tool = self._tools.get(name)
        if tool is None:
            return MCPResponse.error_response(
                request_id, INVALID_PARAMS, f"Unknown tool: {name[:100]}"
            )
        problem = validate(arguments, tool.spec.parameters)
        if problem:
            return self._tool_result(request_id, f"Invalid arguments: {problem}", True)

        result = self._executor.execute(
            ToolCall(
                id=f"mcp-{uuid.uuid4().hex}",
                name=name,
                arguments=json.dumps(arguments),
            ),
            run=run,
        )
        if result.success:
            text = str(result.content or "")
        elif result.metadata.get("status") == "error":
            # An exception inside the tool: its text may hold paths or
            # internals, so the caller gets a fixed message.
            text = f"'{name}' failed with an internal error."
        else:
            # ALP's own refusal (arguments, capability, rate limit, approval,
            # timeout): written for the caller and safe to return.
            text = str(result.content or f"'{name}' failed.")
        return self._tool_result(request_id, text, not result.success)

    def _tool_result(self, request_id: Any, text: str, is_error: bool) -> MCPResponse:
        if len(text) > MAX_RESULT_CHARS:
            text = text[:MAX_RESULT_CHARS] + "\n[truncated]"
        return MCPResponse(
            result=self._complete(
                {"content": [{"type": "text", "text": text}], "isError": is_error}
            ),
            id=request_id,
        )


__all__ = [
    "CACHE_SCOPE",
    "DEFAULT_EXPOSED_TOOLS",
    "LIST_TTL_MS",
    "MCPServer",
    "Rejection",
    "SERVER_METHODS",
    "exposure_problem",
    "select_tools",
]

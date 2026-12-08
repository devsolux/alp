"""Live agent tools of connected connectors.

A connector gives agents tools through :meth:`BaseConnector.agent_tools`. The
tools act on the service directly (search, read, create, update), unlike the
KnowledgeStore, which holds what the last sync indexed.

A managed agent gets a connector only through an active grant
(``alp.agents.grants``): the granted, connected connectors' tools, limited to
the grant's tool selection, plus :class:`ConnectorsSearchTool` over the data
of the granted connectors whose grant includes search. Every call rechecks
the live grant, so revoking a connector stops the next call.
``config["connector_tools"] = false`` turns all of it off.

Contract for a connector's tools:

* A tool is a :class:`ConnectorTool`. Its name is ``<prefix>_<action>``,
  lower case, at most 64 characters of ``[a-z0-9_]``, and unique across
  connectors (prefix it with the connector id or the product name).
* ``writes=True`` marks a tool that changes data in the service (create,
  update, complete, trash, label). Read tools leave ``writes`` False. The flag
  is advertised as the MCP-style ``readOnlyHint``/``destructiveHint``
  metadata and shown in the UI.
* Tools never send messages to other people on the user's behalf (email,
  chat, SMS). Those actions are irreversible and need the user's approval,
  which agent tool calls do not have yet.
* The handler takes the tool's arguments as keyword arguments, validates
  them (the model's arguments are untrusted), and returns text or a
  JSON-serializable value. It raises :class:`ConnectorToolError` with a
  message for the model when the call cannot be made. Any other exception
  is logged and reported as a short, token-free failure.
* ``agent_tools()`` is called on every agent turn, so it must be cheap: no
  network call unless the result is cached (see the Google MCP toolsets).
"""

from __future__ import annotations

import copy
import inspect
import json
import logging
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from alp.core.types import ToolResult
from alp.tools._stubs import BaseTool, ToolSpec

logger = logging.getLogger(__name__)

TOOL_NAME_RE = re.compile(r"^[a-z0-9_]{1,64}$")
# Threads that check and list connectors at once (osascript, cached MCP lists).
_MAX_LISTING_THREADS = 8
# Cap on the text one tool call hands back to the model.
MAX_RESULT_CHARS = 20_000
_ERROR_EXCERPT = 300

EMPTY_PARAMETERS: dict[str, Any] = {"type": "object", "properties": {}}


class ConnectorToolError(RuntimeError):
    """A connector tool call failed for a reason the model should see."""


def _printable(text: str, limit: int = _ERROR_EXCERPT) -> str:
    cleaned = " ".join("".join(ch if ch.isprintable() else " " for ch in text).split())
    return cleaned if len(cleaned) <= limit else cleaned[: limit - 1] + "…"


def render_result(value: Any) -> str:
    """Return *value* as text for the model, capped at ``MAX_RESULT_CHARS``."""
    if value is None:
        text = "Done."
    elif isinstance(value, str):
        text = value
    else:
        text = json.dumps(value, ensure_ascii=False, default=str)
    if len(text) > MAX_RESULT_CHARS:
        text = text[: MAX_RESULT_CHARS - 1] + "…"
    return text


class ConnectorTool(BaseTool):
    """One live tool of a connector."""

    def __init__(
        self,
        *,
        connector_id: str,
        connector_name: str,
        name: str,
        description: str,
        handler: Callable[..., Any],
        parameters: Mapping[str, Any] | None = None,
        writes: bool = False,
        timeout_seconds: float = 60.0,
    ) -> None:
        if not TOOL_NAME_RE.match(name):
            raise ValueError(f"Invalid connector tool name {name!r}")
        self.tool_id = name
        self.is_local = False
        self._connector_id = connector_id
        self._connector_name = connector_name
        self._name = name
        self._description = description
        self._handler = handler
        try:
            self._signature: inspect.Signature | None = inspect.signature(handler)
        except (TypeError, ValueError):
            self._signature = None
        self._parameters = dict(parameters) if parameters else dict(EMPTY_PARAMETERS)
        self._writes = writes
        self._timeout = timeout_seconds

    @property
    def connector_id(self) -> str:
        return self._connector_id

    @property
    def writes(self) -> bool:
        return self._writes

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name=self._name,
            description=f"[{self._connector_name}] {self._description}".strip(),
            parameters=self._parameters,
            category="connector",
            timeout_seconds=self._timeout,
            # The same floor as MCP adapter tools: a capability policy that
            # does not grant tool:invoke keeps an agent off every connector.
            required_capabilities=["tool:invoke"],
            metadata={
                "connector_id": self._connector_id,
                "writes": self._writes,
                "readOnlyHint": not self._writes,
                "destructiveHint": self._writes,
            },
        )

    def execute(self, **params: Any) -> ToolResult:
        problem = _access_problem(self)
        if problem:
            return ToolResult(tool_name=self._name, content=problem, success=False)
        if self._signature is not None:
            # Unknown or missing keyword arguments from the model. Checked
            # before the call, so a TypeError raised inside the handler is
            # reported as the bug it is, not as the model's mistake.
            try:
                self._signature.bind(**params)
            except TypeError as exc:
                return ToolResult(
                    tool_name=self._name,
                    content=f"Invalid arguments: {_printable(str(exc))}",
                    success=False,
                )
        try:
            value = self._handler(**params)
        except ConnectorToolError as exc:
            return ToolResult(
                tool_name=self._name, content=_printable(str(exc), 1000), success=False
            )
        except Exception as exc:
            from alp.connectors.oauth import ReconnectRequiredError, SetupRequiredError

            if isinstance(exc, ReconnectRequiredError | SetupRequiredError):
                message = str(exc)
            else:
                logger.warning("Connector tool %s failed", self._name, exc_info=True)
                message = f"{type(exc).__name__}: {exc}"
            return ToolResult(
                tool_name=self._name,
                content=f"{self._connector_name} tool failed: {_printable(message)}",
                success=False,
            )
        return ToolResult(
            tool_name=self._name,
            content=render_result(value),
            success=True,
            metadata={"connector_id": self._connector_id, "writes": self._writes},
        )


# ---------------------------------------------------------------------------
# Argument helpers for handlers
# ---------------------------------------------------------------------------


def require_str(params: Mapping[str, Any], key: str, *, max_len: int = 10_000) -> str:
    """Return the non-empty string argument *key*, or raise."""
    value = params.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ConnectorToolError(f"'{key}' must be a non-empty string.")
    if len(value) > max_len:
        raise ConnectorToolError(f"'{key}' is longer than {max_len} characters.")
    return value.strip()


def optional_str(
    params: Mapping[str, Any], key: str, *, max_len: int = 10_000
) -> str | None:
    """Return the string argument *key*, ``None`` when absent or empty."""
    value = params.get(key)
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise ConnectorToolError(f"'{key}' must be a string.")
    if len(value) > max_len:
        raise ConnectorToolError(f"'{key}' is longer than {max_len} characters.")
    return value.strip()


def bounded_int(
    params: Mapping[str, Any], key: str, *, default: int, low: int, high: int
) -> int:
    """Return the integer argument *key* clamped to ``[low, high]``."""
    value = params.get(key)
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        raise ConnectorToolError(f"'{key}' must be an integer.")
    try:
        number = int(value)
    except (TypeError, ValueError, OverflowError):
        raise ConnectorToolError(f"'{key}' must be an integer.") from None
    return max(low, min(high, number))


def optional_bool(params: Mapping[str, Any], key: str, *, default: bool) -> bool:
    value = params.get(key)
    if value is None:
        return default
    if not isinstance(value, bool):
        raise ConnectorToolError(f"'{key}' must be true or false.")
    return value


# ---------------------------------------------------------------------------
# Search over everything the connectors indexed
# ---------------------------------------------------------------------------


def _access_problem(tool: Any) -> str | None:
    """Why the agent may no longer call *tool* (a bound grant check), or None."""
    check = getattr(tool, "recheck_access", None)
    return check() if callable(check) else None


class ConnectorsSearchTool(BaseTool):
    """Full-text search over the KnowledgeStore, per connector or all.

    With *allowed*, the search is a managed agent's: every call asks which of
    *sources* the agent may still search and searches only those.
    """

    tool_id = "connectors_search"

    def __init__(
        self,
        sources: Mapping[str, tuple[str, ...]],
        names: Mapping[str, str],
        knowledge_db_path: str | Path | None = None,
        *,
        allowed: Callable[[], set[str]] | None = None,
    ) -> None:
        self._sources = dict(sources)
        self._names = dict(names)
        self._db_path = knowledge_db_path
        self._allowed = allowed

    @property
    def spec(self) -> ToolSpec:
        listing = ", ".join(
            f"{cid} ({self._names.get(cid, cid)})" for cid in sorted(self._sources)
        )
        return ToolSpec(
            name=self.tool_id,
            description=(
                "Search everything the connected connectors have synced (emails, "
                "messages, documents, notes, events, contacts and more) with "
                "full-text search. Results name their connector, title, date and "
                f"link. Connected connectors: {listing or 'none'}."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "What to look for."},
                    "connector": {
                        "type": "string",
                        "enum": sorted(self._sources),
                        "description": "Search only this connector's data.",
                    },
                    "doc_type": {
                        "type": "string",
                        "description": (
                            "Only this document type, e.g. email, message, "
                            "document, note, event, contact, task."
                        ),
                    },
                    "since": {
                        "type": "string",
                        "description": "Only items after this ISO 8601 time.",
                    },
                    "until": {
                        "type": "string",
                        "description": "Only items before this ISO 8601 time.",
                    },
                    "top_k": {
                        "type": "integer",
                        "description": "Maximum results (default 10, at most 50).",
                    },
                },
                "required": ["query"],
            },
            category="connector",
            required_capabilities=["memory:read"],
            metadata={"readOnlyHint": True, "destructiveHint": False},
        )

    def execute(self, **params: Any) -> ToolResult:
        from alp.connectors.retriever import TwoStageRetriever
        from alp.connectors.store import KnowledgeStore
        from alp.tools.knowledge_search import KnowledgeSearchTool

        query = params.get("query")
        if not isinstance(query, str) or not query.strip():
            return ToolResult(
                tool_name=self.tool_id, content="'query' is required.", success=False
            )
        connector = params.get("connector")
        searchable = self._sources
        if self._allowed is not None:
            live = self._allowed()
            searchable = {cid: s for cid, s in self._sources.items() if cid in live}
            if not searchable:
                return ToolResult(
                    tool_name=self.tool_id,
                    content="This agent no longer has access to any connector data.",
                    success=False,
                )
        if connector not in (None, "") and connector not in searchable:
            return ToolResult(
                tool_name=self.tool_id,
                content=f"Unknown, disconnected or not granted connector "
                f"{connector!r}. Use one of: {', '.join(sorted(searchable))}.",
                success=False,
            )
        try:
            top_k = max(1, min(50, int(params.get("top_k") or 10)))
        except (TypeError, ValueError, OverflowError):
            top_k = 10
        base = {
            "query": query.strip(),
            "top_k": top_k,
            **{
                key: params[key]
                for key in ("doc_type", "since", "until")
                if isinstance(params.get(key), str) and params[key]
            },
        }
        sources: Iterable[str | None]
        if connector:
            sources = searchable[connector]
        elif self._allowed is not None:
            # A managed agent searches only its granted connectors' data.
            sources = tuple(
                dict.fromkeys(src for group in searchable.values() for src in group)
            )
        else:
            sources = (None,)
        store = KnowledgeStore(str(self._db_path) if self._db_path else "")
        try:
            search = KnowledgeSearchTool(retriever=TwoStageRetriever(store))
            parts: list[str] = []
            ok = False
            for source in sources:
                result = search.execute(
                    **base, **({"source": source} if source else {})
                )
                ok = ok or result.success
                if result.content:
                    parts.append(str(result.content))
        finally:
            store.close()
        return ToolResult(
            tool_name=self.tool_id,
            content=render_result("\n\n".join(parts) or "No results."),
            success=ok,
        )


# ---------------------------------------------------------------------------
# Collecting the tools of connected connectors
# ---------------------------------------------------------------------------


def _in_parallel(fn: Callable[[Any], Any], items: Sequence[Any]) -> list[Any]:
    """Return ``[fn(item) for item in items]``, run on a few threads, in order."""
    if len(items) < 2:
        return [fn(item) for item in items]
    workers = min(_MAX_LISTING_THREADS, len(items))
    with ThreadPoolExecutor(
        max_workers=workers, thread_name_prefix="alp-connectors"
    ) as pool:
        return list(pool.map(fn, items))


def _connected_instance(connector_id: str) -> Any | None:
    from alp.core.registry import ConnectorRegistry

    try:
        connector = ConnectorRegistry.get(connector_id)()
    except Exception:
        logger.debug("Could not create connector %s", connector_id, exc_info=True)
        return None
    try:
        return connector if connector.is_connected() else None
    except Exception:
        logger.debug("is_connected failed for %s", connector_id, exc_info=True)
        return None


def _connected_connectors() -> list[Any]:
    from alp.core.registry import ConnectorRegistry

    try:
        import alp.connectors  # noqa: F401
    except Exception:
        pass
    found = _in_parallel(_connected_instance, sorted(ConnectorRegistry.keys()))
    return [connector for connector in found if connector is not None]


def _listed_tools(connector: Any) -> list[BaseTool] | None:
    try:
        return list(connector.agent_tools())
    except Exception:
        logger.warning(
            "Could not load the agent tools of %s",
            connector.connector_id,
            exc_info=True,
        )
        return None


def connected_connector_tools(
    *, knowledge_db_path: str | Path | None = None
) -> list[BaseTool]:
    """Return the live tools of every connected connector, names unique.

    The list starts with :class:`ConnectorsSearchTool` when a connected
    connector syncs data. Connectors are checked and listed on a few threads
    at once, so a slow one (a cold MCP tool list, osascript) does not add up
    with the others; the order stays by connector id. A connector whose
    ``agent_tools()`` fails is skipped; the others still load.
    """
    connectors = _connected_connectors()
    tools: list[BaseTool] = []
    seen: set[str] = set()
    sources: dict[str, tuple[str, ...]] = {}
    names: dict[str, str] = {}
    for connector in connectors:
        if getattr(connector, "syncs", True):
            sources[connector.connector_id] = tuple(connector.knowledge_sources())
            names[connector.connector_id] = connector.display_name
    if sources:
        search = ConnectorsSearchTool(sources, names, knowledge_db_path)
        tools.append(search)
        seen.add(search.tool_id)
    for connector, connector_tools in zip(
        connectors, _in_parallel(_listed_tools, connectors), strict=True
    ):
        for tool in connector_tools or ():
            name = tool.spec.name
            if name in seen:
                logger.warning(
                    "Connector tool %s of %s is a duplicate name; skipped",
                    name,
                    connector.connector_id,
                )
                continue
            seen.add(name)
            tools.append(tool)
    return tools


def _bind_access(tool: BaseTool, check: Callable[[], str | None]) -> BaseTool:
    """A copy of *tool* that rechecks the agent's grant before every call.

    Connectors may cache their tool objects, so the original is never
    changed. The executor asks ``recheck_access`` before it runs any call.
    """
    bound = copy.copy(tool)
    bound.recheck_access = check  # type: ignore[attr-defined]
    return bound


def agent_connector_tools(
    agent: Mapping[str, Any],
    grants: Any,
    *,
    knowledge_db_path: str | Path | None = None,
) -> list[BaseTool]:
    """Return the connector tools a managed *agent* is granted.

    *grants* is the agent store (``AgentManager``): its ``grants(agent_id)``
    lists the agent's connector grants and ``connector_grant`` reads one live
    grant. Only connected connectors with an active grant count; a grant's
    tool selection limits their tools (``None``: all, ``[]``: none) and its
    ``search`` flag adds their synced data to ``connectors_search``.
    """
    config = agent.get("config") or {}
    if isinstance(config, Mapping) and config.get("connector_tools", True) is False:
        return []
    agent_id = agent.get("id")
    if agent.get("status") == "archived" or not agent_id or grants is None:
        return []
    try:
        rows = [g for g in grants.grants(agent_id).connectors if g["active"]]
    except Exception:
        logger.warning("Could not read connector grants", exc_info=True)
        return []
    if not rows:
        return []
    granted = {row["connector_id"]: row for row in rows}
    connectors = [
        connector
        for connector in _in_parallel(_connected_instance, sorted(granted))
        if connector is not None
    ]

    def live(connector_id: str) -> dict[str, Any] | None:
        try:
            return grants.connector_grant(agent_id, connector_id)
        except Exception:
            logger.warning("Could not read a connector grant", exc_info=True)
            return None

    def tool_check(connector_id: str, name: str) -> Callable[[], str | None]:
        def check() -> str | None:
            grant = live(connector_id)
            if grant is None:
                return (
                    "This agent no longer has access to this connector (it was "
                    "revoked or turned off for this agent)."
                )
            selection = grant["tool_selection"]
            if selection is not None and name not in selection:
                return "This connector tool is no longer allowed for this agent."
            return None

        return check

    def searchable() -> set[str]:
        out: set[str] = set()
        for connector_id in granted:
            grant = live(connector_id)
            if grant is not None and grant.get("search"):
                out.add(connector_id)
        return out

    tools: list[BaseTool] = []
    seen: set[str] = set()
    sources: dict[str, tuple[str, ...]] = {}
    names: dict[str, str] = {}
    for connector in connectors:
        cid = connector.connector_id
        if granted[cid].get("search") and getattr(connector, "syncs", True):
            sources[cid] = tuple(connector.knowledge_sources())
            names[cid] = connector.display_name
    if sources:
        search = ConnectorsSearchTool(
            sources, names, knowledge_db_path, allowed=searchable
        )
        tools.append(search)
        seen.add(search.tool_id)
    for connector, listed in zip(
        connectors, _in_parallel(_listed_tools, connectors), strict=True
    ):
        cid = connector.connector_id
        selection = granted[cid]["tool_selection"]
        for tool in listed or ():
            name = tool.spec.name
            if selection is not None and name not in selection:
                continue
            if name in seen:
                logger.warning(
                    "Connector tool %s of %s is a duplicate name; skipped", name, cid
                )
                continue
            seen.add(name)
            tools.append(_bind_access(tool, tool_check(cid, name)))
    return tools


__all__ = [
    "EMPTY_PARAMETERS",
    "MAX_RESULT_CHARS",
    "TOOL_NAME_RE",
    "ConnectorTool",
    "ConnectorToolError",
    "ConnectorsSearchTool",
    "agent_connector_tools",
    "bounded_int",
    "connected_connector_tools",
    "optional_bool",
    "optional_str",
    "render_result",
    "require_str",
]

"""Base types for connectors."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    # Type-only: importing alp.tools here would load every tool module while
    # this module is half-initialized, and the tools that import a connector
    # (weather) would fail to register.
    from alp.tools._stubs import BaseTool


@dataclass(slots=True)
class Attachment:
    """A file attached to a document (email attachment, shared file, etc.)."""

    filename: str
    mime_type: str
    size_bytes: int
    sha256: str = ""
    content: bytes = field(default=b"", repr=False)


@dataclass(slots=True)
class Document:
    """Universal schema for data from any connector.

    All connectors normalize their output to this format before ingestion.

    Provenance fields (``source_id``, ``participants_raw``, ``channel``)
    default to empty; connectors should populate them. The pipeline derives
    ``source_id`` from ``doc_id`` by stripping the ``{source}:`` prefix when
    not set explicitly.
    """

    doc_id: str
    source: str
    doc_type: str
    content: str
    title: str = ""
    author: str = ""
    participants: list[str] = field(default_factory=list)
    timestamp: datetime = field(default_factory=datetime.now)
    thread_id: str | None = None
    url: str | None = None
    attachments: list[Attachment] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)
    # Optional source details; connectors that do not track them leave the
    # defaults.
    source_id: str = ""
    participants_raw: list[str] = field(default_factory=list)
    channel: str | None = None


def to_utc(value: datetime) -> datetime:
    """Return *value* as an aware UTC datetime.

    ``since`` arrives aware from the sync engine and naive (local time) from
    callers such as the digest collector; comparing the two raises
    ``TypeError``. A naive value is read as local time, like
    :meth:`datetime.astimezone` does.
    """
    return value.astimezone(UTC)


@dataclass(slots=True)
class SyncStatus:
    """Progress of a connector's sync operation."""

    state: str = "idle"
    items_synced: int = 0
    items_total: int = 0
    last_sync: datetime | None = None
    cursor: str | None = None
    error: str | None = None


class BaseConnector(ABC):
    """Abstract base for connectors.

    Each connector knows how to authenticate with a service, bulk-sync
    its data as ``Document`` objects, and optionally give agents live
    tools (:meth:`agent_tools`, see :mod:`alp.connectors.agent_tools`).
    """

    connector_id: str
    display_name: str
    auth_type: str  # "oauth" | "token" | "local" | "filesystem"
    indexed_sources: tuple[str, ...] = ()
    # False for a connector that only gives agents tools (Google Docs): it
    # indexes nothing, so the router never starts a sync for it and its
    # sync() yields nothing.
    syncs: bool = True
    # True for a ``local`` connector that reads a public web source (Hacker
    # News, RSS). The server lets any API client connect one; every other
    # local connector reads private data of this computer and needs the
    # operator.
    public_source: bool = False
    # False when the cursor records what was read (file versions, row ids)
    # instead of a position the service can refuse. SyncEngine drops a cursor
    # that can expire after a run that failed before it yielded anything.
    cursor_expires: bool = True
    # The resume position of the running sync() that sync_status() reports as
    # ``cursor``. It belongs to one run only: see reset_sync_cursor().
    _last_cursor: str | None = None

    def knowledge_sources(self) -> tuple[str, ...]:
        """Return KnowledgeStore source values owned by this connector."""
        return self.indexed_sources or (self.connector_id,)

    def reset_sync_cursor(self) -> None:
        """Forget the resume position an earlier :meth:`sync` run reported.

        SyncEngine calls this before every run and checkpoints what
        ``sync_status().cursor`` reports while the run goes on. Without the
        reset, a connector that sets its cursor only at a page boundary or at
        the end would report the previous run's cursor until then, and a run
        that fails in between would resume from it (after a disconnect, from
        a position past everything the new run had not reached yet).

        A connector that reports its cursor from another attribute than
        ``_last_cursor`` overrides this.
        """
        self._last_cursor = None

    @abstractmethod
    def is_connected(self) -> bool:
        """Return True if the connector has valid credentials."""

    @abstractmethod
    def disconnect(self) -> None:
        """Revoke credentials and clean up."""

    @abstractmethod
    def sync(
        self, *, since: datetime | None = None, cursor: str | None = None
    ) -> Iterator[Document]:
        """Yield documents from the connector.

        If *since* is given, only return items created/modified after that time.
        If *cursor* is given, resume from a previous checkpoint.
        """

    @abstractmethod
    def sync_status(self) -> SyncStatus:
        """Return current sync progress."""

    def local_setup_problem(self) -> str | None:
        """Return what keeps ALP from reading this connector's data, or None.

        Connecting a ``local`` connector stores the user's opt-in, then calls
        this and refuses with the message when there is one. Local connectors
        override it to name, without a network call, what the user must fix
        first: Full Disk Access, an app that is not installed, no database
        found, or a computer that is not a Mac. The default finds nothing.
        """
        return None

    def auth_url(self) -> str:
        """Generate an OAuth consent URL.  Only relevant for auth_type='oauth'."""
        raise NotImplementedError(f"{self.connector_id} does not use OAuth")

    def handle_callback(self, code: str) -> None:
        """Handle the OAuth callback.  Only relevant for auth_type='oauth'."""
        raise NotImplementedError(f"{self.connector_id} does not use OAuth")

    def agent_tools(self) -> list[BaseTool]:
        """Return the live tools this connector gives agents while connected.

        Each is a :class:`alp.connectors.agent_tools.ConnectorTool`; see that
        module for the contract. Called on every agent turn, so it must be
        cheap. The default is none.
        """
        return []

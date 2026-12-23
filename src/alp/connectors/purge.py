"""Delete what a disconnected or repointed connector indexed.

``POST /v1/connectors/{id}/disconnect`` and ``alp connect --disconnect`` both
call :func:`purge_connector_data` after the connector's own ``disconnect()``
has deleted its credentials, so the two remove the same things: the chunks the
connector wrote to the KnowledgeStore and its sync checkpoint. Connecting a
folder or mailbox connector to another folder or mailbox calls it too, before
the new source is synced.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any


def connector_sources(connector_id: str, connector: Any = None) -> tuple[str, ...]:
    """Return the KnowledgeStore ``source`` values *connector* writes.

    *connector* may be an instance (its ``knowledge_sources()``) or a class (its
    ``indexed_sources``). Without either, the source is the connector id.
    """
    if connector is not None and not isinstance(connector, type):
        getter = getattr(connector, "knowledge_sources", None)
        if callable(getter):
            return tuple(getter())
    explicit = getattr(connector, "indexed_sources", ())
    return tuple(explicit) if explicit else (connector_id,)


def _instantiate_and_check(connector_id: str) -> bool:
    from alp.core.registry import ConnectorRegistry

    return bool(ConnectorRegistry.get(connector_id)().is_connected())


def sources_to_purge(
    connector_id: str,
    connector: Any,
    *,
    is_connected: Callable[[str], bool] = _instantiate_and_check,
) -> set[str]:
    """Return the sources of *connector_id* that no other connected connector owns.

    Two connectors can write one source: Gmail with Google sign-in and Gmail
    with an app password both write ``source="gmail"``. A shared source is
    kept while ``is_connected(other_id)`` says another owner is connected, and
    also when that check fails, because unknown ownership must not delete data.
    """
    from alp.core.registry import ConnectorRegistry

    purge = set(connector_sources(connector_id, connector))
    for other_id in ConnectorRegistry.keys():
        if other_id == connector_id:
            continue
        shared = purge.intersection(
            connector_sources(other_id, ConnectorRegistry.get(other_id))
        )
        if not shared:
            continue
        try:
            other_connected = is_connected(other_id)
        except Exception:  # noqa: BLE001 — ownership unknown: keep the data
            other_connected = True
        if other_connected:
            purge.difference_update(shared)
    return purge


def purge_connector_data(
    connector_id: str,
    connector: Any,
    *,
    is_connected: Callable[[str], bool] = _instantiate_and_check,
) -> set[str]:
    """Delete *connector_id*'s sync checkpoint and the chunks it indexed.

    Call it after ``connector.disconnect()``, or once the connector reads
    another folder or mailbox. Sources that another connected
    connector also writes are kept (:func:`sources_to_purge`). When deleting the
    chunks fails, the checkpoint is put back and the error is raised, so the
    next sync does not skip what is still indexed and a later disconnect can
    try again. Returns the sources that were purged.
    """
    from alp.connectors.pipeline import IngestionPipeline
    from alp.connectors.store import KnowledgeStore
    from alp.connectors.sync_engine import SyncEngine

    sources = sources_to_purge(connector_id, connector, is_connected=is_connected)
    with KnowledgeStore() as store:
        with SyncEngine(pipeline=IngestionPipeline(store=store)) as engine:
            old_checkpoint = engine.get_checkpoint(connector_id)
            engine.reset_checkpoint(connector_id)
            try:
                store.delete_by_sources(sources)
            except Exception:
                engine.restore_checkpoint(connector_id, old_checkpoint)
                raise
    return sources


__all__ = ["connector_sources", "purge_connector_data", "sources_to_purge"]

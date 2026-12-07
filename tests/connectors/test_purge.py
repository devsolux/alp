"""Tests for the disconnect purge shared by the router and ``alp connect``."""

from __future__ import annotations

import pytest

from alp.connectors.purge import connector_sources, sources_to_purge
from alp.core.registry import ConnectorRegistry


class _Mail:
    indexed_sources = ("mail_src",)

    def knowledge_sources(self) -> tuple[str, ...]:
        return self.indexed_sources


class _Other:
    pass


def test_connector_sources_reads_instance_class_or_id() -> None:
    assert connector_sources("mail", _Mail()) == ("mail_src",)
    assert connector_sources("mail", _Mail) == ("mail_src",)
    assert connector_sources("other", _Other) == ("other",)
    assert connector_sources("other") == ("other",)


@pytest.mark.parametrize(
    ("peer_state", "expected"),
    [(False, {"mail_src"}), (True, set()), (RuntimeError("no keychain"), set())],
)
def test_shared_source_is_kept_while_a_peer_is_or_may_be_connected(
    peer_state, expected: set[str]
) -> None:
    ConnectorRegistry.register_value("mail_a", _Mail)
    ConnectorRegistry.register_value("mail_b", _Mail)
    ConnectorRegistry.register_value("unrelated", _Other)
    asked: list[str] = []

    def is_connected(connector_id: str) -> bool:
        asked.append(connector_id)
        if isinstance(peer_state, Exception):
            raise peer_state
        return peer_state

    assert sources_to_purge("mail_a", _Mail(), is_connected=is_connected) == expected
    # Only a connector that shares a source is asked.
    assert asked == ["mail_b"]

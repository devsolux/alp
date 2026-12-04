"""``create_app`` runs its shutdown hooks from a lifespan handler."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

pytest.importorskip("fastapi", reason="fastapi required for server app tests")

from fastapi.testclient import TestClient  # noqa: E402

from alp.core.config import ALPConfig  # noqa: E402
from alp.server import app as app_module  # noqa: E402


def test_shutdown_hooks_run_in_registration_order() -> None:
    events: list[str] = []
    config = ALPConfig()
    config.traces.enabled = False
    channel_bridge = MagicMock()
    channel_bridge.disconnect.side_effect = lambda: events.append("managed-runtime")
    memory_service = MagicMock()
    memory_service.stop.side_effect = lambda: events.append("memory-service")

    app = app_module.create_app(
        MagicMock(),
        "test-model",
        config=config,
        channel_bridge=channel_bridge,
        memory_service=memory_service,
    )

    # Nothing is registered through the deprecated ``on_event`` hooks.
    assert app.router.on_startup == []
    assert app.router.on_shutdown == []
    with TestClient(app):
        assert events == []
    assert events == ["managed-runtime", "memory-service"]


def test_memory_service_hook_is_only_registered_with_a_service() -> None:
    events: list[str] = []
    config = ALPConfig()
    config.traces.enabled = False
    channel_bridge = MagicMock()
    channel_bridge.disconnect.side_effect = lambda: events.append("managed-runtime")

    app = app_module.create_app(
        MagicMock(), "test-model", config=config, channel_bridge=channel_bridge
    )
    with TestClient(app):
        pass

    assert events == ["managed-runtime"]

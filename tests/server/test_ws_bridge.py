"""Tests for WebSocket event bridge."""

from __future__ import annotations

import asyncio
import threading
import time
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from alp.core.events import EventBus, EventType

try:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    HAS_FASTAPI = True
except ImportError:
    HAS_FASTAPI = False

pytestmark = pytest.mark.skipif(not HAS_FASTAPI, reason="fastapi not installed")


@pytest.fixture
def event_bus():
    return EventBus()


@pytest.fixture
def app(event_bus):
    from alp.server.ws_bridge import create_ws_router

    app = FastAPI()
    router = create_ws_router(event_bus)
    app.include_router(router)
    return app


class TestWSBridge:
    def test_websocket_receives_events(self, app, event_bus):
        client = TestClient(app)
        with client.websocket_connect("/v1/agents/events") as ws:
            event_bus.publish(
                EventType.AGENT_TICK_START,
                {
                    "agent_id": "test-123",
                    "agent_name": "test",
                },
            )
            time.sleep(0.05)  # Let call_soon_threadsafe deliver to queue
            data = ws.receive_json()
            assert data["type"] == "agent_tick_start"
            assert data["data"]["agent_id"] == "test-123"

    def test_websocket_filters_by_agent_id(self, app, event_bus):
        client = TestClient(app)
        with client.websocket_connect("/v1/agents/events?agent_id=agent-A") as ws:
            # This event should NOT be received (different agent)
            event_bus.publish(EventType.AGENT_TICK_START, {"agent_id": "agent-B"})
            # This event SHOULD be received
            event_bus.publish(EventType.AGENT_TICK_START, {"agent_id": "agent-A"})
            time.sleep(0.05)  # Let call_soon_threadsafe deliver to queue
            data = ws.receive_json()
            assert data["data"]["agent_id"] == "agent-A"

    def test_client_disconnect_stops_handler(self, event_bus):
        async def exercise():
            from alp.server.ws_bridge import create_ws_router

            class FakeWebSocket:
                app = SimpleNamespace(state=SimpleNamespace(api_key=""))
                query_params = {}
                headers = {}

                async def accept(self, subprotocol=None):
                    pass

                async def receive(self):
                    return {"type": "websocket.disconnect"}

            endpoint = create_ws_router(event_bus).routes[0].endpoint
            await asyncio.wait_for(endpoint(FakeWebSocket()), timeout=1)

        asyncio.run(exercise())

    def test_simultaneous_client_message_does_not_drop_event(self, event_bus):
        async def exercise():
            from alp.server.ws_bridge import create_ws_router

            class FakeWebSocket:
                def __init__(self):
                    self.app = SimpleNamespace(state=SimpleNamespace(api_key=""))
                    self.query_params = {}
                    self.headers = {}
                    self.sent = []
                    self.receive_count = 0
                    self.disconnect = asyncio.Event()

                async def accept(self, subprotocol=None):
                    pass

                async def receive(self):
                    self.receive_count += 1
                    if self.receive_count == 1:
                        event_bus.publish(
                            EventType.AGENT_TICK_START, {"agent_id": "not-dropped"}
                        )
                        return {"type": "websocket.receive", "text": "client message"}
                    await self.disconnect.wait()
                    return {"type": "websocket.disconnect"}

                async def send_json(self, payload):
                    self.sent.append(payload)
                    self.disconnect.set()

            websocket = FakeWebSocket()
            endpoint = create_ws_router(event_bus).routes[0].endpoint

            await asyncio.wait_for(endpoint(websocket), timeout=1)

            assert websocket.sent[0]["data"]["agent_id"] == "not-dropped"

        asyncio.run(exercise())

    def test_a_slow_client_gets_the_newest_events_and_how_many_it_missed(
        self, event_bus
    ):
        """Regression: a full queue raised inside the event loop, where nothing
        caught it, and the newest events were the ones that got lost."""
        loop_errors = []

        async def exercise():
            from alp.server.ws_bridge import _MAX_QUEUED_EVENTS, create_ws_router

            extra = 5
            sent = []

            class SlowWebSocket:
                app = SimpleNamespace(state=SimpleNamespace(api_key=""))
                query_params = {}
                headers = {}

                def __init__(self):
                    self.sending = asyncio.Event()
                    self.ready = asyncio.Event()
                    self.disconnect = asyncio.Event()

                async def accept(self, subprotocol=None):
                    pass

                async def receive(self):
                    await self.disconnect.wait()
                    return {"type": "websocket.disconnect"}

                async def send_json(self, payload):
                    sent.append(payload)
                    self.sending.set()
                    await self.ready.wait()
                    if payload["data"].get("n") == _MAX_QUEUED_EVENTS + extra:
                        self.disconnect.set()

            def publish(n):
                event_bus.publish(EventType.TOOL_CALL_START, {"n": n})

            asyncio.get_running_loop().set_exception_handler(
                lambda loop, context: loop_errors.append(context)
            )
            websocket = SlowWebSocket()
            endpoint = create_ws_router(event_bus).routes[0].endpoint
            handler = asyncio.create_task(endpoint(websocket))
            await asyncio.sleep(0)
            publish(0)
            await websocket.sending.wait()
            for n in range(1, _MAX_QUEUED_EVENTS + extra + 1):
                publish(n)
            await asyncio.sleep(0)
            websocket.ready.set()
            await asyncio.wait_for(handler, timeout=10)
            return extra, sent

        extra, sent = asyncio.run(exercise())

        assert loop_errors == []
        first, notice, *rest = sent
        assert first["data"]["n"] == 0
        assert (notice["type"], notice["data"]) == ("events_dropped", {"count": extra})
        assert [p["data"]["n"] for p in rest] == list(range(extra + 1, extra + 101))

    def test_cancelling_handler_cleans_up_child_tasks(self, event_bus):
        async def exercise():
            from alp.server.ws_bridge import create_ws_router

            class FakeWebSocket:
                def __init__(self):
                    self.app = SimpleNamespace(state=SimpleNamespace(api_key=""))
                    self.query_params = {}
                    self.headers = {}
                    self.receiving = asyncio.Event()
                    self.receive_cancelled = asyncio.Event()

                async def accept(self, subprotocol=None):
                    pass

                async def receive(self):
                    self.receiving.set()
                    try:
                        await asyncio.Event().wait()
                    finally:
                        self.receive_cancelled.set()

            websocket = FakeWebSocket()
            endpoint = create_ws_router(event_bus).routes[0].endpoint
            handler = asyncio.create_task(endpoint(websocket))
            await websocket.receiving.wait()

            handler.cancel()
            with pytest.raises(asyncio.CancelledError):
                await handler

            assert websocket.receive_cancelled.is_set()
            assert not [
                task
                for task in asyncio.all_tasks()
                if task is not asyncio.current_task() and not task.done()
            ]

        asyncio.run(exercise())


class TestIncludeAllRoutesBusWiring:
    """Regression: the WS endpoint must subscribe on the same EventBus that
    channels/agents actually publish to (app.state.bus), not the unrelated
    get_event_bus() global singleton, whose events never reach a connected
    browser client."""

    def test_uses_app_state_bus_not_global_singleton(self):
        from alp.core.events import reset_event_bus
        from alp.server.api_routes import include_all_routes

        reset_event_bus()  # isolate from other tests' global singleton state
        app = FastAPI()
        real_bus = EventBus()
        app.state.bus = real_bus
        include_all_routes(app)

        client = TestClient(app)
        with client.websocket_connect("/v1/agents/events") as ws:
            real_bus.publish(EventType.AGENT_TICK_START, {"agent_id": "test-123"})
            time.sleep(0.05)
            data = ws.receive_json()
            assert data["data"]["agent_id"] == "test-123"

    @pytest.mark.parametrize(
        ("path", "payload"),
        [
            ("/v1/managed-agents/test-123/run", None),
            (
                "/v1/managed-agents/test-123/messages",
                {"content": "run now", "mode": "immediate", "stream": False},
            ),
        ],
    )
    def test_managed_agent_run_paths_publish_to_app_bus(self, path, payload):
        from alp.agents.executor import AgentExecutor
        from alp.core.events import reset_event_bus
        from alp.server.api_routes import include_all_routes

        reset_event_bus()
        app_bus = EventBus()
        manager = MagicMock()
        manager.get_agent.return_value = {
            "id": "test-123",
            "name": "test",
            "status": "idle",
            "config": {},
        }
        manager.send_message.return_value = {
            "id": "message-123",
            "agent_id": "test-123",
            "content": "run now",
            "mode": "immediate",
        }

        app = FastAPI()
        app.state.bus = app_bus
        app.state.agent_manager = manager
        include_all_routes(app)

        executed = threading.Event()
        observed_buses = []

        def publish_tick(executor, agent_id, **_kwargs):
            observed_buses.append(executor._bus)
            executor._bus.publish(EventType.AGENT_TICK_START, {"agent_id": agent_id})
            executed.set()

        client = TestClient(app)
        with (
            patch.object(AgentExecutor, "execute_tick", publish_tick),
            patch(
                "alp.server.agent_manager_routes._make_lightweight_system",
                return_value=MagicMock(),
            ) as make_system,
            client.websocket_connect("/v1/agents/events?agent_id=test-123") as ws,
        ):
            request_kwargs = {"json": payload} if payload is not None else {}
            response = client.post(path, **request_kwargs)
            assert response.status_code == 200
            assert executed.wait(timeout=1)
            assert observed_buses == [app_bus]
            data = ws.receive_json()

        assert data["type"] == "agent_tick_start"
        assert data["data"]["agent_id"] == "test-123"
        make_system.assert_called_once()

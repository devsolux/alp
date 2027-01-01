"""WebSocket bridge: EventBus → connected WebSocket clients."""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import Any

from alp.core.events import Event, EventBus, EventType

try:
    from fastapi import APIRouter, WebSocket, WebSocketDisconnect
except ImportError:  # pragma: no cover
    pass  # FastAPI is optional; create_ws_router will fail at call time

logger = logging.getLogger(__name__)

# Agent-related event types to forward
_AGENT_EVENTS = {
    EventType.AGENT_TICK_START,
    EventType.AGENT_TICK_END,
    EventType.AGENT_TICK_ERROR,
    EventType.AGENT_BUDGET_EXCEEDED,
    EventType.AGENT_STALL_DETECTED,
    EventType.AGENT_MESSAGE_RECEIVED,
    EventType.AGENT_CHECKPOINT_SAVED,
    EventType.TOOL_CALL_START,
    EventType.TOOL_CALL_END,
    EventType.INFERENCE_START,
    EventType.INFERENCE_END,
}


_MAX_QUEUED_EVENTS = 100


@dataclass(slots=True)
class _Client:
    """The events waiting for one socket. Only its event loop may touch them."""

    loop: asyncio.AbstractEventLoop
    queue: asyncio.Queue[dict[str, Any]] = field(
        default_factory=lambda: asyncio.Queue(maxsize=_MAX_QUEUED_EVENTS)
    )
    dropped: int = 0

    def add(self, payload: dict[str, Any]) -> None:
        if self.queue.full():
            # The client is too slow. The newest events say how the agent is
            # doing now, so the oldest one goes.
            self.queue.get_nowait()
            self.dropped += 1
        self.queue.put_nowait(payload)


def create_ws_router(event_bus: EventBus) -> Any:
    """Create a FastAPI router with a WebSocket endpoint for agent events.

    A client that reads too slowly loses the oldest events. An
    ``events_dropped`` message with their ``count`` then comes before the rest.
    """
    router = APIRouter()
    clients: dict[WebSocket, _Client] = {}

    def _on_event(event: Event) -> None:
        """Forward event to all connected WebSocket client queues (thread-safe)."""
        payload = {
            "type": event.event_type.value,
            "timestamp": event.timestamp,
            "data": event.data or {},
        }
        for ws, client in list(clients.items()):
            agent_filter = getattr(ws, "_agent_filter", None)
            # Tick events carry "agent_id"; tool-call events carry "agent".
            # Match either so a per-agent subscriber actually receives the
            # tool calls that make up its live trace (without this, only
            # tick_start/end pass the filter and the trace looks empty).
            data = event.data or {}
            event_agent = data.get("agent_id") or data.get("agent")
            if agent_filter and event_agent != agent_filter:
                continue
            try:
                client.loop.call_soon_threadsafe(client.add, payload)
            except RuntimeError:
                pass  # Loop closed

    # Subscribe to all agent events
    for event_type in _AGENT_EVENTS:
        event_bus.subscribe(event_type, _on_event)

    @router.websocket("/v1/agents/events")
    async def agent_events(websocket: WebSocket) -> None:
        from alp.server.auth_middleware import authenticate_websocket

        expected_key = getattr(websocket.app.state, "api_key", "")
        authorized, subprotocol = authenticate_websocket(websocket, expected_key)
        if not authorized:
            # Closing before accept rejects the HTTP upgrade request.
            await websocket.close(code=1008)
            return
        await websocket.accept(subprotocol=subprotocol)
        # Parse agent_id filter from query string
        agent_id = websocket.query_params.get("agent_id")
        websocket._agent_filter = agent_id  # type: ignore[attr-defined]
        client = _Client(asyncio.get_running_loop())
        clients[websocket] = client
        recv: asyncio.Task | None = None
        payload: asyncio.Task | None = None
        disconnected = False
        try:
            recv = asyncio.create_task(websocket.receive())
            payload = asyncio.create_task(client.queue.get())
            while True:
                done, _ = await asyncio.wait(
                    {recv, payload}, return_when=asyncio.FIRST_COMPLETED
                )
                if recv in done:
                    # Starlette surfaces a disconnect message only when the app
                    # reads from the socket. Without this receive, the handler
                    # can stay parked on queue.get() after the client leaves.
                    message = await recv
                    if message.get("type") == "websocket.disconnect":
                        disconnected = True
                        break
                    recv = asyncio.create_task(websocket.receive())
                if payload in done:
                    if client.dropped:
                        count, client.dropped = client.dropped, 0
                        await websocket.send_json(
                            {
                                "type": "events_dropped",
                                "timestamp": time.time(),
                                "data": {"count": count},
                            }
                        )
                    await websocket.send_json(payload.result())
                    payload = asyncio.create_task(client.queue.get())
        except WebSocketDisconnect:
            disconnected = True
        finally:
            clients.pop(websocket, None)
            pending = [task for task in (recv, payload) if task is not None]
            for task in pending:
                task.cancel()
            cleanup = asyncio.gather(*pending, return_exceptions=True)
            try:
                await asyncio.shield(cleanup)
            except asyncio.CancelledError:
                if not disconnected:
                    raise

    return router


__all__ = ["create_ws_router"]

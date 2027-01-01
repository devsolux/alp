"""Runs started by API requests, and their event streams.

:func:`request_run` builds the :class:`~alp.core.run_context.RunContext` of one
request: its actor (the operator when the request carries an operator
session, otherwise an API client), its model, and — for streaming requests
started by the operator — the server's approval broker, so a guarded call
shows an approval card in the stream instead of failing.

:class:`RunEventStream` turns a run's events, emitted on worker threads, into
SSE lines on the event loop. Each stream subscribes to its own run only, so
concurrent requests never see each other's events or approvals.
"""

from __future__ import annotations

import asyncio
import contextvars
import json
from collections.abc import AsyncIterator, Callable
from typing import Any

from alp.core.run_context import (
    ACTOR_API,
    ACTOR_OPERATOR,
    Actor,
    RunContext,
    use_run,
)
from alp.server.operator import get_operator_authority, request_operator

STREAM_EVENTS = frozenset(
    {
        "tool_call_start",
        "tool_call_end",
        "approval_required",
        "approval_decision",
        "delegation_start",
        "delegation_end",
        "team_run_start",
        "team_run_end",
    }
)


def request_run(
    request: Any,
    *,
    model: str = "",
    agent_id: str = "",
    interactive: bool = False,
) -> RunContext:
    """The run of one API request. See the module docstring."""
    state = request.app.state
    session = request_operator(request)
    if session is not None:
        actor = Actor(
            kind=ACTOR_OPERATOR, id=session.operator_id, operator_id=session.operator_id
        )
    else:
        actor = Actor(kind=ACTOR_API, id="api")
    broker = getattr(state, "approval_broker", None)
    authority = get_operator_authority(state)
    return RunContext(
        actor=actor,
        model=model,
        agent_id=agent_id,
        approver=broker if (session is not None and interactive) else None,
        control_tools=bool(
            session is not None and authority is not None and authority.control_tools
        ),
    )


def sse_event(name: str, data: dict[str, Any]) -> str:
    return f"event: {name}\ndata: {json.dumps(data, default=str)}\n\n"


class StreamDone:
    __slots__ = ("error", "value")

    def __init__(self, value: Any = None, error: BaseException | None = None) -> None:
        self.value = value
        self.error = error


class RunEventStream:
    """Run work for one run on a worker thread and stream its events."""

    def __init__(self, run: RunContext, names: frozenset[str] = STREAM_EVENTS) -> None:
        self._run = run
        self._names = names
        self._loop = asyncio.get_running_loop()
        self._queue: asyncio.Queue[Any] = asyncio.Queue()
        self._task: asyncio.Future[Any] | None = None
        run.add_sink(self._sink)

    def _sink(self, name: str, data: dict[str, Any]) -> None:
        if name not in self._names:
            return
        try:
            self._loop.call_soon_threadsafe(self._queue.put_nowait, (name, data))
        except RuntimeError:
            pass  # The loop is closed: the client is gone.

    def close(self) -> None:
        """Stop streaming. A run that still works is cancelled."""
        if self._task is not None and not self._task.done():
            # The client went away: stop new dispatch and close any
            # approval the run is waiting on. The thread finishes on its own.
            self._run.cancel("disconnected")
        self._run.remove_sink(self._sink)

    def run(self, work: Callable[[], Any]) -> AsyncIterator[str | StreamDone]:
        """Start *work* now; yield SSE lines meanwhile, then its :class:`StreamDone`.

        *work* runs inside the run's context on a worker thread, so the
        event loop stays free to serve approval decisions meanwhile. It runs
        even if nobody reads the stream.
        """
        run = self._run

        def _call() -> Any:
            with use_run(run):
                return work()

        context = contextvars.copy_context()
        self._task = self._loop.run_in_executor(None, context.run, _call)
        return self._events(self._task)

    async def _events(
        self, task: asyncio.Future[Any]
    ) -> AsyncIterator[str | StreamDone]:
        try:
            while True:
                getter = asyncio.ensure_future(self._queue.get())
                done, _ = await asyncio.wait(
                    {task, getter}, return_when=asyncio.FIRST_COMPLETED
                )
                if getter in done:
                    name, data = getter.result()
                    yield sse_event(name, data)
                    if task not in done:
                        continue
                else:
                    getter.cancel()
                if task in done:
                    while not self._queue.empty():
                        name, data = self._queue.get_nowait()
                        yield sse_event(name, data)
                    break
            try:
                yield StreamDone(task.result())
            except Exception as exc:
                yield StreamDone(error=exc)
        finally:
            self.close()


__all__ = [
    "RunEventStream",
    "STREAM_EVENTS",
    "StreamDone",
    "request_run",
    "sse_event",
]

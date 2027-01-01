"""A2A server — exposes agents via /.well-known/agent.json and /a2a/tasks."""

from __future__ import annotations

import secrets
import threading
from collections.abc import Callable
from typing import Any

from alp.a2a.protocol import (
    A2AResponse,
    A2ATask,
    AgentCard,
    TaskState,
)
from alp.core.events import EventBus, EventType

# States in which a task has its result; a cancel comes too late.
_FINISHED = frozenset({TaskState.COMPLETED, TaskState.FAILED, TaskState.REJECTED})


def _invalid_params(message: str, req_id: str) -> dict[str, Any]:
    return A2AResponse(
        error={"code": -32602, "message": f"Invalid params: {message}"},
        request_id=req_id,
    ).to_dict()


def _task_input(params: dict[str, Any]) -> str | None:
    """Return the task text from *params*, or ``None`` when malformed.

    Accepts the A2A ``message.parts[0].text`` form, falling back to a plain
    ``input`` string. Remote callers are untrusted, so every level is
    type-checked instead of assumed.
    """
    if "message" in params:
        message = params["message"]
        parts = message.get("parts") if isinstance(message, dict) else None
        if not isinstance(parts, list) or not parts:
            return None
        first = parts[0]
        text = first.get("text", "") if isinstance(first, dict) else None
        if not isinstance(text, str):
            return None
        if text:
            return text
    text = params.get("input", "")
    return text if isinstance(text, str) else None


class A2AServer:
    """A2A server that processes incoming tasks via agent execution.

    Can be mounted as routes in the FastAPI server.

    When *auth_token* is set, every :meth:`handle_request` call must present a
    matching bearer token or it is rejected before any agent runs. The token
    is advertised on the agent card's ``authentication`` field. When unset,
    the server is unauthenticated — only mount it on a trusted network.
    """

    def __init__(
        self,
        agent_card: AgentCard,
        *,
        handler: Callable[[str], str] | None = None,
        bus: EventBus | None = None,
        auth_token: str | None = None,
    ) -> None:
        self._card = agent_card
        self._handler = handler
        self._bus = bus
        self._auth_token = auth_token or None
        self._tasks: dict[str, A2ATask] = {}
        # A cancel arrives on another thread while the handler works.
        self._state_lock = threading.Lock()
        if self._auth_token:
            # Advertise the required scheme on the discovery card.
            self._card.authentication = {"schemes": ["bearer"]}

    @property
    def agent_card(self) -> AgentCard:
        return self._card

    def authenticate(self, token: str | None) -> bool:
        """Constant-time check of a presented bearer *token*.

        Returns ``True`` when no ``auth_token`` is configured (auth disabled).
        """
        if not self._auth_token:
            return True
        if not token:
            return False
        # Compare bytes: ``compare_digest`` raises TypeError for ``str`` with
        # non-ASCII characters, which would turn a bad token into a crash.
        try:
            presented = token.encode("utf-8")
            expected = self._auth_token.encode("utf-8")
        except UnicodeEncodeError:
            return False
        return secrets.compare_digest(presented, expected)

    def handle_request(
        self,
        request_data: dict[str, Any],
        *,
        token: str | None = None,
    ) -> dict[str, Any]:
        """Process a JSON-RPC 2.0 A2A request.

        *token* is the bearer credential extracted by the transport (e.g. the
        HTTP ``Authorization`` header). It is validated before dispatch when
        the server is configured with an ``auth_token``.
        """
        req_id = request_data.get("id", "")
        if not self.authenticate(token):
            return A2AResponse(
                error={"code": -32001, "message": "Unauthorized"},
                request_id=req_id,
            ).to_dict()

        method = request_data.get("method", "")
        params = request_data.get("params", {})
        if method in ("tasks/send", "tasks/get", "tasks/cancel") and not isinstance(
            params, dict
        ):
            return _invalid_params("params must be an object", req_id)

        if method == "tasks/send":
            return self._handle_task_send(params, req_id)
        elif method == "tasks/get":
            return self._handle_task_get(params, req_id)
        elif method == "tasks/cancel":
            return self._handle_task_cancel(params, req_id)
        else:
            return A2AResponse(
                error={"code": -32601, "message": f"Method not found: {method}"},
                request_id=req_id,
            ).to_dict()

    def _handle_task_send(self, params: dict[str, Any], req_id: str) -> dict[str, Any]:
        """Handle tasks/send — create and execute a task."""
        input_text = _task_input(params)
        if input_text is None:
            return _invalid_params(
                "expected message.parts[0].text or input as a string", req_id
            )

        task = A2ATask(input_text=input_text)
        self._tasks[task.task_id] = task

        if self._bus:
            self._bus.publish(
                EventType.A2A_TASK_RECEIVED,
                {"task_id": task.task_id, "input": input_text},
            )

        if self._advance(task, TaskState.WORKING):
            try:
                if self._handler:
                    result = self._handler(input_text)
                else:
                    result = f"No handler configured for A2A task: {input_text}"
            except Exception as exc:
                self._advance(task, TaskState.FAILED, str(exc))
            else:
                self._advance(task, TaskState.COMPLETED, result)

        if self._bus:
            self._bus.publish(
                EventType.A2A_TASK_COMPLETED,
                {"task_id": task.task_id, "state": task.state.value},
            )

        return A2AResponse(result=task.to_dict(), request_id=req_id).to_dict()

    def _advance(self, task: A2ATask, state: TaskState, output: str = "") -> bool:
        """Move *task* on to *state*, unless it was canceled meanwhile."""
        with self._state_lock:
            if task.state is TaskState.CANCELED:
                return False
            task.state = state
            task.output_text = output
            if state is TaskState.COMPLETED:
                task.history.append({"role": "agent", "content": output})
            return True

    def _handle_task_get(self, params: dict[str, Any], req_id: str) -> dict[str, Any]:
        """Handle tasks/get — retrieve task status."""
        task_id = params.get("id", "")
        if not isinstance(task_id, str):
            return _invalid_params("id must be a string", req_id)
        task = self._tasks.get(task_id)
        if not task:
            return A2AResponse(
                error={"code": -32602, "message": f"Task not found: {task_id}"},
                request_id=req_id,
            ).to_dict()
        return A2AResponse(result=task.to_dict(), request_id=req_id).to_dict()

    def _handle_task_cancel(
        self,
        params: dict[str, Any],
        req_id: str,
    ) -> dict[str, Any]:
        """Handle tasks/cancel — cancel a task that has not finished."""
        task_id = params.get("id", "")
        if not isinstance(task_id, str):
            return _invalid_params("id must be a string", req_id)
        task = self._tasks.get(task_id)
        if not task:
            return A2AResponse(
                error={"code": -32602, "message": f"Task not found: {task_id}"},
                request_id=req_id,
            ).to_dict()
        with self._state_lock:
            finished = task.state in _FINISHED
            if not finished:
                task.state = TaskState.CANCELED
        if finished:
            # TaskNotCancelableError in the A2A specification.
            return A2AResponse(
                error={
                    "code": -32002,
                    "message": f"Task cannot be canceled: it has {task.state.value}",
                },
                request_id=req_id,
            ).to_dict()
        return A2AResponse(result=task.to_dict(), request_id=req_id).to_dict()

    def get_routes(self) -> list[dict[str, Any]]:
        """Return route definitions for mounting in a web framework."""
        return [
            {
                "path": "/.well-known/agent.json",
                "method": "GET",
                "handler": "agent_card",
            },
            {"path": "/a2a/tasks", "method": "POST", "handler": "handle_request"},
        ]


__all__ = ["A2AServer"]

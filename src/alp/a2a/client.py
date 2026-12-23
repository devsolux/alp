"""A2A client — discover and call external A2A agents."""

from __future__ import annotations

from typing import Any

from alp.a2a.protocol import A2AError, A2ARequest, A2ATask, AgentCard, TaskState


class A2AClient:
    """Client for calling external A2A-compatible agents.

    Discovers agent capabilities via /.well-known/agent.json and
    sends tasks via /a2a/tasks.
    """

    def __init__(self, base_url: str, *, timeout: float = 30.0) -> None:
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout
        self._card: AgentCard | None = None

    def discover(self) -> AgentCard:
        """Fetch the agent card from /.well-known/agent.json."""
        import httpx

        resp = httpx.get(
            f"{self._base_url}/.well-known/agent.json",
            timeout=self._timeout,
        )
        resp.raise_for_status()
        data = resp.json()
        self._card = AgentCard(
            name=data.get("name", ""),
            description=data.get("description", ""),
            url=data.get("url", self._base_url),
            version=data.get("version", ""),
            capabilities=data.get("capabilities", []),
            skills=data.get("skills", []),
        )
        return self._card

    def _call(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        """Make one JSON-RPC call and return the task object it answers with.

        Raises :class:`A2AError` with the remote agent's message for a
        JSON-RPC error, and for an answer that carries no task.
        """
        import httpx

        resp = httpx.post(
            f"{self._base_url}/a2a/tasks",
            json=A2ARequest(method=method, params=params).to_dict(),
            timeout=self._timeout,
        )
        resp.raise_for_status()
        answer = resp.json()
        if not isinstance(answer, dict):
            answer = {}
        error = answer.get("error")
        if isinstance(error, dict):
            message = str(error.get("message", "Unknown error"))[:500]
            raise A2AError(f"{message} (code {error.get('code')})")
        result = answer.get("result")
        if not isinstance(result, dict):
            raise A2AError(f"The remote agent sent no task in answer to {method}")
        return result

    def send_task(self, input_text: str, **kwargs: Any) -> A2ATask:
        """Send a task to the remote agent and return the result."""
        message = {"role": "user", "parts": [{"text": input_text}]}
        result = self._call("tasks/send", {"message": message})
        return A2ATask(
            task_id=result.get("id", ""),
            state=_task_state(result),
            input_text=result.get("input", input_text),
            output_text=result.get("output", ""),
            history=result.get("history", []),
        )

    def get_task(self, task_id: str) -> A2ATask:
        """Get the status of a previously submitted task."""
        result = self._call("tasks/get", {"id": task_id})
        return A2ATask(
            task_id=result.get("id", task_id),
            state=_task_state(result),
            output_text=result.get("output", ""),
        )

    def cancel_task(self, task_id: str) -> A2ATask:
        """Cancel a running task."""
        result = self._call("tasks/cancel", {"id": task_id})
        return A2ATask(
            task_id=result.get("id", task_id),
            state=_task_state(result, default=TaskState.CANCELED),
        )


def _task_state(
    result: dict[str, Any], default: TaskState = TaskState.UNKNOWN
) -> TaskState:
    """The state a remote agent reports; ``UNKNOWN`` for one A2A lacks."""
    try:
        return TaskState(result.get("state", default))
    except ValueError:
        return TaskState.UNKNOWN


__all__ = ["A2AClient"]

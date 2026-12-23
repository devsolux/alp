"""A2AClient and A2AAgentTool against an in-memory remote agent."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from alp.a2a import A2AError
from alp.a2a.client import A2AClient
from alp.a2a.protocol import TaskState
from alp.a2a.tool import A2AAgentTool

ERROR = {"error": {"code": -32000, "message": "The model is overloaded"}}


@pytest.fixture
def remote(monkeypatch):
    """Set ``remote["answer"]`` to what the remote agent answers a call with."""
    state: dict[str, Any] = {"answer": {}, "sent": []}

    def post(url, *, json, timeout):
        state["sent"].append(json)
        request = httpx.Request("POST", url)
        return httpx.Response(200, json=state["answer"], request=request)

    monkeypatch.setattr(httpx, "post", post)
    return state


@pytest.fixture
def client() -> A2AClient:
    return A2AClient("http://agent.test")


class TestClient:
    def test_send_task(self, remote, client):
        remote["answer"] = {
            "result": {"id": "t1", "state": "completed", "output": "42", "input": "q"}
        }
        task = client.send_task("q")
        assert task.state is TaskState.COMPLETED
        assert (task.task_id, task.output_text) == ("t1", "42")
        assert remote["sent"][0]["method"] == "tasks/send"

    @pytest.mark.parametrize("call", ["send_task", "get_task", "cancel_task"])
    def test_an_error_keeps_its_message(self, remote, client, call):
        """Regression: the caller got an empty task instead of the error."""
        remote["answer"] = ERROR
        with pytest.raises(A2AError, match=r"The model is overloaded \(code -32000\)"):
            getattr(client, call)("t1")

    @pytest.mark.parametrize("answer", [{}, {"result": None}, {"result": "x"}, []])
    def test_an_answer_without_a_task_is_an_error(self, remote, client, answer):
        remote["answer"] = answer
        with pytest.raises(A2AError, match="sent no task in answer to tasks/send"):
            client.send_task("q")

    @pytest.mark.parametrize(
        ("state", "expected"),
        [
            ("working", TaskState.WORKING),
            ("input-required", TaskState.INPUT_REQUIRED),
            ("auth-required", TaskState.AUTH_REQUIRED),
            ("rejected", TaskState.REJECTED),
            ("made-up", TaskState.UNKNOWN),
            (None, TaskState.UNKNOWN),
        ],
    )
    def test_a_task_can_be_written_out(self, remote, client, state, expected):
        """Regression: to_dict() raised for every task of the client."""
        remote["answer"] = {"result": {"id": "t1", "state": state}}
        for task in (client.send_task("q"), client.get_task("t1")):
            assert task.state is expected
            assert json.loads(json.dumps(task.to_dict()))["state"] == expected.value

    def test_cancel_without_a_state_means_canceled(self, remote, client):
        remote["answer"] = {"result": {"id": "t1"}}
        assert client.cancel_task("t1").to_dict()["state"] == "canceled"


class TestTool:
    @pytest.fixture
    def tool(self, client) -> A2AAgentTool:
        return A2AAgentTool(client, name="remote")

    def test_completed_task(self, remote, tool):
        remote["answer"] = {
            "result": {"id": "t1", "state": "completed", "output": "42"}
        }
        result = tool.execute(input="q")
        assert (result.success, result.content) == (True, "42")
        assert result.metadata == {"task_id": "t1", "state": "completed"}

    @pytest.mark.parametrize("state", ["working", "submitted", "failed"])
    def test_a_task_without_an_answer_is_no_success(self, remote, tool, state):
        """Regression: "working" was a success with empty content."""
        remote["answer"] = {"result": {"id": "t1", "state": state, "output": "part"}}
        result = tool.execute(input="q")
        assert not result.success
        assert result.content == (
            f"The remote task t1 is not completed (state: {state}). part"
        )
        assert result.metadata["state"] == state

    def test_an_error_reaches_the_caller(self, remote, tool):
        remote["answer"] = ERROR
        result = tool.execute(input="q")
        assert not result.success
        assert "The model is overloaded" in result.content

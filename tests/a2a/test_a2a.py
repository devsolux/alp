"""Tests for A2A protocol (Phase 16.1)."""

from __future__ import annotations

import pytest

from alp.a2a.protocol import (
    A2ARequest,
    A2AResponse,
    A2ATask,
    AgentCard,
    TaskState,
)
from alp.a2a.server import A2AServer
from alp.core.events import EventBus, EventType


class TestAgentCard:
    def test_create_card(self):
        card = AgentCard(
            name="TestAgent",
            description="A test agent",
            url="http://localhost:8000",
        )
        assert card.name == "TestAgent"

    def test_to_dict(self):
        card = AgentCard(name="TestAgent", capabilities=["text"])
        d = card.to_dict()
        assert d["name"] == "TestAgent"
        assert "text" in d["capabilities"]


class TestA2ATask:
    def test_initial_state(self):
        task = A2ATask(input_text="Hello")
        assert task.state == TaskState.SUBMITTED
        assert task.input_text == "Hello"

    def test_to_dict(self):
        task = A2ATask(input_text="Hello")
        d = task.to_dict()
        assert d["state"] == "submitted"
        assert d["input"] == "Hello"
        assert "id" in d


class TestA2ARequest:
    def test_create_request(self):
        req = A2ARequest(method="tasks/send", params={"input": "hello"})
        assert req.method == "tasks/send"

    def test_to_dict(self):
        req = A2ARequest(method="tasks/send")
        d = req.to_dict()
        assert d["jsonrpc"] == "2.0"
        assert d["method"] == "tasks/send"

    def test_to_json(self):
        req = A2ARequest(method="tasks/get")
        j = req.to_json()
        assert "tasks/get" in j


class TestA2AResponse:
    def test_success_response(self):
        resp = A2AResponse(result={"output": "hello"}, request_id="1")
        d = resp.to_dict()
        assert d["result"]["output"] == "hello"
        assert d["id"] == "1"
        assert "error" not in d

    def test_error_response(self):
        resp = A2AResponse(
            error={"code": -32601, "message": "Not found"},
            request_id="2",
        )
        d = resp.to_dict()
        assert d["error"]["code"] == -32601

    def test_from_json(self):
        import json

        data = json.dumps({"jsonrpc": "2.0", "result": "ok", "id": "3"})
        resp = A2AResponse.from_json(data)
        assert resp.result == "ok"
        assert resp.request_id == "3"


class TestA2AServer:
    def test_task_send(self):
        card = AgentCard(name="Test")
        server = A2AServer(card, handler=lambda x: f"Echo: {x}")
        response = server.handle_request(
            {
                "jsonrpc": "2.0",
                "method": "tasks/send",
                "params": {"input": "Hello"},
                "id": "1",
            }
        )
        assert response["result"]["state"] == "completed"
        assert "Echo: Hello" in response["result"]["output"]

    def test_task_send_with_message_format(self):
        card = AgentCard(name="Test")
        server = A2AServer(card, handler=lambda x: f"Got: {x}")
        response = server.handle_request(
            {
                "jsonrpc": "2.0",
                "method": "tasks/send",
                "params": {"message": {"role": "user", "parts": [{"text": "Hi"}]}},
                "id": "1",
            }
        )
        assert response["result"]["state"] == "completed"
        assert "Got: Hi" in response["result"]["output"]

    def test_task_get(self):
        card = AgentCard(name="Test")
        server = A2AServer(card, handler=lambda x: x)
        # First send a task
        send_resp = server.handle_request(
            {
                "jsonrpc": "2.0",
                "method": "tasks/send",
                "params": {"input": "test"},
                "id": "1",
            }
        )
        task_id = send_resp["result"]["id"]

        # Now get it
        get_resp = server.handle_request(
            {
                "jsonrpc": "2.0",
                "method": "tasks/get",
                "params": {"id": task_id},
                "id": "2",
            }
        )
        assert get_resp["result"]["id"] == task_id

    def test_task_get_not_found(self):
        card = AgentCard(name="Test")
        server = A2AServer(card)
        response = server.handle_request(
            {
                "jsonrpc": "2.0",
                "method": "tasks/get",
                "params": {"id": "nonexistent"},
                "id": "1",
            }
        )
        assert "error" in response

    def _running_task(self, handler):
        """A server whose *handler* works on a task, and that task's ID."""
        bus = EventBus()
        started: list[str] = []
        bus.subscribe(
            EventType.A2A_TASK_RECEIVED, lambda e: started.append(e.data["task_id"])
        )
        server = A2AServer(
            AgentCard(name="Test"),
            handler=lambda text: handler(server, started[0], text),
            bus=bus,
        )
        return server, bus

    @staticmethod
    def _call(server, method, **params):
        return server.handle_request(
            {"jsonrpc": "2.0", "method": method, "params": params, "id": "1"}
        )

    @pytest.mark.parametrize("fails", [False, True])
    def test_a_canceled_task_stays_canceled(self, fails):
        """Regression: the handler's late result overwrote the cancel."""

        def handler(server, task_id, text):
            canceled = self._call(server, "tasks/cancel", id=task_id)
            assert canceled["result"]["state"] == "canceled"
            if fails:
                raise RuntimeError("interrupted")
            return "late answer"

        server, bus = self._running_task(handler)
        states: list[str] = []
        bus.subscribe(
            EventType.A2A_TASK_COMPLETED, lambda e: states.append(e.data["state"])
        )

        sent = self._call(server, "tasks/send", input="test")["result"]

        assert (sent["state"], sent["output"], sent["history"]) == ("canceled", "", [])
        assert self._call(server, "tasks/get", id=sent["id"])["result"] == sent
        assert states == ["canceled"]

    def test_a_task_canceled_before_it_starts_does_not_run(self):
        bus = EventBus()
        called: list[str] = []
        server = A2AServer(AgentCard(name="Test"), handler=called.append, bus=bus)
        bus.subscribe(
            EventType.A2A_TASK_RECEIVED,
            lambda e: self._call(server, "tasks/cancel", id=e.data["task_id"]),
        )

        sent = self._call(server, "tasks/send", input="test")["result"]

        assert sent["state"] == "canceled"
        assert called == []

    @pytest.mark.parametrize("state", ["completed", "failed"])
    def test_a_finished_task_cannot_be_canceled(self, state):
        """Regression: a cancel after the fact hid the result."""

        def handler(text):
            if state == "failed":
                raise RuntimeError("broken")
            return text

        server = A2AServer(AgentCard(name="Test"), handler=handler)
        sent = self._call(server, "tasks/send", input="test")["result"]

        refused = self._call(server, "tasks/cancel", id=sent["id"])

        assert refused["error"]["code"] == -32002
        assert state in refused["error"]["message"]
        assert self._call(server, "tasks/get", id=sent["id"])["result"] == sent

    def test_canceling_twice_is_no_error(self):
        def handler(server, task_id, text):
            self._call(server, "tasks/cancel", id=task_id)
            again = self._call(server, "tasks/cancel", id=task_id)
            assert again["result"]["state"] == "canceled"
            return text

        server, _ = self._running_task(handler)

        assert self._call(server, "tasks/send", input="x")["result"]["state"] == (
            "canceled"
        )

    def test_unknown_method(self):
        card = AgentCard(name="Test")
        server = A2AServer(card)
        response = server.handle_request(
            {
                "jsonrpc": "2.0",
                "method": "unknown/method",
                "params": {},
                "id": "1",
            }
        )
        assert "error" in response
        assert response["error"]["code"] == -32601

    def test_events_emitted(self):
        bus = EventBus(record_history=True)
        card = AgentCard(name="Test")
        server = A2AServer(card, handler=lambda x: x, bus=bus)
        server.handle_request(
            {
                "jsonrpc": "2.0",
                "method": "tasks/send",
                "params": {"input": "test"},
                "id": "1",
            }
        )
        event_types = {e.event_type for e in bus.history}
        assert EventType.A2A_TASK_RECEIVED in event_types
        assert EventType.A2A_TASK_COMPLETED in event_types

    def test_handler_error(self):
        card = AgentCard(name="Test")

        def bad_handler(x):
            raise ValueError("boom")

        server = A2AServer(card, handler=bad_handler)
        response = server.handle_request(
            {
                "jsonrpc": "2.0",
                "method": "tasks/send",
                "params": {"input": "test"},
                "id": "1",
            }
        )
        assert response["result"]["state"] == "failed"


class TestA2AServerInvalidParams:
    """Malformed remote params are a JSON-RPC -32602, not a raised exception."""

    @pytest.mark.parametrize(
        "params",
        [
            {"message": {"role": "user", "parts": []}},
            {"message": "Hi"},
            {"message": {"parts": ["Hi"]}},
            {"message": {"parts": [{"text": 42}]}},
            {"input": ["Hi"]},
            ["Hi"],
        ],
    )
    def test_task_send_rejects_malformed_params(self, params):
        called: list[str] = []
        server = A2AServer(AgentCard(name="Test"), handler=called.append)
        response = server.handle_request(
            {"jsonrpc": "2.0", "method": "tasks/send", "params": params, "id": "1"}
        )
        assert response["error"]["code"] == -32602
        assert called == []

    @pytest.mark.parametrize("method", ["tasks/get", "tasks/cancel"])
    def test_task_lookup_rejects_non_object_params(self, method):
        server = A2AServer(AgentCard(name="Test"), handler=lambda x: x)
        response = server.handle_request(
            {"jsonrpc": "2.0", "method": method, "params": ["id"], "id": "1"}
        )
        assert response["error"]["code"] == -32602

    @pytest.mark.parametrize("method", ["tasks/get", "tasks/cancel"])
    def test_task_lookup_rejects_unhashable_id(self, method):
        server = A2AServer(AgentCard(name="Test"), handler=lambda x: x)
        response = server.handle_request(
            {"jsonrpc": "2.0", "method": method, "params": {"id": ["x"]}, "id": "1"}
        )
        assert response["error"]["code"] == -32602

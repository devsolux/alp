"""Approvals in the chat stream, end to end over HTTP.

The operator signs in, asks the configured agent to do something that needs
approval, sees the ``approval_required`` event in the stream, approves it with
``POST /v1/approvals/{id}/approve`` and gets the answer in the same stream.
Without a session the same request changes nothing.
"""

from __future__ import annotations

import json
import threading
import time
from typing import Any
from unittest.mock import MagicMock

import pytest

fastapi = pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from alp.agents.orchestrator import OrchestratorAgent  # noqa: E402
from alp.core.types import ToolResult  # noqa: E402
from alp.security.approvals import ApprovalBroker  # noqa: E402
from alp.server.app import create_app  # noqa: E402
from alp.server.operator import OPERATOR_HEADER, OperatorAuthority  # noqa: E402
from alp.tools._stubs import BaseTool, ToolSpec  # noqa: E402
from alp.tools.approval_store import ApprovalStore  # noqa: E402

BOOTSTRAP = "operator-bootstrap-credential-0123456789"


class _Notify(BaseTool):
    tool_id = "notify_team"

    def __init__(self) -> None:
        self.calls = 0

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name=self.tool_id,
            description="Message the team.",
            parameters={
                "type": "object",
                "properties": {"text": {"type": "string"}},
                "required": ["text"],
            },
            required_capabilities=["channel:send"],
        )

    def execute(self, **params: Any) -> ToolResult:
        self.calls += 1
        return ToolResult(tool_name=self.tool_id, content="delivered")


def _engine() -> MagicMock:
    engine = MagicMock()
    engine.engine_id = "mock"
    engine.health.return_value = True
    engine.list_models.return_value = ["test-model"]
    engine.generate.side_effect = [
        {
            "content": "",
            "tool_calls": [
                {
                    "id": "call-1",
                    "name": "notify_team",
                    "arguments": json.dumps({"text": "Deploy is done"}),
                }
            ],
            "finish_reason": "tool_calls",
        },
        {"content": "Told the team.", "finish_reason": "stop"},
    ]
    return engine


def _config():
    from alp.core.config import ALPConfig

    cfg = ALPConfig()
    cfg.traces.enabled = False
    cfg.security.enabled = False
    cfg.agent.context_from_memory = False
    return cfg


def _client(tmp_path) -> tuple[TestClient, _Notify, ApprovalStore]:
    tool = _Notify()
    engine = _engine()
    agent = OrchestratorAgent(
        engine,
        "test-model",
        tools=[tool],
        agent_id="server-agent",
        parallel_tools=False,
    )
    store = ApprovalStore(str(tmp_path / "approvals.db"))
    app = create_app(
        engine,
        "test-model",
        agent=agent,
        config=_config(),
        operator_authority=OperatorAuthority(bootstrap=BOOTSTRAP, local=True),
        approval_broker=ApprovalBroker(store, default_timeout=10),
    )
    return TestClient(app), tool, store


def _events(lines: list[str]) -> list[tuple[str, Any]]:
    events: list[tuple[str, Any]] = []
    name = ""
    for line in lines:
        if line.startswith("event: "):
            name = line[len("event: ") :]
        elif line.startswith("data: "):
            data = line[len("data: ") :]
            events.append(
                (name or "message", data if data == "[DONE]" else json.loads(data))
            )
            name = ""
    return events


def _stream(client: TestClient, headers: dict[str, str]) -> list[str]:
    with client.stream(
        "POST",
        "/v1/chat/completions",
        headers=headers,
        json={
            "model": "test-model",
            "stream": True,
            "messages": [{"role": "user", "content": "Tell the team"}],
        },
    ) as response:
        assert response.status_code == 200
        return list(response.iter_lines())


def _approve_when_asked(client, headers, decision: str) -> threading.Thread:
    def worker() -> None:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            pending = client.get("/v1/approvals/pending", headers=headers).json()
            ids = [a["id"] for a in pending["actions"] if a["kind"] == "interactive"]
            if ids:
                client.post(f"/v1/approvals/{ids[0]}/{decision}", headers=headers)
                return
            time.sleep(0.05)

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    return thread


def _sign_in(client: TestClient) -> dict[str, str]:
    session = client.post("/v1/operator/session", json={"token": BOOTSTRAP}).json()
    return {OPERATOR_HEADER: session["session"]}


def test_the_operator_approves_in_the_stream(tmp_path) -> None:
    client, tool, store = _client(tmp_path)
    headers = _sign_in(client)

    approver = _approve_when_asked(client, headers, "approve")
    events = _events(_stream(client, headers))
    approver.join(timeout=5)

    names = [name for name, _ in events]
    assert names.index("approval_required") < names.index("approval_decision")
    assert names.index("approval_decision") < names.index("tool_call_end")
    required = dict(events)["approval_required"]
    assert required["tool"] == "notify_team"
    assert required["effect"]["effect"] == "send"
    assert required["preview"] == {"text": "Deploy is done"}
    assert dict(events)["approval_decision"]["status"] == "claimed"
    assert tool.calls == 1
    content = "".join(
        data["choices"][0]["delta"].get("content") or ""
        for name, data in events
        if name == "message" and data != "[DONE]" and data.get("choices")
    )
    assert "Told the team." in content
    assert store.get_action(required["approval_id"]).status == "executed"


def test_a_denied_call_does_not_run(tmp_path) -> None:
    client, tool, store = _client(tmp_path)
    headers = _sign_in(client)

    approver = _approve_when_asked(client, headers, "deny")
    events = _events(_stream(client, headers))
    approver.join(timeout=5)

    assert dict(events)["approval_decision"]["status"] == "denied"
    assert tool.calls == 0


def test_without_a_session_nothing_waits_or_runs(tmp_path) -> None:
    client, tool, store = _client(tmp_path)

    events = _events(_stream(client, {}))

    assert "approval_required" not in [name for name, _ in events]
    assert tool.calls == 0
    assert store.list_pending(kind=None) == []


def test_another_client_cannot_decide_the_operators_approval(tmp_path) -> None:
    client, tool, store = _client(tmp_path)
    headers = _sign_in(client)
    seen: list[int] = []

    def intruder() -> None:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            pending = client.get("/v1/approvals/pending", headers=headers).json()
            ids = [a["id"] for a in pending["actions"] if a["kind"] == "interactive"]
            if ids:
                # No session, and a different session: both refused.
                seen.append(client.post(f"/v1/approvals/{ids[0]}/approve").status_code)
                client.post(f"/v1/approvals/{ids[0]}/deny", headers=headers)
                return
            time.sleep(0.05)

    thread = threading.Thread(target=intruder, daemon=True)
    thread.start()
    events = _events(_stream(client, headers))
    thread.join(timeout=5)

    assert seen == [401]
    assert dict(events)["approval_decision"]["status"] == "denied"
    assert tool.calls == 0

"""Messages respect an archived or paused managed agent."""

from __future__ import annotations

import time

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from alp.agents.manager import AgentManager  # noqa: E402
from alp.core.config import ALPConfig  # noqa: E402
from alp.engine._stubs import InferenceEngine, StreamChunk  # noqa: E402
from alp.server.app import create_app  # noqa: E402


class _Engine(InferenceEngine):
    engine_id = "fake"

    def generate(self, messages, *, model, **kwargs):
        return {"content": "hi", "usage": {}, "finish_reason": "stop"}

    async def stream(self, messages, *, model, **kwargs):
        yield "hi"

    async def stream_full(self, messages, *, model, **kwargs):
        yield StreamChunk(content="hi", finish_reason="stop")

    def list_models(self):
        return ["m"]

    def health(self):
        return True


@pytest.fixture
def agents(tmp_path):
    config = ALPConfig()
    config.traces.enabled = False
    config.security.audit_log_path = str(tmp_path / "audit.db")
    manager = AgentManager(db_path=str(tmp_path / "agents.db"))
    app = create_app(_Engine(), "m", config=config, agent_manager=manager)
    yield TestClient(app), manager
    manager.close()


def _wait_for_status(manager: AgentManager, agent_id: str, status: str) -> None:
    deadline = time.monotonic() + 10
    while manager.get_agent(agent_id)["status"] != status:
        assert time.monotonic() < deadline, manager.get_agent(agent_id)["status"]
        time.sleep(0.02)


@pytest.mark.parametrize(
    "body",
    [
        {"stream": True},
        {"mode": "immediate"},
        {"mode": "queued"},
    ],
)
def test_a_message_does_not_revive_an_archived_agent(agents, body):
    client, manager = agents
    agent_id = manager.create_agent(name="old", agent_type="simple")["id"]
    manager.delete_agent(agent_id)

    response = client.post(
        f"/v1/managed-agents/{agent_id}/messages", json={"content": "wake up", **body}
    )

    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "agent_archived"
    assert manager.get_agent(agent_id)["status"] == "archived"
    assert manager.list_messages(agent_id) == []


def test_archiving_during_the_request_is_a_409_too(agents, monkeypatch):
    client, manager = agents
    agent_id = manager.create_agent(name="old", agent_type="simple")["id"]
    start_tick = manager.start_tick

    def archive_first(wanted: str) -> None:
        manager.delete_agent(wanted)
        start_tick(wanted)

    monkeypatch.setattr(manager, "start_tick", archive_first)

    response = client.post(
        f"/v1/managed-agents/{agent_id}/messages",
        json={"content": "hello", "stream": True},
    )

    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "agent_archived"
    assert manager.get_agent(agent_id)["status"] == "archived"


def test_a_paused_agent_answers_and_stays_paused(agents):
    client, manager = agents
    agent_id = manager.create_agent(name="p", agent_type="simple")["id"]
    manager.pause_agent(agent_id)

    response = client.post(
        f"/v1/managed-agents/{agent_id}/messages",
        json={"content": "hello", "stream": True},
    )

    assert response.status_code == 200
    assert "[DONE]" in response.text
    _wait_for_status(manager, agent_id, "paused")

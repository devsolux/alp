"""Every chat path copes with an assistant message whose content is null."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from alp.agents.simple import SimpleAgent  # noqa: E402
from alp.core.config import ALPConfig  # noqa: E402
from alp.core.types import Role  # noqa: E402
from alp.engine._stubs import StreamChunk  # noqa: E402
from alp.server.app import create_app  # noqa: E402

_CALL = {
    "id": "call_1",
    "type": "function",
    "function": {"name": "weather", "arguments": "{}"},
}
_MESSAGES = [
    {"role": "user", "content": "Weather?"},
    {"role": "assistant", "content": None, "tool_calls": [_CALL]},
    {"role": "tool", "content": "sunny", "tool_call_id": "call_1"},
]


def _app(tmp_path, *, agent: bool = False, memory: bool = False):
    seen: list = []
    engine = MagicMock(engine_id="ollama")
    engine.list_models.return_value = ["m"]

    def generate(messages, **kwargs):
        seen.append(messages)
        return {"content": "ok", "usage": {}}

    async def stream(messages, **kwargs):
        seen.append(messages)
        yield StreamChunk(content="ok")

    engine.generate.side_effect = generate
    engine.stream_full = stream
    config = ALPConfig()
    config.traces.enabled = False
    config.agent.context_from_memory = memory
    config.security.audit_log_path = str(tmp_path / "audit.db")
    service = MagicMock()
    service.list_facts.return_value = []
    app = create_app(
        engine,
        "m",
        config=config,
        agent=SimpleAgent(engine, "m") if agent else None,
        memory_service=service if memory else None,
    )
    return TestClient(app), seen


@pytest.mark.parametrize("memory", [False, True])
@pytest.mark.parametrize("stream", [False, True])
def test_the_engine_gets_the_tool_call(tmp_path, stream, memory):
    client, seen = _app(tmp_path, memory=memory)

    response = client.post(
        "/v1/chat/completions",
        json={"model": "m", "messages": _MESSAGES, "stream": stream},
    )

    assert response.status_code == 200
    assert "ok" in response.text
    (assistant,) = [m for m in seen[0] if m.role == Role.ASSISTANT]
    assert not assistant.content
    assert assistant.tool_calls[0].name == "weather"


def test_an_agent_accepts_a_null_last_message(tmp_path):
    client, _ = _app(tmp_path, agent=True)

    response = client.post(
        "/v1/chat/completions", json={"model": "m", "messages": _MESSAGES[:2]}
    )

    assert response.status_code == 200

"""Concurrent requests to the configured agent stay isolated.

``_handle_agent`` runs every request on a fork of the shared agent, inside the
request's own run. One request's model, loop counts, taint or events never
reach another, and the shared agent itself never changes.
"""

from __future__ import annotations

import threading
import time
from unittest.mock import MagicMock

import pytest

fastapi = pytest.importorskip("fastapi")

from alp.agents._stubs import AgentResult, BaseAgent, ToolUsingAgent  # noqa: E402
from alp.core.run_context import RunContext, current_run  # noqa: E402
from alp.server.models import ChatCompletionRequest, ChatMessage  # noqa: E402
from alp.server.routes import _handle_agent  # noqa: E402


def _make_request(model: str, text: str) -> ChatCompletionRequest:
    return ChatCompletionRequest(
        model=model,
        messages=[ChatMessage(role="user", content=text)],
    )


class _RecordingAgent(BaseAgent):
    """Reports the model and run it saw partway through ``run()``."""

    agent_id = "recording"

    def __init__(self, model: str) -> None:
        super().__init__(MagicMock(), model, temperature=0.1, max_tokens=16)

    def run(self, input: str, context=None, **kwargs) -> AgentResult:
        time.sleep(0.005)
        seen_model = self._model
        run = current_run()
        time.sleep(0.005)
        return AgentResult(
            content=f"{input}:{seen_model}:{run.run_id if run else '-'}", turns=1
        )


def test_concurrent_model_overrides_do_not_leak_or_change_shared_agent():
    agent = _RecordingAgent(model="default-model")
    n_workers = 16
    results: dict[int, str] = {}
    runs: dict[int, RunContext] = {}
    lock = threading.Lock()

    def worker(i: int) -> None:
        model = f"model-{i}"
        run = RunContext(model=model)
        resp = _handle_agent(agent, model, _make_request(model, f"req-{i}"), run=run)
        with lock:
            results[i] = resp.choices[0].message.content
            runs[i] = run

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(n_workers)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
        assert not t.is_alive(), "worker thread hung"

    for i in range(n_workers):
        assert results[i] == f"req-{i}:model-{i}:{runs[i].run_id}"
    assert agent._model == "default-model"


def test_empty_model_keeps_the_agent_model():
    agent = _RecordingAgent(model="default-model")
    resp = _handle_agent(agent, "", _make_request("", "hi"))
    assert resp.choices[0].message.content.startswith("hi:default-model:")


class _ToolAgent(ToolUsingAgent):
    agent_id = "tool-agent"

    def run(self, input: str, context=None, **kwargs) -> AgentResult:
        return AgentResult(content=input, turns=1)


def test_fork_gives_tool_agents_their_own_executor_and_loop_guard():
    agent = _ToolAgent(
        MagicMock(), "m", tools=[], temperature=0.1, max_tokens=16, max_turns=3
    )
    fork = agent.fork(model="other")

    assert fork._model == "other"
    assert agent._model == "m"
    assert fork._executor is not agent._executor
    assert fork._executor._fallback_run is not agent._executor._fallback_run
    assert fork._tools is not agent._tools
    if agent._loop_guard is not None:
        assert fork._loop_guard is not agent._loop_guard

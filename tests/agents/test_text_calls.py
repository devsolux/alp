"""Tool calls written as text, and sentences that only look like one."""

from __future__ import annotations

import pytest

from alp.agents._text_calls import find_action
from alp.agents.monitor_operative import MonitorOperativeAgent
from alp.agents.native_openhands import NativeOpenHandsAgent
from alp.agents.native_react import NativeReActAgent
from tests.agents.fake_engine import FakeEngine

ANSWER = "Recommended action: restart the router."


@pytest.mark.parametrize(
    ("text", "tool"),
    [
        ("Action: search", "search"),
        ("Thought: go\n  action: search\nAction Input: {}", "search"),
        ("I need it. Action: search\nAction Input: {}", "search"),
        ("Action: a\nAction: b\nAction Input: {}", "a"),
        (ANSWER, None),
        ("Next action: none.\nWe are done.", None),
        ("Just an answer.", None),
    ],
)
def test_find_action(text, tool) -> None:
    call = find_action(text)

    assert (call and call[0]) == tool
    if call:
        assert text[: call[1]].endswith(tool)


@pytest.mark.parametrize(
    "agent_cls", [NativeReActAgent, NativeOpenHandsAgent, MonitorOperativeAgent]
)
def test_a_sentence_about_an_action_is_the_answer(agent_cls) -> None:
    """Regression: it ran as a tool named "restart the router."."""
    engine = FakeEngine([{"content": ANSWER, "finish_reason": "stop"}])

    result = agent_cls(engine, "test-model").run("What now?")

    assert result.content == ANSWER
    assert result.tool_results == []

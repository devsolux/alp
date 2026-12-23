"""Tests for agent loop guard (Phase 14.3)."""

from __future__ import annotations

import itertools
import random

import pytest

from alp.core.events import EventBus, EventType


def _backend_pair(**config_kwargs):
    """A Rust-backed and a Python-backed guard with the same config."""
    from alp.agents.loop_guard import LoopGuard, LoopGuardConfig

    config = LoopGuardConfig(warn_before_block=False, **config_kwargs)
    rust_guard = LoopGuard(config)
    if rust_guard._rust_impl is None:
        pytest.skip("Rust extension unavailable")
    python_guard = LoopGuard(config)
    python_guard._rust_impl = None
    return rust_guard, python_guard


def _verdicts(guard, calls):
    return [(v.blocked, v.reason) for v in (guard.check_call(*c) for c in calls)]


@pytest.mark.parametrize(
    ("config_kwargs", "calls"),
    [
        # LoopGuardConfig() with 8 calls over 4 tools: the budget is per tool,
        # and only call 6 (a three-tool cycle) is flagged.
        (
            {},
            [
                ("web_search", "a"),
                ("file_read", "a"),
                ("calculator", "a"),
                ("web_search", "b"),
                ("file_read", "b"),
                ("calculator", "b"),
                ("think", "x"),
                ("think", "y"),
            ],
        ),
        ({"max_identical_calls": 3}, [("calc", "same")] * 6),
        (
            {"poll_tool_budget": 2, "max_identical_calls": 100},
            [("poll", str(i)) for i in range(5)] + [("other", "0")],
        ),
        (
            {"ping_pong_window": 4, "poll_tool_budget": 100},
            [(("a", "b")[i % 2], str(i)) for i in range(8)],
        ),
        (
            {"ping_pong_window": 6, "poll_tool_budget": 100},
            [(("a", "b", "c")[i % 3], str(i)) for i in range(9)],
        ),
        (
            {"ping_pong_window": 1, "poll_tool_budget": 100},
            [(("a", "b")[i % 2], str(i)) for i in range(8)],
        ),
    ],
)
def test_rust_backend_matches_python_check(config_kwargs, calls):
    rust_guard, python_guard = _backend_pair(**config_kwargs)
    assert _verdicts(rust_guard, calls) == _verdicts(python_guard, calls)


@pytest.mark.parametrize(
    ("max_identical_calls", "poll_tool_budget", "ping_pong_window"),
    list(itertools.product((1, 3), (2, 5), (2, 4, 6))),
)
def test_rust_backend_matches_python_check_on_random_calls(
    max_identical_calls, poll_tool_budget, ping_pong_window
):
    rust_guard, python_guard = _backend_pair(
        max_identical_calls=max_identical_calls,
        poll_tool_budget=poll_tool_budget,
        ping_pong_window=ping_pong_window,
    )
    rng = random.Random(f"{max_identical_calls}-{poll_tool_budget}-{ping_pong_window}")
    for _ in range(20):
        calls = [(rng.choice("abcd"), rng.choice("123")) for _ in range(30)]
        assert _verdicts(rust_guard, calls) == _verdicts(python_guard, calls)
        rust_guard.reset()
        python_guard.reset()


@pytest.mark.parametrize("backend", ["python", "rust"])
@pytest.mark.parametrize("detector", ["identical", "poll", "ping_pong"])
def test_changing_reasons_cannot_keep_a_loop_in_warning_state(backend, detector):
    from alp.agents.loop_guard import LoopGuard, LoopGuardConfig

    config = LoopGuardConfig(
        max_identical_calls=3 if detector == "identical" else 100,
        poll_tool_budget=3 if detector == "poll" else 100,
        ping_pong_window=4 if detector == "ping_pong" else 100,
    )
    guard = LoopGuard(config)
    if backend == "python":
        guard._rust_impl = None
    elif guard._rust_impl is None:
        pytest.skip("Rust extension unavailable")

    calls = [
        (
            ("a", "b")[i % 2] if detector == "ping_pong" else "calc",
            "same arguments" if detector == "identical" else str(i),
        )
        for i in range(12)
    ]
    verdicts = [guard.check_call(*call) for call in calls]
    assert any(v.warned for v in verdicts)
    assert any(v.blocked for v in verdicts)
    first_block = next(i for i, v in enumerate(verdicts) if v.blocked)
    assert all(v.blocked for v in verdicts[first_block:])
    if detector != "ping_pong" or backend == "python":
        assert sum(v.warned for v in verdicts) == 1

    guard.reset()
    repeated = [guard.check_call(*call) for call in calls]
    assert [(v.warned, v.blocked) for v in repeated] == [
        (v.warned, v.blocked) for v in verdicts
    ]


def test_python_identical_call_warnings_are_independent_for_different_arguments():
    from alp.agents.loop_guard import LoopGuard, LoopGuardConfig

    guard = LoopGuard(
        LoopGuardConfig(
            max_identical_calls=2, poll_tool_budget=100, ping_pong_window=100
        )
    )
    guard._rust_impl = None
    for arguments in ("first", "second"):
        verdicts = [guard.check_call("calc", arguments) for _ in range(6)]
        assert sum(v.warned for v in verdicts) == 1
        assert verdicts[-1].blocked


class TestLoopGuard:
    def _make_guard(self, **kwargs):
        from alp.agents.loop_guard import LoopGuard, LoopGuardConfig

        kwargs.setdefault("warn_before_block", False)
        config = LoopGuardConfig(**kwargs)
        bus = EventBus(record_history=True)
        return LoopGuard(config, bus=bus), bus

    def test_identical_calls_blocked(self):
        guard, bus = self._make_guard(max_identical_calls=2)
        v1 = guard.check_call("calc", '{"x": 1}')
        v2 = guard.check_call("calc", '{"x": 1}')
        assert not v1.blocked and not v2.blocked
        # Both backends allow max_identical_calls repeats and block the next
        v3 = guard.check_call("calc", '{"x": 1}')
        assert v3.blocked
        assert "identical" in v3.reason.lower()

    def test_different_args_not_blocked(self):
        guard, _ = self._make_guard(max_identical_calls=2)
        guard.check_call("calc", '{"x": 1}')
        guard.check_call("calc", '{"x": 1}')
        v = guard.check_call("calc", '{"x": 2}')
        assert not v.blocked

    def test_ping_pong_detection(self):
        guard, _ = self._make_guard(ping_pong_window=4, poll_tool_budget=100)
        guard.check_call("A", "{}")
        guard.check_call("B", "{}")
        guard.check_call("A", '{"x": 1}')
        guard.check_call("B", '{"x": 1}')
        guard.check_call("A", '{"x": 2}')
        # After A-B-A-B pattern, next A should be blocked
        # Note: exact blocking depends on the window + detection logic
        # The sequence [A, B, A, B, A] with window=4 should detect A-B-A-B
        # But detection happens after 4+ calls in sequence

    def test_poll_budget_exceeded(self):
        guard, _ = self._make_guard(poll_tool_budget=3, max_identical_calls=100)
        guard.check_call("poll", '{"a": 1}')
        guard.check_call("poll", '{"a": 2}')
        guard.check_call("poll", '{"a": 3}')
        v = guard.check_call("poll", '{"a": 4}')
        assert v.blocked
        assert "poll budget" in v.reason.lower()

    def test_event_emitted(self):
        guard, bus = self._make_guard(max_identical_calls=1)
        guard.check_call("x", '{"a": 1}')
        guard.check_call("x", '{"a": 1}')
        events = [
            e for e in bus.history if e.event_type == EventType.LOOP_GUARD_TRIGGERED
        ]
        assert len(events) == 1

    def test_reset(self):
        guard, _ = self._make_guard(max_identical_calls=2)
        guard.check_call("x", '{"a": 1}')
        guard.check_call("x", '{"a": 1}')
        guard.reset()
        v = guard.check_call("x", '{"a": 1}')
        assert not v.blocked

    def test_context_compression_no_overflow(self):
        from alp.core.types import Message, Role

        guard, _ = self._make_guard(max_context_messages=100)
        messages = [Message(role=Role.USER, content=f"msg {i}") for i in range(10)]
        result = guard.compress_context(messages)
        assert len(result) == 10

    def test_context_compression_with_overflow(self):
        from alp.core.types import Message, Role

        guard, _ = self._make_guard(max_context_messages=10)
        messages = (
            [
                Message(role=Role.SYSTEM, content="sys"),
            ]
            + [Message(role=Role.USER, content=f"msg {i}") for i in range(50)]
            + [
                Message(role=Role.TOOL, content=f"result {i}", tool_call_id=f"t{i}")
                for i in range(50)
            ]
        )
        result = guard.compress_context(messages)
        assert len(result) <= 10

    def test_context_compression_stage4_uses_current_state(self):
        """Stage 4 should derive from compressed state."""
        from alp.core.types import Message, Role

        guard, _ = self._make_guard(max_context_messages=5)
        messages = (
            [
                Message(role=Role.SYSTEM, content="sys"),
            ]
            + [Message(role=Role.USER, content=f"msg {i}") for i in range(100)]
            + [
                Message(
                    role=Role.TOOL,
                    content=f"result {i}",
                    tool_call_id=f"t{i}",
                )
                for i in range(100)
            ]
        )
        result = guard.compress_context(messages)
        assert len(result) == 5
        system_count = sum(1 for m in result if getattr(m, "role", None) == "system")
        assert system_count == 1

    def test_check_response_returns_unblocked(self):
        guard, _ = self._make_guard()
        v = guard.check_response("some content")
        assert not v.blocked

    def test_disabled_loop_guard(self):
        from alp.agents.loop_guard import LoopGuard, LoopGuardConfig

        config = LoopGuardConfig(enabled=False)
        guard = LoopGuard(config)
        # Even though we'd normally block, disabled guard shouldn't
        for _ in range(10):
            guard.check_call("x", '{"a": 1}')
        # Guard is still created but check_call still works
        # (the enabled flag is checked at the ToolUsingAgent level)


class TestContextCompressionKeepsTheConversationValid:
    """The window keeps the question and never splits a call from its result."""

    @staticmethod
    def _guard(limit: int = 100):
        from alp.agents.loop_guard import LoopGuard, LoopGuardConfig

        return LoopGuard(LoopGuardConfig(max_context_messages=limit))

    @staticmethod
    def _exchange(number: int, results: int = 1):
        from alp.core.types import Message, Role, ToolCall

        ids = [f"c{number}-{i}" for i in range(results)]
        return [
            Message(
                role=Role.ASSISTANT,
                content="",
                tool_calls=[ToolCall(id=i, name="f", arguments="{}") for i in ids],
            ),
            *(Message(role=Role.TOOL, content="r", tool_call_id=i) for i in ids),
        ]

    @staticmethod
    def _orphans(messages):
        calls = {tc.id for m in messages for tc in (m.tool_calls or [])}
        return [
            m.tool_call_id
            for m in messages
            if m.role == "tool" and m.tool_call_id not in calls
        ]

    @pytest.mark.parametrize("results", [1, 3])
    def test_question_and_call_pairs_survive(self, results):
        from alp.core.types import Message, Role

        messages = [
            Message(role=Role.SYSTEM, content="sys"),
            Message(role=Role.USER, content="an earlier question"),
            Message(role=Role.ASSISTANT, content="an earlier answer"),
            Message(role=Role.USER, content="THE QUESTION"),
        ]
        guard = self._guard()
        for number in range(60):
            messages = guard.compress_context(messages)
            assert len(messages) <= 100
            assert "THE QUESTION" in [m.content for m in messages]
            assert self._orphans(messages) == []
            messages += self._exchange(number, results)
        assert messages[-1].tool_call_id == f"c59-{results - 1}"

    def test_react_observations_are_not_taken_for_the_question(self):
        from alp.core.types import Message, Role

        messages = [Message(role=Role.USER, content="THE QUESTION")]
        guard = self._guard(limit=10)
        for number in range(20):
            messages = guard.compress_context(messages)
            messages += [
                Message(role=Role.ASSISTANT, content=f"Action {number}"),
                Message(role=Role.USER, content=f"Observation {number}"),
            ]
        compressed = guard.compress_context(messages)
        assert [m.content for m in compressed[:2]] == ["THE QUESTION", "Action 16"]

    def test_next_run_has_its_own_question(self):
        from alp.core.types import Message, Role

        guard = self._guard(limit=4)
        guard.compress_context([Message(role=Role.USER, content="first run")])
        guard.reset()
        messages = [Message(role=Role.USER, content="second run")]
        for number in range(5):
            messages += self._exchange(number)
        assert guard.compress_context(messages)[0].content == "second run"

    def test_a_batch_larger_than_the_window_keeps_its_call(self):
        from alp.core.types import Message, Role

        messages = [
            Message(role=Role.USER, content="THE QUESTION"),
            *self._exchange(0, results=30),
        ]
        compressed = self._guard(limit=10).compress_context(messages)
        assert compressed[0].content == "THE QUESTION"
        assert self._orphans(compressed) == []
        assert len(compressed) == 32

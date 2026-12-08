"""Run context: lineage, deadlines, cancellation, taint and run-scoped events."""

from __future__ import annotations

import asyncio
import threading
import time

import pytest

from alp.core.events import EventBus, EventType
from alp.core.run_context import (
    ACTOR_OPERATOR,
    Actor,
    RunCancelledError,
    RunContext,
    current_run,
    use_run,
)


def test_use_run_sets_and_restores_the_current_run() -> None:
    outer = RunContext()
    inner = RunContext()
    assert current_run() is None
    with use_run(outer):
        assert current_run() is outer
        with use_run(inner):
            assert current_run() is inner
        assert current_run() is outer
    assert current_run() is None


def test_children_share_the_root_and_reach_their_ancestors_sinks() -> None:
    root = RunContext(actor=Actor(kind=ACTOR_OPERATOR, id="op", operator_id="op"))
    child = root.child(agent_id="researcher")
    seen: list[tuple[str, dict]] = []
    root.add_sink(lambda name, data: seen.append((name, data)))

    child.emit("delegation_start", {"agent": "researcher"})

    assert child.root_run_id == root.run_id
    assert child.parent_run_id == root.run_id
    assert child.actor == root.actor
    assert seen[0][1]["run_id"] == child.run_id
    assert seen[0][1]["root_run_id"] == root.run_id


def test_cancelling_a_parent_cancels_its_children() -> None:
    root = RunContext()
    child = root.child(agent_id="a")
    root.cancel("stopped")
    assert child.cancelled
    with pytest.raises(RunCancelledError):
        child.raise_if_cancelled()


def test_a_child_never_outlives_its_parent() -> None:
    root = RunContext(deadline=time.monotonic() + 1)
    child = root.child(agent_id="a", deadline=time.monotonic() + 100)
    remaining = child.remaining()
    assert remaining is not None and remaining <= 1


def test_control_tools_are_not_inherited_unless_both_allow() -> None:
    root = RunContext(control_tools=True)
    assert root.child(agent_id="a").control_tools is False
    assert root.child(agent_id="a", control_tools=True).control_tools is True
    assert RunContext().child(agent_id="a", control_tools=True).control_tools is False


def test_a_child_inherits_its_parents_taint() -> None:
    root = RunContext()
    root.begin_taint(["my api key is sk-proj-" + "x" * 40])
    child = root.child(agent_id="a")
    child.begin_taint([])
    assert root.taint() is not None
    assert child.taint() == root.taint()


def test_the_bus_stamps_events_with_the_current_run() -> None:
    bus = EventBus(record_history=True)
    run = RunContext()
    with use_run(run):
        bus.publish(EventType.TOOL_CALL_START, {"tool": "x"})
    bus.publish(EventType.TOOL_CALL_START, {"tool": "y"})
    stamped, plain = bus.history[-2:]
    assert stamped.data["run_id"] == run.run_id
    assert stamped.data["root_run_id"] == run.root_run_id
    assert "run_id" not in plain.data


def test_event_streams_only_see_their_own_run() -> None:
    from alp.server.runs import RunEventStream, StreamDone

    async def collect(run: RunContext, label: str) -> list[str]:
        lines: list[str] = []

        def work() -> str:
            for i in range(5):
                run.emit("tool_call_start", {"tool": f"{label}-{i}"})
                time.sleep(0.005)
            return label

        async for item in RunEventStream(run).run(work):
            if isinstance(item, StreamDone):
                assert item.value == label
            else:
                lines.append(item)
        return lines

    async def main() -> tuple[list[str], list[str]]:
        return await asyncio.gather(
            collect(RunContext(), "a"), collect(RunContext(), "b")
        )

    a_lines, b_lines = asyncio.run(main())
    assert len(a_lines) == len(b_lines) == 5
    assert all('"a-' in line for line in a_lines)
    assert all('"b-' in line for line in b_lines)


def test_a_disconnected_stream_cancels_its_run() -> None:
    from alp.server.runs import RunEventStream

    run = RunContext()
    started = threading.Event()

    def work() -> None:
        started.set()
        while not run.cancelled:
            time.sleep(0.01)

    async def main() -> None:
        stream = RunEventStream(run).run(work)
        run.emit("tool_call_start", {"tool": "x"})
        await stream.__anext__()
        await stream.aclose()

    asyncio.run(main())
    assert run.cancelled
    assert run.cancel_reason == "disconnected"

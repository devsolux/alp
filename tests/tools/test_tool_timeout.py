"""Tests for tool execution timeout (Phase 14.1)."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from pathlib import Path

from alp.core.events import EventBus, EventType
from alp.core.types import ToolCall, ToolResult
from alp.tools._stubs import (
    _MAX_PENDING_TOOL_CALLS,
    _MAX_TOOL_WORKERS,
    BaseTool,
    ToolExecutor,
    ToolSpec,
)


class SlowTool(BaseTool):
    """A tool that sleeps for a configurable duration."""

    tool_id = "slow_tool"

    def __init__(self, delay: float = 5.0):
        self._delay = delay

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="slow_tool",
            description="A tool that takes a long time.",
            timeout_seconds=1.0,  # 1-second timeout
        )

    def execute(self, **params) -> ToolResult:
        time.sleep(self._delay)
        return ToolResult(tool_name="slow_tool", content="Done", success=True)


class FastTool(BaseTool):
    """A tool that returns immediately."""

    tool_id = "fast_tool"

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="fast_tool",
            description="A fast tool.",
            timeout_seconds=10.0,
        )

    def execute(self, **params) -> ToolResult:
        return ToolResult(
            tool_name="fast_tool",
            content=f"Result: {params.get('input', '')}",
            success=True,
        )


class TestToolTimeout:
    def test_fast_tool_succeeds(self):
        executor = ToolExecutor([FastTool()])
        call = ToolCall(id="1", name="fast_tool", arguments='{"input": "hello"}')
        result = executor.execute(call)
        assert result.success
        assert "hello" in result.content

    def test_slow_tool_times_out(self):
        executor = ToolExecutor([SlowTool(delay=5.0)])
        call = ToolCall(id="1", name="slow_tool", arguments="{}")
        result = executor.execute(call)
        assert not result.success
        assert "timed out" in result.content

    def test_slow_tool_times_out_promptly(self):
        """execute() must return around the configured timeout, not wait
        for the slow tool to actually finish (issue #749)."""
        executor = ToolExecutor([SlowTool(delay=8.0)])
        call = ToolCall(id="1", name="slow_tool", arguments="{}")

        t0 = time.time()
        result = executor.execute(call)
        elapsed = time.time() - t0

        assert not result.success
        assert elapsed < 7.0, (
            f"execute() took {elapsed:.1f}s to return; expected it to "
            "return promptly after the 1s timeout instead of blocking "
            "until the 8s tool finished"
        )

    def test_timeout_event_emitted(self):
        bus = EventBus(record_history=True)
        executor = ToolExecutor([SlowTool(delay=5.0)], bus=bus)
        call = ToolCall(id="1", name="slow_tool", arguments="{}")
        executor.execute(call)

        timeout_events = [
            e for e in bus.history if e.event_type == EventType.TOOL_TIMEOUT
        ]
        assert len(timeout_events) == 1
        assert timeout_events[0].data["tool"] == "slow_tool"

    def test_default_timeout_used(self):
        """When ToolSpec has no timeout, the executor default is used."""

        class NoTimeoutTool(BaseTool):
            tool_id = "no_timeout"

            @property
            def spec(self):
                return ToolSpec(
                    name="no_timeout",
                    description="test",
                    timeout_seconds=0,
                )

            def execute(self, **params):
                return ToolResult(tool_name="no_timeout", content="ok")

        executor = ToolExecutor([NoTimeoutTool()], default_timeout=60.0)
        call = ToolCall(id="1", name="no_timeout", arguments="{}")
        result = executor.execute(call)
        assert result.success

    def test_timeout_seconds_on_toolspec(self):
        spec = ToolSpec(name="test", description="test", timeout_seconds=42.0)
        assert spec.timeout_seconds == 42.0

    def test_unknown_tool(self):
        executor = ToolExecutor([FastTool()])
        call = ToolCall(id="1", name="nonexistent", arguments="{}")
        result = executor.execute(call)
        assert not result.success
        assert "Unknown tool" in result.content

    def test_repeated_timeouts_use_bounded_workers(self):
        """Timed-out calls must not create one live thread per invocation."""
        started: list[str] = []
        release = threading.Event()

        class StuckTool(BaseTool):
            tool_id = "stuck_tool"

            @property
            def spec(self) -> ToolSpec:
                return ToolSpec(
                    name="stuck_tool", description="test", timeout_seconds=0.01
                )

            def execute(self, **params) -> ToolResult:
                started.append(threading.current_thread().name)
                release.wait(120)
                return ToolResult(tool_name="stuck_tool", content="Done", success=True)

        def live_tool_workers() -> set[threading.Thread]:
            return {
                thread
                for thread in threading.enumerate()
                if thread.name.startswith("alp-tool-")
            }

        # Workers left by earlier tests may still be alive, so count only new ones.
        workers_before = live_tool_workers()
        executor = ToolExecutor([StuckTool()])
        results = []

        def call() -> None:
            results.append(
                executor.execute(
                    ToolCall(id=str(len(results)), name="stuck_tool", arguments="{}")
                )
            )

        try:
            # On a busy computer a call can time out before a worker takes it,
            # and a tool of an earlier test can still hold a worker. So call
            # until every worker is stuck, not a fixed number of times.
            deadline = time.monotonic() + 60
            while len(started) < _MAX_TOOL_WORKERS:
                assert time.monotonic() < deadline, f"only {len(started)} are stuck"
                call()
                time.sleep(0.005)
            # Nothing leaves the queue now, so these must fill it.
            for _ in range(_MAX_PENDING_TOOL_CALLS + 1):
                call()

            assert len(results) > _MAX_TOOL_WORKERS + _MAX_PENDING_TOOL_CALLS
            assert len(live_tool_workers() - workers_before) <= _MAX_TOOL_WORKERS
            # The pool is shared, so its total size is bounded even when leftover
            # workers are already alive and the new-worker count above is zero.
            assert len(live_tool_workers()) <= _MAX_TOOL_WORKERS
            assert len(started) == len(set(started)) == _MAX_TOOL_WORKERS
            assert all(not result.success for result in results)
            assert "capacity is exhausted" in results[-1].content
        finally:
            release.set()

    def test_timed_out_tool_does_not_delay_process_exit(self):
        """A permanently blocked tool runs only on daemon workers."""
        source_root = Path(__file__).resolve().parents[2] / "src"
        env = {**os.environ, "PYTHONPATH": str(source_root)}
        script = """
import threading
from alp.core.types import ToolCall, ToolResult
from alp.tools._stubs import BaseTool, ToolExecutor, ToolSpec

block = threading.Event()
class BlockingTool(BaseTool):
    tool_id = "blocking"
    @property
    def spec(self):
        return ToolSpec(name="blocking", description="test", timeout_seconds=0.01)
    def execute(self, **params):
        block.wait()
        return ToolResult(tool_name="blocking", content="done")

result = ToolExecutor([BlockingTool()]).execute(
    ToolCall(id="1", name="blocking", arguments="{}")
)
assert not result.success
"""
        completed = subprocess.run(
            [sys.executable, "-c", script],
            env=env,
            capture_output=True,
            text=True,
            # A hung exit never ends; the margin covers interpreter start-up
            # on a loaded machine.
            timeout=20,
            check=False,
        )
        assert completed.returncode == 0, completed.stderr

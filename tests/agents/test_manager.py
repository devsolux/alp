"""Tests for AgentManager persistent agent lifecycle."""

from __future__ import annotations

import concurrent.futures
import tempfile
import threading
import time
from pathlib import Path

import pytest


@pytest.fixture
def manager():
    """Create an AgentManager with a temp database."""
    from alp.agents.manager import AgentManager

    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "agents.db"
        mgr = AgentManager(db_path=str(db_path))
        yield mgr
        mgr.close()


class TestAgentCRUD:
    def test_create_agent(self, manager):
        agent = manager.create_agent(
            name="researcher",
            agent_type="monitor_operative",
            config={
                "tools": ["web_search"],
                "schedule_type": "cron",
                "schedule_value": "0 9 * * *",
            },
        )
        assert agent["id"]
        assert agent["name"] == "researcher"
        assert agent["agent_type"] == "monitor_operative"
        assert agent["status"] == "idle"

    def test_list_agents(self, manager):
        manager.create_agent(name="agent1", agent_type="simple")
        manager.create_agent(name="agent2", agent_type="orchestrator")
        agents = manager.list_agents()
        assert len(agents) == 2
        names = {a["name"] for a in agents}
        assert names == {"agent1", "agent2"}

    def test_get_agent(self, manager):
        created = manager.create_agent(name="test", agent_type="simple")
        fetched = manager.get_agent(created["id"])
        assert fetched is not None
        assert fetched["name"] == "test"

    def test_get_agent_not_found(self, manager):
        assert manager.get_agent("nonexistent") is None

    def test_update_agent(self, manager):
        from alp.agents.grants import AgentChanges

        created = manager.create_agent(name="old", agent_type="simple")
        updated = manager.apply_changes(
            created["id"],
            AgentChanges(name="new"),
            expected_revision=created["revision"],
            actor="test",
        )
        assert updated["name"] == "new"
        assert updated["revision"] == created["revision"] + 1

    def test_update_agent_refuses_settings(self, manager):
        created = manager.create_agent(name="old", agent_type="simple")
        with pytest.raises(TypeError):
            manager.update_agent(created["id"], name="new")

    def test_a_stale_revision_is_refused(self, manager):
        from alp.agents.grants import AgentChanges, StoreConflict

        created = manager.create_agent(name="old", agent_type="simple")
        manager.apply_changes(
            created["id"], AgentChanges(name="mid"), expected_revision=None, actor="a"
        )
        with pytest.raises(StoreConflict):
            manager.apply_changes(
                created["id"],
                AgentChanges(name="new"),
                expected_revision=created["revision"],
                actor="b",
            )
        assert manager.get_agent(created["id"])["name"] == "mid"

    def test_delete_agent_soft(self, manager):
        created = manager.create_agent(name="doomed", agent_type="simple")
        manager.delete_agent(created["id"])
        agent = manager.get_agent(created["id"])
        assert agent["status"] == "archived"

    def test_pause_resume(self, manager):
        created = manager.create_agent(name="pausable", agent_type="simple")
        manager.pause_agent(created["id"])
        assert manager.get_agent(created["id"])["status"] == "paused"
        manager.resume_agent(created["id"])
        assert manager.get_agent(created["id"])["status"] == "idle"


class TestTaskCRUD:
    def test_create_task(self, manager):
        agent = manager.create_agent(name="worker", agent_type="simple")
        task = manager.create_task(agent["id"], description="Find papers on reasoning")
        assert task["id"]
        assert task["description"] == "Find papers on reasoning"
        assert task["status"] == "pending"

    def test_list_tasks(self, manager):
        agent = manager.create_agent(name="worker", agent_type="simple")
        manager.create_task(agent["id"], description="task1")
        manager.create_task(agent["id"], description="task2")
        tasks = manager.list_tasks(agent["id"])
        assert len(tasks) == 2

    def test_update_task(self, manager):
        agent = manager.create_agent(name="worker", agent_type="simple")
        task = manager.create_task(agent["id"], description="task1")
        updated = manager.update_task(task["id"], status="completed")
        assert updated["status"] == "completed"

    def test_delete_task(self, manager):
        agent = manager.create_agent(name="worker", agent_type="simple")
        task = manager.create_task(agent["id"], description="task1")
        manager.delete_task(task["id"])
        tasks = manager.list_tasks(agent["id"])
        assert len(tasks) == 0


class TestChannelBindings:
    def test_bind_channel(self, manager):
        agent = manager.create_agent(name="slacker", agent_type="simple")
        binding = manager.bind_channel(
            agent["id"],
            channel_type="slack",
            config={
                "channel": "#research",
                "mention_only": False,
                "typing_indicators": True,
            },
        )
        assert binding["id"]
        assert binding["channel_type"] == "slack"

    def test_list_bindings(self, manager):
        agent = manager.create_agent(name="slacker", agent_type="simple")
        manager.bind_channel(
            agent["id"], channel_type="slack", config={"channel": "#a"}
        )
        manager.bind_channel(
            agent["id"], channel_type="telegram", config={"chat_id": "123"}
        )
        bindings = manager.list_channel_bindings(agent["id"])
        assert len(bindings) == 2

    def test_unbind_channel(self, manager):
        agent = manager.create_agent(name="slacker", agent_type="simple")
        binding = manager.bind_channel(agent["id"], channel_type="slack", config={})
        manager.unbind_channel(binding["id"])
        assert len(manager.list_channel_bindings(agent["id"])) == 0


class TestSummaryMemory:
    def test_initial_summary_empty(self, manager):
        agent = manager.create_agent(name="test", agent_type="simple")
        assert agent["summary_memory"] == ""

    def test_update_summary(self, manager):
        agent = manager.create_agent(name="test", agent_type="simple")
        manager.update_summary_memory(agent["id"], "Key finding: X is Y")
        updated = manager.get_agent(agent["id"])
        assert updated["summary_memory"] == "Key finding: X is Y"

    def test_summary_max_length(self, manager):
        # Import the cap from the module so this test follows the constant
        # rather than hardcoding a number that drifts every time the cap is
        # tuned (it was 2000, then 16000 after the truncation fix).
        from alp.agents.manager import _SUMMARY_MAX

        agent = manager.create_agent(name="test", agent_type="simple")
        long_text = "x" * (_SUMMARY_MAX + 1000)
        manager.update_summary_memory(agent["id"], long_text)
        updated = manager.get_agent(agent["id"])
        assert len(updated["summary_memory"]) == _SUMMARY_MAX


class TestConcurrency:
    def test_run_tick_guard(self, manager):
        agent = manager.create_agent(name="busy", agent_type="simple")
        # Simulate agent running
        manager._set_status(agent["id"], "running")
        # Trying to run again should raise
        with pytest.raises(ValueError, match="already executing"):
            manager.start_tick(agent["id"])

    def test_start_tick_is_atomic_across_connections(self, tmp_path, monkeypatch):
        """Only one caller may acquire a tick when two connections race."""
        from alp.agents.manager import AgentManager

        db_path = tmp_path / "agents.db"
        first = AgentManager(str(db_path))
        second = AgentManager(str(db_path))
        try:
            agent = first.create_agent(name="racing", agent_type="simple")

            # The old implementation read the idle row before calling
            # _set_status(). Holding both writers at that boundary makes the
            # check-then-update race deterministic on the unfixed code.
            writers_ready = threading.Barrier(2)
            original_set_status = AgentManager._set_status

            def hold_running_writes(self, agent_id, status):
                if status == "running":
                    writers_ready.wait(timeout=5)
                return original_set_status(self, agent_id, status)

            monkeypatch.setattr(AgentManager, "_set_status", hold_running_writes)

            managers = (first, second)
            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                futures = [
                    pool.submit(current.start_tick, agent["id"]) for current in managers
                ]
                outcomes = []
                for future in futures:
                    try:
                        future.result(timeout=5)
                    except ValueError as exc:
                        outcomes.append(str(exc))
                    else:
                        outcomes.append("success")

            assert outcomes.count("success") == 1
            assert sum("already executing" in outcome for outcome in outcomes) == 1
            assert first.get_agent(agent["id"])["status"] == "running"
        finally:
            first.close()
            second.close()

    def test_start_tick_serializes_its_uncommitted_update(self, manager):
        """Shared-connection callers cannot observe or commit a partial tick."""
        agent = manager.create_agent(name="pending-tick", agent_type="simple")
        original_connection = manager._conn
        update_pending = threading.Event()
        allow_commit = threading.Event()
        reader_started = threading.Event()
        reader_finished = threading.Event()

        class PausedCommit:
            def __getattr__(self, name):
                return getattr(original_connection, name)

            def commit(self):
                update_pending.set()
                assert allow_commit.wait(5)
                return original_connection.commit()

        manager._conn = PausedCommit()

        def read_agent():
            reader_started.set()
            try:
                return manager.get_agent(agent["id"])
            finally:
                reader_finished.set()

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            tick = pool.submit(manager.start_tick, agent["id"])
            assert update_pending.wait(5)
            reader = pool.submit(read_agent)
            assert reader_started.wait(5)
            try:
                assert not reader_finished.wait(0.1), "tick leaked uncommitted state"
            finally:
                allow_commit.set()
            tick.result(timeout=5)
            assert reader.result(timeout=5)["status"] == "running"

    def test_parallel_ticks_on_distinct_agents_share_one_connection(self, manager):
        """Independent agents must not interfere through SQLite transactions."""
        agents = [
            manager.create_agent(name=f"parallel-{index}", agent_type="simple")
            for index in range(8)
        ]
        ready = threading.Barrier(len(agents))

        def tick_many(agent):
            ready.wait(timeout=5)
            for _ in range(50):
                manager.end_tick(agent["id"], manager.start_tick(agent["id"]))

        with concurrent.futures.ThreadPoolExecutor(max_workers=len(agents)) as pool:
            futures = [pool.submit(tick_many, agent) for agent in agents]
            for future in futures:
                future.result(timeout=10)
        assert all(
            manager.get_agent(agent["id"])["status"] == "idle" for agent in agents
        )

    def test_start_tick_overtakes_stale_lock(self, manager):
        agent = manager.create_agent(name="stale", agent_type="simple")
        stale_at = time.time() - manager._STALE_TICK_SECONDS - 1
        manager._conn.execute(
            "UPDATE managed_agents SET status = 'running', updated_at = ? WHERE id = ?",
            (stale_at, agent["id"]),
        )
        manager._conn.commit()

        manager.start_tick(agent["id"])

        refreshed = manager.get_agent(agent["id"])
        assert refreshed["status"] == "running"
        assert refreshed["updated_at"] > stale_at

    @pytest.mark.parametrize(
        ("change_status", "expected_status"),
        [("pause_agent", "paused"), ("delete_agent", "archived")],
    )
    def test_end_tick_preserves_user_status_change(
        self, manager, change_status, expected_status
    ):
        """A late tick cleanup must not undo a user's pause or archive action."""
        agent = manager.create_agent(name="lifecycle", agent_type="simple")
        token = manager.start_tick(agent["id"])

        getattr(manager, change_status)(agent["id"])
        manager.end_tick(agent["id"], token)

        assert manager.get_agent(agent["id"])["status"] == expected_status


class TestCheckpoints:
    def test_save_checkpoint(self, manager):
        agent = manager.create_agent(name="test", agent_type="simple")
        manager.save_checkpoint(
            agent["id"],
            tick_id="tick-001",
            conversation_state={"messages": [{"role": "user", "content": "hello"}]},
            tool_state={"web_search": {"last_query": "test"}},
        )
        checkpoints = manager.list_checkpoints(agent["id"])
        assert len(checkpoints) == 1
        assert checkpoints[0]["tick_id"] == "tick-001"

    def test_get_latest_checkpoint(self, manager):
        agent = manager.create_agent(name="test", agent_type="simple")
        manager.save_checkpoint(agent["id"], "tick-001", {"v": 1}, {})
        manager.save_checkpoint(agent["id"], "tick-002", {"v": 2}, {})

        latest = manager.get_latest_checkpoint(agent["id"])
        assert latest is not None
        assert latest["tick_id"] == "tick-002"
        assert latest["conversation_state"]["v"] == 2

    def test_checkpoint_retention_max_5(self, manager):
        agent = manager.create_agent(name="test", agent_type="simple")
        for i in range(8):
            manager.save_checkpoint(agent["id"], f"tick-{i:03d}", {"v": i}, {})

        checkpoints = manager.list_checkpoints(agent["id"])
        assert len(checkpoints) == 5
        # Oldest should be tick-003 (0,1,2 pruned)
        assert checkpoints[-1]["tick_id"] == "tick-003"

    def test_recover_agent(self, manager):
        agent = manager.create_agent(name="test", agent_type="simple")
        manager.save_checkpoint(agent["id"], "tick-001", {"messages": []}, {})
        manager.update_agent(agent["id"], status="error")

        checkpoint = manager.recover_agent(agent["id"])
        assert checkpoint is not None
        assert manager.get_agent(agent["id"])["status"] == "idle"


class TestMessageQueue:
    def test_send_queued_message(self, manager):
        agent = manager.create_agent(name="test", agent_type="simple")
        msg = manager.send_message(agent["id"], "Focus on transformers", mode="queued")
        assert msg["id"]
        assert msg["direction"] == "user_to_agent"
        assert msg["mode"] == "queued"
        assert msg["status"] == "pending"

    def test_list_messages(self, manager):
        agent = manager.create_agent(name="test", agent_type="simple")
        manager.send_message(agent["id"], "msg1", mode="queued")
        manager.send_message(agent["id"], "msg2", mode="queued")
        messages = manager.list_messages(agent["id"])
        assert len(messages) == 2

    def test_get_pending_messages(self, manager):
        agent = manager.create_agent(name="test", agent_type="simple")
        manager.send_message(agent["id"], "pending1", mode="queued")
        manager.send_message(agent["id"], "pending2", mode="queued")
        pending = manager.get_pending_messages(agent["id"])
        assert len(pending) == 2
        assert all(m["status"] == "pending" for m in pending)

    def test_mark_messages_delivered(self, manager):
        agent = manager.create_agent(name="test", agent_type="simple")
        msg = manager.send_message(agent["id"], "test", mode="queued")
        manager.mark_message_delivered(msg["id"])
        messages = manager.list_messages(agent["id"])
        assert messages[0]["status"] == "delivered"

    def test_add_agent_response(self, manager):
        agent = manager.create_agent(name="test", agent_type="simple")
        manager.send_message(agent["id"], "What did you find?", mode="immediate")
        resp = manager.add_agent_response(agent["id"], "Found 3 papers")
        assert resp["direction"] == "agent_to_user"

    def test_store_agent_response_with_tool_calls(self, manager):
        """Tool calls captured during a turn must survive a list_messages
        round-trip so the UI can re-render them after a page reload."""
        agent = manager.create_agent(name="test", agent_type="simple")
        tool_calls = [
            {
                "tool": "file_read",
                "arguments": '{"path": "~/notes.md"}',
                "result": "hello world",
                "success": True,
                "latency": 12.3,
            },
            {
                "tool": "shell_exec",
                "arguments": '{"command": "ls"}',
                "result": "a.md b.md",
                "success": True,
                "latency": 4.5,
            },
        ]
        manager.store_agent_response(
            agent["id"], "Here is what I found", tool_calls=tool_calls
        )
        messages = manager.list_messages(agent["id"])
        assert len(messages) == 1
        assert messages[0]["content"] == "Here is what I found"
        assert messages[0]["tool_calls"] == tool_calls

    def test_store_agent_response_without_tool_calls(self, manager):
        agent = manager.create_agent(name="test", agent_type="simple")
        manager.store_agent_response(agent["id"], "plain reply")
        messages = manager.list_messages(agent["id"])
        assert messages[0]["tool_calls"] is None


def test_update_agent_budget_fields(tmp_path):
    """update_agent() accepts budget and stall kwargs."""
    import time

    from alp.agents.manager import AgentManager

    mgr = AgentManager(str(tmp_path / "test.db"))
    agent = mgr.create_agent("budget-test")

    # Increment the token counters
    mgr.update_agent(
        agent["id"],
        total_tokens_increment=500,
        input_tokens_increment=400,
        output_tokens_increment=100,
    )
    updated = mgr.get_agent(agent["id"])
    assert updated["total_tokens"] == 500
    assert updated["input_tokens"] == 400
    assert updated["output_tokens"] == 100

    # Accumulate
    mgr.update_agent(agent["id"], total_tokens_increment=200)
    updated = mgr.get_agent(agent["id"])
    assert updated["total_tokens"] == 700

    # Set last_activity_at
    now = time.time()
    mgr.update_agent(agent["id"], last_activity_at=now)
    updated = mgr.get_agent(agent["id"])
    assert updated["last_activity_at"] == now

    # Set stall_retries
    mgr.update_agent(agent["id"], stall_retries=3)
    updated = mgr.get_agent(agent["id"])
    assert updated["stall_retries"] == 3

    mgr.close()


def test_learning_log_crud(tmp_path):
    """AgentManager can write and read learning log entries."""
    from alp.agents.manager import AgentManager

    mgr = AgentManager(str(tmp_path / "test.db"))
    agent = mgr.create_agent("learner")

    entry = mgr.add_learning_log(
        agent["id"],
        "cycle_completed",
        description="Analyzed 20 traces",
        data={"sft_pairs": 5, "status": "completed"},
    )
    assert entry["event_type"] == "cycle_completed"

    logs = mgr.list_learning_log(agent["id"])
    assert len(logs) == 1
    assert logs[0]["data"]["sft_pairs"] == 5

    # Add a second entry
    mgr.add_learning_log(agent["id"], "skill_discovered", description="Found new skill")
    logs = mgr.list_learning_log(agent["id"])
    assert len(logs) == 2

    mgr.close()


class TestSchemaAndThreading:
    def test_agent_has_runtime_columns(self, manager):
        """An agent carries its runtime counters and activity."""
        agent = manager.create_agent(name="test", agent_type="simple")
        assert "total_tokens" in agent
        assert "total_runs" in agent
        assert "last_run_at" in agent
        assert "last_activity_at" in agent
        assert agent["total_tokens"] == 0
        assert agent["total_runs"] == 0

    def test_thread_safety(self, manager):
        """AgentManager should be usable from a different thread."""
        import threading

        results = []

        def create_in_thread():
            agent = manager.create_agent(name="threaded", agent_type="simple")
            results.append(agent)

        t = threading.Thread(target=create_in_thread)
        t.start()
        t.join(timeout=5)
        assert len(results) == 1
        assert results[0]["name"] == "threaded"

    def test_concurrent_updates_are_serialized(self, manager):
        """Concurrent updates on the shared manager connection must not be lost."""
        from concurrent.futures import ThreadPoolExecutor

        agent = manager.create_agent(name="concurrent", agent_type="simple")
        workers = 8
        updates_per_worker = 20

        def update_many():
            for _ in range(updates_per_worker):
                manager.update_agent(agent["id"], total_tokens_increment=1)

        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [pool.submit(update_many) for _ in range(workers)]
            for future in futures:
                future.result()

        updated = manager.get_agent(agent["id"])
        assert updated["total_tokens"] == workers * updates_per_worker


class TestTickAndOperatorStatus:
    """A tick never overrides what the operator decided about the agent."""

    def test_start_tick_refuses_an_archived_agent(self, manager):
        from alp.agents.grants import StoreConflict

        agent_id = manager.create_agent(name="old", agent_type="simple")["id"]
        manager.delete_agent(agent_id)

        with pytest.raises(StoreConflict) as caught:
            manager.start_tick(agent_id)

        assert caught.value.code == "agent_archived"
        assert manager.get_agent(agent_id)["status"] == "archived"

    def test_start_tick_sees_an_archive_that_lands_after_its_read(
        self, manager, monkeypatch
    ):
        """The loop reads again instead of overwriting the archive or spinning."""
        from alp.agents.grants import StoreConflict

        agent_id = manager.create_agent(name="old", agent_type="simple")["id"]
        real_get = manager.get_agent
        reads: list[str] = []

        def archive_after_the_first_read(wanted: str):
            agent = real_get(wanted)
            reads.append(agent["status"])
            if len(reads) == 1:
                manager.delete_agent(wanted)
            return agent

        monkeypatch.setattr(manager, "get_agent", archive_after_the_first_read)

        with pytest.raises(StoreConflict):
            manager.start_tick(agent_id)

        assert real_get(agent_id)["status"] == "archived"

    def test_end_tick_restores_a_pause(self, manager):
        agent_id = manager.create_agent(name="p", agent_type="simple")["id"]
        manager.pause_agent(agent_id)

        token = manager.start_tick(agent_id)
        assert manager.get_agent(agent_id)["status"] == "running"
        manager.end_tick(agent_id, token)
        assert manager.get_agent(agent_id)["status"] == "paused"

    def test_a_resumed_agent_is_idle_after_its_next_tick(self, manager):
        agent_id = manager.create_agent(name="p", agent_type="simple")["id"]
        manager.pause_agent(agent_id)
        token = manager.start_tick(agent_id)
        manager.resume_agent(agent_id)  # while the tick still runs
        manager.end_tick(agent_id, token)
        assert manager.get_agent(agent_id)["status"] == "idle"

        manager.end_tick(agent_id, manager.start_tick(agent_id))
        assert manager.get_agent(agent_id)["status"] == "idle"

    @pytest.mark.parametrize("status", ["error", "needs_attention", "budget_exceeded"])
    def test_a_failed_tick_does_not_lift_a_pause(self, manager, status):
        """The scheduler retries agents in ``error``, so the pause must win."""
        agent_id = manager.create_agent(name="p", agent_type="simple")["id"]
        manager.pause_agent(agent_id)
        manager.end_tick(agent_id, manager.start_tick(agent_id))

        manager.update_agent(agent_id, status=status)

        assert manager.get_agent(agent_id)["status"] == "paused"
        manager.resume_agent(agent_id)
        manager.update_agent(agent_id, status=status)
        assert manager.get_agent(agent_id)["status"] == status


class TestStatusChangesDuringATick:
    """``running`` is the lock of a tick, so nothing but the tick writes over it."""

    @pytest.fixture
    def cli(self, manager):
        """A second connection, as `alp agents` has beside the server."""
        from alp.agents.manager import AgentManager

        other = AgentManager(manager._db_path)
        yield other
        other.close()

    @pytest.fixture
    def agent_id(self, manager):
        return manager.create_agent(name="busy", agent_type="simple")["id"]

    def _assert_locked(self, manager, agent_id):
        assert manager.get_agent(agent_id)["status"] == "running"
        with pytest.raises(ValueError, match="already executing"):
            manager.start_tick(agent_id)

    def test_a_pause_waits_for_the_end_of_the_tick(self, manager, cli, agent_id):
        token = manager.start_tick(agent_id)

        answer = cli.pause_agent(agent_id)

        assert (answer["status"], answer["pause_pending"]) == ("running", True)
        assert manager.get_agent(agent_id)["pause_pending"] is True
        self._assert_locked(manager, agent_id)
        manager.end_tick(agent_id, token)
        after = manager.get_agent(agent_id)
        assert (after["status"], after["pause_pending"]) == ("paused", False)

    def test_a_resume_takes_a_waiting_pause_back(self, manager, cli, agent_id):
        token = manager.start_tick(agent_id)
        cli.pause_agent(agent_id)

        answer = cli.resume_agent(agent_id)

        assert (answer["status"], answer["pause_pending"]) == ("running", False)
        self._assert_locked(manager, agent_id)
        manager.end_tick(agent_id, token)
        assert manager.get_agent(agent_id)["status"] == "idle"

    def test_recovering_a_running_agent_is_refused(self, manager, cli, agent_id):
        from alp.agents.grants import StoreConflict

        manager.start_tick(agent_id)

        with pytest.raises(StoreConflict) as caught:
            cli.recover_agent(agent_id)

        assert caught.value.code == "agent_running"
        self._assert_locked(manager, agent_id)

    def test_a_status_update_does_not_release_the_tick(self, manager, agent_id):
        manager.start_tick(agent_id)
        manager.update_agent(agent_id, status="idle")
        self._assert_locked(manager, agent_id)

    @pytest.mark.parametrize(
        ("change", "status"),
        [
            ("pause_agent", "paused"),
            ("resume_agent", "idle"),
            ("recover_agent", "idle"),
        ],
    )
    def test_the_lock_of_a_dead_tick_is_released(
        self, manager, agent_id, change, status
    ):
        manager.start_tick(agent_id)
        _let_the_tick_die(manager, agent_id)
        getattr(manager, change)(agent_id)
        assert manager.get_agent(agent_id)["status"] == status

    def test_a_waiting_pause_outlives_a_dead_tick(self, manager, agent_id):
        manager.start_tick(agent_id)
        manager.pause_agent(agent_id)
        _let_the_tick_die(manager, agent_id)

        manager.end_tick(agent_id, manager.start_tick(agent_id))

        assert manager.get_agent(agent_id)["status"] == "paused"

    @pytest.mark.parametrize(("pause", "status"), [(True, "paused"), (False, "idle")])
    def test_a_restarted_server_applies_a_waiting_pause(
        self, manager, agent_id, pause, status
    ):
        from alp.agents.manager import AgentManager

        manager.start_tick(agent_id)
        if pause:
            manager.pause_agent(agent_id)
        server = AgentManager(manager._db_path, clear_stale_running=True)
        try:
            after = server.get_agent(agent_id)
            assert (after["status"], after["pause_pending"]) == (status, False)
        finally:
            server.close()


class TestTickOwner:
    """A tick that lost its lock cannot release the lock of its successor."""

    @pytest.fixture
    def agent_id(self, manager):
        return manager.create_agent(name="owned", agent_type="simple")["id"]

    def test_an_overtaken_tick_does_not_end_the_next_one(self, manager, agent_id):
        late = manager.start_tick(agent_id)
        _let_the_tick_die(manager, agent_id)
        current = manager.start_tick(agent_id)

        manager.end_tick(agent_id, late)
        assert manager.get_agent(agent_id)["status"] == "running"

        manager.end_tick(agent_id, current)
        assert manager.get_agent(agent_id)["status"] == "idle"

    def test_the_token_stays_inside_the_store(self, manager, agent_id):
        token = manager.start_tick(agent_id)
        assert token not in str(manager.get_agent(agent_id))

    def test_a_missing_agent_has_no_tick(self, manager):
        from alp.agents.grants import StoreNotFound

        with pytest.raises(StoreNotFound):
            manager.start_tick("missing")

    def test_a_kept_tick_is_not_taken_for_dead(self, manager, agent_id, monkeypatch):
        """A chat turn can wait minutes for a model or an approval."""
        monkeypatch.setattr(manager, "_TICK_HEARTBEAT_SECONDS", 0.02)
        token = manager.start_tick(agent_id)
        manager.update_agent(agent_id, last_activity_at=1.0)
        _let_the_tick_die(manager, agent_id)

        with manager.keep_tick_alive(agent_id, token):
            deadline = time.monotonic() + 10
            # Stall detection looks at this one.
            while manager.get_agent(agent_id)["last_activity_at"] == 1.0:
                assert time.monotonic() < deadline
                time.sleep(0.01)
            with pytest.raises(ValueError, match="already executing"):
                manager.start_tick(agent_id)

    def test_an_ended_tick_is_not_kept_alive(self, manager, agent_id, monkeypatch):
        monkeypatch.setattr(manager, "_TICK_HEARTBEAT_SECONDS", 0.01)
        token = manager.start_tick(agent_id)
        with manager.keep_tick_alive(agent_id, token):
            manager.end_tick(agent_id, token)
            manager.start_tick(agent_id)
            time.sleep(0.05)
            before = manager.get_agent(agent_id)["updated_at"]
            time.sleep(0.1)
            assert manager.get_agent(agent_id)["updated_at"] == before

    def test_only_an_unchanged_tick_is_released_as_stalled(self, manager, agent_id):
        token = manager.start_tick(agent_id)
        seen = manager.get_agent(agent_id)["last_activity_at"]
        manager.update_agent(agent_id, last_activity_at=seen + 1)

        assert manager.release_stalled_tick(agent_id, seen) is False
        assert manager.get_agent(agent_id)["status"] == "running"
        assert manager.release_stalled_tick(agent_id, seen + 1) is True
        assert manager.get_agent(agent_id)["status"] == "idle"

        manager.start_tick(agent_id)
        manager.end_tick(agent_id, token)
        assert manager.get_agent(agent_id)["status"] == "running"


def _let_the_tick_die(manager, agent_id) -> None:
    """Make the running tick look as old as one whose process is gone."""
    with manager._conn:
        manager._conn.execute(
            "UPDATE managed_agents SET updated_at = ? WHERE id = ?",
            (time.time() - manager._STALE_TICK_SECONDS - 1, agent_id),
        )

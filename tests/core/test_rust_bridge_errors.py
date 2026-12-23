"""The alp_rust stores and parsers raise Python exceptions instead of panicking."""

from __future__ import annotations

import json

import pytest

alp_rust = pytest.importorskip("alp_rust")


class TestSessionStore:
    def test_uncreatable_directory_raises_oserror(self):
        # /dev/null is a file, so the database directory cannot be created.
        with pytest.raises(OSError):
            alp_rust.SessionStore(db_path="/dev/null/alp/sessions.db")

    def test_directory_as_database_raises_runtime_error(self, tmp_path):
        with pytest.raises(RuntimeError):
            alp_rust.SessionStore(db_path=str(tmp_path))

    def test_link_to_missing_session_raises_keyerror(self):
        store = alp_rust.SessionStore()
        with pytest.raises(KeyError, match="missing"):
            store.link_channel("missing", "c", "u")
        session = json.loads(store.get_or_create("u", "c", "u", "U"))
        assert session["session_id"] != "missing"
        assert session["identity"]["channel_ids"] == {"c": "u"}

    def test_round_trip(self, tmp_path):
        store = alp_rust.SessionStore(db_path=str(tmp_path / "sub" / "s.db"))
        sid = json.loads(store.get_or_create("u", "c", "u", "U"))["session_id"]
        store.save_message(sid, "user", "hi", "c")
        store.link_channel(sid, "d", "u2")
        store.consolidate(sid)
        sessions = json.loads(store.list_sessions(False, 10))
        assert [s["session_id"] for s in sessions] == [sid]
        assert store.decay(1.0) == 0


class TestSchedulerStore:
    def test_directory_as_database_raises_runtime_error(self, tmp_path):
        with pytest.raises(RuntimeError):
            alp_rust.SchedulerStore(db_path=str(tmp_path))

    @pytest.mark.parametrize(
        ("schedule_type", "value"),
        [("interval", "0"), ("cron", "every day"), ("cron", "0 0 31 2 *")],
    )
    def test_unusable_schedule_raises_valueerror(self, schedule_type, value):
        store = alp_rust.SchedulerStore()
        with pytest.raises(ValueError, match="schedule"):
            store.create_task("t", schedule_type, value)
        assert json.loads(store.list_tasks()) == []

    def test_round_trip(self):
        store = alp_rust.SchedulerStore()
        task = json.loads(store.create_task("t", "interval", "60"))
        assert json.loads(store.get_task(task["id"]))["name"] == "t"
        assert store.get_task("missing") is None
        assert store.update_status(task["id"], "paused")
        assert store.record_run(task["id"], 1.0)
        assert len(json.loads(store.list_tasks())) == 1
        assert store.delete_task(task["id"])
        assert not store.delete_task(task["id"])


class TestTelemetrySessionCore:
    def test_zero_capacity_raises_valueerror(self):
        with pytest.raises(ValueError, match="capacity"):
            alp_rust.TelemetrySessionCore(capacity=0)

    def test_capacity_one_keeps_the_latest_sample(self):
        core = alp_rust.TelemetrySessionCore(capacity=1)
        for ts in (1, 2):
            core.add_sample(alp_rust.TelemetrySample(timestamp_ns=ts))
        assert core.len() == 1


class TestSkillManifest:
    _TOML = """
name = "x"
version = "1"
description = "{description}"
author = "{author}"
signature = "{signature}"
required_capabilities = []
steps = []
[metadata]
alpha = 1
beta = 2
gamma = 3
delta = 4
"""

    def _load(self, description="d", author="a", signature=""):
        return alp_rust.load_skill(
            self._TOML.format(
                description=description, author=author, signature=signature
            )
        )

    def test_non_ascii_signature_is_rejected_without_panic(self):
        manifest = self._load(signature="aéa")
        assert manifest.verify_signature("00" * 32) is False

    def test_manifest_bytes_are_stable_across_loads(self):
        assert len({bytes(self._load().manifest_bytes()) for _ in range(20)}) == 1

    def test_shifted_fields_give_different_bytes(self):
        shifted = self._load(description="Formats notes|trusted", author="attacker")
        trusted = self._load(description="Formats notes", author="trusted|attacker")
        assert shifted.manifest_bytes() != trusted.manifest_bytes()


class TestWorkflow:
    def test_long_chain_validates_without_stack_overflow(self):
        builder = alp_rust.WorkflowBuilder("chain")
        n = 100_000
        for i in range(n):
            builder.add_agent_node(f"n{i}", "a")
        for i in range(1, n):
            builder.connect(f"n{i - 1}", f"n{i}")
        graph = builder.build()
        assert graph.validate() == (True, "valid DAG")
        assert len(graph.topological_sort()) == n


class TestEngineHost:
    @pytest.mark.parametrize("cls", ["GuardrailsEngine", "InstrumentedEngine"])
    def test_host_and_engine_key_are_used(self, cls):
        engine = getattr(alp_rust, cls)(engine_key="vllm", host="http://127.0.0.1:9")
        assert engine.engine_id() == "vllm"
        with pytest.raises(ValueError, match="Unknown engine"):
            getattr(alp_rust, cls)(engine_key="nope")


def test_loop_guard_defaults_match_loop_guard_config():
    from alp.agents.loop_guard import LoopGuardConfig

    config = LoopGuardConfig()
    guard = alp_rust.LoopGuard()
    verdicts = [guard.check("t", "same") for _ in range(config.max_identical_calls + 1)]
    assert verdicts[:-1] == [None] * config.max_identical_calls
    assert verdicts[-1].startswith("Identical call to 't'")

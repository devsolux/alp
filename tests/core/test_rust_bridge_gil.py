"""alp_rust's SQLite-backed bindings release the GIL while they wait on I/O.

Each case blocks one store call on a SQLite lock held by a child process
(locks taken by Python's own ``sqlite3`` in this process would not conflict
with the SQLite copy bundled into ``alp_rust``). While the call waits, this
thread sleeps briefly: with the GIL released it wakes on time; with the GIL
held it stays parked until SQLite's busy timeout (5 s or more) fails the call.
The call runs on a thread other than the one that created the store, so the
cases also check that the stores can be shared between threads.
"""

from __future__ import annotations

import contextlib
import json
import sqlite3
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

alp_rust = pytest.importorskip("alp_rust")

_HOLD_LOCK = """
import sqlite3, sys
conn = sqlite3.connect(sys.argv[1], isolation_level=None)
conn.execute("BEGIN EXCLUSIVE")
print("locked", flush=True)
sys.stdin.readline()
conn.execute("COMMIT")
"""

#: How long this thread sleeps while the store call waits on the lock.
_NAP_S = 0.3
#: An upper bound on the time from starting the call to the end of that nap
#: with the GIL free, well below the busy timeout.
_MAX_NAP_S = 2.5


@contextlib.contextmanager
def _locked(db: Path) -> Iterator[None]:
    """Hold an exclusive SQLite lock on ``db`` from another process."""
    holder = subprocess.Popen(
        [sys.executable, "-I", "-c", _HOLD_LOCK, str(db)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert holder.stdout is not None
        assert holder.stdout.readline().strip() == "locked"
        yield
    finally:
        holder.communicate("\n", timeout=10)
    assert holder.returncode == 0


def _session_store_new(db: Path) -> Callable[[], object]:
    alp_rust.SessionStore(db_path=str(db))
    return lambda: alp_rust.SessionStore(db_path=str(db))


def _session_store_save_message(db: Path) -> Callable[[], object]:
    store = alp_rust.SessionStore(db_path=str(db))
    sid = json.loads(store.get_or_create("u", "c", "u", "U"))["session_id"]
    return lambda: store.save_message(sid, "user", "hi", "c")


def _session_store_list_sessions(db: Path) -> Callable[[], object]:
    store = alp_rust.SessionStore(db_path=str(db))
    return lambda: store.list_sessions(False, 10)


def _scheduler_store_new(db: Path) -> Callable[[], object]:
    alp_rust.SchedulerStore(db_path=str(db))
    return lambda: alp_rust.SchedulerStore(db_path=str(db))


def _scheduler_store_create_task(db: Path) -> Callable[[], object]:
    store = alp_rust.SchedulerStore(db_path=str(db))
    return lambda: store.create_task("t", "interval", "60")


def _scheduler_store_list_tasks(db: Path) -> Callable[[], object]:
    store = alp_rust.SchedulerStore(db_path=str(db))
    return store.list_tasks


def _memory_store(cls: str) -> Callable[[Path], Callable[[], object]]:
    def make(db: Path) -> Callable[[], object]:
        memory = getattr(alp_rust, cls)(path=str(db))
        return lambda: memory.store("some text", "src")

    return make


def _telemetry_store_clear(db: Path) -> Callable[[], object]:
    return alp_rust.TelemetryStore(path=str(db)).clear


def _trace_store_count(db: Path) -> Callable[[], object]:
    return alp_rust.TraceStore(path=str(db)).count


def _trace_analyzer_stats(db: Path) -> Callable[[], object]:
    return alp_rust.TraceAnalyzer(alp_rust.TraceStore(path=str(db))).stats


def _optimization_store_save_trial(db: Path) -> Callable[[], object]:
    # A trial needs its run, which the binding cannot create. Add the run row
    # while no alp_rust connection has the file open.
    del_store = alp_rust.OptimizationStore(path=str(db))
    del del_store
    with contextlib.closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("INSERT INTO optimization_runs (run_id) VALUES ('run')")
    store = alp_rust.OptimizationStore(path=str(db))
    trial = json.dumps({"trial_id": "t1", "config": {"trial_id": "t1"}})
    return lambda: store.save_trial("run", trial)


def _audit_logger_verify_chain(db: Path) -> Callable[[], object]:
    return alp_rust.AuditLogger(path=str(db)).verify_chain


CASES: dict[str, Callable[[Path], Callable[[], object]]] = {
    "SessionStore()": _session_store_new,
    "SessionStore.save_message": _session_store_save_message,
    "SessionStore.list_sessions": _session_store_list_sessions,
    "SchedulerStore()": _scheduler_store_new,
    "SchedulerStore.create_task": _scheduler_store_create_task,
    "SchedulerStore.list_tasks": _scheduler_store_list_tasks,
    "SQLiteMemory.store": _memory_store("SQLiteMemory"),
    "FAISSMemory.store": _memory_store("FAISSMemory"),
    "ColBERTMemory.store": _memory_store("ColBERTMemory"),
    "KnowledgeGraphMemory.store": _memory_store("KnowledgeGraphMemory"),
    "TelemetryStore.clear": _telemetry_store_clear,
    "TraceStore.count": _trace_store_count,
    "TraceAnalyzer.stats": _trace_analyzer_stats,
    "OptimizationStore.save_trial": _optimization_store_save_trial,
    "AuditLogger.verify_chain": _audit_logger_verify_chain,
}


@pytest.mark.parametrize("make_call", list(CASES.values()), ids=list(CASES))
def test_other_threads_run_while_a_store_call_waits(
    tmp_path: Path, make_call: Callable[[Path], Callable[[], object]]
) -> None:
    db = tmp_path / "store.db"
    call = make_call(db)
    outcome: dict[str, object] = {}
    started = threading.Event()

    def worker() -> None:
        started.set()
        try:
            outcome["value"] = call()
        except BaseException as exc:  # pyo3's PanicException is a BaseException
            outcome["error"] = exc

    with _locked(db):
        thread = threading.Thread(target=worker)
        begin = time.monotonic()
        thread.start()
        assert started.wait(5)
        time.sleep(_NAP_S)
        elapsed = time.monotonic() - begin
        waited_on_lock = thread.is_alive()
    thread.join(30)

    assert elapsed < _MAX_NAP_S, f"parked {elapsed:.1f}s: the call held the GIL"
    assert not thread.is_alive()
    assert "error" not in outcome, outcome["error"]
    assert waited_on_lock, "the call never waited on the lock: this case checks nothing"

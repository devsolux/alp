"""Tests for extended API routes."""

import inspect
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

fastapi = pytest.importorskip("fastapi")
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from alp.server.api_routes import (  # noqa: E402
    include_all_routes,
    memory_index,
    memory_search,
    memory_stats,
    memory_store,
)


def _make_app():
    app = FastAPI()
    include_all_routes(app)
    return app


class TestMemoryRoutes:
    # 503 is the documented response when the native ``alp_rust``
    # extension is absent from the venv (see TestMemoryRustMissing below).
    # These tests are only asserting "the route is wired up", so a backend
    # that cannot be built is tolerated the same way a 500 is.
    _BACKEND_OPTIONAL = (200, 500, 503)

    def test_blocking_memory_handlers_use_starlette_threadpool(self):
        """Sync endpoints are automatically dispatched to worker threads."""
        for handler in (memory_store, memory_search, memory_stats, memory_index):
            assert not inspect.iscoroutinefunction(handler)

    def test_search(self):
        client = TestClient(_make_app())
        resp = client.post("/v1/memory/search", json={"query": "test"})
        # May fail if SQLite not set up, that's ok
        assert resp.status_code in self._BACKEND_OPTIONAL

    def test_stats(self):
        client = TestClient(_make_app())
        resp = client.get("/v1/memory/stats")
        assert resp.status_code in self._BACKEND_OPTIONAL


class TestMemoryRustMissing:
    """Regression for #502: when the native ``alp_rust`` extension is
    missing from the serving venv, memory ops must surface a CLEAR, ACTIONABLE
    error — never the misleading "Failed to index path" or a 200 silent no-op.
    """

    @staticmethod
    def _client(monkeypatch):
        # Force the same failure mode as a venv without the compiled extension.
        def _boom():
            raise ImportError("No module named 'alp_rust'")

        import alp._rust_bridge as bridge

        monkeypatch.setattr(bridge, "get_rust_module", _boom)
        return TestClient(_make_app())

    def test_store_is_not_a_silent_noop(self, monkeypatch):
        client = self._client(monkeypatch)
        resp = client.post("/v1/memory/store", json={"content": "hi"})
        # Must NOT return 200 {"status":"stored","note":"no backend..."}.
        assert resp.status_code == 503
        detail = resp.json()["detail"]
        assert "alp_rust" in detail
        assert "maturin develop" in detail

    def test_index_surfaces_actionable_detail(self, monkeypatch, tmp_path):
        (tmp_path / "note.txt").write_text("hello world some content here")
        monkeypatch.setenv("ALP_WORKSPACE", str(tmp_path))
        client = self._client(monkeypatch)
        resp = client.post("/v1/memory/index", json={"path": str(tmp_path)})
        assert resp.status_code == 503
        detail = resp.json()["detail"]
        # The frontend reads this `detail`; it must point at the real cause,
        # not blame the indexed path.
        assert "alp_rust" in detail
        assert detail != "Failed to index path"
        assert detail != "No memory backend available"

    def test_stats_report_the_cause(self, monkeypatch):
        client = self._client(monkeypatch)
        resp = client.get("/v1/memory/stats")
        # Must not report a healthy, empty backend when none could be built.
        assert resp.status_code == 503
        assert "alp_rust" in resp.json()["detail"]


class TestMemoryIndexBoundary:
    """``/v1/memory/index`` must not read arbitrary files for any API client.

    Indexed text comes back through ``/v1/memory/search``, so a path chosen by
    a non-operator client is a file-read primitive.
    """

    BOOTSTRAP = "c" * 40

    def _client(self, monkeypatch):
        from alp.server.operator import OperatorAuthority
        from alp.server.operator_routes import router as operator_router

        monkeypatch.delenv("ALP_WORKSPACE", raising=False)
        app = _make_app()
        app.state.operator_authority = OperatorAuthority(
            bootstrap=self.BOOTSTRAP, local=True
        )
        app.include_router(operator_router)
        return TestClient(app)

    def _operator(self, client) -> dict[str, str]:
        body = client.post(
            "/v1/operator/session", json={"token": self.BOOTSTRAP}
        ).json()
        return {body["header"]: body["session"]}

    def test_without_workspace_roots_a_client_needs_the_operator(
        self, monkeypatch, tmp_path
    ):
        secret = tmp_path / "notes.txt"
        secret.write_text("private notes")
        client = self._client(monkeypatch)

        resp = client.post("/v1/memory/index", json={"path": str(secret)})

        assert resp.status_code == 401

    def test_missing_paths_are_not_revealed_to_a_non_operator(
        self, monkeypatch, tmp_path
    ):
        client = self._client(monkeypatch)

        resp = client.post(
            "/v1/memory/index", json={"path": str(tmp_path / "missing.txt")}
        )

        assert resp.status_code == 401

    def test_the_operator_may_index_without_workspace_roots(
        self, monkeypatch, tmp_path
    ):
        (tmp_path / "note.txt").write_text("hello world some content here")
        client = self._client(monkeypatch)

        resp = client.post(
            "/v1/memory/index",
            json={"path": str(tmp_path)},
            headers=self._operator(client),
        )

        assert resp.status_code in TestMemoryRoutes._BACKEND_OPTIONAL

    def test_alp_data_directory_is_refused_even_for_the_operator(
        self, monkeypatch, tmp_path
    ):
        from alp.core.paths import get_config_dir

        connectors = get_config_dir() / "connectors"
        connectors.mkdir(parents=True, exist_ok=True)
        token_file = connectors / "gmail.json"
        token_file.write_text('{"refresh_token": "secret"}')
        client = self._client(monkeypatch)
        headers = self._operator(client)

        for path in (token_file, get_config_dir()):
            resp = client.post(
                "/v1/memory/index", json={"path": str(path)}, headers=headers
            )
            assert resp.status_code == 403, path

    def test_another_spelling_of_the_data_directory_is_refused(
        self, monkeypatch, tmp_path
    ):
        """``~/.ALP`` is ``~/.alp`` on a case-insensitive disk."""
        home = tmp_path / "alp-home"
        home.mkdir()
        (home / "notes.txt").write_text("a secret that must not be indexed")
        other = tmp_path / "ALP-HOME"
        if not other.exists():
            pytest.skip("needs a case-insensitive disk")
        monkeypatch.setenv("ALP_HOME", str(home))
        client = self._client(monkeypatch)
        backend = MagicMock()
        client.app.state.memory_backend = backend
        headers = self._operator(client)

        for path in (other, other / "notes.txt", other / "missing.txt"):
            resp = client.post(
                "/v1/memory/index", json={"path": str(path)}, headers=headers
            )
            assert resp.status_code == 403, path
            assert "own data directory" in resp.json()["detail"]
        backend.store.assert_not_called()

    def test_workspace_roots_admit_paths_inside_and_refuse_outside(
        self, monkeypatch, tmp_path
    ):
        inside = tmp_path / "work"
        inside.mkdir()
        (inside / "note.txt").write_text("hello world some content here")
        outside = tmp_path / "other.txt"
        outside.write_text("not in the workspace")
        client = self._client(monkeypatch)
        monkeypatch.setenv("ALP_WORKSPACE", str(inside))

        allowed = client.post("/v1/memory/index", json={"path": str(inside)})
        refused = client.post("/v1/memory/index", json={"path": str(outside)})

        assert allowed.status_code in TestMemoryRoutes._BACKEND_OPTIONAL
        assert refused.status_code == 403


def test_indexing_a_folder_again_replaces_its_content(monkeypatch, tmp_path):
    """Regression: every run stored the same chunks once more."""
    pytest.importorskip("alp_rust")
    from alp.tools.storage.sqlite import SQLiteMemory

    docs = tmp_path / "docs"
    docs.mkdir()
    note, other = docs / "note.md", docs / "other.md"
    note.write_text("the first draft about penguins")
    other.write_text("a second file about giraffes")
    monkeypatch.setenv("ALP_WORKSPACE", str(docs))
    app = _make_app()
    app.state.memory_backend = SQLiteMemory(db_path=str(tmp_path / "memory.db"))
    client = TestClient(app)

    def index(path) -> int:
        resp = client.post("/v1/memory/index", json={"path": str(path)})
        assert resp.status_code == 200
        return resp.json()["chunks_indexed"]

    def search(query: str) -> list[dict]:
        resp = client.post("/v1/memory/search", json={"query": query})
        return resp.json()["results"]

    assert index(docs) == 2
    note.write_text("the final version about walruses")
    assert index(docs) == 2

    assert client.get("/v1/memory/stats").json()["entries"] == 2
    assert search("penguins") == []
    (found,) = search("walruses")
    assert found["metadata"]["source"] == str(note.resolve())
    assert len(search("giraffes")) == 1


class TestBudgetRoutes:
    def test_get_budget(self):
        client = TestClient(_make_app())
        resp = client.get("/v1/budget")
        assert resp.status_code == 200
        data = resp.json()
        assert "limits" in data
        assert "usage" in data

    def test_set_limits(self):
        client = TestClient(_make_app())
        resp = client.put("/v1/budget/limits", json={"max_tokens_per_day": 100000})
        assert resp.status_code == 200
        assert resp.json()["limits"]["max_tokens_per_day"] == 100000


class TestMetricsRoute:
    def test_metrics_endpoint(self, tmp_path, monkeypatch):
        """An isolated empty config dir returns the exact no-data response.

        Pinning ``DEFAULT_CONFIG_DIR`` keeps the test independent of the
        machine's real telemetry database and makes any other response a
        regression rather than accepting all possible production states.
        """
        monkeypatch.setenv("ALP_HOME", str(tmp_path))

        client = TestClient(_make_app())
        resp = client.get("/metrics")
        assert resp.status_code == 200
        assert resp.text == "# no telemetry data\n"
        assert resp.headers["content-type"].startswith("text/plain")

    def test_metrics_endpoint_reports_real_stats(self, tmp_path, monkeypatch):
        """Regression for #760: /metrics must report actual aggregated
        stats instead of silently falling back to the placeholder text.

        ``AggregatedStats`` is a dataclass with no ``.get()`` method; calling
        ``stats.get(...)`` would raise ``AttributeError`` on every request,
        which the broad ``except Exception`` papers over as "No metrics
        available", even with real telemetry data in ``telemetry.db``.
        """
        import time

        from alp.core.types import TelemetryRecord
        from alp.telemetry.store import TelemetryStore

        monkeypatch.setenv("ALP_HOME", str(tmp_path))

        db_path = tmp_path / "telemetry.db"
        store = TelemetryStore(db_path)
        store.record(
            TelemetryRecord(
                timestamp=time.time(),
                model_id="test-model",
                engine="ollama",
                prompt_tokens=10,
                completion_tokens=5,
                total_tokens=15,
                latency_seconds=2.0,
            )
        )
        store.close()

        client = TestClient(_make_app())
        resp = client.get("/metrics")
        assert resp.status_code == 200
        assert "No metrics available" not in resp.text
        assert "alp_requests_total 1" in resp.text
        assert "alp_tokens_total 15" in resp.text
        assert "alp_latency_avg_ms 2000" in resp.text

    def test_metrics_endpoint_empty_db_no_division_by_zero(self, tmp_path, monkeypatch):
        """An existing but empty telemetry.db (total_calls=0) must not
        raise ZeroDivisionError when computing average latency."""
        from alp.telemetry.store import TelemetryStore

        monkeypatch.setenv("ALP_HOME", str(tmp_path))

        db_path = tmp_path / "telemetry.db"
        TelemetryStore(db_path).close()  # creates the schema, no records

        client = TestClient(_make_app())
        resp = client.get("/metrics")
        assert resp.status_code == 200
        assert "No metrics available" not in resp.text
        assert "alp_requests_total 0" in resp.text
        assert "alp_latency_avg_ms 0" in resp.text

    def test_metrics_endpoint_uses_active_app_telemetry_path(self, tmp_path):
        import time

        from alp.core.types import TelemetryRecord
        from alp.telemetry.store import TelemetryStore

        db_path = tmp_path / "runtime" / "custom-telemetry.sqlite"
        store = TelemetryStore(db_path)
        store.record(
            TelemetryRecord(
                timestamp=time.time(),
                model_id="configured-model",
                engine="ollama",
                prompt_tokens=4,
                completion_tokens=3,
                total_tokens=7,
                latency_seconds=0.5,
            )
        )
        store.close()

        app = _make_app()
        app.state.config = SimpleNamespace(
            telemetry=SimpleNamespace(db_path=str(db_path))
        )
        resp = TestClient(app).get("/metrics")

        assert resp.status_code == 200
        assert "alp_requests_total 1" in resp.text
        assert "alp_tokens_total 7" in resp.text
        assert "alp_latency_avg_ms 500" in resp.text


class TestSkillRoutes:
    def test_list_skills(self):
        client = TestClient(_make_app())
        resp = client.get("/v1/skills")
        assert resp.status_code == 200
        assert "skills" in resp.json()


class TestSessionRoutes:
    @pytest.fixture
    def app(self, tmp_path):
        app = _make_app()
        app.state.config = SimpleNamespace(
            sessions=SimpleNamespace(
                db_path=str(tmp_path / "custom" / "sessions.db"), max_age_hours=24.0
            )
        )
        return app

    def test_without_a_database_the_list_is_empty(self, app, tmp_path):
        client = TestClient(app)
        assert client.get("/v1/sessions").json() == {"sessions": []}
        assert client.get("/v1/sessions/none").status_code == 404
        assert not (tmp_path / "custom").exists()

    def test_reads_the_configured_session_store(self, app):
        from alp.sessions import SessionStore

        store = SessionStore(app.state.config.sessions.db_path)
        first = store.get_or_create("u1", display_name="Alice")
        second = store.get_or_create("u2", channel="slack", channel_user_id="s2")
        store.save_message(second.session_id, "user", "hello", channel="slack")
        store.close()
        client = TestClient(app)

        listed = client.get("/v1/sessions").json()
        assert "error" not in listed
        assert [s["session_id"] for s in listed["sessions"]] == [
            second.session_id,
            first.session_id,
        ]
        assert "messages" not in listed["sessions"][0]
        assert len(client.get("/v1/sessions?limit=1").json()["sessions"]) == 1

        session = client.get(f"/v1/sessions/{second.session_id}").json()
        assert session["identity"]["channel_ids"] == {"slack": "s2"}
        assert [(m["role"], m["content"]) for m in session["messages"]] == [
            ("user", "hello")
        ]
        assert client.get("/v1/sessions/none").status_code == 404


def test_feedback_reaches_the_configured_trace_store(tmp_path):
    from alp.core.types import Trace
    from alp.traces.store import TraceStore

    db_path = tmp_path / "custom-traces.db"
    store = TraceStore(db_path)
    trace = Trace(query="q", result="r")
    store.save(trace)
    app = _make_app()
    app.state.config = SimpleNamespace(traces=SimpleNamespace(db_path=str(db_path)))

    resp = TestClient(app).post(
        "/v1/feedback", json={"trace_id": trace.trace_id, "score": 1.0}
    )

    assert resp.status_code == 200
    assert store.get(trace.trace_id).feedback == 1.0
    store.close()


@pytest.mark.parametrize("score", ["1e999", "-1e999", "NaN", "-0.1", "1.1", "50"])
def test_feedback_refuses_a_score_outside_zero_to_one(tmp_path, score):
    """Regression: JSON has no infinity, so once one was stored, every request
    for the list of traces failed."""
    from alp.core.types import Trace
    from alp.traces.store import TraceStore

    store = TraceStore(tmp_path / "traces.db")
    trace = Trace(query="q", result="r")
    store.save(trace)
    app = _make_app()
    app.state.config = SimpleNamespace(
        traces=SimpleNamespace(db_path=str(tmp_path / "traces.db"))
    )
    app.state.trace_store = store
    client = TestClient(app, raise_server_exceptions=False)

    response = client.post(
        "/v1/feedback",
        content=f'{{"trace_id": "{trace.trace_id}", "score": {score}}}',
        headers={"Content-Type": "application/json"},
    )

    assert response.status_code == 422
    assert response.json() == {"detail": "'score' must be a number from 0 to 1"}
    assert store.get(trace.trace_id).feedback is None
    assert client.get("/v1/traces").status_code == 200
    store.close()


class TestTraceRoutes:
    def test_list_traces(self):
        client = TestClient(_make_app())
        resp = client.get("/v1/traces")
        assert resp.status_code == 200
        # Off by default, and told apart from "nothing recorded yet".
        assert resp.json() == {"traces": [], "enabled": False}

    def test_list_traces_says_when_recording_is_on(self, tmp_path):
        from alp.traces.store import TraceStore

        app = _make_app()
        app.state.trace_store = TraceStore(tmp_path / "traces.db")
        resp = TestClient(app).get("/v1/traces")
        assert resp.json() == {"traces": [], "enabled": True}
        app.state.trace_store.close()

    def test_serialised_steps_have_viewer_fields(self):
        from alp.core.types import StepType, Trace, TraceStep
        from alp.server.api_routes import _serialise_trace

        trace = Trace(
            query="q",
            steps=[
                TraceStep(
                    step_type=StepType.GENERATE,
                    timestamp=1.0,
                    duration_seconds=1.2345,
                    input={"model": "m"},
                    output={"content": "hi", "tool_calls": []},
                    metadata={"ttft": 0.5},
                ),
                TraceStep(step_type=StepType.RESPOND, timestamp=2.0),
            ],
        )

        steps = _serialise_trace(trace)["steps"]

        assert steps[0]["step_type"] == "generate"
        assert steps[0]["duration_ms"] == 1234
        assert steps[0]["data"] == {"model": "m", "content": "hi", "ttft": 0.5}
        assert steps[0]["output"] == {"content": "hi", "tool_calls": []}
        assert steps[1]["duration_ms"] == 0
        assert steps[1]["data"] == {}

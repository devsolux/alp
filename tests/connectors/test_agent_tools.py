"""Tests for the connector agent-tool contract (alp.connectors.agent_tools)."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from alp.connectors._stubs import BaseConnector, Document, SyncStatus
from alp.connectors.agent_tools import (
    MAX_RESULT_CHARS,
    ConnectorsSearchTool,
    ConnectorTool,
    ConnectorToolError,
    agent_connector_tools,
    bounded_int,
    connected_connector_tools,
    optional_bool,
    optional_str,
    render_result,
    require_str,
)
from alp.connectors.oauth import ReconnectRequiredError
from alp.connectors.pipeline import IngestionPipeline
from alp.connectors.store import KnowledgeStore
from alp.core.registry import ConnectorRegistry


def _tool(handler, *, name="demo_read", writes=False) -> ConnectorTool:
    return ConnectorTool(
        connector_id="demo",
        connector_name="Demo",
        name=name,
        description="Read a demo thing.",
        handler=handler,
        parameters={
            "type": "object",
            "properties": {"query": {"type": "string"}},
            "required": ["query"],
        },
        writes=writes,
    )


class TestConnectorTool:
    def test_spec_carries_connector_and_write_flags(self):
        spec = _tool(lambda **_: "ok", name="demo_edit", writes=True).spec
        assert spec.name == "demo_edit"
        assert spec.description == "[Demo] Read a demo thing."
        assert spec.category == "connector"
        assert spec.required_capabilities == ["tool:invoke"]
        assert spec.metadata == {
            "connector_id": "demo",
            "writes": True,
            "readOnlyHint": False,
            "destructiveHint": True,
        }

    def test_read_tool_is_read_only(self):
        spec = _tool(lambda **_: "ok").spec
        assert spec.metadata["readOnlyHint"] is True
        assert spec.metadata["writes"] is False

    @pytest.mark.parametrize("name", ["", "Demo", "demo-read", "x" * 65, "démo"])
    def test_invalid_names_are_rejected(self, name):
        with pytest.raises(ValueError):
            _tool(lambda **_: "ok", name=name)

    def test_text_and_json_results(self):
        assert _tool(lambda **kw: f"hi {kw['query']}").execute(query="x").content == (
            "hi x"
        )
        result = _tool(lambda **_: {"items": [1, 2]}).execute(query="x")
        assert result.success is True
        assert json.loads(result.content) == {"items": [1, 2]}
        assert result.metadata == {"connector_id": "demo", "writes": False}

    def test_none_result_reads_done(self):
        assert _tool(lambda **_: None).execute(query="x").content == "Done."

    def test_connector_tool_error_is_shown_to_the_model(self):
        def handler(**_):
            raise ConnectorToolError("No such list.")

        result = _tool(handler).execute(query="x")
        assert result.success is False
        assert result.content == "No such list."

    def test_unexpected_arguments_fail_cleanly(self):
        result = _tool(lambda *, query: query).execute(query="x", extra=1)
        assert result.success is False
        assert result.content.startswith("Invalid arguments:")

    def test_missing_arguments_fail_cleanly(self):
        result = _tool(lambda *, query: query).execute()
        assert result.success is False
        assert result.content.startswith("Invalid arguments:")

    def test_a_type_error_inside_the_handler_is_a_tool_failure(self):
        # Regression: a handler bug that raises TypeError used to be blamed
        # on the model's arguments.
        def handler(*, query):
            return len(None)  # type: ignore[arg-type]

        result = _tool(handler).execute(query="x")
        assert result.success is False
        assert not result.content.startswith("Invalid arguments")
        assert result.content.startswith("Demo tool failed: TypeError")

    def test_reconnect_errors_keep_their_message(self):
        def handler(**_):
            raise ReconnectRequiredError("Demo", "the token was revoked")

        result = _tool(handler).execute(query="x")
        assert result.success is False
        assert "Demo tool failed" in result.content
        assert "revoked" in result.content

    def test_unexpected_errors_are_short_and_printable(self):
        def handler(**_):
            raise RuntimeError("line one\nline two\x00" + "x" * 1000)

        result = _tool(handler).execute(query="x")
        assert result.success is False
        assert "\n" not in result.content
        assert "\x00" not in result.content
        assert len(result.content) < 400

    def test_long_results_are_capped(self):
        text = render_result("y" * (MAX_RESULT_CHARS + 50))
        assert len(text) == MAX_RESULT_CHARS
        assert text.endswith("…")


class TestArgumentHelpers:
    def test_require_str(self):
        assert require_str({"q": "  hi "}, "q") == "hi"
        for bad in ({}, {"q": ""}, {"q": "   "}, {"q": 3}):
            with pytest.raises(ConnectorToolError):
                require_str(bad, "q")
        with pytest.raises(ConnectorToolError):
            require_str({"q": "abc"}, "q", max_len=2)

    def test_optional_str(self):
        assert optional_str({}, "q") is None
        assert optional_str({"q": ""}, "q") is None
        assert optional_str({"q": " a "}, "q") == "a"
        with pytest.raises(ConnectorToolError):
            optional_str({"q": 1}, "q")

    def test_bounded_int(self):
        assert bounded_int({}, "n", default=5, low=1, high=10) == 5
        assert bounded_int({"n": "7"}, "n", default=5, low=1, high=10) == 7
        assert bounded_int({"n": 99}, "n", default=5, low=1, high=10) == 10
        assert bounded_int({"n": -4}, "n", default=5, low=1, high=10) == 1
        for bad in ("x", True, [1]):
            with pytest.raises(ConnectorToolError):
                bounded_int({"n": bad}, "n", default=5, low=1, high=10)

    def test_optional_bool(self):
        assert optional_bool({}, "b", default=True) is True
        assert optional_bool({"b": False}, "b", default=True) is False
        with pytest.raises(ConnectorToolError):
            optional_bool({"b": "yes"}, "b", default=True)


def _connector_class(connector_id, *, connected=True, syncs=True, tools=(), fail=False):
    class Demo(BaseConnector):
        display_name = connector_id.title()
        auth_type = "local"

        def __init__(self) -> None:
            self.connector_id = connector_id
            self.syncs = syncs

        def is_connected(self) -> bool:
            return connected

        def disconnect(self) -> None:
            pass

        def sync(self, *, since=None, cursor=None):
            yield from ()

        def sync_status(self) -> SyncStatus:
            return SyncStatus()

        def agent_tools(self):
            if fail:
                raise RuntimeError("listing failed")
            return [
                ConnectorTool(
                    connector_id=connector_id,
                    connector_name=self.display_name,
                    name=name,
                    description="tool",
                    handler=lambda **_: "ok",
                )
                for name in tools
            ]

    return Demo


@pytest.fixture
def only_these_connectors(monkeypatch):
    """Replace the registry's connectors for one test."""

    def install(classes: dict[str, type]) -> None:
        monkeypatch.setattr(
            ConnectorRegistry, "keys", classmethod(lambda cls: list(classes))
        )
        monkeypatch.setattr(
            ConnectorRegistry, "get", classmethod(lambda cls, key: classes[key])
        )

    return install


class TestConnectedConnectorTools:
    def test_only_connected_connectors_contribute(self, only_these_connectors):
        only_these_connectors(
            {
                "alpha": _connector_class("alpha", tools=["alpha_read"]),
                "beta": _connector_class("beta", connected=False, tools=["beta_read"]),
                "gamma": _connector_class("gamma", syncs=False, tools=["gamma_edit"]),
            }
        )
        tools = connected_connector_tools()
        names = [tool.spec.name for tool in tools]
        assert names == ["connectors_search", "alpha_read", "gamma_edit"]
        search = tools[0]
        # Tools-only connectors have nothing indexed to search.
        assert search.spec.parameters["properties"]["connector"]["enum"] == ["alpha"]

    def test_a_failing_connector_does_not_hide_the_others(self, only_these_connectors):
        only_these_connectors(
            {
                "alpha": _connector_class("alpha", fail=True),
                "beta": _connector_class("beta", tools=["beta_read"]),
            }
        )
        names = [tool.spec.name for tool in connected_connector_tools()]
        assert names == ["connectors_search", "beta_read"]

    def test_duplicate_names_keep_the_first(self, only_these_connectors):
        only_these_connectors(
            {
                "alpha": _connector_class("alpha", syncs=False, tools=["same_read"]),
                "beta": _connector_class("beta", syncs=False, tools=["same_read"]),
            }
        )
        tools = connected_connector_tools()
        assert [tool.spec.name for tool in tools] == ["same_read"]
        assert tools[0].connector_id == "alpha"

    def test_slow_connectors_are_listed_at_the_same_time(self, only_these_connectors):
        import threading

        # Each listing waits until the other has started: run one after the
        # other, the barrier times out and both listings fail.
        barrier = threading.Barrier(2, timeout=5)

        def waiting(connector_id):
            cls = _connector_class(connector_id, syncs=False)

            class Waiting(cls):
                def agent_tools(self):
                    barrier.wait()
                    return [
                        ConnectorTool(
                            connector_id=connector_id,
                            connector_name=connector_id,
                            name=f"{connector_id}_read",
                            description="tool",
                            handler=lambda **_: "ok",
                        )
                    ]

            return Waiting

        only_these_connectors({"beta": waiting("beta"), "alpha": waiting("alpha")})
        names = [tool.spec.name for tool in connected_connector_tools()]
        # Ordered by connector id, whichever listing finished first.
        assert names == ["alpha_read", "beta_read"]

    def test_no_connected_connector_means_no_tools(self, only_these_connectors):
        only_these_connectors({"alpha": _connector_class("alpha", connected=False)})
        assert connected_connector_tools() == []


class TestAgentConnectorGrants:
    """A managed agent gets connector tools only through an explicit grant."""

    @pytest.fixture
    def manager(self, tmp_path):
        from alp.agents.manager import AgentManager

        mgr = AgentManager(db_path=str(tmp_path / "agents.db"))
        yield mgr
        mgr.close()

    @pytest.fixture(autouse=True)
    def _connectors(self, only_these_connectors):
        only_these_connectors(
            {
                "alpha": _connector_class("alpha", tools=["alpha_read", "alpha_send"]),
                "beta": _connector_class("beta", tools=["beta_read"]),
            }
        )

    def _agent(self, manager, *changes, config=None):
        from alp.agents.grants import AgentChanges

        return manager.create_agent(
            "a",
            "monitor_operative",
            config or {},
            grants=AgentChanges(connectors=changes),
        )

    @staticmethod
    def _names(tools):
        return sorted(tool.spec.name for tool in tools)

    def test_no_grant_means_no_connector_tools(self, manager):
        assert agent_connector_tools(self._agent(manager), manager) == []

    def test_a_grant_gives_that_connectors_tools_only(self, manager):
        from alp.agents.grants import ConnectorChange

        agent = self._agent(manager, ConnectorChange("alpha", search=False))
        assert self._names(agent_connector_tools(agent, manager)) == [
            "alpha_read",
            "alpha_send",
        ]

    def test_search_adds_the_connectors_synced_data(self, manager):
        from alp.agents.grants import ConnectorChange

        agent = self._agent(manager, ConnectorChange("alpha", tool_selection=[]))
        assert self._names(agent_connector_tools(agent, manager)) == [
            "connectors_search"
        ]

    def test_a_tool_selection_limits_the_tools(self, manager):
        from alp.agents.grants import ConnectorChange

        agent = self._agent(
            manager,
            ConnectorChange("alpha", tool_selection=["alpha_read"], search=False),
        )
        assert self._names(agent_connector_tools(agent, manager)) == ["alpha_read"]

    def test_an_empty_selection_grants_no_tools(self, manager):
        from alp.agents.grants import ConnectorChange

        agent = self._agent(
            manager, ConnectorChange("alpha", tool_selection=[], search=False)
        )
        assert agent_connector_tools(agent, manager) == []

    def test_an_inactive_grant_gives_nothing(self, manager):
        from alp.agents.grants import ConnectorChange

        agent = self._agent(manager, ConnectorChange("alpha", active=False))
        assert agent_connector_tools(agent, manager) == []

    def test_the_kill_switch_and_archived_agents_give_nothing(self, manager):
        from alp.agents.grants import ConnectorChange

        off = self._agent(
            manager, ConnectorChange("alpha"), config={"connector_tools": False}
        )
        assert agent_connector_tools(off, manager) == []
        agent = self._agent(manager, ConnectorChange("alpha"))
        manager.delete_agent(agent["id"])
        archived = manager.get_agent(agent["id"])
        assert agent_connector_tools(archived, manager) == []

    def test_revoking_stops_the_next_call(self, manager):
        from alp.agents.grants import AgentChanges, ConnectorChange

        agent = self._agent(manager, ConnectorChange("alpha", search=False))
        (tool, *_) = agent_connector_tools(agent, manager)
        assert tool.recheck_access() is None
        manager.apply_changes(
            agent["id"],
            AgentChanges(connectors=(ConnectorChange("alpha", remove=True),)),
            expected_revision=manager.get_agent(agent["id"])["revision"],
            actor="test",
        )
        assert "no longer has access" in tool.recheck_access()
        result = tool.execute()
        assert not result.success

    def test_narrowing_the_selection_stops_a_dropped_tool(self, manager):
        from alp.agents.grants import AgentChanges, ConnectorChange

        agent = self._agent(manager, ConnectorChange("alpha"))
        tools = {t.spec.name: t for t in agent_connector_tools(agent, manager)}
        manager.apply_changes(
            agent["id"],
            AgentChanges(
                connectors=(ConnectorChange("alpha", tool_selection=["alpha_read"]),)
            ),
            expected_revision=manager.get_agent(agent["id"])["revision"],
            actor="test",
        )
        assert tools["alpha_read"].recheck_access() is None
        assert "no longer allowed" in tools["alpha_send"].recheck_access()


class TestConnectorsSearchTool:
    @pytest.fixture
    def db(self, tmp_path):
        path = tmp_path / "knowledge.db"
        store = KnowledgeStore(str(path))
        pipeline = IngestionPipeline(store=store)
        when = datetime(2026, 11, 1, tzinfo=UTC)
        pipeline.ingest(
            [
                Document(
                    doc_id="alpha:1",
                    source="alpha",
                    doc_type="note",
                    content="The quarterly budget review is on Friday.",
                    title="Budget",
                    timestamp=when,
                ),
                Document(
                    doc_id="beta:1",
                    source="beta",
                    doc_type="note",
                    content="Budget numbers for the offsite.",
                    title="Offsite",
                    timestamp=when,
                ),
            ]
        )
        store.close()
        return path

    def _tool(self, db):
        return ConnectorsSearchTool(
            {"alpha": ("alpha",), "beta": ("beta",)},
            {"alpha": "Alpha", "beta": "Beta"},
            db,
        )

    def test_searches_every_connector(self, db):
        result = self._tool(db).execute(query="budget")
        assert result.success is True
        assert "Budget" in result.content
        assert "Offsite" in result.content

    def test_searches_one_connector(self, db):
        result = self._tool(db).execute(query="budget", connector="beta")
        assert result.success is True
        assert "Offsite" in result.content
        assert "quarterly" not in result.content

    def test_rejects_unknown_connectors_and_empty_queries(self, db):
        unknown = self._tool(db).execute(query="budget", connector="gamma")
        assert unknown.success is False
        assert "alpha, beta" in unknown.content
        assert self._tool(db).execute(query=" ").success is False

    def test_spec_lists_connected_connectors(self, db):
        spec = self._tool(db).spec
        assert "alpha (Alpha)" in spec.description
        assert spec.parameters["required"] == ["query"]
        assert spec.metadata["readOnlyHint"] is True

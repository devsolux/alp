"""Tests for workflow engine (Phase 15.1)."""

from __future__ import annotations

import logging
import threading
import time

import pytest

from alp.core.events import EventBus, EventType
from alp.core.run_context import current_run
from alp.workflow.builder import WorkflowBuilder
from alp.workflow.engine import WorkflowEngine
from alp.workflow.graph import WorkflowGraph
from alp.workflow.types import NodeType, WorkflowEdge, WorkflowNode


class AgentSystem:
    """Answers each agent with its scripted reply, or with its name."""

    tool_executor = None

    def __init__(self, replies=None) -> None:
        self.asked: list[str] = []
        self._replies = replies or {}

    def ask(self, prompt, *, agent=None, tools=None):
        self.asked.append(agent)
        reply = self._replies.get(agent, agent)
        return {"content": reply() if callable(reply) else reply}


class TestWorkflowGraph:
    def test_add_node(self):
        g = WorkflowGraph("test")
        g.add_node(WorkflowNode(id="a", node_type=NodeType.AGENT))
        assert g.get_node("a") is not None
        assert len(g.nodes) == 1

    def test_add_duplicate_node_raises(self):
        g = WorkflowGraph("test")
        g.add_node(WorkflowNode(id="a", node_type=NodeType.AGENT))
        with pytest.raises(ValueError, match="Duplicate"):
            g.add_node(WorkflowNode(id="a", node_type=NodeType.AGENT))

    def test_add_edge(self):
        g = WorkflowGraph("test")
        g.add_node(WorkflowNode(id="a", node_type=NodeType.AGENT))
        g.add_node(WorkflowNode(id="b", node_type=NodeType.AGENT))
        g.add_edge(WorkflowEdge(source="a", target="b"))
        assert len(g.edges) == 1

    def test_add_edge_missing_source_raises(self):
        g = WorkflowGraph("test")
        g.add_node(WorkflowNode(id="b", node_type=NodeType.AGENT))
        with pytest.raises(ValueError, match="Source"):
            g.add_edge(WorkflowEdge(source="a", target="b"))

    def test_validate_acyclic(self):
        g = WorkflowGraph("test")
        g.add_node(WorkflowNode(id="a", node_type=NodeType.AGENT))
        g.add_node(WorkflowNode(id="b", node_type=NodeType.AGENT))
        g.add_edge(WorkflowEdge(source="a", target="b"))
        valid, msg = g.validate()
        assert valid

    def test_validate_cyclic(self):
        g = WorkflowGraph("test")
        g.add_node(WorkflowNode(id="a", node_type=NodeType.AGENT))
        g.add_node(WorkflowNode(id="b", node_type=NodeType.AGENT))
        g.add_edge(WorkflowEdge(source="a", target="b"))
        g.add_edge(WorkflowEdge(source="b", target="a"))
        valid, msg = g.validate()
        assert not valid
        assert "Cycle" in msg

    def test_topological_sort(self):
        g = WorkflowGraph("test")
        g.add_node(WorkflowNode(id="a", node_type=NodeType.AGENT))
        g.add_node(WorkflowNode(id="b", node_type=NodeType.AGENT))
        g.add_node(WorkflowNode(id="c", node_type=NodeType.AGENT))
        g.add_edge(WorkflowEdge(source="a", target="b"))
        g.add_edge(WorkflowEdge(source="b", target="c"))
        order = g.topological_sort()
        assert order.index("a") < order.index("b")
        assert order.index("b") < order.index("c")

    def test_execution_stages(self):
        g = WorkflowGraph("test")
        g.add_node(WorkflowNode(id="a", node_type=NodeType.AGENT))
        g.add_node(WorkflowNode(id="b", node_type=NodeType.AGENT))
        g.add_node(WorkflowNode(id="c", node_type=NodeType.AGENT))
        g.add_edge(WorkflowEdge(source="a", target="c"))
        g.add_edge(WorkflowEdge(source="b", target="c"))
        stages = g.execution_stages()
        # a and b can run in parallel (stage 1), c after (stage 2)
        assert len(stages) == 2
        assert set(stages[0]) == {"a", "b"}
        assert stages[1] == ["c"]

    def test_predecessors_successors(self):
        g = WorkflowGraph("test")
        g.add_node(WorkflowNode(id="a", node_type=NodeType.AGENT))
        g.add_node(WorkflowNode(id="b", node_type=NodeType.AGENT))
        g.add_edge(WorkflowEdge(source="a", target="b"))
        assert g.predecessors("b") == ["a"]
        assert g.successors("a") == ["b"]


class TestWorkflowBuilder:
    def test_build_simple(self):
        wf = (
            WorkflowBuilder("test")
            .add_agent("a", agent="simple")
            .add_agent("b", agent="simple")
            .connect("a", "b")
            .build()
        )
        assert wf.name == "test"
        assert len(wf.nodes) == 2
        assert len(wf.edges) == 1

    def test_sequential(self):
        wf = (
            WorkflowBuilder("seq")
            .add_agent("a", agent="simple")
            .add_agent("b", agent="simple")
            .add_agent("c", agent="simple")
            .sequential("a", "b", "c")
            .build()
        )
        assert len(wf.edges) == 2

    def test_build_cyclic_raises(self):
        with pytest.raises(ValueError, match="Invalid"):
            (
                WorkflowBuilder("bad")
                .add_agent("a", agent="simple")
                .add_agent("b", agent="simple")
                .connect("a", "b")
                .connect("b", "a")
                .build()
            )


class TestWorkflowEngine:
    def test_run_invalid_graph(self):
        engine = WorkflowEngine()
        g = WorkflowGraph("bad")
        g.add_node(WorkflowNode(id="a", node_type=NodeType.AGENT))
        g.add_node(WorkflowNode(id="b", node_type=NodeType.AGENT))
        g.add_edge(WorkflowEdge(source="a", target="b"))
        g.add_edge(WorkflowEdge(source="b", target="a"))
        result = engine.run(g)
        assert not result.success

    def test_run_transform_node(self):
        bus = EventBus(record_history=True)
        engine = WorkflowEngine(bus=bus)
        wf = WorkflowBuilder("test").add_transform("t", transform="concatenate").build()
        result = engine.run(wf, initial_input="hello")
        assert result.success

    def test_events_emitted(self):
        bus = EventBus(record_history=True)
        engine = WorkflowEngine(bus=bus)
        wf = WorkflowBuilder("test").add_transform("t", transform="concatenate").build()
        engine.run(wf, initial_input="hello")
        event_types = {e.event_type for e in bus.history}
        assert EventType.WORKFLOW_START in event_types
        assert EventType.WORKFLOW_END in event_types


def _branching(reply: str) -> tuple[AgentSystem, WorkflowGraph]:
    """triage -> check -> (urgent -> page | later), then both into report."""
    graph = (
        WorkflowBuilder("route")
        .add_agent("triage", agent="triage")
        .add_condition("check", expr="'urgent' in outputs['triage']")
        .add_agent("urgent", agent="urgent")
        .add_agent("page", agent="page")
        .add_agent("later", agent="later")
        .add_agent("report", agent="report")
        .connect("triage", "check")
        .connect("check", "urgent", condition="true")
        .connect("check", "later", condition="false")
        .sequential("urgent", "page", "report")
        .connect("later", "report")
        .build()
    )
    return AgentSystem({"triage": reply}), graph


class TestConditionalRouting:
    @pytest.mark.parametrize(
        ("reply", "asked", "skipped"),
        [
            ("urgent!", ["triage", "urgent", "page", "report"], ["later"]),
            ("a newsletter", ["triage", "later", "report"], ["urgent", "page"]),
        ],
    )
    def test_only_the_met_branch_runs(self, reply, asked, skipped):
        # Every node ran, whatever the condition of the edge to it.
        system, graph = _branching(reply)
        result = WorkflowEngine().run(graph, system, initial_input="mail")
        assert result.success
        assert system.asked == asked
        assert result.metadata["skipped"] == skipped
        assert not {step.node_id for step in result.steps} & set(skipped)
        assert result.final_output == "report"

    @pytest.mark.parametrize(
        ("condition", "runs"),
        [
            ("", True),
            ("'urgent' in outputs['a']", True),
            ("'boring' in outputs['a']", False),
            ("len(outputs['a']) > 3", True),
            ("TRUE", False),
        ],
    )
    def test_an_edge_condition_reads_the_outputs(self, condition, runs):
        graph = (
            WorkflowBuilder("edge")
            .add_agent("a", agent="a")
            .add_agent("b", agent="b")
            .connect("a", "b", condition=condition)
            .build()
        )
        system = AgentSystem({"a": "urgent"})
        result = WorkflowEngine().run(graph, system)
        assert system.asked == (["a", "b"] if runs else ["a"])
        assert result.success
        assert result.metadata["skipped"] == ([] if runs else ["b"])

    @pytest.mark.parametrize("condition", ["outputs['typo']", "a b", "open('x')"])
    def test_a_condition_that_cannot_be_evaluated_is_not_met(self, condition, caplog):
        graph = (
            WorkflowBuilder("edge")
            .add_agent("a", agent="a")
            .add_agent("b", agent="b")
            .connect("a", "b", condition=condition)
            .build()
        )
        system = AgentSystem()
        with caplog.at_level(logging.WARNING):
            result = WorkflowEngine().run(graph, system)
        assert system.asked == ["a"]
        assert result.metadata["skipped"] == ["b"]
        assert "a -> b cannot be evaluated" in caplog.text


class TestNodeTimeout:
    @pytest.mark.parametrize("slow_nodes", [["a"], ["a", "b"]])
    def test_a_slow_node_fails_at_the_timeout(self, slow_nodes):
        # The timeout was applied to nodes that had already finished.
        release = threading.Event()
        runs = []

        def slow():
            runs.append(current_run())
            release.wait(30)
            return "late"

        builder = WorkflowBuilder("slow")
        for node_id in slow_nodes:
            builder.add_agent(node_id, agent="slow")
        builder.add_agent("next", agent="next")
        for node_id in slow_nodes:
            builder.connect(node_id, "next")
        system = AgentSystem({"slow": slow})
        try:
            started = time.monotonic()
            result = WorkflowEngine(default_node_timeout=1).run(builder.build(), system)
            assert time.monotonic() - started < 15
        finally:
            release.set()

        assert not result.success
        assert {step.node_id for step in result.steps} == set(slow_nodes)
        assert {step.output for step in result.steps} == {"Node timed out after 1s"}
        assert "next" not in system.asked
        # The abandoned node can call no more tools.
        assert len(runs) == len(slow_nodes)
        assert all(run.cancelled for run in runs)

    def test_a_loop_node_stops_after_the_timeout(self):
        done = threading.Event()

        def step():
            time.sleep(0.4)
            if len(system.asked) > 5:
                done.set()
            return "again"

        system = AgentSystem({"slow": step})
        graph = (
            WorkflowBuilder("loop").add_loop("l", agent="slow", max_iterations=50)
        ).build()
        result = WorkflowEngine(default_node_timeout=1).run(graph, system)
        assert not result.success
        assert not done.wait(3)

    def test_nodes_run_in_the_context_of_the_caller(self):
        from alp.core.run_context import RunContext, use_run

        seen = []
        system = AgentSystem({"a": lambda: seen.append(current_run()) or "ok"})
        graph = WorkflowBuilder("ctx").add_agent("a", agent="a").build()
        outer = RunContext()
        with use_run(outer):
            assert WorkflowEngine().run(graph, system).success
        assert seen[0].root_run_id == outer.run_id

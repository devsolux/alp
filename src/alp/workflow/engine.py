"""WorkflowEngine — executes a WorkflowGraph against a ALPSystem."""

from __future__ import annotations

import concurrent.futures
import logging
import threading
import time
from typing import Any

from alp.core.events import EventBus, EventType
from alp.core.run_context import RunContext, current_run, use_run
from alp.workflow.graph import WorkflowGraph
from alp.workflow.types import (
    NodeType,
    WorkflowEdge,
    WorkflowNode,
    WorkflowResult,
    WorkflowStepResult,
)

logger = logging.getLogger(__name__)


class WorkflowEngine:
    """Execute DAG-based workflows.

    Sequential nodes run in topological order. Parallel-eligible nodes
    (same execution stage, no inter-dependencies) run via ThreadPoolExecutor.
    Condition nodes evaluate expressions against prior step outputs.
    Loop nodes use LoopGuard from Phase 14.3.

    A node with incoming edges runs when at least one of them is taken: its
    source ran, and its ``condition`` is met. The other nodes are skipped, and
    so is everything reachable only through them; the result lists them in
    ``metadata["skipped"]``. An edge's ``condition`` is one of:

    * empty: always met;
    * ``true`` or ``false``: met when the source's output is that word, in any
      case, as a condition node's output is;
    * an expression over ``outputs``, as in a condition node, for example
      ``"'urgent' in outputs['triage']"``. One that cannot be evaluated is
      not met.

    A node that runs longer than ``default_node_timeout`` seconds fails, and
    the workflow with it. Its thread cannot be stopped, but it can call no
    more tools.
    """

    def __init__(
        self,
        *,
        bus: EventBus | None = None,
        max_parallel: int = 4,
        default_node_timeout: int = 300,
    ) -> None:
        self._bus = bus
        self._max_parallel = max_parallel
        self._default_node_timeout = default_node_timeout

    def run(
        self,
        graph: WorkflowGraph,
        system: Any = None,  # ALPSystem
        *,
        initial_input: str = "",
        context: dict[str, Any] | None = None,
    ) -> WorkflowResult:
        """Execute a workflow graph end-to-end."""
        valid, msg = graph.validate()
        if not valid:
            return WorkflowResult(
                workflow_name=graph.name,
                success=False,
                final_output=f"Invalid workflow: {msg}",
            )

        t0 = time.time()
        if self._bus:
            self._bus.publish(
                EventType.WORKFLOW_START,
                {"workflow": graph.name},
            )

        # State: outputs keyed by node_id
        outputs: dict[str, str] = {"_input": initial_input}
        ctx = dict(context or {})
        all_steps: list[WorkflowStepResult] = []
        skipped: list[str] = []
        success = True
        run = current_run() or RunContext()

        for ready in graph.execution_stages():
            stage = [nid for nid in ready if self._is_reached(nid, outputs, graph)]
            skipped.extend(nid for nid in ready if nid not in stage)
            if not stage:
                continue
            if len(stage) == 1:
                # Sequential execution
                step = self._execute_node(
                    graph.get_node(stage[0]),  # type: ignore[arg-type]
                    outputs,
                    ctx,
                    system,
                    graph,
                    run,
                )
                all_steps.append(step)
                outputs[stage[0]] = step.output
                if not step.success:
                    success = False
                    break
            else:
                # Parallel execution
                with concurrent.futures.ThreadPoolExecutor(
                    max_workers=min(len(stage), self._max_parallel),
                ) as pool:
                    futures = {
                        pool.submit(
                            self._execute_node,
                            graph.get_node(nid),
                            dict(outputs),
                            dict(ctx),
                            system,
                            graph,
                            run,
                        ): nid
                        for nid in stage
                    }
                    for future in concurrent.futures.as_completed(futures):
                        nid = futures[future]
                        try:
                            step = future.result()
                        except Exception as exc:
                            step = WorkflowStepResult(
                                node_id=nid,
                                success=False,
                                output=f"Node execution error: {exc}",
                            )
                        all_steps.append(step)
                        outputs[nid] = step.output
                        if not step.success:
                            success = False

            if not success:
                break

        total = time.time() - t0
        # Final output is the output of the last executed node
        final_output = all_steps[-1].output if all_steps else ""

        if self._bus:
            self._bus.publish(
                EventType.WORKFLOW_END,
                {"workflow": graph.name, "success": success, "duration": total},
            )

        return WorkflowResult(
            workflow_name=graph.name,
            success=success,
            steps=all_steps,
            final_output=final_output,
            total_duration_seconds=total,
            metadata={"skipped": skipped},
        )

    def _is_reached(
        self, node_id: str, outputs: dict[str, str], graph: WorkflowGraph
    ) -> bool:
        """Whether *node_id* starts the workflow or an edge to it is taken."""
        incoming = [edge for edge in graph.edges if edge.target == node_id]
        return not incoming or any(
            # A skipped source has no output.
            edge.source in outputs and self._condition_met(edge, outputs)
            for edge in incoming
        )

    @staticmethod
    def _condition_met(edge: WorkflowEdge, outputs: dict[str, str]) -> bool:
        condition = edge.condition.strip()
        if not condition:
            return True
        if condition.lower() in ("true", "false"):
            return outputs[edge.source].strip().lower() == condition.lower()
        from alp.tools.templates.loader import safe_eval_expr

        try:
            return bool(safe_eval_expr(condition, {"outputs": outputs}))
        except Exception as exc:
            logger.warning(
                "Condition %r of the edge %s -> %s cannot be evaluated: %s",
                condition,
                edge.source,
                edge.target,
                exc,
            )
            return False

    def _execute_node(
        self,
        node: WorkflowNode,
        outputs: dict[str, str],
        ctx: dict[str, Any],
        system: Any,
        graph: WorkflowGraph,
        run: RunContext,
    ) -> WorkflowStepResult:
        """Execute a single workflow node within the node timeout."""
        if self._bus:
            self._bus.publish(
                EventType.WORKFLOW_NODE_START,
                {"node": node.id, "type": node.node_type.value},
            )

        t0 = time.time()
        timeout = self._default_node_timeout
        # The deadline ends the tool calls of a node that outlives its timeout.
        node_run = run.child(
            agent_id=node.agent, deadline=time.monotonic() + float(timeout)
        )
        results: list[WorkflowStepResult] = []

        def work() -> None:
            with use_run(node_run):
                results.append(self._run_node(node, outputs, system, graph))

        worker = threading.Thread(
            target=work, daemon=True, name=f"workflow-node-{node.id}"
        )
        worker.start()
        worker.join(timeout)
        if results:
            result = results[0]
        else:
            result = WorkflowStepResult(
                node_id=node.id,
                success=False,
                output=f"Node timed out after {timeout}s",
            )
        if node.node_type == NodeType.TOOL:
            # What a tool read keeps gating the tool nodes after it. An agent
            # checks the text it is given instead.
            run.add_taint(node_run.taint())
        result.duration_seconds = time.time() - t0

        if self._bus:
            self._bus.publish(
                EventType.WORKFLOW_NODE_END,
                {
                    "node": node.id,
                    "success": result.success,
                    "duration": result.duration_seconds,
                },
            )

        return result

    def _run_node(
        self,
        node: WorkflowNode,
        outputs: dict[str, str],
        system: Any,
        graph: WorkflowGraph,
    ) -> WorkflowStepResult:
        """Run the node's handler; an error becomes a failed step."""
        try:
            if node.node_type == NodeType.AGENT:
                return self._run_agent_node(node, outputs, system, graph)
            if node.node_type == NodeType.TOOL:
                return self._run_tool_node(node, outputs, system)
            if node.node_type == NodeType.CONDITION:
                return self._run_condition_node(node, outputs)
            if node.node_type == NodeType.TRANSFORM:
                return self._run_transform_node(node, outputs)
            if node.node_type == NodeType.LOOP:
                return self._run_loop_node(node, outputs, system, graph)
        except Exception as exc:
            return WorkflowStepResult(
                node_id=node.id,
                success=False,
                output=f"Node error: {exc}",
            )
        return WorkflowStepResult(
            node_id=node.id,
            success=False,
            output=f"Unknown node type: {node.node_type}",
        )

    def _get_node_input(
        self,
        node: WorkflowNode,
        outputs: dict[str, str],
        graph: WorkflowGraph,
    ) -> str:
        """Get input for a node from predecessor outputs."""
        preds = graph.predecessors(node.id)
        if preds:
            parts = [outputs.get(p, "") for p in preds if outputs.get(p)]
            return "\n\n".join(parts) if parts else outputs.get("_input", "")
        return outputs.get("_input", "")

    def _run_agent_node(
        self,
        node: WorkflowNode,
        outputs: dict[str, str],
        system: Any,
        graph: WorkflowGraph,
    ) -> WorkflowStepResult:
        """Execute an agent node."""
        input_text = self._get_node_input(node, outputs, graph)
        if system is None:
            return WorkflowStepResult(
                node_id=node.id,
                success=False,
                output="No system available for agent execution.",
            )
        try:
            result = system.ask(
                input_text,
                agent=node.agent or None,
                tools=node.tools or None,
            )
            return WorkflowStepResult(
                node_id=node.id,
                success=True,
                output=result.get("content", ""),
            )
        except Exception as exc:
            return WorkflowStepResult(
                node_id=node.id,
                success=False,
                output=f"Agent error: {exc}",
            )

    def _run_tool_node(
        self,
        node: WorkflowNode,
        outputs: dict[str, str],
        system: Any,
    ) -> WorkflowStepResult:
        """Execute a tool node."""
        tool_name = node.config.get("tool_name", "")
        tool_args = node.config.get("tool_args", "{}")
        if system and system.tool_executor:
            from alp.core.types import ToolCall

            tc = ToolCall(id=f"wf_{node.id}", name=tool_name, arguments=tool_args)
            tr = system.tool_executor.execute(tc)
            return WorkflowStepResult(
                node_id=node.id,
                success=tr.success,
                output=tr.content,
            )
        return WorkflowStepResult(
            node_id=node.id,
            success=False,
            output="No tool executor available.",
        )

    def _run_condition_node(
        self,
        node: WorkflowNode,
        outputs: dict[str, str],
    ) -> WorkflowStepResult:
        """Evaluate a condition expression against outputs."""
        expr = node.condition_expr
        if not expr:
            return WorkflowStepResult(
                node_id=node.id,
                success=True,
                output="true",
            )
        # Simple expression evaluation — check if key exists and is truthy.
        # A bare eval() (even with empty __builtins__) is escapable via
        # attribute/subclass walks. Use the shared allowlist AST interpreter
        # instead: it has no attribute access, no dunder names, and no
        # reachable callables beyond a fixed set of safe builtins, and it caps
        # ``**`` results, sequence repetition and concatenation so that
        # expressions like 9**9**9 or "a" * 10**10 fail fast instead of
        # exhausting CPU or memory. Anything it cannot evaluate raises and is
        # treated as a false condition (unchanged fail-safe behavior).
        from alp.tools.templates.loader import safe_eval_expr

        try:
            result = str(bool(safe_eval_expr(expr, {"outputs": outputs})))
        except Exception:
            result = "false"
        return WorkflowStepResult(
            node_id=node.id,
            success=True,
            output=result,
        )

    def _run_transform_node(
        self,
        node: WorkflowNode,
        outputs: dict[str, str],
    ) -> WorkflowStepResult:
        """Apply a text transformation."""
        expr = node.transform_expr
        preds = [outputs.get(p, "") for p in outputs if p != "_input"]
        combined = "\n\n".join(preds) if preds else ""
        if expr == "concatenate":
            return WorkflowStepResult(node_id=node.id, output=combined)
        if expr == "first_line":
            return WorkflowStepResult(
                node_id=node.id,
                output=combined.split("\n")[0] if combined else "",
            )
        return WorkflowStepResult(node_id=node.id, output=combined)

    def _run_loop_node(
        self,
        node: WorkflowNode,
        outputs: dict[str, str],
        system: Any,
        graph: WorkflowGraph,
    ) -> WorkflowStepResult:
        """Execute a loop node (re-runs agent until condition or max iterations)."""
        input_text = self._get_node_input(node, outputs, graph)
        max_iter = node.max_iterations
        last_output = input_text
        run = current_run()
        for i in range(max_iter):
            if run is not None and run.cancelled:
                break  # the node timed out
            if system:
                result = system.ask(last_output, agent=node.agent or None)
                last_output = result.get("content", "")
                # Check if loop should terminate
                if (
                    node.condition_expr
                    and node.condition_expr.lower() in last_output.lower()
                ):
                    break
            else:
                break
        return WorkflowStepResult(
            node_id=node.id,
            success=True,
            output=last_output,
            metadata={"iterations": i + 1},
        )


__all__ = ["WorkflowEngine"]

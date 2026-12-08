"""Tools that declare ``requires_confirmation`` ask the run's approver."""

from __future__ import annotations

from typing import Any

import pytest

from alp.core.run_context import ACTOR_CLI, Actor, RunContext, use_run
from alp.core.types import ToolCall, ToolResult
from alp.security.approvals import PromptApprover
from alp.security.effects import ExecutionPolicy
from alp.tools._stubs import BaseTool, ToolExecutor, ToolSpec
from alp.tools.approval_store import ApprovalStore


class _SafeTool(BaseTool):
    tool_id = "safe"

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(name="safe", description="A safe tool.")

    def execute(self, **params: Any) -> ToolResult:
        return ToolResult(tool_name="safe", content="safe result", success=True)


class _DangerousTool(BaseTool):
    tool_id = "dangerous"

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="dangerous",
            description="A dangerous tool.",
            requires_confirmation=True,
        )

    def execute(self, **params: Any) -> ToolResult:
        return ToolResult(tool_name="dangerous", content="executed!", success=True)


def _run(tmp_path, answer: bool | None) -> tuple[RunContext, list[str]]:
    """A terminal run whose prompt answers *answer* (``None``: no terminal)."""
    cards: list[str] = []

    def prompt(card: str) -> bool:
        cards.append(card)
        return bool(answer)

    approver = (
        None
        if answer is None
        else PromptApprover(
            ApprovalStore(str(tmp_path / "approvals.db")),
            prompt,
            operator_id="cli:test",
        )
    )
    run = RunContext(
        actor=Actor(kind=ACTOR_CLI, id="cli:test", operator_id="cli:test"),
        approver=approver,
    )
    return run, cards


def _call(executor: ToolExecutor, name: str, run: RunContext) -> ToolResult:
    with use_run(run):
        return executor.execute(ToolCall(id="1", name=name, arguments="{}"))


def test_without_an_approver_the_call_changes_nothing(tmp_path) -> None:
    run, _ = _run(tmp_path, None)
    result = _call(ToolExecutor([_DangerousTool()]), "dangerous", run)
    assert result.success is False
    assert result.metadata["status"] == "approval_required"
    assert result.metadata["reason"] == "marked as requiring confirmation"


def test_a_denied_prompt_blocks_the_call(tmp_path) -> None:
    run, cards = _run(tmp_path, False)
    result = _call(ToolExecutor([_DangerousTool()]), "dangerous", run)
    assert result.success is False
    assert len(cards) == 1
    assert "dangerous" in cards[0]


def test_an_approved_prompt_runs_the_call(tmp_path) -> None:
    run, cards = _run(tmp_path, True)
    result = _call(ToolExecutor([_DangerousTool()]), "dangerous", run)
    assert result.success is True
    assert result.content == "executed!"
    assert result.metadata["approval"]["status"] == "executed"
    assert len(cards) == 1


def test_tools_without_confirmation_never_prompt(tmp_path) -> None:
    run, cards = _run(tmp_path, False)
    result = _call(ToolExecutor([_SafeTool()]), "safe", run)
    assert result.success is True
    assert cards == []


@pytest.mark.parametrize("enforce", [True, False])
def test_enforce_tool_confirmation_controls_declared_confirmation(
    tmp_path, enforce: bool
) -> None:
    run, cards = _run(tmp_path, False)
    executor = ToolExecutor(
        [_DangerousTool()],
        execution_policy=ExecutionPolicy(enforce_tool_confirmation=enforce),
    )
    result = _call(executor, "dangerous", run)
    assert result.success is not enforce
    assert len(cards) == (1 if enforce else 0)

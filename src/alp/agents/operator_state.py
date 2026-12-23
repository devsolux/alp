"""State that the operative agents keep between ticks.

``operative`` and ``monitor_operative`` remember two things about each
operator:

* the conversation of recent ticks, in the :class:`~alp.sessions.session.SessionStore`;
* one state document, in the memory backend.

A memory backend only offers text search. The state document therefore starts
with a marker word that appears nowhere else, so the search for it cannot
return other documents that merely look similar.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from typing import Any

from alp.agents._stubs import AgentContext, with_system_prompt
from alp.core.types import Message, Role, ToolCall

logger = logging.getLogger(__name__)

# How many messages of earlier ticks a tick starts with.
_HISTORY_MESSAGES = 10
# How much of a tick's answer becomes the state, if the agent stored none.
_AUTO_STATE_CHARS = 1000
# Only state documents hold the marker. A backend without ``replace_source``
# keeps the earlier ones, so read enough of them to find the newest.
_STATE_SEARCH_LIMIT = 1000


class OperatorStateMixin:
    """Session history and state for an agent with an ``operator_id``."""

    # First part of the operator's name in both stores.
    state_namespace: str

    _operator_id: str | None
    _session_store: Any | None
    _memory_backend: Any | None

    @property
    def _operator_name(self) -> str:
        return f"{self.state_namespace}:{self._operator_id}"

    @property
    def _state_key(self) -> str:
        return f"{self._operator_name}:state"

    @property
    def _state_marker(self) -> str:
        digest = hashlib.sha256(self._state_key.encode()).hexdigest()
        return f"state{digest[:16]}"

    # -- State document ------------------------------------------------------

    def _recall_state(self) -> str:
        """The operator's last saved state, or ``""``."""
        if not self._memory_backend or not self._operator_id:
            return ""
        marker = self._state_marker
        try:
            found = [
                result
                for result in self._memory_backend.retrieve(
                    marker, top_k=_STATE_SEARCH_LIMIT
                )
                if result.source == self._state_key
                and result.content.startswith(marker)
            ]
        except Exception as exc:
            logger.warning("Could not recall the state of %s: %s", self._state_key, exc)
            return ""
        if not found:
            return ""
        newest = max(found, key=lambda result: result.metadata.get("saved_at", 0.0))
        return newest.content.removeprefix(marker).strip()

    def _persist_state(self, state: str) -> None:
        """Save *state* as the operator's state, in place of the last one."""
        if not self._memory_backend or not self._operator_id or not state.strip():
            return
        try:
            self._replace_document(
                self._state_key,
                f"{self._state_marker}\n{state}",
                {"saved_at": time.time()},
            )
        except Exception as exc:
            logger.warning("Could not save the state of %s: %s", self._state_key, exc)

    def _auto_persist_state(self, content: str) -> None:
        """Save the start of the tick's answer as the state."""
        self._persist_state(content[:_AUTO_STATE_CHARS])

    def _state_in_call(self, tool_call: ToolCall) -> str | None:
        """The state that *tool_call* stores, if it is a state update."""
        if tool_call.name != "memory_store" or not self._operator_id:
            return None
        try:
            arguments = json.loads(tool_call.arguments)
        except (json.JSONDecodeError, TypeError):
            return None
        if not isinstance(arguments, dict):
            return None
        # The tool calls it ``source``; operator prompts call it the key.
        if self._state_key not in (arguments.get("source"), arguments.get("key")):
            return None
        return str(arguments.get("content") or "")

    def _replace_document(
        self, source: str, text: str, metadata: dict[str, Any]
    ) -> None:
        """Store *text* as the only document of *source*, where supported."""
        replace_source = getattr(self._memory_backend, "replace_source", None)
        if callable(replace_source):
            replace_source(source, [(text, metadata)])
        else:
            self._memory_backend.store(text, source=source, metadata=metadata)

    # -- Session history -----------------------------------------------------

    def _load_session(self) -> list[Message]:
        """The last messages of the operator's earlier ticks."""
        if not self._session_store or not self._operator_id:
            return []
        try:
            session = self._session_store.get_or_create(self._operator_name)
            return [
                Message(role=Role(message.role), content=message.content)
                for message in session.messages[-_HISTORY_MESSAGES:]
            ]
        except Exception as exc:
            logger.warning(
                "Could not load the session of %s: %s", self._operator_name, exc
            )
            return []

    def _save_session(self, input_text: str, response: str) -> None:
        """Add the tick's input and answer to the operator's session."""
        if not self._session_store or not self._operator_id:
            return
        if not response.strip():
            return  # Nothing to continue from; engines reject empty turns.
        try:
            session = self._session_store.get_or_create(self._operator_name)
            for role, content in (("user", input_text), ("assistant", response)):
                self._session_store.save_message(session.session_id, role, content)
        except Exception as exc:
            logger.warning(
                "Could not save the session of %s: %s", self._operator_name, exc
            )

    # -- Prompt --------------------------------------------------------------

    def _build_operative_messages(
        self,
        input: str,
        context: AgentContext | None,
        *,
        system_prompt: str | None = None,
        session_messages: list[Message] | None = None,
    ) -> list[Message]:
        """The system prompt, earlier ticks, the context and the input."""
        messages = list(session_messages or ())
        if context is not None:
            messages.extend(context.conversation.messages)
        messages.append(Message(role=Role.USER, content=input))
        return with_system_prompt(messages, system_prompt)


__all__ = ["OperatorStateMixin"]

"""ChannelBridge — unified orchestrator for multi-channel messaging."""

from __future__ import annotations

import logging
import re
import time
from typing import Any

from alp.channels._stubs import BaseChannel, ChannelMessage, ChannelStatus
from alp.channels.allowlist import check_sender
from alp.core.events import EventBus, EventType
from alp.server.session_store import SessionStore

logger = logging.getLogger(__name__)

_DEFAULT_MAX_LENGTH = 4000
# Twilio refuses more than 1600 characters; a trial account adds its own prefix.
SMS_MAX_LENGTH = 1500
# Channels that show text as it is, without Markdown.
_PLAIN_TEXT_CHANNELS = frozenset({"twilio", "sendblue"})
_MORE_NOTICE = "\n\n... (reply /more for the rest)"
_UNAVAILABLE = "Sorry, I couldn't process that right now. Try again in a moment."

_HELP_TEXT = """\
Available commands:
/agents — list running agents
/agent <id> status — agent state and current task
/agent <id> <message> — send a message to an agent
/agent <id> pause — pause an agent
/agent <id> resume — resume an agent
/notify <channel> — set where to receive notifications
/sessions — list your active sessions
/more — get the rest of a truncated response
/help — show this message\
"""

# Events the bridge subscribes to for notifications
_NOTIFICATION_EVENTS = [
    EventType.AGENT_TICK_END,
    EventType.AGENT_TICK_ERROR,
    EventType.AGENT_BUDGET_EXCEEDED,
    EventType.SCHEDULER_TASK_END,
]


_CODE = re.compile(
    r"```[^\n`]*\n(.*?)```|(?<!`)(`+)(?!`)([^\n]+?)(?<!`)\2(?!`)", re.DOTALL
)
# Longest marker first. Emphasis touches its text and no other word, so
# "2 * 3 * 4", "2*3*4" and MAX_RETRY_COUNT are left alone.
_EMPHASIS = [
    re.compile(
        rf"(?<![\w{c}]){re.escape(c * n)}(?=[^\s{c}])(.+?)(?<=[^\s{c}])"
        rf"{re.escape(c * n)}(?![\w{c}])",
        re.ASCII,
    )
    for c in "*_"
    for n in (3, 2, 1)
]
# "$x^2$", but not the text between two prices: "$5 a month, $20 a year".
_INLINE_MATH = re.compile(r"\$(?=[^\s\d$])([^$\n]*[^\s$])\$(?!\d)")


def format_for_sms(text: str) -> str:
    """*text* without Markdown/LaTeX markers, for clean iMessage/SMS display."""
    # Code is set aside, so nothing inside it is taken for a marker.
    code: list[str] = []

    def set_aside(match: re.Match[str]) -> str:
        code.append((match[1] or match[3] or "").strip("\n"))
        return f"\0{len(code) - 1}\0"

    text = _CODE.sub(set_aside, text.replace("\0", ""))
    # Remove markdown headers (## Header -> Header)
    text = re.sub(r"^#{1,6}\s+", "", text, flags=re.MULTILINE)
    # Remove bold/italic markers
    for emphasis in _EMPHASIS:
        text = emphasis.sub(r"\1", text)
    # Remove LaTeX
    text = re.sub(r"\$\$[\s\S]*?\$\$", "", text)
    text = _INLINE_MATH.sub("", text)
    # Remove image syntax ![alt](url)
    text = re.sub(r"!\[[^\]]*\]\([^)]+\)", "", text)
    # Remove markdown links [text](url) -> text
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    # Convert markdown bullet lists to plain bullets
    text = re.sub(r"^[\s]*[-*]\s+", "- ", text, flags=re.MULTILINE)
    # Collapse excessive blank lines
    text = re.sub(r"\n{3,}", "\n\n", text)
    return re.sub(r"\0(\d+)\0", lambda match: code[int(match[1])], text).strip()


class ChannelBridge:
    """Orchestrates incoming messages across multiple channel adapters.

    Also exposes the ``BaseChannel``-style ``send()``/``status()``/
    ``list_channels()`` surface over all adapters, so the channel routes and
    ``ALPSystem`` can use ``app.state.channel_bridge`` as a single channel.

    Parameters
    ----------
    channel_config:
        ``ALPConfig.channel``. Its ``[channel.<name>] allowed_senders`` decide
        who may use the bridge; without it nobody may.
    system:
        The :class:`~alp.system.core.ALPSystem` whose
        ``answer_channel_message`` answers chat, the same handler
        ``wire_channel`` installs on the adapters.
    deep_research_agent:
        Answers chat when there is no *system* (SendBlue bound to a managed
        agent from the web UI).
    """

    def __init__(
        self,
        channels: dict[str, BaseChannel],
        session_store: SessionStore,
        bus: EventBus,
        *,
        channel_config: Any = None,
        system: Any = None,
        agent_manager: Any = None,
        deep_research_agent: Any = None,
    ) -> None:
        self._channels = channels
        self._session_store = session_store
        self._bus = bus
        self._channel_config = channel_config
        self._system = system
        self._agent_manager = agent_manager
        self._deep_research_agent = deep_research_agent
        self._notification_timestamps: dict[str, float] = {}
        self._subscribe_notifications()

    # --------------------------------------------------------------
    # Adapters and senders
    # --------------------------------------------------------------

    def allows(self, channel_type: str, sender_id: str) -> bool:
        """Whether *sender_id* may use *channel_type* (logs a refusal)."""
        return check_sender(self._channel_config, channel_type, sender_id)

    def adapter(self, channel_type: str) -> BaseChannel | None:
        """The adapter for *channel_type*, if this bridge has one."""
        return self._channels.get(channel_type)

    def add_channel(self, channel_type: str, channel: BaseChannel) -> None:
        """Add or replace the adapter for *channel_type*."""
        self._channels[channel_type] = channel

    def remove_channel(self, channel_type: str) -> None:
        """Stop using the adapter for *channel_type*, if there is one."""
        self._channels.pop(channel_type, None)

    def reply(self, channel_type: str, recipient: str, content: str) -> bool:
        """Send *content* to *recipient* through the *channel_type* adapter."""
        channel = self._channels.get(channel_type)
        if channel is None:
            logger.warning(
                "No %s adapter is configured, so the reply was not sent",
                channel_type,
            )
            return False
        try:
            return channel.send(recipient, content)
        except Exception:
            logger.exception("Sending the %s reply failed", channel_type)
            return False

    # --------------------------------------------------------------
    # BaseChannel-style interface over every adapter
    # --------------------------------------------------------------

    def connect(self) -> None:
        for ch in self._channels.values():
            ch.connect()

    def disconnect(self) -> None:
        for ch in self._channels.values():
            ch.disconnect()

    def list_channels(self) -> list[str]:
        result: list[str] = []
        for ch in self._channels.values():
            result.extend(ch.list_channels())
        return result

    def status(self) -> ChannelStatus:
        statuses = [ch.status() for ch in self._channels.values()]
        if not statuses:
            return ChannelStatus.DISCONNECTED
        if any(s == ChannelStatus.CONNECTED for s in statuses):
            return ChannelStatus.CONNECTED
        if all(s == ChannelStatus.ERROR for s in statuses):
            return ChannelStatus.ERROR
        return ChannelStatus.DISCONNECTED

    def send(
        self,
        channel: str,
        content: str,
        *,
        conversation_id: str = "",
        metadata: dict[str, Any] | None = None,
    ) -> bool:
        """Send *content* to the destination *channel*, such as a chat ID.

        The name of an adapter can come first (``telegram:123456789``), and has
        to when several are connected; otherwise this raises ``ValueError``.
        """
        name, _, destination = channel.partition(":")
        adapter = self._channels.get(name) if destination else None
        if adapter is None:
            if len(self._channels) != 1:
                names = ", ".join(sorted(self._channels)) or "none"
                raise ValueError(
                    "Put the name of a connected channel before the destination, "
                    f"for example telegram:123456789. Connected: {names}."
                )
            (adapter,) = self._channels.values()
            destination = channel
        return adapter.send(
            destination,
            content,
            conversation_id=conversation_id,
            metadata=metadata,
        )

    # --------------------------------------------------------------
    # Incoming message handling
    # --------------------------------------------------------------

    def handle_incoming(
        self,
        sender_id: str,
        content: str,
        channel_type: str,
        metadata: dict[str, Any] | None = None,
        max_length: int = _DEFAULT_MAX_LENGTH,
    ) -> str:
        """Answer one inbound message; ``""`` means send nothing back.

        The sender check comes first, so a sender who is not in
        ``[channel.<channel_type>] allowed_senders`` runs no command, no
        agent and no tool, and gets no reply.
        """
        if not self.allows(channel_type, sender_id):
            return ""
        self._session_store.get_or_create(sender_id, channel_type)

        # Command routing
        stripped = content.strip()
        if stripped.startswith("/"):
            result = self._handle_command(sender_id, stripped, channel_type)
            if result is not None:
                return self._first_part(sender_id, channel_type, result, max_length)

        # Regular chat
        return self._handle_chat(sender_id, stripped, channel_type, max_length)

    # --------------------------------------------------------------
    # Command parsing
    # --------------------------------------------------------------

    def _handle_command(
        self,
        sender_id: str,
        content: str,
        channel_type: str,
    ) -> str | None:
        parts = content.split(None, 2)
        cmd = parts[0].lower()

        if cmd == "/help":
            return _HELP_TEXT

        if cmd == "/more":
            return self._handle_more(sender_id, channel_type)

        if cmd == "/notify" and len(parts) >= 2:
            pref = parts[1]
            self._session_store.set_notification_preference(
                sender_id, channel_type, pref
            )
            return f"Notifications will be sent to {pref}."

        if cmd == "/sessions":
            return self._handle_sessions(sender_id)

        if cmd == "/agents":
            return self._handle_agents_list()

        if cmd == "/agent" and len(parts) >= 2:
            agent_id = parts[1]
            rest = parts[2] if len(parts) > 2 else "status"
            return self._handle_agent_command(agent_id, rest)

        # Unknown command — fall through to chat
        return None

    def _handle_more(self, sender_id: str, channel_type: str) -> str:
        session = self._session_store.get_or_create(sender_id, channel_type)
        pending = session.get("pending_response")
        if pending:
            self._session_store.clear_pending_response(sender_id, channel_type)
            return pending
        return "No pending response."

    def _handle_agents_list(self) -> str:
        if not self._agent_manager:
            return "No agent manager configured."
        agents = self._agent_manager.list_agents()
        if not agents:
            return "No agents currently running."
        lines = []
        for a in agents:
            name = a.get("name", a.get("agent_id", "unknown"))
            status = a.get("status", "unknown")
            lines.append(f"  {name} — {status}")
        return "Running agents:\n" + "\n".join(lines)

    def _handle_agent_command(self, agent_id: str, action: str) -> str:
        if not self._agent_manager:
            return "No agent manager configured."
        action_lower = action.strip().lower()
        if action_lower == "status":
            state = self._agent_manager.get_agent(agent_id)
            if state is None:
                return f"Agent '{agent_id}' not found."
            name = state.get("name", agent_id)
            status = state.get("status", "unknown")
            return f"Agent '{name}': {status}"
        if action_lower in {"pause", "resume"}:
            from alp.agents.grants import AgentStoreError

            change = (
                self._agent_manager.pause_agent
                if action_lower == "pause"
                else self._agent_manager.resume_agent
            )
            try:
                agent = change(agent_id)
            except AgentStoreError as exc:
                return f"Agent '{agent_id}': {exc.message}"
            if agent["pause_pending"]:
                return f"Agent '{agent_id}' pauses when its current run ends."
            return f"Agent '{agent_id}' {action_lower}d."
        # Treat as a message to the agent
        agent = self._agent_manager.get_agent(agent_id)
        if agent is None:
            return f"Agent '{agent_id}' not found."
        self._agent_manager.send_message(agent_id, action)
        return f"Message sent to agent '{agent.get('name', agent_id)}'."

    # --------------------------------------------------------------
    # Chat handling
    # --------------------------------------------------------------

    def _handle_sessions(self, sender_id: str) -> str:
        targets = self._session_store.get_notification_targets()
        user_sessions = [t for t in targets if t["sender_id"] == sender_id]
        if not user_sessions:
            return "No active sessions with notification preferences."
        lines = []
        for s in user_sessions:
            lines.append(
                f"  {s['channel_type']} -> "
                f"notifications: {s['preferred_notification_channel']}"
            )
        return "Your sessions:\n" + "\n".join(lines)

    def _handle_chat(
        self,
        sender_id: str,
        content: str,
        channel_type: str,
        max_length: int,
    ) -> str:
        if self._system is not None:
            # The handler wire_channel installs: one session per sender.
            try:
                response_text = self._system.answer_channel_message(
                    ChannelMessage(
                        channel=channel_type,
                        sender=sender_id,
                        content=content,
                        conversation_id=sender_id,
                    )
                )
            except Exception:
                logger.exception("Channel message handler error")
                return _UNAVAILABLE
            return self._format_response(
                sender_id, channel_type, response_text, max_length
            )

        self._session_store.append_message(sender_id, channel_type, "user", content)
        if self._deep_research_agent is None:
            self._session_store.append_message(
                sender_id, channel_type, "assistant", _UNAVAILABLE
            )
            return _UNAVAILABLE

        try:
            # Senders write at the same time, and each run has its own state.
            result = self._deep_research_agent.fork().run(content)
            response_text = result.content or "No results found."
        except Exception:
            logger.exception("DeepResearch agent failed")
            response_text = _UNAVAILABLE

        # Format and possibly truncate
        formatted = self._format_response(
            sender_id, channel_type, response_text, max_length
        )
        self._session_store.append_message(
            sender_id, channel_type, "assistant", response_text
        )
        return formatted

    def _format_response(
        self,
        sender_id: str,
        channel_type: str,
        response: str,
        max_length: int,
    ) -> str:
        if channel_type in _PLAIN_TEXT_CHANNELS:
            response = format_for_sms(response)
        return self._first_part(sender_id, channel_type, response, max_length)

    def _first_part(
        self, sender_id: str, channel_type: str, text: str, max_length: int
    ) -> str:
        """As much of *text* as fits; ``/more`` sends the rest, part by part."""
        text = text.strip()
        if len(text) <= max_length:
            return text
        cut_at = max_length - len(_MORE_NOTICE)
        # Between words, unless that would leave the part half empty.
        gap = max(text.rfind(" ", 0, cut_at + 1), text.rfind("\n", 0, cut_at + 1))
        if gap > cut_at // 2:
            cut_at = gap
        self._session_store.set_pending_response(
            sender_id, channel_type, text[cut_at:].lstrip()
        )
        return text[:cut_at].rstrip() + _MORE_NOTICE

    # --------------------------------------------------------------
    # Notifications
    # --------------------------------------------------------------

    def _subscribe_notifications(self) -> None:
        for event_type in _NOTIFICATION_EVENTS:
            self._bus.subscribe(event_type, self._on_notification_event)

    def _on_notification_event(self, event) -> None:  # noqa: ANN001
        event_key = str(event.event_type)
        now = time.time()

        # Rate limit: max 1 per event type per 5 minutes
        last = self._notification_timestamps.get(event_key, 0)
        if now - last < 300:
            return

        message = self._format_notification(event)
        if not message:
            return
        self._notification_timestamps[event_key] = now

        targets = self._session_store.get_notification_targets()
        for target in targets:
            sender_id = target["sender_id"]
            # A target registered before allowed_senders existed, or since
            # removed from it, gets nothing.
            if not check_sender(
                self._channel_config, target["channel_type"], sender_id, log=False
            ):
                continue
            pref_channel = target["preferred_notification_channel"]
            self._send_notification(pref_channel, sender_id, message)

    def _event_name(self, data: dict[str, Any]) -> str:
        """The agent or task an event is about, by name where it has one."""
        agent_id = data.get("agent_id", "")
        if agent_id and self._agent_manager is not None:
            agent = self._agent_manager.get_agent(agent_id)
            if agent is not None:
                return agent.get("name") or agent_id
        return agent_id or data.get("task_id") or "unknown"

    def _format_notification(  # noqa: ANN201
        self,
        event,  # noqa: ANN001
    ) -> str | None:
        data = event.data or {}
        name = self._event_name(data)

        if event.event_type == EventType.AGENT_TICK_END:
            return f"Agent '{name}' finished."
        if event.event_type == EventType.AGENT_TICK_ERROR:
            error = data.get("error", "unknown error")
            return f"Agent '{name}' error: {error}"
        if event.event_type == EventType.AGENT_BUDGET_EXCEEDED:
            return f"Agent '{name}' used up its token budget."
        if event.event_type == EventType.SCHEDULER_TASK_END:
            if data.get("success", True):
                return f"Scheduled task '{name}' completed."
            error = data.get("error", "unknown error")
            return f"Scheduled task '{name}' failed: {error}"
        return None

    def _send_notification(
        self,
        channel_type: str,
        sender_id: str,
        message: str,
    ) -> None:
        ch = self._channels.get(channel_type)
        if ch is None:
            logger.warning(
                "No adapter for notification channel %s",
                channel_type,
            )
            return
        try:
            ch.send(sender_id, message)
        except Exception:
            logger.exception("Failed to send notification to %s", channel_type)

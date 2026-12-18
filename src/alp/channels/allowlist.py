"""Who may talk to ALP through an inbound channel.

A webhook signature, a bot token or an IMAP login proves only that the
platform delivered a message, not who wrote it, and every inbound channel
hands the text to an agent that can read the owner's data. Each inbound
channel's config therefore lists the senders it answers in
``allowed_senders``:

- empty (the default): nobody. A channel answers no one until the owner
  lists themselves.
- ``"*"``: anyone who can reach the channel.
- otherwise platform sender IDs: phone numbers in E.164 (``+15551234567``),
  email addresses, Telegram, Discord, Slack or X user IDs, WhatsApp IDs.

Every inbound path calls :func:`check_sender` before any agent, tool or
command runs. A rejected message gets no reply. One INFO line names the
channel and the sender ID, so the owner can add it, and never the message.
"""

from __future__ import annotations

import logging
import re
from email.utils import parseaddr
from typing import Any

logger = logging.getLogger(__name__)

ALLOW_ANYONE = "*"

# Channels whose sender IDs are phone numbers. A bare run of digits there is
# a number without its "+": the WhatsApp Cloud API sends "15551234567".
PHONE_CHANNELS = frozenset(
    {"bluebubbles", "sendblue", "twilio", "whatsapp", "whatsapp_baileys"}
)

# WhatsApp JID servers whose user part is a phone number
# ("15551234567@s.whatsapp.net", with ":<device>" on linked devices).
_WHATSAPP_PHONE_SERVERS = frozenset({"s.whatsapp.net", "c.us"})
_PHONE_FORMATTING = re.compile(r"[\s().-]")
_PHONE_NUMBER = re.compile(r"\+?[0-9]{3,15}")
_MAX_LOGGED_ID = 200


def normalize_sender(channel: str, sender: Any) -> str:
    """The form of *sender* that allow-list entries are compared in.

    - A ``whatsapp:`` prefix (Twilio's WhatsApp senders) is dropped.
    - A WhatsApp phone JID becomes its number.
    - Anything else with an ``@`` is parsed as an email address
      (``Name <a@b>`` gives ``a@b``) and compared case-insensitively.
    - A phone number becomes E.164: formatting characters are dropped and a
      ``+`` is added on the phone channels.
    - Other IDs (Telegram, Discord, Slack, X) are compared exactly.
    """
    value = str(sender).strip()
    if value[:9].casefold() == "whatsapp:":
        value = value[9:].strip()
    user, at, server = value.rpartition("@")
    if at and server.casefold() in _WHATSAPP_PHONE_SERVERS:
        value = user.split(":", 1)[0]
    elif at:
        return parseaddr(value)[1].casefold()
    number = _PHONE_FORMATTING.sub("", value)
    if _PHONE_NUMBER.fullmatch(number) and (
        number.startswith("+") or channel in PHONE_CHANNELS
    ):
        return "+" + number.lstrip("+")
    return value


def allowed_senders(channel_config: Any, channel: str) -> list[str]:
    """The ``allowed_senders`` of ``[channel.<channel>]`` in *channel_config*.

    A channel without that setting, or no config at all, allows nobody. A
    TOML string is read as a comma-separated list.
    """
    section = getattr(channel_config, channel, None)
    value = getattr(section, "allowed_senders", None)
    if value is None:
        return []
    items = value if isinstance(value, list | tuple | set | frozenset) else [value]
    entries: list[str] = []
    for item in items:
        entries.extend(part.strip() for part in str(item).split(","))
    return [entry for entry in entries if entry]


def check_sender(
    channel_config: Any,
    channel: str,
    sender: Any,
    *,
    log: bool = True,
) -> bool:
    """Whether *sender* may use *channel* under *channel_config*.

    *channel_config* is ``ALPConfig.channel``; *channel* is the channel key
    (``"telegram"``, ``"twilio"``, ...), which is also its config section.
    When the sender is not allowed this logs one INFO line with the channel
    and the sender ID (unless *log* is false) and returns ``False``.
    """
    entries = allowed_senders(channel_config, channel)
    if ALLOW_ANYONE in entries:
        return True
    who = normalize_sender(channel, sender)
    if who and who in {normalize_sender(channel, entry) for entry in entries}:
        return True
    if log:
        logger.info(
            "Ignored a %s message from %r: add this sender to "
            "[channel.%s] allowed_senders to answer it",
            channel,
            (who or str(sender).strip())[:_MAX_LOGGED_ID],
            channel,
        )
    return False


__all__ = [
    "ALLOW_ANYONE",
    "PHONE_CHANNELS",
    "allowed_senders",
    "check_sender",
    "normalize_sender",
]

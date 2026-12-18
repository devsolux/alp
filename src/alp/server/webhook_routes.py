"""Webhook endpoints for receiving messages from external platforms."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Request, Response
from starlette.responses import PlainTextResponse

from alp.channels.allowlist import check_sender

logger = logging.getLogger(__name__)


def _log_task_exception(task: asyncio.Task) -> None:
    """Log exceptions from background message handling tasks."""
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None:
        logger.error(
            "Background message handling failed: %s",
            exc,
            exc_info=exc,
        )


class _MalformedPayload(ValueError):
    """An authenticated webhook body does not have the expected shape."""


def _secrets_match(presented: str, expected: str) -> bool:
    """Constant-time comparison of UTF-8 bytes.

    ``hmac.compare_digest`` raises ``TypeError`` for ``str`` arguments with
    non-ASCII characters, which turned a crafted header into a 500.
    """
    try:
        return hmac.compare_digest(presented.encode("utf-8"), expected.encode("utf-8"))
    except UnicodeEncodeError:
        return False


def _json_object(body: bytes) -> dict[str, Any]:
    """Parse *body* as a JSON object or raise :class:`_MalformedPayload`."""
    try:
        payload = json.loads(body)
    except ValueError as exc:
        raise _MalformedPayload("body is not valid JSON") from exc
    if not isinstance(payload, dict):
        raise _MalformedPayload("body must be a JSON object")
    return payload


# Absent and ``null`` fields read as empty; any other wrong type is malformed.


def _object_field(container: dict[str, Any], key: str) -> dict[str, Any]:
    value = container.get(key)
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise _MalformedPayload(f"'{key}' must be an object")
    return value


def _list_field(container: dict[str, Any], key: str) -> list[Any]:
    value = container.get(key)
    if value is None:
        return []
    if not isinstance(value, list):
        raise _MalformedPayload(f"'{key}' must be an array")
    return value


def _str_field(container: dict[str, Any], key: str) -> str:
    value = container.get(key)
    if value is None:
        return ""
    if not isinstance(value, str):
        raise _MalformedPayload(f"'{key}' must be a string")
    return value


def _whatsapp_text_messages(payload: dict[str, Any]) -> list[tuple[str, str]]:
    """Return ``(sender, text)`` for every text message in a Cloud API payload.

    The whole payload is validated before anything is dispatched, so a
    malformed entry cannot leave a batch half-processed.
    """
    messages: list[tuple[str, str]] = []
    for entry in _list_field(payload, "entry"):
        if not isinstance(entry, dict):
            raise _MalformedPayload("'entry' items must be objects")
        for change in _list_field(entry, "changes"):
            if not isinstance(change, dict):
                raise _MalformedPayload("'changes' items must be objects")
            value = _object_field(change, "value")
            for message in _list_field(value, "messages"):
                if not isinstance(message, dict):
                    raise _MalformedPayload("'messages' items must be objects")
                if message.get("type") != "text":
                    continue
                sender = _str_field(message, "from")
                text = _str_field(_object_field(message, "text"), "body")
                if not sender or not text:
                    raise _MalformedPayload("text messages need 'from' and a body")
                messages.append((sender, text))
    return messages


def _validate_twilio_signature(
    auth_token: str,
    url: str,
    params: dict,
    signature: str,
) -> bool:
    """Validate Twilio webhook signature using the SDK.

    Fails closed: returns ``False`` if the SDK is not installed or
    if no auth_token is configured.
    """
    if not auth_token:
        logger.error("Twilio auth token not configured — rejecting webhook")
        return False
    try:
        from twilio.request_validator import RequestValidator

        validator = RequestValidator(auth_token)
        return validator.validate(url, params, signature)
    except ImportError:
        logger.error(
            "twilio SDK not installed — rejecting webhook. "
            "Install it: pip install twilio"
        )
        return False


def _format_for_sms(text: str) -> str:
    """Strip markdown/LaTeX formatting for clean iMessage/SMS display."""
    import re

    # Remove markdown headers (## Header -> Header)
    text = re.sub(r"^#{1,6}\s+", "", text, flags=re.MULTILINE)
    # Remove bold/italic markers
    text = re.sub(r"\*{1,3}([^*]+)\*{1,3}", r"\1", text)
    text = re.sub(r"_{1,3}([^_]+)_{1,3}", r"\1", text)
    # Remove inline code backticks
    text = re.sub(r"`([^`]+)`", r"\1", text)
    # Remove code blocks
    text = re.sub(r"```[\s\S]*?```", "", text)
    # Remove LaTeX
    text = re.sub(r"\$\$[\s\S]*?\$\$", "", text)
    text = re.sub(r"\$[^$]+\$", "", text)
    # Remove markdown links [text](url) -> text
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    # Remove image syntax ![alt](url)
    text = re.sub(r"!\[[^\]]*\]\([^)]+\)", "", text)
    # Convert markdown bullet lists to plain bullets
    text = re.sub(r"^[\s]*[-*]\s+", "- ", text, flags=re.MULTILINE)
    # Collapse excessive blank lines
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _bluebubbles_chat_guid(data: dict[str, Any]) -> str:
    """The GUID of the chat a BlueBubbles message belongs to, or ``""``.

    BlueBubbles serializes a message with its ``chats``; replies go to a chat
    GUID (``/api/v1/message/text`` takes ``chatGuid``), not to a handle.
    """
    for chat in _list_field(data, "chats"):
        if not isinstance(chat, dict):
            raise _MalformedPayload("'chats' items must be objects")
        guid = _str_field(chat, "guid")
        if guid:
            return guid
    return ""


_SMS_REPLY_LIMIT = 1500
_UNAVAILABLE = "Sorry, I couldn't process that right now. Try again in a moment."


def _sms_text(response: str) -> str:
    """*response* as plain text within Twilio's SMS limit."""
    clean = _format_for_sms(response)
    if len(clean) > _SMS_REPLY_LIMIT:
        clean = clean[:_SMS_REPLY_LIMIT] + "\n\n(truncated)"
    return clean


def _twilio_sender(app_state: Any, bridge: Any) -> Callable[[str, str], None] | None:
    """How to text a Twilio sender back, or ``None`` when nothing can.

    The bridge's Twilio adapter (``[channel] default_channel = "twilio"``)
    comes first, then the Twilio binding of a managed agent. Runs in a worker
    thread: reading the bindings is blocking I/O.
    """
    adapter = bridge.adapter("twilio") if bridge is not None else None
    if adapter is not None:

        def _send_with_adapter(to: str, text: str) -> None:
            adapter.send(to, text)

        return _send_with_adapter

    mgr = getattr(app_state, "agent_manager", None)
    if mgr is None:
        return None
    for agent in mgr.list_agents():
        for binding in mgr.list_channel_bindings(agent.get("id", "")):
            if binding.get("channel_type") != "twilio":
                continue
            cfg = binding.get("config", {})
            sid = cfg.get("account_sid", "")
            token = cfg.get("auth_token", "")
            from_number = cfg.get("phone_number", "")
            if not (sid and token and from_number):
                continue
            from twilio.rest import Client

            client = Client(sid, token)

            def _send_with_client(to: str, text: str) -> None:
                client.messages.create(body=text, from_=from_number, to=to)

            return _send_with_client
    return None


def _research_fallback(app_state: Any, question: str) -> str:
    """Answer *question* with a DeepResearchAgent when no bridge exists."""
    engine = getattr(app_state, "engine", None)
    if engine is None:
        return ""
    from alp.agents.deep_research import DeepResearchAgent
    from alp.agents.tool_resolver import build_deep_research_tools

    agent = DeepResearchAgent(
        engine=engine,
        model=getattr(app_state, "model", "") or "",
        tools=build_deep_research_tools(engine=engine, model=""),
        bus=getattr(app_state, "bus", None),
        capability_policy=getattr(app_state, "capability_policy", None),
        rate_limiter=getattr(app_state, "rate_limiter", None),
        agent_id="server:webhook:twilio",
        max_turns=5,
    )
    return agent.run(question).content or ""


def create_webhook_router(
    bridge: Any = None,
    twilio_auth_token: str = "",
    bluebubbles_password: str = "",
    whatsapp_verify_token: str = "",
    whatsapp_app_secret: str = "",
    sendblue_channel: Any = None,
) -> APIRouter:
    """Create a FastAPI router with webhook endpoints.

    A valid signature proves only that the platform delivered a message.
    Each route then checks the sender against
    ``[channel.<name>] allowed_senders`` before it acknowledges, runs or
    answers anything; a rejected sender gets no reply.

    Args:
        bridge: ChannelBridge for routing messages. Without one, each request
            uses ``app.state.channel_bridge`` (set by ``alp serve`` or by a
            SendBlue binding made later).
        twilio_auth_token: Twilio auth token for signatures.
        bluebubbles_password: BlueBubbles server password.
        whatsapp_verify_token: WhatsApp verification token.
        whatsapp_app_secret: WhatsApp app secret for HMAC.
        sendblue_channel: SendBlueChannel instance for reply-back.
    """
    router = APIRouter(prefix="/webhooks", tags=["webhooks"])

    def _active_bridge(request: Request) -> Any:
        return bridge or getattr(request.app.state, "channel_bridge", None)

    def _sender_allowed(
        request: Request, active_bridge: Any, channel_type: str, sender: str
    ) -> bool:
        if active_bridge is not None:
            return bool(active_bridge.allows(channel_type, sender))
        config = getattr(request.app.state, "config", None)
        return check_sender(getattr(config, "channel", None), channel_type, sender)

    def _answer_in_background(
        active_bridge: Any, channel_type: str, sender: str, text: str, reply_to: str
    ) -> None:
        """Answer one message off the event loop and send the reply."""

        def _answer() -> None:
            response = active_bridge.handle_incoming(sender, text, channel_type)
            if not response:
                return
            if not reply_to:
                logger.warning(
                    "The %s message has no reply address; the answer was not sent",
                    channel_type,
                )
                return
            active_bridge.reply(channel_type, reply_to, response)

        task = asyncio.create_task(asyncio.to_thread(_answer))
        task.add_done_callback(_log_task_exception)

    # ----------------------------------------------------------
    # Twilio SMS
    # ----------------------------------------------------------

    @router.post("/twilio")
    async def twilio_incoming(request: Request) -> Response:
        form = await request.form()
        params = dict(form)
        signature = request.headers.get("X-Twilio-Signature", "")
        url = str(request.url)
        empty_twiml = Response(
            content="<Response></Response>",
            media_type="application/xml",
        )

        # Fail closed: an unconfigured token means we cannot verify the sender,
        # so reject rather than trust unsigned input.
        if not twilio_auth_token:
            logger.error("Twilio webhook rejected: TWILIO_AUTH_TOKEN not configured.")
            return Response("Webhook signature verification not configured", 403)
        if not _validate_twilio_signature(twilio_auth_token, url, params, signature):
            return Response("Invalid signature", status_code=403)

        from_number = params.get("From", "")
        body = params.get("Body", "")
        if not isinstance(from_number, str) or not isinstance(body, str):
            return Response("Malformed payload", status_code=400)
        if not from_number or not body:
            return empty_twiml

        active_bridge = _active_bridge(request)
        if not _sender_allowed(request, active_bridge, "twilio", from_number):
            return empty_twiml
        app_state = request.app.state

        def _handle_twilio() -> None:
            try:
                send_sms = _twilio_sender(app_state, active_bridge)
            except Exception as exc:
                logger.warning("Twilio client setup failed: %s", type(exc).__name__)
                send_sms = None

            if send_sms is not None:
                try:
                    send_sms(from_number, "Message received! Working on it now...")
                except Exception as exc:
                    logger.warning("Twilio ack failed: %s", type(exc).__name__)

            if active_bridge is not None:
                response = active_bridge.handle_incoming(
                    from_number,
                    body,
                    "twilio",
                    max_length=1600,
                )
            else:
                try:
                    response = _research_fallback(app_state, body)
                except Exception:
                    logger.exception("Twilio research fallback failed")
                    response = _UNAVAILABLE

            if response and send_sms is not None:
                try:
                    send_sms(from_number, _sms_text(response))
                except Exception as exc:
                    logger.warning("Twilio reply failed: %s", type(exc).__name__)

        task = asyncio.create_task(asyncio.to_thread(_handle_twilio))
        task.add_done_callback(_log_task_exception)

        return empty_twiml

    # ----------------------------------------------------------
    # BlueBubbles (iMessage)
    # ----------------------------------------------------------

    @router.post("/bluebubbles")
    async def bluebubbles_incoming(
        request: Request,
    ) -> Response:
        auth = request.headers.get("Authorization", "")
        # Fail closed when no password is configured.
        if not bluebubbles_password:
            logger.error("BlueBubbles webhook rejected: password not configured.")
            return Response("Webhook authentication not configured", 403)
        if not _secrets_match(auth, bluebubbles_password):
            return Response("Invalid password", status_code=403)

        try:
            payload = _json_object(await request.body())
            if payload.get("type", "") != "new-message":
                return Response("OK", status_code=200)
            data = _object_field(payload, "data")
            # Messages this Mac sent, ALP's own replies included, come back
            # as new-message events too; answering them would loop.
            if data.get("isFromMe") is True:
                return Response("OK", status_code=200)
            sender = _str_field(_object_field(data, "handle"), "address")
            text = _str_field(data, "text")
            chat_guid = _bluebubbles_chat_guid(data)
        except _MalformedPayload as exc:
            return Response(f"Malformed payload: {exc}", status_code=400)
        if not sender or not text:
            return Response("OK", status_code=200)

        active_bridge = _active_bridge(request)
        if active_bridge is None:
            logger.warning(
                "BlueBubbles message ignored: no channel bridge "
                '(set [channel] default_channel = "bluebubbles")'
            )
            return Response("OK", status_code=200)
        if not active_bridge.allows("bluebubbles", sender):
            return Response("OK", status_code=200)

        _answer_in_background(active_bridge, "bluebubbles", sender, text, chat_guid)
        return Response("OK", status_code=200)

    # ----------------------------------------------------------
    # WhatsApp Cloud API
    # ----------------------------------------------------------

    @router.get("/whatsapp")
    async def whatsapp_verify(request: Request) -> Response:
        mode = request.query_params.get("hub.mode", "")
        token = request.query_params.get("hub.verify_token", "")
        challenge = request.query_params.get("hub.challenge", "")

        # Fail closed: never echo the challenge if no verify token is set,
        # otherwise an empty token would match an empty query value.
        if not whatsapp_verify_token:
            return Response("Forbidden", status_code=403)
        if mode == "subscribe" and _secrets_match(token, whatsapp_verify_token):
            return PlainTextResponse(challenge)
        return Response("Forbidden", status_code=403)

    @router.post("/whatsapp")
    async def whatsapp_incoming(
        request: Request,
    ) -> Response:
        body_bytes = await request.body()

        # Fail closed: reject when no app secret is configured to verify HMAC.
        if not whatsapp_app_secret:
            logger.error("WhatsApp webhook rejected: app secret not configured.")
            return Response("Webhook signature verification not configured", 403)
        signature = request.headers.get("X-Hub-Signature-256", "")
        expected = (
            "sha256="
            + hmac.new(
                whatsapp_app_secret.encode(),
                body_bytes,
                hashlib.sha256,
            ).hexdigest()
        )
        if not _secrets_match(signature, expected):
            return Response("Invalid signature", status_code=403)

        try:
            messages = _whatsapp_text_messages(_json_object(body_bytes))
        except _MalformedPayload as exc:
            return Response(f"Malformed payload: {exc}", status_code=400)
        if not messages:
            return Response("OK", status_code=200)

        active_bridge = _active_bridge(request)
        if active_bridge is None:
            logger.warning(
                "WhatsApp message ignored: no channel bridge "
                '(set [channel] default_channel = "whatsapp")'
            )
            return Response("OK", status_code=200)
        for sender, text in messages:
            if active_bridge.allows("whatsapp", sender):
                _answer_in_background(active_bridge, "whatsapp", sender, text, sender)

        return Response("OK", status_code=200)

    # ----------------------------------------------------------
    # SendBlue (iMessage / SMS)
    # ----------------------------------------------------------

    @router.post("/sendblue")
    async def sendblue_incoming(request: Request) -> Response:
        active_bridge = _active_bridge(request)
        # The SendBlue channel: passed in, bound from the web UI, or the
        # bridge's adapter when [channel] default_channel = "sendblue".
        sb = sendblue_channel or getattr(request.app.state, "sendblue_channel", None)
        if sb is None and active_bridge is not None:
            sb = active_bridge.adapter("sendblue")

        # Fail closed: require a configured channel + webhook secret to verify
        # the sender before reading or processing the body.
        expected_secret = getattr(sb, "webhook_secret", "")
        if not isinstance(expected_secret, str) or not expected_secret:
            logger.error("SendBlue webhook rejected: webhook_secret not configured.")
            return Response("Webhook secret not configured", status_code=403)
        # SendBlue sends the secret of the webhook in this header
        # (https://docs.sendblue.com/guides/chat-sdk-adapter).
        header_secret = request.headers.get("sb-signing-secret", "")
        if not _secrets_match(header_secret, expected_secret):
            return Response("Invalid secret", status_code=403)

        try:
            payload = _json_object(await request.body())
            # Ignore outbound status callbacks
            if payload.get("is_outbound", False):
                return Response("OK", status_code=200)
            from_number = _str_field(payload, "from_number")
            content = _str_field(payload, "content")
        except _MalformedPayload as exc:
            return Response(f"Malformed payload: {exc}", status_code=400)

        if not from_number or not content:
            return Response("OK", status_code=200)

        if not active_bridge:
            logger.warning("No channel bridge — cannot process SendBlue msg")
            return Response("OK", status_code=200)
        if not active_bridge.allows("sendblue", from_number):
            return Response("OK", status_code=200)

        reply_channel = sb

        # Message queue tracking (per-sender)
        _sendblue_queues = getattr(request.app.state, "_sendblue_queues", None)
        if _sendblue_queues is None:
            import threading as _th

            _sendblue_queues = {}
            _sendblue_queues["_lock"] = _th.Lock()
            request.app.state._sendblue_queues = _sendblue_queues

        def _handle_and_reply() -> None:
            import threading

            lock = _sendblue_queues["_lock"]

            # Track queue depth for this sender
            with lock:
                q = _sendblue_queues.setdefault(from_number, {"pending": 0})
                q["pending"] += 1
                position = q["pending"]

            # Immediate acknowledgment
            if position > 1:
                reply_channel.send(
                    from_number,
                    f"Message received! Message {position} in queue, will respond ASAP",
                )
            else:
                reply_channel.send(
                    from_number,
                    "Message received! Working on it now...",
                )

            # Periodic "still working" reminders every 60s
            done_event = threading.Event()

            def _send_reminders() -> None:
                while not done_event.wait(60):
                    reply_channel.send(
                        from_number,
                        "Still working! Will reply ASAP",
                    )

            reminder = threading.Thread(target=_send_reminders, daemon=True)
            reminder.start()

            try:
                response = active_bridge.handle_incoming(
                    from_number, content, "sendblue"
                )
            finally:
                done_event.set()
                with lock:
                    q["pending"] = max(0, q["pending"] - 1)

            # Format response for clean text message display
            if response:
                reply_channel.send(from_number, _format_for_sms(response))

        task = asyncio.create_task(asyncio.to_thread(_handle_and_reply))
        task.add_done_callback(_log_task_exception)

        return Response("OK", status_code=200)

    return router

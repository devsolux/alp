"""Agents answer channel messages without blocking the channel's event loop."""

from __future__ import annotations

import asyncio
import sys
import threading
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from alp.channels._worker import run_beside_loop
from alp.channels.discord_channel import DiscordChannel
from alp.channels.telegram import TelegramChannel


def test_an_error_does_not_leave_the_loop_waiting(monkeypatch):
    monkeypatch.setattr(threading, "excepthook", lambda _args: None)

    def fail() -> None:
        raise RuntimeError("boom")

    asyncio.run(asyncio.wait_for(run_beside_loop(fail), timeout=10))


def _message(text: str) -> SimpleNamespace:
    person = SimpleNamespace(id=7)
    place = SimpleNamespace(id=42)
    return SimpleNamespace(
        id=text, author=person, channel=place, content=text, from_user=person
    )


class _Service:
    """Two messages arrive at once; then the loop must still get a turn."""

    def __init__(self, release: threading.Event) -> None:
        self.release = release
        self.handler = None
        self.finished = threading.Event()

    async def deliver(self, *calls) -> None:
        tasks = [asyncio.create_task(call) for call in calls]
        await asyncio.sleep(0.05)
        # The heartbeat: with the agent on the loop, this line is never reached.
        self.release.set()
        await asyncio.gather(*tasks)
        self.finished.set()


def _discord(service: _Service) -> dict:
    class Client:
        user = None

        def __init__(self, **_kwargs) -> None:
            pass

        def event(self, handler):
            self.on_message = handler

        async def login(self, _token) -> None:
            pass

        async def connect(self, **_kwargs) -> None:
            await service.deliver(
                self.on_message(_message("a")), self.on_message(_message("b"))
            )

        async def close(self) -> None:
            pass

        def is_closed(self) -> bool:
            return True

    intents = SimpleNamespace(default=lambda: SimpleNamespace())
    return {"discord": SimpleNamespace(Client=Client, Intents=intents)}


@pytest.fixture
def answered():
    """A handler that works until the event loop had its turn."""
    release = threading.Event()
    log: list[str] = []

    def handler(cm) -> None:
        log.append(f"start {cm.content}")
        assert release.wait(timeout=10)
        log.append(f"end {cm.content}")

    return SimpleNamespace(release=release, log=log, handler=handler)


def test_discord_stays_connected_while_the_agent_works(answered):
    """Regression: the agent ran on the loop, so no heartbeat was sent."""
    service = _Service(answered.release)
    ch = DiscordChannel(bot_token="t")
    ch.on_message(answered.handler)
    with patch.dict(sys.modules, _discord(service)):
        ch.connect()
        assert service.finished.wait(timeout=5)
        ch.disconnect()
    # One after the other, in the order they came.
    assert answered.log == ["start a", "end a", "start b", "end b"]


def test_telegram_keeps_polling_while_the_agent_works(answered):
    ch = TelegramChannel(bot_token="t")
    ch.on_message(answered.handler)
    service = _Service(answered.release)
    app = SimpleNamespace(
        add_handler=lambda handler: setattr(service, "handler", handler)
    )

    class Builder:
        def token(self, _token):
            return self

        def build(self):
            return app

    async def lifecycle(_app, _stop) -> None:
        message = _message("a")
        message.message_id, message.chat, message.text = 1, message.channel, "a"
        await service.deliver(service.handler(SimpleNamespace(message=message), None))

    ext = SimpleNamespace(
        ApplicationBuilder=Builder,
        MessageHandler=lambda _filter, handler: handler,
        filters=SimpleNamespace(TEXT=None),
    )
    modules = {"telegram": SimpleNamespace(ext=ext), "telegram.ext": ext}
    with (
        patch.dict(sys.modules, modules),
        patch.object(ch, "_run_polling_lifecycle", lifecycle),
    ):
        ch.connect()
        assert service.finished.wait(timeout=5)
        ch.disconnect()
    assert answered.log == ["start a", "end a"]

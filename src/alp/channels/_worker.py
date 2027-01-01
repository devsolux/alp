"""Run blocking message handlers beside a channel's event loop."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable


async def run_beside_loop(handle: Callable[[], None]) -> None:
    """Run *handle* in a thread and wait for it without blocking the loop.

    An agent can work on an answer for minutes. On the loop it would stop the
    heartbeats of the connection, and the service would close it.

    Not ``asyncio.to_thread``: Python waits for its threads at exit, and ALP
    must be able to stop while an agent works.
    """
    loop = asyncio.get_running_loop()
    done: asyncio.Future[None] = loop.create_future()

    def finish() -> None:
        if not done.done():
            done.set_result(None)

    def work() -> None:
        try:
            handle()
        finally:
            try:
                loop.call_soon_threadsafe(finish)
            except RuntimeError:
                pass  # The channel was closed in the meantime.

    threading.Thread(target=work, name="alp-channel-message", daemon=True).start()
    await done


__all__ = ["run_beside_loop"]

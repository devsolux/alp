"""End the server when the program that started it is gone.

The desktop app stops its ``alp serve`` when it quits. After a crash or a
forced quit nobody does, and the server would keep the port, its memory and the
cloud keys in its environment. The app therefore starts it with a pipe as
standard input, keeps the other end open without ever writing to it, and sets
``ALP_EXIT_WITH_PARENT=1``. The system closes that end when the app's process
ends, however it ends, and :func:`exit_with_parent` sees the end of the input.

A server without the variable, such as one from a terminal, a service manager
or ``alp start``, never looks at its standard input.
"""

from __future__ import annotations

import logging
import os
import signal
import threading
import time

logger = logging.getLogger(__name__)

EXIT_WITH_PARENT_ENV = "ALP_EXIT_WITH_PARENT"
# A clean shutdown that hangs must not leave the server behind after all.
SHUTDOWN_GRACE = 10.0


def exit_with_parent() -> None:
    """Shut down once standard input ends, if the launcher asked for it.

    Does nothing unless ``ALP_EXIT_WITH_PARENT`` is ``1``. The variable is
    removed once read and standard input becomes empty, so a program the server
    starts neither inherits the request nor waits on the launcher's pipe.
    """
    if os.environ.pop(EXIT_WITH_PARENT_ENV, "") != "1":
        return
    pipe = os.dup(0)
    null = os.open(os.devnull, os.O_RDONLY)
    os.dup2(null, 0)
    os.close(null)
    threading.Thread(
        target=_shut_down_at_end_of, args=(pipe,), name="parent-watch", daemon=True
    ).start()


def _shut_down_at_end_of(pipe: int) -> None:
    try:
        while os.read(pipe, 4096):
            pass
    except OSError:
        pass  # A broken pipe says the same: the launcher is gone.
    logger.warning("Standard input ended, so the launcher is gone; shutting down")
    # Not os.kill: on Windows that ends the process without a clean shutdown.
    signal.raise_signal(signal.SIGTERM)
    time.sleep(SHUTDOWN_GRACE)
    os._exit(1)


__all__ = ["EXIT_WITH_PARENT_ENV", "exit_with_parent"]

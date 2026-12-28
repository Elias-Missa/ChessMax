"""Closing engines when the program ends."""

from __future__ import annotations

import threading
from collections.abc import Callable


def when_the_program_ends(close: Callable[[], None], name: str) -> None:
    """Call ``close`` once the main thread is done.

    ``atexit`` is too late: Python joins python-chess's engine threads first, and
    such a thread only ends when its engine quits, so the process would hang on
    exit forever.
    """

    def watch() -> None:
        threading.main_thread().join()
        close()

    threading.Thread(target=watch, name=name, daemon=True).start()

"""Send Telegram messages without holding up the dispatcher.

A send can take a minute when Telegram is slow or unreachable (three tries
with waits). The dispatcher must not stand still for that, so it hands
messages to an ``Outbox``: one background thread that sends them in order.
"""

from __future__ import annotations

import contextlib
import queue
import threading
from collections.abc import Callable
from typing import Any

from forge.telegram.notify import Notifier

MAX_QUEUED = 500


class Outbox:
    def __init__(self, notifier: Notifier) -> None:
        self.notifier = notifier
        self._queue: queue.Queue[Callable[[], Any] | None] = queue.Queue()
        self._thread: threading.Thread | None = None
        self.dropped = 0

    def _put(self, job: Callable[[], Any]) -> None:
        if not self.notifier.enabled:
            return
        if self._queue.qsize() >= MAX_QUEUED:
            self.dropped += 1  # Telegram has been down for a long time
            return
        self._queue.put(job)
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(target=self._work, name="telegram-outbox", daemon=True)
            self._thread.start()

    def _work(self) -> None:
        while True:
            job = self._queue.get()
            if job is None:
                return
            with contextlib.suppress(Exception):
                job()

    def send(self, text: str, sound: bool = False, bead: str = "") -> None:
        self._put(lambda: self.notifier.send(text, sound=sound, bead=bead))

    def report(self, event: dict[str, Any]) -> None:
        self._put(lambda: self.notifier.report(event))

    def close(self, timeout: float = 15.0) -> None:
        """Send what is queued (for at most ``timeout`` seconds), then stop."""
        thread = self._thread
        if thread is None or not thread.is_alive():
            return
        self._queue.put(None)
        thread.join(timeout)

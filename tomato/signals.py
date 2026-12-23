"""Wake local SSE readers after commit. SQLite remains the replay source."""
import asyncio
from contextlib import contextmanager
from threading import Lock


class OrderSignals:
    def __init__(self):
        self._listeners = {}
        self._guard = Lock()

    @contextmanager
    def subscribe(self, order_id):
        flag = asyncio.Event()
        recipient = asyncio.get_running_loop(), flag
        with self._guard:
            self._listeners.setdefault(order_id, set()).add(recipient)
        try:
            yield flag
        finally:
            with self._guard:
                remaining = self._listeners[order_id]
                remaining.discard(recipient)
                if not remaining:
                    del self._listeners[order_id]

    def notify(self, changed):
        with self._guard:
            targets = [pair for oid in changed for pair in self._listeners.get(oid, ())]
        for loop, flag in targets:
            try:
                loop.call_soon_threadsafe(flag.set)
            except RuntimeError:
                # A disconnected reader's loop may already be shut down.
                continue

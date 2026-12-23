import asyncio
import tempfile
import unittest

from tomato.config import Config
from tomato.store import Store


class AfterCommit(unittest.IsolatedAsyncioTestCase):
    async def test_rollback_does_not_wake_or_leak_into_next_transaction(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Config(tmp+"/test.db", "x"*32, "demo"))
            try:
                with store.signals.subscribe("A") as a, store.signals.subscribe("B") as b:
                    with self.assertRaises(RuntimeError):
                        with store.write():
                            store.changed("A")
                            raise RuntimeError("injected")
                    def publish():
                        with store.write():
                            store.changed("B")
                    await asyncio.to_thread(publish)
                    await asyncio.wait_for(b.wait(), 1)
                    self.assertFalse(a.is_set())
            finally:
                store.close()

    async def test_multiple_readers_and_disconnect(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Config(tmp+"/test.db", "x"*32, "demo"))
            try:
                with store.signals.subscribe("A") as disconnected:
                    pass
                with store.signals.subscribe("A") as first, store.signals.subscribe("A") as second:
                    with store.write():
                        store.changed("A")
                    await asyncio.wait_for(asyncio.gather(first.wait(),second.wait()), 1)
                    self.assertFalse(disconnected.is_set())
            finally:
                store.close()

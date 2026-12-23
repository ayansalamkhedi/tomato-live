import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from .signals import OrderSignals


def uid():
    return uuid4().hex


class Problem(Exception):
    def __init__(self, status, code, message, headers=None):
        super().__init__(message)
        self.status, self.code, self.headers = status, code, headers


class Store:
    """One writer connection per instance. BEGIN IMMEDIATE also fences other processes."""

    def __init__(self, config, clock=time.time):
        self.cfg, self.now = config, clock
        self.wake = threading.Event()
        self.signals = OrderSignals()
        self._changed = set()
        self._lock = threading.Lock()
        self._local = threading.local()
        self._readers = []
        Path(config.db_path).parent.mkdir(parents=True, exist_ok=True)
        self.writer = self._connect()
        self.writer.execute("PRAGMA journal_mode=WAL")
        self.writer.executescript(Path(__file__).with_name("schema.sql").read_text())

    def _connect(self):
        conn = sqlite3.connect(self.cfg.db_path, timeout=5, isolation_level=None,
                               check_same_thread=False, cached_statements=100)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA cache_size=-2048")
        return conn

    @contextmanager
    def write(self):
        with self._lock:
            self._changed = set()
            with self.writer as db:
                db.execute("BEGIN IMMEDIATE")
                yield db
            # The connection context committed successfully. Rollbacks skip this path.
            committed = self._changed
        if committed:
            self.signals.notify(committed)

    def changed(self, order_id):
        """Only call while holding the writer transaction."""
        self._changed.add(order_id)

    @contextmanager
    def read(self):
        if not hasattr(self._local, "reader"):
            conn = self._connect()
            conn.execute("PRAGMA query_only=ON")
            self._local.reader = conn
            self._readers.append(conn)
        with self._local.reader as db:
            db.execute("BEGIN")
            yield db

    def close(self):
        for conn in self._readers + [self.writer]:
            conn.close()

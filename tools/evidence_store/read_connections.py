"""Bounded reuse for a single fixed, read-only PostgreSQL identity."""
from contextlib import contextmanager
from threading import Lock
from time import monotonic

from .contracts import EvidenceTimeout
from .postgres import PostgresEvidenceStore


class ReadConnections(PostgresEvidenceStore):
    """One workspace per instance. Never mix login identities or write connections."""

    def __init__(self, dsn, limit=16):
        if type(limit) is not int or not 1 <= limit <= 16:
            raise ValueError("Expected 1 to 16 connections")
        self._dsn = dsn
        self._limit = limit
        self._lock = Lock()
        self._leased = 0
        self._idle = []
        self._closed = False

    @property
    def dsn(self):
        return self._dsn

    def close(self):
        with self._lock:
            self._closed = True
            idle, self._idle = self._idle, []
        for _, conn in idle:
            conn.close()

    @contextmanager
    def _connect(self):
        with self._lock:
            if self._closed:
                raise RuntimeError("Read connections closed")
            if self._leased >= self._limit:
                raise EvidenceTimeout("All read connections are in use")
            self._leased += 1
            opened, conn = self._idle.pop() if self._idle else (0, None)
        reusable = False
        try:
            if conn is None or conn.closed or monotonic() - opened >= 30:
                if conn is not None:
                    conn.close()
                opened = monotonic()
                conn = super()._connect()
                conn.read_only = True
            yield conn
            # The next checkout must acquire a new snapshot and see changes to grants.
            conn.rollback()
            reusable = not conn.closed
        finally:
            with self._lock:
                self._leased -= 1
                if reusable and not self._closed:
                    self._idle.append((opened, conn))
                    conn = None
            if conn is not None:
                conn.close()

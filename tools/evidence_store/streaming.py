"""Read one trusted, fixed PostgreSQL physical replica after a per-read WAL barrier.

Publishers must commit synchronously. Only WAL flushed at the primary barrier
is covered. Operators must keep a fixed pair without promotions or reparenting.
Checkpoint timelines can lag a role change and do not prove ancestry.
"""
from contextlib import contextmanager
import time

from .postgres import PostgresEvidenceStore


class ReplicaNotReady(RuntimeError):
    """An endpoint or replay position could not be verified for this read."""


_IDENTITY = ("SELECT pg_is_in_recovery(), (pg_control_system()).system_identifier, "
             "(pg_control_checkpoint()).timeline_id, current_database(), session_user, current_user, ")
# Immediately after a WAL segment switch, the insert position may already
# include a reserved page header that no reader can replay until a later write.
_PRIMARY = _IDENTITY + "CASE WHEN NOT pg_is_in_recovery() THEN pg_current_wal_flush_lsn()::text END"
_REPLICA = _IDENTITY + "pg_last_wal_replay_lsn() >= %s::pg_lsn"


class _ReplicaStore(PostgresEvidenceStore):
    """Reuse the catalog, document and graph SQL on the same checked connection."""

    def __init__(self, primary, replica):
        self.primary = primary
        self.replica = replica

    @contextmanager
    def _connect(self):
        with self.primary._connect() as primary:
            primary.read_only = True
            origin = primary.execute(_PRIMARY).fetchone()
            if not origin or origin[0] is not False or None in origin[1:]:
                raise ReplicaNotReady("Expected a primary with a known WAL position")
        with self.replica._connect() as conn:
            conn.read_only = True
            deadline = time.monotonic() + 0.5
            while True:
                row = conn.execute(_REPLICA, (origin[-1],)).fetchone()
                if not row or row[0] is not True or row[1:-1] != origin[1:-1]:
                    raise ReplicaNotReady("Physical replica or database identity mismatch")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise ReplicaNotReady("Replay was not confirmed within the read budget")
                if row[-1] is True:
                    break
                time.sleep(min(0.025, remaining))
            # The barrier query may have acquired a snapshot before replay.
            # Discard it without reconnecting, then let the consumer set isolation.
            conn.rollback()
            yield conn


class StreamingReader:
    """Expose only the evidence read ports. No failover or stale-read fallback."""

    source = "streaming-replica"

    def __init__(self, primary, replica):
        self._store = _ReplicaStore(primary, replica)

    def _connect(self):
        return self._store._connect()

    def load(self, ref):
        return self._store.load(ref)

    def walk(self, request):
        return self._store.walk(request)

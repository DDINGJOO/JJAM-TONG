"""Connection reuse must not retain an old snapshot or cross workspace identities."""
import os
from contextlib import closing
import unittest
from unittest.mock import Mock, patch

import psycopg

from .contracts import EvidenceTimeout
from .postgres import PostgresEvidenceStore
from .read_connections import ReadConnections


class ReadConnectionTests(unittest.TestCase):
    def setUp(self):
        self.store = ReadConnections("local-reader", limit=2)
        self.addCleanup(self.store.close)
        self.connect_patch = patch.object(PostgresEvidenceStore, "_connect", side_effect=lambda: Mock(closed=False))
        self.start = self.connect_patch.start()
        self.addCleanup(self.connect_patch.stop)

    def test_new_snapshot_per_checkout_and_no_rebinding(self):
        with self.store._connect() as first:
            self.assertTrue(first.read_only)
        first.rollback.assert_called_once()
        with self.store._connect() as next_read:
            self.assertIs(first, next_read)
        self.assertEqual(2, first.rollback.call_count)
        self.start.assert_called_once()
        with self.assertRaises(AttributeError):
            self.store.dsn = "another-tenant"

    def test_exclusive_limit_and_shutdown(self):
        with self.store._connect() as first, self.store._connect() as second:
            self.assertIsNot(first, second)
            with self.assertRaises(EvidenceTimeout), self.store._connect():
                self.fail("unbounded connections")
            self.store.close()
            first.close.assert_not_called()
        first.close.assert_called_once()
        second.close.assert_called_once()
        with self.assertRaises(RuntimeError), self.store._connect():
            self.fail("unexpected new read during shutdown")

    def test_discard_on_error_and_release_after_failed_open(self):
        refused = psycopg.OperationalError("unavailable")
        first, second = Mock(closed=False), Mock(closed=False)
        self.start.side_effect = [refused, first, second]
        with self.assertRaises(psycopg.OperationalError), self.store._connect():
            self.fail("unexpected successful checkout")
        with self.assertRaises(psycopg.OperationalError), self.store._connect():
            raise refused
        first.close.assert_called_once()
        with self.store._connect() as new:
            self.assertIs(second, new)

    def test_refresh_after_lifetime(self):
        with patch("jjamtong.platform.evidence.read_connections.monotonic", return_value=100):
            with self.store._connect() as first:
                pass
        with patch("jjamtong.platform.evidence.read_connections.monotonic", return_value=130):
            with self.store._connect() as next_read:
                self.assertIsNot(first, next_read)
        first.close.assert_called_once()

    @unittest.skipUnless(os.getenv("JJAMTONG_TEST_TENANT_LAB") == "1", "Disposable PostgreSQL lab disabled")
    def test_grant_change_applies_to_the_same_backend(self):
        from experiments.workspace_checks.lab import Lab
        from experiments.workspace_checks.readers import _login
        from .tenant_reader import revoke_reader
        from .test_contracts import sample

        self.connect_patch.stop()
        with Lab([sample()]).open() as lab:
            role, restricted = _login(lab, lab.tenant)
            with closing(ReadConnections(restricted.dsn, 1)) as store:
                with store._connect() as conn:
                    pid = conn.execute("SELECT pg_backend_pid()").fetchone()
                    self.assertEqual("on", conn.execute("SHOW transaction_read_only").fetchone()[0])
                    self.assertEqual(1, conn.execute("SELECT count(*) FROM jjamtong_evidence_v1.analysis").fetchone()[0])
                with lab.connect() as admin:
                    revoke_reader(admin, role)
                with self.assertRaises(psycopg.errors.InsufficientPrivilege), store._connect() as conn:
                    self.assertEqual(pid, conn.execute("SELECT pg_backend_pid()").fetchone())
                    conn.execute("SELECT 1 FROM jjamtong_evidence_v1.analysis")

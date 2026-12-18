"""Exercise the flush/replay boundary without depending on wall-clock sleep."""
from dataclasses import replace
import os
import unittest
from unittest.mock import MagicMock, Mock, patch

import psycopg

from .postgres import PostgresEvidenceStore
from .streaming import ReplicaNotReady, StreamingReader
from .test_contracts import reference, request, sample
from jjamtong.tools.evidence_web.service import EvidenceWorkspace


class StreamingReaderTests(unittest.TestCase):
    def setUp(self):
        self.primary, self.replica = Mock(), Mock()
        self.upstream, self.follower = MagicMock(), MagicMock()
        for store, conn in ((self.primary, self.upstream), (self.replica, self.follower)):
            store._connect.return_value.__enter__ = Mock(return_value=conn)
            store._connect.return_value.__exit__ = Mock(return_value=False)
        self.identity = (24089, 7, "history", "observer", "reader")
        self.upstream.execute.return_value.fetchone.return_value = (False, *self.identity, "0/3000000")
        self.ready = (True, *self.identity, True)
        self.follower.execute.return_value.fetchone.return_value = self.ready
        self.reader = StreamingReader(self.primary, self.replica)

    def test_idle_base_backup_uses_flush_not_reserved_insert_header(self):
        with self.reader._connect() as conn:
            self.assertIs(conn, self.follower)
            self.assertTrue(conn.read_only)
            conn.rollback.assert_called_once()
        primary_sql = self.upstream.execute.call_args.args[0]
        self.assertIn("pg_current_wal_flush_lsn()", primary_sql)
        self.assertNotIn("pg_current_wal_insert_lsn()", primary_sql)
        statement, position = self.follower.execute.call_args.args
        self.assertIn("pg_last_wal_replay_lsn()", statement)
        self.assertNotIn("pg_last_wal_receive_lsn()", statement)
        self.assertEqual(("0/3000000",), position)
        self.replica._connect.assert_called_once()
        self.assertFalse(hasattr(self.reader, "publish"))
        self.assertFalse(hasattr(self.reader, "initialize"))

    def test_primary_must_have_an_authoritative_position(self):
        for row in (None, (True, *self.identity, None), (False, *self.identity, None),
                    (False, None, *self.identity[1:], "0/3000000")):
            with self.subTest(row=row), self.assertRaises(ReplicaNotReady):
                self.upstream.execute.return_value.fetchone.return_value = row
                self.reader.load(reference(sample()))
        self.replica._connect.assert_not_called()

    def test_role_timeline_system_database_and_login_are_checked(self):
        for i, changed in enumerate((False, 99999, 8, "other", "service", "other-reader")):
            row = self.ready[:i] + (changed,) + self.ready[i + 1:]
            self.follower.execute.return_value.fetchone.return_value = row
            with self.subTest(column=i), self.assertRaises(ReplicaNotReady):
                self.reader.walk(request(sample()))
        self.follower.rollback.assert_not_called()
        self.primary.load.assert_not_called()

    def test_pause_is_not_missing_history_and_a_later_read_can_recover(self):
        rows = self.follower.execute.return_value.fetchone
        rows.return_value = (*self.ready[:-1], False)
        with patch("jjamtong.platform.evidence.streaming.time") as clock:
            clock.monotonic.side_effect = [1, 1.5]
            with self.assertRaises(ReplicaNotReady):
                EvidenceWorkspace(self.reader, "team-a").snapshots({})
        self.follower.rollback.assert_not_called()
        self.upstream.execute.return_value.fetchone.return_value = (False, *self.identity, "0/5000000")
        rows.side_effect = [(*self.ready[:-1], None), self.ready]
        with patch("jjamtong.platform.evidence.streaming.time.sleep") as sleep:
            with self.reader._connect() as conn:
                self.assertIs(conn, self.follower)
                self.assertEqual(("0/5000000",), conn.execute.call_args.args[1])
                conn.rollback.assert_called_once()
            sleep.assert_called_once()
        self.assertEqual(2, self.primary._connect.call_count)
        self.assertEqual(2, self.replica._connect.call_count)

    def test_confirmation_arriving_after_the_budget_is_rejected(self):
        with patch("jjamtong.platform.evidence.streaming.time") as clock:
            clock.monotonic.side_effect = [0, 0.501]
            with self.assertRaises(ReplicaNotReady):
                self.reader.load(reference(sample()))
        self.follower.rollback.assert_not_called()

    def test_loss_of_primary_does_not_allow_a_stale_read(self):
        self.primary._connect.side_effect = psycopg.errors.ConnectionFailure()
        with self.assertRaises(psycopg.errors.ConnectionFailure):
            self.reader.load(reference(sample()))
        self.replica._connect.assert_not_called()

    def test_replica_denial_does_not_retry_on_owner(self):
        self.follower.execute.side_effect = psycopg.errors.InsufficientPrivilege()
        with self.assertRaises(psycopg.errors.InsufficientPrivilege):
            self.reader.load(reference(sample()))
        self.primary.load.assert_not_called()
        self.primary._connect.assert_called_once()


@unittest.skipUnless(os.getenv("JJAMTONG_TEST_STREAMING_LAB") == "1", "Disposable replication lab disabled")
class PhysicalReplicaTests(unittest.TestCase):
    def test_idle_after_base_backup_then_pause_and_resume(self):
        from psycopg.conninfo import conninfo_to_dict, make_conninfo
        from experiments.workspace_checks.lab import Lab
        from experiments.workspace_checks.readers import _login
        from experiments.workspace_checks.streaming import _wait, commit_lsn, replica, wait_replay

        initial = sample("initial", "first-build")
        with Lab([initial]).open() as lab:
            _, primary = _login(lab, lab.tenant)
            with replica(lab) as standby:
                port = conninfo_to_dict(standby.store.dsn)["port"]
                reader = StreamingReader(primary, PostgresEvidenceStore(make_conninfo(primary.dsn, port=port)))
                workspace = EvidenceWorkspace(reader, lab.tenant)
                # No write after base backup may be needed to satisfy a read.
                self.assertEqual(initial, reader.load(replace(reference(initial), tenant=lab.tenant)))
                graph = replace(request(initial), ref=replace(reference(initial), tenant=lab.tenant))
                self.assertEqual(primary.walk(graph), reader.walk(graph))
                self.assertEqual(1, len(workspace.snapshots({})["snapshots"]))
                with standby.connect() as conn:
                    conn.execute("SELECT pg_wal_replay_pause()")
                _wait(standby, "SELECT pg_get_wal_replay_pause_state() = 'paused'")
                self.assertTrue(lab.store.publish(lab.tenant, sample("later", "second-build")))
                with self.assertRaises(ReplicaNotReady):
                    workspace.snapshots({})
                with standby.connect() as conn:
                    conn.execute("SELECT pg_wal_replay_resume()")
                wait_replay(standby, commit_lsn(lab))
                self.assertEqual(2, len(workspace.snapshots({})["snapshots"]))

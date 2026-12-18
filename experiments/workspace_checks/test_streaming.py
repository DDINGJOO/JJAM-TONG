"""Boundary and verdict checks for the disposable streaming pair."""
import unittest
from unittest.mock import MagicMock, call, patch

import psycopg

from . import streaming


class ReplicationTests(unittest.TestCase):
    def setUp(self):
        self.standby = MagicMock()
        self.conn = self.standby.connect.return_value.__enter__.return_value

    def test_waits_for_replay_and_never_treats_missing_positions_as_ready(self):
        self.conn.execute.return_value.fetchone.side_effect = [(None,), (False,), (True,)]
        with patch.object(streaming.time, "sleep") as sleep:
            streaming.wait_replay(self.standby, "0/57C")
        self.assertEqual(sleep.call_count, 2)
        self.assertTrue(self.conn.autocommit)
        query, params = self.conn.execute.call_args.args
        self.assertIn("pg_is_in_recovery()", query)
        self.assertIn("pg_last_wal_replay_lsn()", query)
        self.assertEqual(params, ("0/57C",))

    def test_failed_replay_has_a_deadline(self):
        self.conn.execute.return_value.fetchone.return_value = (False,)
        with patch.object(streaming.time, "monotonic", side_effect=[0, 0, 5]), \
                patch.object(streaming.time, "sleep"), self.assertRaises(TimeoutError):
            streaming.wait_replay(self.standby, "1/00", timeout=4)

    def test_lag_must_be_measurable_and_first_commit_invisible(self):
        with patch.object(streaming, "_wait") as received:
            for lag, record in ((0, None), (-1, None), (None, None), (1, {"stored": True})):
                self.conn.execute.return_value.fetchone.return_value = (lag,)
                self.standby.store.load.return_value = record
                with self.subTest(lag=lag, record=record), self.assertRaises(AssertionError):
                    streaming._check_lag(self.standby, "1/00", "ref")
            self.conn.execute.return_value.fetchone.return_value = (371,)
            self.standby.store.load.return_value = None
            self.assertEqual(371, streaming._check_lag(self.standby, "1/00", "ref"))
            self.assertIn("pg_last_wal_receive_lsn()", received.call_args.args[1])

    def test_read_only_is_distinct_from_permission_denial_or_noop(self):
        with self.assertRaises(AssertionError):
            streaming._check_read_only(self.standby)
        self.conn.execute.side_effect = psycopg.errors.InsufficientPrivilege()
        with self.assertRaises(psycopg.errors.InsufficientPrivilege):
            streaming._check_read_only(self.standby)
        self.conn.execute.side_effect = psycopg.errors.ReadOnlySqlTransaction()
        streaming._check_read_only(self.standby)


class DisposablePairTests(unittest.TestCase):
    def setUp(self):
        self.lab = streaming.Lab([])
        self.lab._id = "1" * 64
        self.lab.store = MagicMock()
        self.lab.store.dsn = f"postgresql://evidence:{self.lab._password}@127.0.0.1:4242/evidence"

    def test_rejects_unlabelled_or_retargeted_primary_before_allocating(self):
        for replies in ([b"false"], [b"true", b"127.0.0.1:4243"]):
            with patch.object(streaming, "require_local_engine"), \
                    patch.object(streaming, "docker", side_effect=replies) as command, self.assertRaises(ValueError):
                with streaming.replica(self.lab):
                    self.fail("Unexpected replica")
            self.assertEqual(command.call_count, len(replies))
            self.lab.store._connect.assert_not_called()

    def test_start_failure_releases_only_new_resources(self):
        network, child = "2" * 64, "3" * 64
        calls = [b"true", b"127.0.0.1:4242", network.encode(), b"", child.encode(),
                 TimeoutError(), b"", b"", b""]
        with patch.object(streaming, "require_local_engine"), \
                patch.object(streaming, "_remove_role") as remove, \
                patch.object(streaming, "docker", side_effect=calls) as command, self.assertRaises(TimeoutError):
            with streaming.replica(self.lab):
                self.fail("Unexpected replica")
        remove.assert_called_once()
        self.assertEqual(command.call_args_list[-3:], [
            call("rm", "-f", "-v", child),
            call("network", "disconnect", "--force", network, self.lab._id),
            call("network", "rm", network)])

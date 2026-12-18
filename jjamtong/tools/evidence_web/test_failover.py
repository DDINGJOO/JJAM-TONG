"""Fail closed on ambiguous failures, unpinned data and incomplete restores."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from threading import Barrier
import unittest
from unittest.mock import Mock, patch

import psycopg

from tools.evidence_store.contracts import GraphResult, VersionMismatch
from tools.evidence_store.test_contracts import reference, request, sample
from . import failover


class FailoverTests(unittest.TestCase):
    def setUp(self):
        self.index = sample()
        self.ref = reference(self.index)
        self.entries = [{"ref": asdict(reference(sample("run-b", "build-b")))},
                        {"ref": asdict(self.ref)}]
        self.primary, self.standby = Mock(), Mock()
        for store in (self.primary, self.standby):
            store.snapshots.return_value = {"snapshots": self.entries, "hasMore": False}
            store.load.return_value = self.index
            store.signature = (b"runs", b"methods", b"calls")
        for attr, operation in (("PostgresCatalog", lambda store: store),
                                ("_fingerprint", lambda store, tenant: store.signature)):
            patcher = patch.object(failover, attr, side_effect=operation)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.reader = self.new_reader()

    def new_reader(self):
        return failover.FailoverReader(self.primary, self.standby, self.ref.tenant)

    def test_catalog_must_be_complete_before_arming(self):
        for page in ({"snapshots": [], "hasMore": False},
                     {"snapshots": self.entries, "hasMore": True}):
            self.primary.snapshots.return_value = page
            with self.assertRaises(VersionMismatch):
                self.new_reader()

    def test_catalog_loss_retries_one_page_and_stays_on_standby(self):
        self.primary.snapshots.side_effect = psycopg.errors.AdminShutdown()
        page = self.reader.snapshots(self.ref.tenant, 1, 0)
        self.assertEqual(page["snapshots"], self.entries[:1])
        self.assertTrue(page["hasMore"])
        self.assertEqual("standby", self.reader.source)
        self.assertEqual(self.index, self.reader.load(self.ref))
        self.standby.load.side_effect = psycopg.errors.ConnectionFailure()
        with self.assertRaises(psycopg.errors.ConnectionFailure):
            self.reader.load(self.ref)
        self.primary.load.assert_not_called()

    def test_graph_loss_retries_exact_query(self):
        query = request(self.index)
        self.primary.walk.side_effect = psycopg.errors.ConnectionFailure()
        self.standby.walk.return_value = GraphResult(query, "PARTIAL", [], [], ["DEPTH_LIMIT"], {})
        result = self.reader.walk(query)
        self.standby.walk.assert_called_once_with(query)
        self.assertEqual(["DEPTH_LIMIT"], result.reasons)

    def test_refuse_cross_tenant_and_preserve_unknowns_and_wrong_hash(self):
        with self.assertRaises(ValueError):
            self.reader.snapshots("other", 10, 0)
        with self.assertRaises(ValueError):
            self.reader.load(replace(self.ref, tenant="other"))
        unknown = replace(self.ref, run_id="other")
        self.assertIsNone(self.reader.load(unknown))
        graph = self.reader.walk(replace(request(self.index), ref=unknown))
        self.assertEqual(["HISTORY_NOT_COLLECTED"], graph.reasons)
        with self.assertRaises(VersionMismatch):
            self.reader.load(replace(self.ref, index_sha256="0" * 64))
        self.primary.load.assert_not_called()
        self.assertEqual(self.index, self.reader.load(self.ref))

    def test_timeout_and_ambiguous_errors_never_switch(self):
        for error in (psycopg.errors.QueryCanceled(), psycopg.errors.TooManyConnections(),
                      psycopg.OperationalError(), psycopg.errors.ConnectionTimeout()):
            with self.subTest(error=type(error)), self.assertRaises(type(error)):
                self.primary.load.side_effect = error
                self.reader.load(self.ref)
        self.standby.snapshots.assert_not_called()
        self.assertEqual("primary", self.reader.source)

    def test_known_denial_still_blocks_after_a_later_outage(self):
        for error in (psycopg.errors.InsufficientPrivilege(), psycopg.errors.InvalidPassword(),
                      psycopg.errors.InvalidAuthorizationSpecification()):
            reader = self.new_reader()
            self.primary.load.side_effect = error
            with self.assertRaises(type(error)):
                reader.load(self.ref)
            self.primary.load.side_effect = psycopg.errors.ConnectionFailure()
            with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                reader.load(self.ref)
            self.assertEqual("denied", reader.source)
        self.standby.snapshots.assert_not_called()

    def test_terminal_state_takes_precedence_over_cached_run_and_hash(self):
        for error in (psycopg.errors.InsufficientPrivilege, VersionMismatch):
            reader = self.new_reader()
            self.primary.load.side_effect = error()
            with self.assertRaises(error):
                reader.load(self.ref)
            for ref in (replace(self.ref, run_id="absent"), replace(self.ref, index_sha256="0" * 64)):
                with self.assertRaises(error):
                    reader.load(ref)
                with self.assertRaises(error):
                    reader.walk(replace(request(self.index), ref=ref))

    def test_permission_denial_during_standby_verification_stops_retries(self):
        self.primary.load.side_effect = psycopg.errors.ConnectionFailure()
        self.standby.snapshots.side_effect = psycopg.errors.InsufficientPrivilege()
        for _ in range(2):
            with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                self.reader.load(self.ref)
        self.standby.snapshots.assert_called_once()
        self.assertEqual("denied", self.reader.source)

    def test_stateless_connect_failure_requires_no_server_response(self):
        self.primary.dsn = "host=127.0.0.1"
        self.primary.load.side_effect = psycopg.OperationalError(pgconn=Mock())
        with patch.object(psycopg.pq, "PGconn") as connection:
            for ping in (psycopg.pq.Ping.OK, psycopg.pq.Ping.REJECT, psycopg.pq.Ping.NO_ATTEMPT):
                connection.ping.return_value = ping
                with self.assertRaises(psycopg.OperationalError):
                    self.reader.load(self.ref)
            self.standby.snapshots.assert_not_called()
            connection.ping.return_value = psycopg.pq.Ping.NO_RESPONSE
            self.assertEqual(self.index, self.reader.load(self.ref))
            self.assertEqual("standby", self.reader.source)

    def test_observed_later_run_disarms_even_if_old_catalog_returns(self):
        self.primary.snapshots.return_value = {
            "snapshots": [{"ref": asdict(reference(sample("new", "new-build")))}] + self.entries,
            "hasMore": False}
        with self.assertRaises(VersionMismatch):
            self.reader.snapshots(self.ref.tenant, 1, 0)
        self.primary.snapshots.return_value = {"snapshots": self.entries, "hasMore": False}
        self.primary.load.side_effect = psycopg.errors.ConnectionFailure()
        with self.assertRaises(VersionMismatch):
            self.reader.load(self.ref)
        self.assertEqual("disarmed", self.reader.source)
        self.standby.snapshots.assert_not_called()

    def test_incomplete_or_changed_standby_does_not_serve_any_run(self):
        self.primary.load.side_effect = psycopg.errors.ConnectionFailure()
        changed = {"ref": asdict(replace(self.ref, index_sha256="0" * 64))}
        for entries in (self.entries[1:], self.entries[:1] + [changed], self.entries + [changed]):
            self.standby.snapshots.return_value = {"snapshots": entries, "hasMore": False}
            with self.assertRaises(VersionMismatch):
                self.reader.load(self.ref)
        self.standby.snapshots.return_value = {"snapshots": self.entries, "hasMore": False}
        self.standby.signature = (b"runs", b"methods", b"partial")
        with self.assertRaises(VersionMismatch):
            self.reader.load(self.ref)
        self.standby.load.assert_not_called()
        self.assertEqual("primary", self.reader.source)

    def test_missing_pinned_run_never_becomes_an_empty_result(self):
        self.primary.load.return_value = None
        with self.assertRaises(VersionMismatch):
            self.reader.load(self.ref)
        self.standby.snapshots.assert_not_called()
        self.assertEqual("disarmed", self.reader.source)

    def test_concurrent_failure_validates_standby_once(self):
        barrier = Barrier(4, timeout=3)

        def lose_connection(ref):
            barrier.wait()
            raise psycopg.errors.ConnectionFailure()

        self.primary.load.side_effect = lose_connection
        with ThreadPoolExecutor(max_workers=4) as pool:
            self.assertEqual([self.index] * 4, list(pool.map(self.reader.load, [self.ref] * 4)))
        self.standby.snapshots.assert_called_once()
        self.assertEqual(4, self.standby.load.call_count)


class FailoverCommandTests(unittest.TestCase):
    def launch(self, enabled, standby):
        import os
        from apps.web import __main__ as cli

        from . import __main__ as legacy
        self.assertIs(legacy.main, cli.main)
        env = {"JJAMTONG_EVIDENCE_DSN": "primary"}
        if standby:
            env["JJAMTONG_EVIDENCE_STANDBY_DSN"] = standby
        args = ["evidence_web", "--tenant", "org", "--max-concurrent-requests", "8"]
        if enabled:
            args.append("--pinned-standby")
        with patch.dict(os.environ, env, clear=True), patch("sys.argv", args), \
                patch.object(cli, "WorkspaceServer") as server, patch.object(cli, "FailoverReader") as reader, \
                patch("sys.stderr"), patch("sys.stdout"):
            cli.main()
            self.assertEqual(8, server.call_args.kwargs["max_concurrent_requests"])
            return server.call_args.args[0], reader

    def test_explicit_opt_in_wires_both_catalog_and_reads(self):
        workspace, reader = self.launch(False, "backup")
        reader.assert_not_called()
        self.assertEqual("primary", workspace.store.dsn)
        workspace, reader = self.launch(True, "backup")
        self.assertIs(workspace.store, reader.return_value)
        self.assertIs(workspace.catalog, workspace.store)
        primary, standby, tenant = reader.call_args.args
        self.assertEqual(("primary", "backup", "org"), (primary.dsn, standby.dsn, tenant))

    def test_stored_trace_reader_cannot_bypass_replica_selection(self):
        import os
        from apps.web import __main__ as cli

        env = {"JJAMTONG_EVIDENCE_DSN": "primary", "JJAMTONG_EVIDENCE_STANDBY_DSN": "backup",
               "JJAMTONG_EVIDENCE_REPLICA_DSN": "replica"}
        args = ["evidence_web", "--tenant", "org", "--trace-source-id", "events"]
        for flag in ("--pinned-standby", "--streaming-replica"):
            with self.subTest(flag=flag), patch.dict(os.environ, env, clear=True), patch("sys.argv", args + [flag]), \
                    patch("sys.stderr"), patch.object(cli, "WorkspaceServer") as server, self.assertRaises(SystemExit) as error:
                cli.main()
            self.assertEqual(2, error.exception.code)
            server.assert_not_called()

    def test_missing_or_identical_standby_stops_startup(self):
        for dsn in (None, "primary"):
            with self.assertRaises(SystemExit) as result:
                self.launch(True, dsn)
            self.assertEqual(2, result.exception.code)

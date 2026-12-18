"""Run with JJAMTONG_TEST_TENANT_LAB=1. Never change a configured database."""
import os
import unittest

from .test_contracts import sample


@unittest.skipUnless(os.getenv("JJAMTONG_TEST_TENANT_LAB") == "1", "Disposable PostgreSQL lab disabled")
class TenantReaderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from experiments.workspace_checks.lab import Lab
        from psycopg import errors, sql
        from . import tenant_reader
        from .postgres import PREFIX

        cls.errors = errors
        cls.sql = sql
        cls.reader = tenant_reader
        cls.prefix = PREFIX
        cls.tables = ("analysis", "method", "call")
        context = Lab([sample(), sample("other-run", "other-build")]).open()
        cls.lab = context.__enter__()
        cls.addClassCleanup(context.__exit__, None, None, None)
        cls.lab.store.publish("shared.run", sample())

    def setUp(self):
        self.conn = self.lab.connect()
        self.addCleanup(self.conn.close)
        # Nest the admin calls in a transaction to isolate global roles and table policies.
        self.conn.execute("SELECT 1")

    def assert_scope(self, role, tenant, runs):
        with self.conn.transaction(force_rollback=True):
            self.conn.execute(self.sql.SQL("SET LOCAL ROLE {}").format(self.sql.Identifier(role)))
            for name in self.tables:
                table = self.prefix + name
                rows = self.conn.execute("SELECT DISTINCT tenant_id, run_id FROM " + table).fetchall()
                self.assertCountEqual([(tenant, run) for run in runs], rows)
                with self.assertRaises(self.errors.InsufficientPrivilege), self.conn.transaction():
                    self.conn.execute("DELETE FROM " + table + " WHERE false")

    def test_two_tenants_and_permissive_policy_do_not_widen_access(self):
        self.reader.provision_reader(self.conn, self.lab.tenant, "first-reader")
        self.reader.provision_reader(self.conn, "shared.run", "second_reader")
        for name in self.tables:
            self.conn.execute("CREATE POLICY general_read ON " + self.prefix + name +
                              " FOR SELECT TO PUBLIC USING (true)")
        self.assert_scope("first-reader", self.lab.tenant, ["run-a", "other-run"])
        self.assert_scope("second_reader", "shared.run", ["run-a"])
        self.reader.revoke_reader(self.conn, "first-reader")
        self.assert_scope("second_reader", "shared.run", ["run-a"])
        with self.conn.transaction(force_rollback=True):
            self.conn.execute('SET LOCAL ROLE "first-reader"')
            for name in self.tables:
                with self.assertRaises(self.errors.InsufficientPrivilege), self.conn.transaction():
                    self.conn.execute("SELECT 1 FROM " + self.prefix + name)

    def test_existing_role_is_never_reused_or_revoked(self):
        self.conn.execute("CREATE ROLE unrelated NOLOGIN")
        self.conn.execute("GRANT SELECT ON " + self.prefix + "analysis TO unrelated")
        with self.assertRaises(self.errors.DuplicateObject):
            self.reader.provision_reader(self.conn, self.lab.tenant, "unrelated")
        with self.assertRaises(ValueError):
            self.reader.revoke_reader(self.conn, "unrelated")
        self.assertTrue(self.conn.execute("SELECT has_table_privilege('unrelated', %s, 'SELECT')",
                                          (self.prefix + "analysis",)).fetchone()[0])

    def test_partial_provision_rolls_back_role_and_policies(self):
        self.conn.execute("GRANT UPDATE ON " + self.prefix + "call TO PUBLIC")
        with self.assertRaises(ValueError):
            self.reader.provision_reader(self.conn, "example", "new_reader")
        self.assertIsNone(self.conn.execute("SELECT 1 FROM pg_roles WHERE rolname='new_reader'").fetchone())
        for table in self.tables:
            self.assertFalse(self.conn.execute("SELECT relrowsecurity FROM pg_class WHERE oid=%s::regclass",
                                               (self.prefix + table,)).fetchone()[0])

    def test_partial_revocation_fails_and_rolls_back_if_table_grants_changed(self):
        self.reader.provision_reader(self.conn, "shared.run", "reader")
        self.conn.execute("GRANT SELECT ON " + self.prefix + "call TO PUBLIC")
        with self.assertRaises(ValueError):
            self.reader.revoke_reader(self.conn, "reader")
        self.assert_scope("reader", "shared.run", ["run-a"])
        self.conn.execute("REVOKE SELECT ON " + self.prefix + "call FROM PUBLIC")
        self.reader.revoke_reader(self.conn, "reader")
        for table in self.tables:
            self.assertFalse(self.conn.execute("SELECT has_table_privilege('reader', %s, 'SELECT')",
                                               (self.prefix + table,)).fetchone()[0])

    def test_invalid_identity_fails_before_database_changes(self):
        for tenant, role in (("", "reader"), ("team", ""), ("team", "r" * 64), ("team", None)):
            with self.subTest(tenant=tenant, role=role), self.assertRaises(ValueError):
                self.reader.provision_reader(self.conn, tenant, role)

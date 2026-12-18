"""Failure controls for the permission checks on a disposable PostgreSQL lab."""
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock

from psycopg.errors import InsufficientPrivilege, UndefinedTable

from .permissions import READ, _check_catalog, _denied, _require_rows


class PermissionControls(unittest.TestCase):
    def test_only_explicit_privilege_denial_passes(self):
        conn = MagicMock()
        with self.assertRaises(AssertionError):
            _denied(conn, READ)
        conn.execute.side_effect = UndefinedTable()
        with self.assertRaises(UndefinedTable):
            _denied(conn, READ)
        conn.execute.side_effect = InsufficientPrivilege()
        _denied(conn, READ)

    def test_row_policy_must_retain_exact_authorized_rows(self):
        conn = MagicMock()
        own = [("north", "run-1", "a"), ("north", "run-2", "b")]
        other = ("south", "run-1", "a")
        conn.execute.return_value.fetchall.return_value = own[::-1]
        _require_rows(conn, own)
        for rows in ([], [own[0], other], own + [other], own + [own[0]]):
            with self.subTest(rows=rows), self.assertRaises(AssertionError):
                conn.execute.return_value.fetchall.return_value = rows
                _require_rows(conn, own)

    def test_catalog_must_reject_tenant_field_without_returning_records(self):
        own = [("team", "run", "sha")]
        entry = {"ref": dict(tenant="team", run_id="run", index_sha256="sha")}
        catalog = {"snapshots": [entry], "hasMore": False}
        denied = {"error": "INVALID_QUERY"}
        for status, response in [(200, catalog), (500, denied), (400, dict(denied, snapshots=[entry]))]:
            with self.subTest(status=status), self.assertRaises(AssertionError):
                get = Mock(side_effect=[(200, catalog), (status, response)])
                _check_catalog(SimpleNamespace(get=get), "other", own)

    def test_catalog_cannot_include_records_from_another_tenant(self):
        entry = {"ref": dict(tenant="other", run_id="run", index_sha256="sha")}
        get = Mock(return_value=(200, {"snapshots": [entry], "hasMore": False}))
        with self.assertRaises(AssertionError):
            _check_catalog(SimpleNamespace(get=get), "other", [("team", "run", "sha")])

"""Synthetic controls for tenant-scoped evidence reads."""
import unittest
from unittest.mock import MagicMock

from psycopg.errors import InsufficientPrivilege, UndefinedTable

from .probe import check, read


class ReadTests(unittest.TestCase):
    def test_denied_read_rolls_back_and_empty_read_stays_empty(self):
        conn = MagicMock()
        cursor = MagicMock()
        cursor.fetchall.return_value = []
        conn.execute.side_effect = [InsufficientPrivilege(), cursor]
        statement = "SELECT tenant_id FROM sample"
        self.assertIsNone(read(conn, statement))
        conn.transaction.assert_called_once_with(force_rollback=True)
        conn.transaction.return_value.__exit__.assert_called_once()
        self.assertEqual(read(conn, statement), [])
        conn.execute.assert_called_with(statement)
        cursor.fetchall.assert_called_once_with()

    def test_unrelated_failures_propagate(self):
        conn = MagicMock()
        conn.execute.side_effect = UndefinedTable()
        with self.assertRaises(UndefinedTable):
            read(conn, "SELECT * FROM missing")
        conn.execute.side_effect = None
        conn.execute.return_value.fetchall.side_effect = TimeoutError()
        with self.assertRaises(TimeoutError):
            read(conn, "SELECT * FROM sample")


class RowTests(unittest.TestCase):
    def test_denial_and_empty_results_are_distinct_in_both_directions(self):
        check(None, None)
        check([], [])
        for actual, expected in ((None, []), ([], None), (None, [("east",)]), ([("east",)], None)):
            with self.subTest(actual=actual, expected=expected), self.assertRaises(AssertionError):
                check(actual, expected)

    def test_reordering_preserves_counts_but_replacing_rows_does_not(self):
        first = ("east", "shared-run", "graph", 1)
        second = ("east", "shared-run", "graph", 2)
        other = ("west", "shared-run", "graph", 1)
        expected = [first, first, second]
        check([second, first, first], expected)
        for rows in ([first, second], [first, second, second], [other, first, second],
                     expected + [other], []):
            with self.subTest(rows=rows), self.assertRaises(AssertionError):
                check(rows, expected)

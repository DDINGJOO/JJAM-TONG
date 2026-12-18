import unittest
from dataclasses import replace

from jjamtong.tools.evidence_web.workload_evidence import Execution, Link, query_workload_page


class CollectionWindowTest(unittest.TestCase):
    execution = Execution("lab", "qa", "mail", "b", "d", ("kubernetes", "east", "pod"))
    row = Link(execution, "observed", "inventory", 1, 4, 7)

    def page(self, rows, **options):
        return query_workload_page(rows, organization="lab", environment="qa", service="mail",
                                   valid_at=3, known_at=9, grant_revision="g", limit=1,
                                   **options)

    def test_late_collection_and_validity(self):
        old = replace(self.row, collected_at=6)
        rows = [old, replace(self.row, valid_until=3), replace(self.row, collected_at=10),
                replace(self.row, collected_at=9)]
        result = self.page(rows, collected_since=6)
        self.assertEqual(result, dict(status="match", reason=None, evidence=rows[-1:], cursor=None))
        self.assertEqual(self.page(rows)["evidence"], [old])
        self.assertEqual(self.page(rows, collected_since=9)["reason"], "no_link")
        for invalid in (True, "6", 10):
            with self.assertRaises(ValueError):
                self.page([], collected_since=invalid)

    def test_grants_and_missing_time(self):
        hidden = replace(self.execution, build="other")
        for tick in (None, False):
            gap = replace(self.row, collected_at=tick)
            rows = [gap, self.row]
            result = self.page(rows, collected_since=6, execution_grants=[self.execution])
            self.assertEqual(result["reason"], "incomplete_link")
            self.assertEqual(result["evidence"], [self.row])
            rows[0] = replace(gap, execution=hidden)
            self.assertEqual(self.page(rows, collected_since=6,
                                       execution_grants=[self.execution])["status"], "match")
            self.assertEqual(self.page(rows, collected_since=6, execution_grants=[])["status"],
                             "restricted")

    def test_cursor_binds_window_even_with_identical_rows(self):
        rows = [self.row, replace(self.row, collected_at=8, kind="declared")]
        cursor = self.page(rows, collected_since=6)["cursor"]
        self.assertEqual(self.page(rows, collected_since=6, cursor=cursor)["evidence"], rows[1:])
        for changed in (5, None):
            with self.assertRaises(ValueError):
                self.page(rows, collected_since=changed, cursor=cursor)

import unittest
from dataclasses import replace

from jjamtong.tools.evidence_web.workload_evidence import Execution, Link, query_workload_page


class SourcePageTest(unittest.TestCase):
    execution = Execution("lab", "west", "queue", "b", "green", ("vm", "zone", "vm", "2"))
    first = Link(execution, "observed", "watch", 1, 7, 2)
    second = replace(first, collected_at=3)

    def page(self, rows, **options):
        return query_workload_page(iter(rows), organization="lab", environment="west",
                                   service="queue", valid_at=4, known_at=5,
                                   grant_revision="g", limit=1, **options)

    def test_filter_before_limit_and_bind_even_unchanged_snapshot(self):
        rows = [self.first, self.second]
        other = replace(self.first, source="Watch")
        self.assertEqual(self.page([other] + rows, source="watch")["evidence"], rows[:1])
        page = self.page(rows, source="watch")
        self.assertEqual(page["reason"], "query_limit")
        cursor = page["cursor"]
        self.assertEqual(self.page(rows, source="watch", cursor=cursor),
                         dict(status="match", reason=None, evidence=rows[1:], cursor=None))
        for options in ({}, {"source": "Watch"}):
            with self.assertRaises(ValueError):
                self.page(rows, cursor=cursor, **options)

    def test_missing_source_only_for_visible_links(self):
        gap = replace(self.first, source=" ")
        rows = [self.first, replace(gap, collected_at=6), replace(gap, valid_until=4)]
        self.assertEqual(self.page(rows, source="watch")["status"], "match")
        self.assertEqual(self.page(rows, source="other")["status"], "unknown")
        self.assertEqual(self.page(rows + [gap], source="watch"),
                         dict(status="partial", reason="incomplete_link",
                              evidence=[self.first], cursor=None))
        for invalid in (None, " ", 2):
            with self.assertRaises(ValueError):
                self.page(rows, source=invalid)

    def test_recheck_execution_grants(self):
        rows = [self.first, self.second]
        cursor = self.page(rows, source="watch", execution_grants=[self.execution])["cursor"]
        revoked = dict(source="watch", execution_grants=[])
        self.assertEqual(self.page(rows, **revoked)["status"], "restricted")
        with self.assertRaises(ValueError):
            self.page(rows, cursor=cursor, **revoked)

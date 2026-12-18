"""#11 · Keep broken attempt records separate from confirmed observation gaps."""
from contextlib import closing
import sqlite3
import unittest

from .restart_history import summarize


def replay(rows, expected, observed):
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE attempts(at INTEGER, checked INTEGER, error TEXT)")
        db.executemany("INSERT INTO attempts VALUES (?, ?, ?)", rows)
        return summarize(db, expected, observed)


class RestartHistoryFaultTests(unittest.TestCase):
    def test_bad_failure_evidence_does_not_erase_other_gaps_or_recovery(self):
        failure = (17, 4, "missing_page:2")
        for case, records in (
                ("missing", []),
                ("duplicate", [failure, failure]),
                ("conflicting errors", [failure, (17, 4, "source_unavailable:1")]),
                ("conflicting outcomes", [(17, 17, None), failure]),
                ("unobserved success", [(17, 17, None)]),
                ("future success", [(17, 29, "missing_page:2")]),
                ("empty reason", [(17, 4, "")])):
            with self.subTest(case=case):
                rows = [(29, 29, None), (8, 4, "missing_page:1"), (4, 4, None),
                        (38, 29, "source_unavailable:0")] + records
                self.assertEqual(replay(rows, [4, 8, 17, 29, 38], [4, 29]), {
                    "last_success": 29,
                    "gaps": [(8, 4, "missing_page:1"), (38, 29, "source_unavailable:0")],
                    "invalid": [17],
                })

    def test_no_success_before_first_observation(self):
        rows = [(21, 21, None), (3, None, "missing_page:1")]
        self.assertEqual(replay(rows, [3, 9, 21], []), {
            "last_success": None,
            "gaps": [(3, None, "missing_page:1")],
            "invalid": [9, 21],
        })

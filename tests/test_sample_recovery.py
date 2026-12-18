"""Synthetic follow-up plans for a single authorized build and log."""
import unittest

from jjamtong.tools.evidence_web.flow_collect import request_sample_gaps, sample_recovery


class SampleRecoveryTest(unittest.TestCase):
    def setUp(self):
        scope = dict(organization="lab", environment="dev", service="loom", buildSha256="c"*64)
        self.grants = {("c"*64, "d"*64)}
        self.query = {"from": 1, "until": 29, "width": 5, "buildSha256": "c"*64,
                      "logSha256": "d"*64}
        record = dict(scope, logSha256="d"*64, status="matched", matchedSpans=2,
                      conflictingSpans=0, mismatchedSpans=0, rejectedBatches=0,
                      coverage=[{"from": 1, "until": 22}],
                      traces=[dict(traceSha256=ref*64, spanCount=1, startUnixNano=t, endUnixNano=t)
                              for ref, t in [("1", 11), ("2", 23)]])
        self.result = request_sample_gaps(record, dict(self.query, **scope),
                                          grants={tuple(scope.values())})

    def plan(self, **updates):
        return sample_recovery(dict(self.result, **updates), self.query, grants=self.grants)

    def test_merge_only_adjacent_actions_including_partial_with_sample(self):
        plan = self.plan()
        self.assertEqual(plan["status"], "partial")
        self.assertEqual(plan["recollect"], [dict(fromUnixNano="1", untilUnixNano="11"),
                                             dict(fromUnixNano="16", untilUnixNano="21")])
        self.assertEqual(plan["verifyCoverage"], [dict(fromUnixNano="21", untilUnixNano="29")])

    def test_complete_and_excluded(self):
        windows = [dict(w, coverage="covered", requests=1) for w in self.result["windows"]]
        plan = self.plan(windows=windows, status="sampled")
        self.assertEqual((plan["status"], plan["recollect"], plan["verifyCoverage"]),
                         ("sampled", [], []))
        self.assertEqual(self.plan(windows=windows, excluded=1)["status"], "partial")

    def test_missing_overlap_and_conflict(self):
        rows = self.result["windows"]
        for windows in (rows[:-1], [rows[0], dict(rows[1], fromUnixNano="5"), *rows[2:]],
                        [dict(rows[0], requests=False), *rows[1:]]):
            self.assertEqual(self.plan(windows=windows)["status"], "unknown")
        self.assertEqual(self.plan(status="sampled")["status"], "unknown")
        self.assertEqual(sample_recovery(None, None)["status"], "unknown")

    def test_scope_and_access(self):
        for key in ("buildSha256", "logSha256"):
            self.assertEqual(self.plan(**{key: "e"*64})["status"], "mismatch")
        self.assertEqual(sample_recovery(self.result, self.query), {"status": "restricted"})
        self.assertEqual(self.plan(status="restricted"), {"status": "restricted"})


if __name__ == "__main__":
    unittest.main()

"""#7 Match analysis runs to their exact commits even when builds share a name."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import lookup_observations


class ObservationRunCommitsTest(unittest.TestCase):
    scope = dict(org="mill", environment="dev", service="grain", repository="silo",
                 commit="revA", build="daily", module="stock", method="Bin.count()")
    trace = dict(scope, run="east", source="probe", target_at="1", collected_at="3",
                 index_digest="i", analyzer_version="1", schema_version="2", config="base")
    first = dict(trace, source="index")
    second = dict(first, run="west", commit="revB")
    pairs = frozenset({("east", "revA"), ("west", "revB")})

    def lookup(self, rows, **filters):
        filters.setdefault("analysis_run_commits", self.pairs)
        return lookup_observations([self.trace], rows, organization="mill", **filters)[0]

    def test_crossed_commits_and_build_intersection(self):
        crossed = [dict(self.first, commit="revB"), dict(self.second, commit="revA")]
        rows = [self.first, self.second, *crossed]
        default, = lookup_observations([self.trace], rows, organization="mill")
        self.assertEqual(len(default["checks"]), 4)
        result = self.lookup(rows)
        self.assertEqual(result["status"], "candidate")
        self.assertEqual([check["analysis"] for check in result["checks"]], rows[:2])
        self.assertEqual(self.lookup(crossed)["status"], "no-snapshot")
        result = self.lookup(rows, analysis_run_commits=set(self.pairs),
                             analysis_run_builds={("west", "daily")})
        self.assertEqual(result["status"], "mismatch")
        self.assertEqual([check["differences"] for check in result["checks"]], [["commit", "run"]])

    def test_grants_and_missing_time(self):
        self.assertEqual(self.lookup(None, run_grants=set()), {"status": "restricted"})
        grants = {tuple(self.scope.values()) + ("east",)}
        self.assertEqual(self.lookup([self.second], run_grants=grants)["status"], "no-snapshot")
        result = self.lookup([self.first], run_grants=grants, known_at=5)
        self.assertEqual((result["status"], result["reason"]), ("unknown", "missing-analysis-time"))

    def test_missing_fields_and_invalid_pairs(self):
        rows = [dict(self.first, commit=[]), dict(self.first, run=None)]
        for key in ("run", "commit"):
            rows.append({k: v for k, v in self.first.items() if k != key})
        self.assertEqual(self.lookup(rows)["status"], "no-snapshot")
        valid = ("east", "revA")
        for pairs in (None, set(), [valid], {valid, ("west",)}, {valid, ("west", " ")},
                      {valid, (1, "revB")}, {("east", "reva")}):
            with self.subTest(pairs=pairs):
                result = self.lookup([self.first], analysis_run_commits=pairs)
                self.assertEqual(result["status"], "no-snapshot")
                self.assertEqual(result["checks"], [])

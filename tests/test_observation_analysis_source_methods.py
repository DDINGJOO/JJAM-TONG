"""#7 Select analysis methods by source within a single module and run."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import lookup_observations


class AnalysisSourceMethodsTest(unittest.TestCase):
    scope = dict(org="delta", environment="qa", service="maps", repository="atlas",
                 commit="v", build="b", module="geo", method="Map.find(int)")
    trace = dict(scope, run="r", source="probe", target_at="1", collected_at="2",
                 index_digest="x", analyzer_version="1", schema_version="1", config="base")
    first = dict(trace, source="scan")
    second = dict(first, source="cache", method="Map.find(String)")
    pairs = frozenset({("scan", "Map.find(int)"), ("cache", "Map.find(String)")})

    def lookup(self, rows, **filters):
        filters.setdefault("analysis_source_methods", self.pairs)
        return lookup_observations([self.trace], rows, organization="delta", **filters)[0]

    def test_exact_overloads_and_intersection(self):
        crossed = [dict(self.first, source="cache"), dict(self.second, source="scan")]
        rows = [self.first, *crossed, self.second]
        default, = lookup_observations([self.trace], rows, organization="delta")
        self.assertEqual(len(default["checks"]), 4)
        result = self.lookup(iter(rows))
        self.assertEqual(result["status"], "candidate")
        self.assertEqual([c["analysis"] for c in result["checks"]], [self.first, self.second])
        self.assertEqual(self.lookup(crossed)["status"], "no-snapshot")
        result = self.lookup(rows, analysis_source_methods=set(self.pairs),
                             analysis_source_modules={("cache", "geo")})
        self.assertEqual(result["status"], "mismatch")
        self.assertEqual([c["differences"] for c in result["checks"]], [["method"]])

    def test_grants_and_time(self):
        self.assertEqual(self.lookup(None, run_grants=set()), {"status": "restricted"})
        grants = {tuple(self.scope.values()) + ("r",)}
        self.assertEqual(self.lookup([self.second], run_grants=grants)["status"], "no-snapshot")
        result = self.lookup([self.first], run_grants=grants, known_at=5)
        self.assertEqual((result["status"], result["reason"]), ("unknown", "missing-analysis-time"))

    def test_missing_fields_and_invalid_pairs(self):
        rows = [dict(self.first, source=[]), dict(self.first, method=[])]
        for key in ("source", "method"):
            rows.append({k: v for k, v in self.first.items() if k != key})
        self.assertEqual(self.lookup(rows)["status"], "no-snapshot")
        valid = ("scan", "Map.find(int)")
        for pairs in (None, set(), [valid], {valid, ("cache",)}, {valid, (" ", "m")},
                      {valid, ("cache", " ")}, {valid, ("cache", 1)}, {("scan", "Map.Find(int)")}):
            with self.subTest(pairs=pairs):
                result = self.lookup([self.first], analysis_source_methods=pairs)
                self.assertEqual(result["status"], "no-snapshot")
                self.assertEqual(result["checks"], [])

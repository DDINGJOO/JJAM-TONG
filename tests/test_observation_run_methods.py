"""#7 Match each analysis run to the requested method signature."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import lookup_observations


class ObservationRunMethodsTest(unittest.TestCase):
    scope = dict(org="lab", environment="qa", service="atlas", repository="maps",
                 commit="rev", build="b", module="geo", method="Grid.find(int)")
    trace = dict(scope, run="one", source="probe", target_at="1", collected_at="2",
                 index_digest="idx", analyzer_version="v", schema_version="s", config="base")
    first = dict(trace, source="index")
    second = dict(first, run="two", method="Grid.find(String)")
    pairs = frozenset({("one", "Grid.find(int)"), ("two", "Grid.find(String)")})

    def lookup(self, rows, **filters):
        filters.setdefault("analysis_run_methods", self.pairs)
        return lookup_observations([self.trace], rows, organization="lab", **filters)[0]

    def test_overloads_stay_paired_with_runs_and_intersect_other_filters(self):
        crossed = [dict(self.first, run="two"), dict(self.second, run="one")]
        rows = [self.first, self.second, *crossed]
        default, = lookup_observations([self.trace], rows, organization="lab")
        self.assertEqual(len(default["checks"]), 4)
        result = self.lookup(rows)
        self.assertEqual(result["status"], "candidate")
        self.assertEqual([c["analysis"] for c in result["checks"]], rows[:2])
        self.assertEqual(self.lookup(crossed)["status"], "no-snapshot")
        result = self.lookup(rows, analysis_run_methods=set(self.pairs),
                             analysis_run_modules={("two", "geo")})
        self.assertEqual(result["status"], "mismatch")
        self.assertEqual([c["analysis"] for c in result["checks"]], [self.second])

    def test_grants_and_missing_time(self):
        self.assertEqual(self.lookup(None, run_grants=set()), {"status": "restricted"})
        grants = {tuple(self.scope.values()) + ("one",)}
        self.assertEqual(self.lookup([self.second], run_grants=grants)["status"], "no-snapshot")
        result = self.lookup([self.first], run_grants=grants, known_at=3)
        self.assertEqual((result["status"], result["reason"]), ("unknown", "missing-analysis-time"))

    def test_missing_fields_and_invalid_pairs_select_nothing(self):
        rows = [dict(self.first, run=[]), dict(self.first, method=[])]
        for key in ("run", "method"):
            rows.append({k: v for k, v in self.first.items() if k != key})
        self.assertEqual(self.lookup(rows)["status"], "no-snapshot")
        valid = ("one", "Grid.find(int)")
        for pairs in (None, set(), [valid], {valid, ("two",)}, {valid, ("two", " ")},
                      {valid, (1, "other")}, {("one", "Grid.Find(int)")}):
            with self.subTest(pairs=pairs):
                result = self.lookup([self.first], analysis_run_methods=pairs)
                self.assertEqual(result["status"], "no-snapshot")
                self.assertEqual(result["checks"], [])

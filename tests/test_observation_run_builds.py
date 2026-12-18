"""#7 Filter analysis history by exact run and build pairs."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import lookup_observations


class ObservationRunBuildsTest(unittest.TestCase):
    scope = dict(org="lab", environment="dev", service="print", repository="ink",
                 commit="c", build="blue", module="pages", method="Page.render()")
    trace = dict(scope, run="one", source="probe", target_at="t", collected_at="u",
                 index_digest="i", analyzer_version="1", schema_version="2", config="v")
    first = dict(trace, source="archive")
    second = dict(first, run="two", build="red", source="live")
    pairs = frozenset({("one", "blue"), ("two", "red")})

    def lookup(self, rows, **filters):
        filters.setdefault("analysis_run_builds", self.pairs)
        return lookup_observations([self.trace], rows, organization="lab", **filters)[0]

    def test_crossed_builds_and_intersection_with_run_sources(self):
        crossed = [dict(self.first, build="red"), dict(self.second, build="blue")]
        rows = [self.first, self.second, *crossed]
        self.assertEqual(len(lookup_observations([self.trace], rows, organization="lab")[0]["checks"]), 4)
        result = self.lookup(rows)
        self.assertEqual(result["status"], "candidate")
        self.assertEqual([check["analysis"] for check in result["checks"]], rows[:2])
        self.assertEqual(self.lookup(crossed)["status"], "no-snapshot")
        result = self.lookup(rows, analysis_run_builds=set(self.pairs),
                             analysis_run_sources={("two", "live")})
        self.assertEqual(result["status"], "mismatch")
        self.assertEqual([check["differences"] for check in result["checks"]], [["build", "run"]])

    def test_grants_and_missing_time(self):
        self.assertEqual(self.lookup(None, run_grants=set()), {"status": "restricted"})
        grants = {tuple(self.scope.values()) + ("one",)}
        self.assertEqual(self.lookup([self.second], run_grants=grants)["status"], "no-snapshot")
        result = self.lookup([self.first], known_at=4, run_grants=grants)
        self.assertEqual((result["status"], result["reason"]), ("unknown", "missing-analysis-time"))

    def test_missing_fields_and_invalid_pairs(self):
        rows = [dict(self.first, build=[]), dict(self.first, run=None)]
        for field in ("run", "build"):
            rows.append({k: v for k, v in self.first.items() if k != field})
        self.assertEqual(self.lookup(rows)["status"], "no-snapshot")
        valid = ("one", "blue")
        for pairs in (None, set(), [valid], {valid, ("two",)}, {valid, (" ", "red")},
                      {valid, ("two", 1)}, {("one", "Blue")}):
            with self.subTest(pairs=pairs):
                result = self.lookup([self.first], analysis_run_builds=pairs)
                self.assertEqual(result["status"], "no-snapshot")
                self.assertEqual(result["checks"], [])

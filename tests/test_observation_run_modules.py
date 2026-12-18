"""#7 Select analyses by run and module within a shared build."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import lookup_observations


class ObservationRunModulesTest(unittest.TestCase):
    scope = dict(org="bay", environment="dev", service="maps", repository="atlas",
                 commit="c", build="map-8", module="tiles", method="Map.draw()")
    trace = dict(scope, run="a", source="probe", target_at="t", collected_at="u",
                 index_digest="i", analyzer_version="1", schema_version="2", config="v")
    first = dict(trace, source="static")
    second = dict(first, run="b", module="roads")
    pairs = frozenset({("a", "tiles"), ("b", "roads")})

    def lookup(self, rows, **filters):
        filters.setdefault("analysis_run_modules", self.pairs)
        return lookup_observations([self.trace], rows, organization="bay", **filters)[0]

    def test_crossed_modules_and_build_intersection(self):
        crossed = [dict(self.first, module="roads"), dict(self.second, module="tiles")]
        rows = [self.first, *crossed, self.second]
        default, = lookup_observations([self.trace], rows, organization="bay")
        self.assertEqual(len(default["checks"]), 4)
        result = self.lookup(iter(rows))
        self.assertEqual(result["status"], "candidate")
        self.assertEqual([c["analysis"] for c in result["checks"]], [self.first, self.second])
        self.assertEqual(self.lookup(crossed)["status"], "no-snapshot")
        result = self.lookup(rows, analysis_run_modules=set(self.pairs),
                             analysis_run_builds={("b", "map-8")})
        self.assertEqual(result["status"], "mismatch")
        self.assertEqual([c["differences"] for c in result["checks"]], [["module", "run"]])

    def test_grants_and_missing_time(self):
        self.assertEqual(self.lookup(None, run_grants=set()), {"status": "restricted"})
        grants = {tuple(self.scope.values()) + ("a",)}
        self.assertEqual(self.lookup([self.second], run_grants=grants)["status"], "no-snapshot")
        result = self.lookup([self.first], run_grants=grants, known_at=2)
        self.assertEqual((result["status"], result["reason"]), ("unknown", "missing-analysis-time"))

    def test_missing_fields_and_invalid_pairs(self):
        rows = [dict(self.first, module=[]), dict(self.first, run=None)]
        for field in ("run", "module"):
            rows.append({k: v for k, v in self.first.items() if k != field})
        self.assertEqual(self.lookup(rows)["status"], "no-snapshot")
        valid = ("a", "tiles")
        for pairs in (None, set(), [valid], {valid, ("b",)}, {valid, (" ", "roads")},
                      {valid, ("b", 1)}, {("a", "Tiles")}):
            with self.subTest(pairs=pairs):
                result = self.lookup([self.first], analysis_run_modules=pairs)
                self.assertEqual(result["status"], "no-snapshot")
                self.assertEqual(result["checks"], [])

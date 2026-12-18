"""#7 Match analyzer versions to individual analysis runs."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import lookup_observations


class ObservationRunAnalyzersTest(unittest.TestCase):
    scope = dict(org="harbor", environment="qa", service="tide", repository="charts",
                 commit="c", build="b", module="water", method="Gauge.read()")
    trace = dict(scope, run="east", analyzer_version="v1", source="probe", target_at="t",
                 collected_at="u", index_digest="i", config="full", schema_version="3")
    east = dict(trace, source="index")
    west = dict(east, run="west", analyzer_version="v2")
    pairs = frozenset({("east", "v1"), ("west", "v2")})

    def lookup(self, rows, **filters):
        filters.setdefault("analysis_run_analyzers", self.pairs)
        return lookup_observations([self.trace], rows, organization="harbor", **filters)[0]

    def test_pairs_filter_analyses_before_conflict_detection(self):
        swapped = [dict(self.east, analyzer_version="v2"), dict(self.west, analyzer_version="v1")]
        rows = [*swapped, self.east, self.west]
        default, = lookup_observations([self.trace], rows, organization="harbor")
        self.assertEqual(default["status"], "conflict")
        result = self.lookup(iter(rows))
        self.assertEqual(result["status"], "candidate")
        self.assertEqual([c["analysis"] for c in result["checks"]], [self.east, self.west])
        self.assertEqual(self.lookup(swapped)["status"], "no-snapshot")
        result = self.lookup(rows, analysis_run_analyzers=set(self.pairs),
                             analysis_run_configs={("west", "full")})
        self.assertEqual(result["status"], "mismatch")
        self.assertEqual([c["analysis"] for c in result["checks"]], [self.west])
        result = self.lookup(rows, analyzer_version="v1")
        self.assertEqual([c["analysis"] for c in result["checks"]], [self.east])

    def test_grants_and_missing_time(self):
        self.assertEqual(self.lookup(None, run_grants=set()), {"status": "restricted"})
        grants = {tuple(self.scope.values()) + ("east",)}
        self.assertEqual(self.lookup([self.west], run_grants=grants)["status"], "no-snapshot")
        result = self.lookup([self.east], run_grants=grants, known_at=2)
        self.assertEqual((result["status"], result["reason"]), ("unknown", "missing-analysis-time"))

    def test_missing_fields_and_invalid_pairs(self):
        rows = [dict(self.east, analyzer_version=[]), dict(self.east, run=None)]
        for field in ("run", "analyzer_version"):
            rows.append({k: v for k, v in self.east.items() if k != field})
        self.assertEqual(self.lookup(rows)["status"], "no-snapshot")
        valid = ("east", "v1")
        for pairs in (None, set(), [valid], {valid, ("west",)}, {valid, ("west", " ")},
                      {valid, (1, "v2")}, {("east", "V1")}):
            with self.subTest(pairs=pairs):
                result = self.lookup([self.east], analysis_run_analyzers=pairs)
                self.assertEqual(result["status"], "no-snapshot")
                self.assertEqual(result["checks"], [])

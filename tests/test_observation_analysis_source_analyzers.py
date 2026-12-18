"""#7 Distinguish analyzer versions by analysis source for one build."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import lookup_observations


class AnalysisSourceAnalyzersTest(unittest.TestCase):
    scope = dict(org="atlas", environment="qa", service="mapper", repository="terrain",
                 commit="c", build="b", module="geo/grid", method="Tile.draw()")
    trace = dict(scope, run="r", source="probe", target_at="1", collected_at="2",
                 index_digest="i", analyzer_version="v1", schema_version="2", config="full")
    first = dict(trace, source="local")
    second = dict(first, source="mirror", analyzer_version="v2")
    pairs = frozenset({("local", "v1"), ("mirror", "v2")})

    def lookup(self, rows, **filters):
        filters.setdefault("analysis_source_analyzers", self.pairs)
        return lookup_observations([self.trace], rows, organization="atlas", **filters)[0]

    def test_exact_pairs_before_conflict_detection(self):
        crossed = [dict(self.first, source="mirror"), dict(self.second, source="local")]
        rows = [self.first, *crossed, self.second]
        default, = lookup_observations([self.trace], rows, organization="atlas")
        self.assertEqual(len(default["checks"]), 4)
        result = self.lookup(iter(rows))
        self.assertEqual(result["status"], "conflict")
        self.assertEqual([c["analysis"] for c in result["checks"]], [self.first, self.second])
        self.assertEqual(self.lookup(crossed)["status"], "no-snapshot")
        selected = self.lookup(rows, analysis_run_analyzers={("r", "v1")})
        self.assertEqual(selected["candidates"], [self.first])
        other = self.lookup(rows, analysis_source_analyzers=set(self.pairs), analysis_source="mirror")
        self.assertEqual(other["status"], "mismatch")
        self.assertEqual([c["differences"] for c in other["checks"]], [["analyzer_version"]])

    def test_grants_and_missing_analysis_time(self):
        self.assertEqual(self.lookup(None, run_grants=set()), {"status": "restricted"})
        grants = {tuple(self.scope.values()) + ("r",)}
        denied = dict(self.first, run="private")
        self.assertEqual(self.lookup([denied], run_grants=grants)["status"], "no-snapshot")
        result = self.lookup([self.first], run_grants=grants, known_at=5)
        self.assertEqual((result["status"], result["reason"]), ("unknown", "missing-analysis-time"))

    def test_missing_fields_and_invalid_filters_select_nothing(self):
        rows = [dict(self.first, source=[]), dict(self.first, analyzer_version=[])]
        for key in ("source", "analyzer_version"):
            rows.append({k: v for k, v in self.first.items() if k != key})
        empty = self.lookup([])
        self.assertEqual(empty["status"], "no-snapshot")
        self.assertEqual(self.lookup(rows), empty)
        valid = ("local", "v1")
        for pairs in (None, set(), [valid], {valid, ("mirror",)}, {valid, (" ", "v2")},
                      {valid, ("mirror", " ")}, {valid, ("mirror", 2)}, {("local", "V1")}):
            with self.subTest(pairs=pairs):
                self.assertEqual(self.lookup([self.first], analysis_source_analyzers=pairs), empty)

"""#7 Select configurations by analysis source within one run."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import lookup_observations


class AnalysisSourceConfigsTest(unittest.TestCase):
    scope = dict(org="loom", environment="dev", service="dye", repository="workshop",
                 commit="c", build="b", module="core/color", method="Mix.apply()")
    trace = dict(scope, run="r", source="probe", target_at="1", collected_at="2",
                 index_digest="i", analyzer_version="1", schema_version="2", config="full")
    first = dict(trace, source="indexer")
    second = dict(first, source="cache", config="fast")
    pairs = frozenset({("indexer", "full"), ("cache", "fast")})

    def lookup(self, rows, **filters):
        filters.setdefault("analysis_source_configs", self.pairs)
        return lookup_observations([self.trace], rows, organization="loom", **filters)[0]

    def test_exact_pairs_intersect_before_conflict_detection(self):
        crossed = [dict(self.first, source="cache"), dict(self.second, source="indexer")]
        rows = [self.first, *crossed, self.second]
        default, = lookup_observations([self.trace], rows, organization="loom")
        self.assertEqual(len(default["checks"]), 4)
        result = self.lookup(iter(rows))
        self.assertEqual(result["status"], "conflict")
        self.assertEqual([c["analysis"] for c in result["checks"]], [self.first, self.second])
        self.assertEqual(self.lookup(crossed)["status"], "no-snapshot")
        selected = self.lookup(rows, analysis_run_configs={("r", "full")})
        self.assertEqual(selected["status"], "candidate")
        self.assertEqual(selected["candidates"], [self.first])
        other = self.lookup(rows, analysis_source_configs=set(self.pairs), analysis_source="cache")
        self.assertEqual(other["status"], "mismatch")
        self.assertEqual([c["differences"] for c in other["checks"]], [["config"]])

    def test_grants_and_analysis_time(self):
        self.assertEqual(self.lookup(None, run_grants=set()), {"status": "restricted"})
        grants = {tuple(self.scope.values()) + ("r",)}
        denied = dict(self.first, run="private")
        self.assertEqual(self.lookup([denied], run_grants=grants)["status"], "no-snapshot")
        result = self.lookup([self.first], run_grants=grants, known_at=5)
        self.assertEqual((result["status"], result["reason"]), ("unknown", "missing-analysis-time"))
        rows = [dict(self.first, known_at=4), dict(self.first, source="cache")]
        self.assertEqual(self.lookup(rows, run_grants=grants, known_at=5)["status"], "candidate")

    def test_missing_fields_and_invalid_filters_select_nothing(self):
        rows = [dict(self.first, source=[]), dict(self.first, config=[])]
        for key in ("source", "config"):
            rows.append({k: v for k, v in self.first.items() if k != key})
        empty = self.lookup([])
        self.assertEqual(empty["status"], "no-snapshot")
        self.assertEqual(self.lookup(rows), empty)
        valid = ("indexer", "full")
        for pairs in (None, set(), [valid], {valid, ("cache",)}, {valid, (" ", "fast")},
                      {valid, ("cache", " ")}, {valid, ("cache", 1)}, {("indexer", "Full")}):
            with self.subTest(pairs=pairs):
                self.assertEqual(self.lookup([self.first], analysis_source_configs=pairs), empty)

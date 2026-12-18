"""#7 Keep schema versions paired with their analysis sources within one build."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import lookup_observations


class AnalysisSourceSchemasTest(unittest.TestCase):
    scope = dict(org="delta", environment="qa", service="reader", repository="archive",
                 commit="c", build="b", module="io/text", method="Page.read()")
    trace = dict(scope, run="r", source="probe", target_at="1", collected_at="2",
                 index_digest="i", analyzer_version="3", schema_version="v1", config="full")
    first = dict(trace, source="cache")
    second = dict(first, source="export", schema_version="v2")
    pairs = frozenset({("cache", "v1"), ("export", "v2")})

    def lookup(self, rows, **filters):
        filters.setdefault("analysis_source_schemas", self.pairs)
        return lookup_observations([self.trace], rows, organization="delta", **filters)[0]

    def test_pairs_intersect_with_run_and_source_before_conflict_detection(self):
        crossed = [dict(self.first, source="export"), dict(self.second, source="cache")]
        rows = [self.first, *crossed, self.second]
        default, = lookup_observations([self.trace], rows, organization="delta")
        self.assertEqual(len(default["checks"]), 4)
        result = self.lookup(iter(rows))
        self.assertEqual(result["status"], "conflict")
        self.assertEqual([c["analysis"] for c in result["checks"]], [self.first, self.second])
        self.assertEqual(self.lookup(crossed)["status"], "no-snapshot")
        selected = self.lookup(rows, analysis_run_schemas={("r", "v1")})
        self.assertEqual(selected["status"], "candidate")
        self.assertEqual(selected["candidates"], [self.first])
        other = self.lookup(rows, analysis_source_schemas=set(self.pairs), analysis_source="export")
        self.assertEqual(other["status"], "mismatch")
        self.assertEqual([c["differences"] for c in other["checks"]], [["schema_version"]])

    def test_grants_and_visibility(self):
        self.assertEqual(self.lookup(None, run_grants=set()), {"status": "restricted"})
        grants = {tuple(self.scope.values()) + ("r",)}
        denied = dict(self.first, run="private")
        self.assertEqual(self.lookup([denied], run_grants=grants)["status"], "no-snapshot")
        result = self.lookup([self.first], run_grants=grants, known_at=5)
        self.assertEqual((result["status"], result["reason"]), ("unknown", "missing-analysis-time"))
        rows = [dict(self.first, known_at=5), dict(self.first, schema_version="v2")]
        self.assertEqual(self.lookup(rows, run_grants=grants, known_at=5)["status"], "candidate")

    def test_missing_fields_and_malformed_filters_select_nothing(self):
        rows = [dict(self.first, source=[]), dict(self.first, schema_version=[])]
        for key in ("source", "schema_version"):
            rows.append({k: v for k, v in self.first.items() if k != key})
        empty = self.lookup([])
        self.assertEqual(empty["status"], "no-snapshot")
        self.assertEqual(self.lookup(rows), empty)
        valid = ("cache", "v1")
        for pairs in (None, set(), [valid], {valid, ("export",)}, {valid, (" ", "v2")},
                      {valid, ("export", " ")}, {valid, ("export", 2)}, {("cache", "V1")}):
            with self.subTest(pairs=pairs):
                self.assertEqual(self.lookup([self.first], analysis_source_schemas=pairs), empty)

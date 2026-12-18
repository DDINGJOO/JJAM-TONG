"""#7 Select analysis modules by source within a single build and run."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import lookup_observations


class AnalysisSourceModulesTest(unittest.TestCase):
    scope = dict(org="ridge", environment="qa", service="index", repository="books",
                 commit="v", build="b", module="lib/text", method="Index.read()")
    trace = dict(scope, run="r", source="probe", target_at="1", collected_at="2",
                 index_digest="x", analyzer_version="1", schema_version="1", config="base")
    first = dict(trace, source="scanner")
    second = dict(first, source="archive", module="images")
    pairs = frozenset({("scanner", "lib/text"), ("archive", "images")})

    def lookup(self, rows, **filters):
        filters.setdefault("analysis_source_modules", self.pairs)
        return lookup_observations([self.trace], rows, organization="ridge", **filters)[0]

    def test_crossed_modules_and_build_intersection(self):
        crossed = [dict(self.first, source="archive"), dict(self.second, source="scanner")]
        rows = [self.first, *crossed, self.second]
        default, = lookup_observations([self.trace], rows, organization="ridge")
        self.assertEqual(len(default["checks"]), 4)
        result = self.lookup(iter(rows))
        self.assertEqual(result["status"], "candidate")
        self.assertEqual([c["analysis"] for c in result["checks"]], [self.first, self.second])
        self.assertEqual(self.lookup(crossed)["status"], "no-snapshot")
        result = self.lookup(rows, analysis_source_modules=set(self.pairs),
                             analysis_source_builds={("archive", "b")})
        self.assertEqual(result["status"], "mismatch")
        self.assertEqual([c["differences"] for c in result["checks"]], [["module"]])

    def test_grants_and_missing_time(self):
        self.assertEqual(self.lookup(None, run_grants=set()), {"status": "restricted"})
        grants = {tuple(self.scope.values()) + ("r",)}
        self.assertEqual(self.lookup([self.second], run_grants=grants)["status"], "no-snapshot")
        result = self.lookup([self.first], run_grants=grants, known_at=5)
        self.assertEqual((result["status"], result["reason"]), ("unknown", "missing-analysis-time"))

    def test_missing_fields_and_invalid_pairs(self):
        rows = [dict(self.first, source=[]), dict(self.first, module=[])]
        for key in ("source", "module"):
            rows.append({k: v for k, v in self.first.items() if k != key})
        self.assertEqual(self.lookup(rows)["status"], "no-snapshot")
        valid = ("scanner", "lib/text")
        for pairs in (None, set(), [valid], {valid, ("archive",)}, {valid, (" ", "images")},
                      {valid, ("archive", " ")}, {valid, ("archive", 1)}, {("scanner", "lib/Text")}):
            with self.subTest(pairs=pairs):
                result = self.lookup([self.first], analysis_source_modules=pairs)
                self.assertEqual(result["status"], "no-snapshot")
                self.assertEqual(result["checks"], [])

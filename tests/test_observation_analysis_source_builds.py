"""#7 Restrict each analysis source to its builds of a shared commit."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import lookup_observations


class AnalysisSourceBuildsTest(unittest.TestCase):
    scope = dict(org="mill", environment="qa", service="stock", repository="grain/store",
                 commit="rev", build="A", module="bins", method="Bin.count()")
    trace = dict(scope, run="one", source="sensor", target_at="1", collected_at="2",
                 index_digest="x", analyzer_version="1", schema_version="1", config="base")
    first = dict(trace, source="scanner")
    second = dict(first, source="archive", build="B")
    pairs = frozenset({("scanner", "A"), ("archive", "B")})

    def lookup(self, rows, **options):
        options.setdefault("analysis_source_builds", self.pairs)
        return lookup_observations([self.trace], rows, organization="mill", **options)[0]

    def test_crossed_builds_and_commit_intersection(self):
        crossed = [dict(self.first, source="archive"), dict(self.second, source="scanner")]
        rows = [self.first, *crossed, self.second]
        default, = lookup_observations([self.trace], rows, organization="mill")
        self.assertEqual(default["status"], "conflict")
        result = self.lookup(iter(rows))
        self.assertEqual(result["status"], "candidate")
        self.assertEqual([c["analysis"] for c in result["checks"]], [self.first, self.second])
        self.assertEqual(self.lookup(crossed)["status"], "no-snapshot")
        result = self.lookup(rows, analysis_source_builds=set(self.pairs),
                             analysis_source_commits={("archive", "rev")})
        self.assertEqual(result["status"], "mismatch")
        self.assertEqual([c["analysis"] for c in result["checks"]], [self.second])

    def test_grants_and_missing_analysis_time(self):
        self.assertEqual(self.lookup(None, run_grants=set()), {"status": "restricted"})
        grants = {tuple(self.scope.values()) + ("one",)}
        self.assertEqual(self.lookup([self.second], run_grants=grants)["status"], "no-snapshot")
        result = self.lookup([self.first], run_grants=grants, known_at=5)
        self.assertEqual((result["status"], result["reason"]), ("unknown", "missing-analysis-time"))

    def test_missing_fields_and_invalid_selections(self):
        rows = [dict(self.first, source=[]), dict(self.first, build=[])]
        for key in ("source", "build"):
            rows.append({k: v for k, v in self.first.items() if k != key})
        self.assertEqual(self.lookup(rows)["status"], "no-snapshot")
        valid = ("scanner", "A")
        for pairs in (None, set(), [valid], {valid, ("archive",)}, {valid, (" ", "B")},
                      {valid, ("archive", " ")}, {valid, ("archive", 1)}, {("scanner", "a")}):
            with self.subTest(pairs=pairs):
                result = self.lookup([self.first], analysis_source_builds=pairs)
                self.assertEqual(result["status"], "no-snapshot")
                self.assertEqual(result["checks"], [])

"""#7 Scope analysis provenance to its repository across shared runs."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import lookup_observations


class AnalysisSourceRepositoriesTest(unittest.TestCase):
    scope = dict(org="reef", environment="qa", service="tides", repository="sea/core",
                 commit="a", build="b", module="level", method="Gauge.read()")
    trace = dict(scope, run="one", source="sensor", target_at="1", collected_at="2",
                 index_digest="x", analyzer_version="1", schema_version="1", config="base")
    first = dict(trace, source="scanner")
    second = dict(first, source="archive", repository="lake/core")
    pairs = frozenset({("scanner", "sea/core"), ("archive", "lake/core")})

    def lookup(self, rows, **options):
        options.setdefault("analysis_source_repositories", self.pairs)
        return lookup_observations([self.trace], rows, organization="reef", **options)[0]

    def test_crossed_sources_cannot_create_conflicts(self):
        crossed = [dict(self.first, source="archive"), dict(self.second, source="scanner")]
        rows = [self.first, *crossed, self.second]
        default, = lookup_observations([self.trace], rows, organization="reef")
        self.assertEqual(default["status"], "conflict")
        result = self.lookup(iter(rows))
        self.assertEqual(result["status"], "candidate")
        self.assertEqual([c["analysis"] for c in result["checks"]], [self.first, self.second])
        self.assertEqual(self.lookup(crossed)["status"], "no-snapshot")
        result = self.lookup(rows, analysis_source_repositories=set(self.pairs),
                             analysis_sources={"archive"})
        self.assertEqual(result["status"], "mismatch")
        self.assertEqual([c["analysis"] for c in result["checks"]], [self.second])

    def test_grants_and_analysis_time(self):
        self.assertEqual(self.lookup(None, run_grants=set()), {"status": "restricted"})
        grants = {tuple(self.scope.values()) + ("one",)}
        self.assertEqual(self.lookup([self.second], run_grants=grants)["status"], "no-snapshot")
        result = self.lookup([self.first], run_grants=grants, known_at=5)
        self.assertEqual((result["status"], result["reason"]), ("unknown", "missing-analysis-time"))

    def test_missing_fields_and_invalid_selections(self):
        rows = [dict(self.first, source=[]), dict(self.first, repository=None)]
        for key in ("source", "repository"):
            rows.append({k: v for k, v in self.first.items() if k != key})
        self.assertEqual(self.lookup(rows)["status"], "no-snapshot")
        valid = ("scanner", "sea/core")
        for pairs in (None, set(), [valid], {valid, ("archive",)}, {valid, (" ", "lake/core")},
                      {valid, ("archive", 1)}, {("scanner", "Sea/core")}):
            with self.subTest(pairs=pairs):
                result = self.lookup([self.first], analysis_source_repositories=pairs)
                self.assertEqual(result["status"], "no-snapshot")
                self.assertEqual(result["checks"], [])

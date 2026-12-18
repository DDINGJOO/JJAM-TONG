"""#7 Keep artifact digests paired with the analysis source that supplied them."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import lookup_observations


class AnalysisSourceArtifactsTest(unittest.TestCase):
    scope = dict(org="port", environment="qa", service="route", repository="maps/path",
                 commit="rev", build="shared", module="paths", method="Path.find()")
    trace = dict(scope, run="r1", source="probe", target_at="1", collected_at="2",
                 index_digest="index", analyzer_version="1", schema_version="2",
                 config="base", artifact_digest="A")
    first = dict(trace, source="scan")
    second = dict(first, source="cache", artifact_digest="B", run="r2")
    pairs = frozenset({("scan", "A"), ("cache", "B")})

    def lookup(self, rows, **options):
        options.setdefault("analysis_source_artifacts", self.pairs)
        return lookup_observations([self.trace], rows, organization="port", **options)[0]

    def test_crossed_pairs_are_removed_before_comparison(self):
        crossed = [dict(self.first, source="cache"), dict(self.second, source="scan")]
        rows = [self.first, *crossed, self.second]
        default, = lookup_observations([self.trace], rows, organization="port")
        self.assertEqual(default["status"], "conflict")
        result = self.lookup(iter(rows), require_artifact_digest=True)
        self.assertEqual(result["status"], "candidate")
        self.assertEqual([c["analysis"] for c in result["checks"]], [self.first, self.second])
        self.assertEqual(self.lookup(crossed)["status"], "no-snapshot")

    def test_intersection_and_optional_digest_comparison(self):
        rows = [self.first, self.second, dict(self.first, artifact_digest="B")]
        result = self.lookup(rows, analysis_source_artifacts=set(self.pairs),
                             analysis_run_artifacts={("r1", "B"), ("r2", "B")})
        self.assertEqual([c["analysis"]["source"] for c in result["checks"]], ["cache"])
        self.assertNotIn("artifact_digest", result["checks"][0]["analysis"])
        other = dict(self.first, source="cache", artifact_digest="B")
        self.assertEqual(self.lookup([other])["status"], "candidate")
        self.assertEqual(self.lookup([other], require_artifact_digest=True)["status"], "mismatch")

    def test_grants_and_missing_time(self):
        self.assertEqual(self.lookup(None, run_grants=set()), {"status": "restricted"})
        grants = {tuple(self.scope.values()) + ("r1",)}
        self.assertEqual(self.lookup([self.second], run_grants=grants)["status"], "no-snapshot")
        result = self.lookup([self.first], run_grants=grants, known_at=5)
        self.assertEqual((result["status"], result["reason"]), ("unknown", "missing-analysis-time"))

    def test_missing_fields_and_invalid_filters_select_nothing(self):
        rows = [dict(self.first, source=[]), dict(self.first, artifact_digest=[])]
        for key in ("source", "artifact_digest"):
            rows.append({k: v for k, v in self.first.items() if k != key})
        self.assertEqual(self.lookup(rows)["status"], "no-snapshot")
        valid = ("scan", "A")
        for pairs in (None, set(), [valid], {valid, ("cache",)}, {valid, (" ", "B")},
                      {valid, ("cache", " ")}, {valid, ("cache", 1)}, {("scan", "a")}):
            with self.subTest(pairs=pairs):
                result = self.lookup([self.first], analysis_source_artifacts=pairs)
                self.assertEqual(result["status"], "no-snapshot")
                self.assertEqual(result["checks"], [])

"""#7 Select artifact digests independently for each analysis run."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import lookup_observations


class ObservationRunArtifactsTest(unittest.TestCase):
    scope = dict(org="east", environment="qa", service="fares", repository="rail",
                 commit="abc", build="18", module="pricing", method="Fare.read()")
    trace = dict(scope, run="first", index_digest="ix", schema_version="s", analyzer_version="v",
                 config="full", source="probe", target_at="t", collected_at="u", artifact_digest="A")
    first = dict(trace, source="scanner")
    second = dict(first, run="second", artifact_digest="B")
    pairs = frozenset({("first", "A"), ("second", "B")})

    def lookup(self, rows, **filters):
        filters.setdefault("analysis_run_artifacts", self.pairs)
        return lookup_observations([self.trace], rows, organization="east", **filters)[0]

    def test_swapped_pairs_excluded_before_conflict_detection(self):
        swapped = [dict(self.first, artifact_digest="B"), dict(self.second, artifact_digest="A")]
        rows = [*swapped, self.second, self.first]
        default, = lookup_observations([self.trace], rows, organization="east",
                                       require_artifact_digest=True)
        self.assertEqual(default["status"], "conflict")
        result = self.lookup(iter(rows), require_artifact_digest=True)
        self.assertEqual(result["status"], "candidate")
        self.assertEqual([c["analysis"] for c in result["checks"]], [self.second, self.first])
        self.assertEqual(self.lookup(swapped)["status"], "no-snapshot")
        self.assertEqual(self.lookup(rows, analysis_run_builds={("second", "18")},
                                     artifact_digest="A")["status"], "no-snapshot")

    def test_analysis_selection_is_independent_of_trace_comparison(self):
        row = dict(self.first, artifact_digest="C")
        pairs = {("first", "C")}
        result = self.lookup([row], analysis_run_artifacts=pairs)
        self.assertEqual(result["status"], "candidate")
        self.assertNotIn("artifact_digest", result["checks"][0]["analysis"])
        compared = self.lookup([row], analysis_run_artifacts=pairs, require_artifact_digest=True)
        self.assertEqual(compared["status"], "mismatch")
        self.assertEqual(compared["checks"][0]["differences"], ["artifact_digest"])

    def test_grants_and_cutoff(self):
        self.assertEqual(self.lookup(None, run_grants=set()), {"status": "restricted"})
        grants = {tuple(self.scope.values()) + ("first",)}
        self.assertEqual(self.lookup([self.second], run_grants=grants)["status"], "no-snapshot")
        rows = [dict(self.first, artifact_digest="B"), dict(self.first, known_at=3)]
        self.assertEqual(self.lookup(rows, known_at=3)["status"], "candidate")
        self.assertEqual(self.lookup([self.first], known_at=3)["reason"], "missing-analysis-time")

    def test_missing_fields_and_invalid_sets(self):
        for key in ("run", "artifact_digest"):
            missing = {k: v for k, v in self.first.items() if k != key}
            self.assertEqual(self.lookup([missing, dict(self.first, **{key: []})])["status"],
                             "no-snapshot")
        valid = ("first", "A")
        for pairs in (None, set(), [valid], {valid, ("second",)}, {valid, (" ", "B")},
                      {valid, ("second", 2)}, {valid, ("second", " ")}, {("first", "a")}):
            with self.subTest(pairs=pairs):
                result = self.lookup([self.first], analysis_run_artifacts=pairs)
                self.assertEqual(result["status"], "no-snapshot")
                self.assertEqual(result["checks"], [])

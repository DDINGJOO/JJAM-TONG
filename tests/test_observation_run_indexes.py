"""#7 Select index digests per analysis run of the same build."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import lookup_observations


class ObservationRunIndexesTest(unittest.TestCase):
    scope = dict(org="north", environment="dev", service="rates", repository="exchange",
                 commit="abc", build="42", module="core", method="Rate.read()")
    trace = dict(scope, run="old", index_digest="ix1", schema_version="s", analyzer_version="v",
                 config="full", source="probe", target_at="t", collected_at="u")
    old = dict(trace, source="scanner")
    new = dict(old, run="new", index_digest="ix2")
    pairs = frozenset({("old", "ix1"), ("new", "ix2")})

    def lookup(self, rows, **filters):
        filters.setdefault("analysis_run_indexes", self.pairs)
        return lookup_observations([self.trace], rows, organization="north", **filters)[0]

    def test_swapped_indexes_excluded_before_conflict_detection(self):
        swapped = [dict(self.old, index_digest="ix2"), dict(self.new, index_digest="ix1")]
        rows = [*swapped, self.new, self.old]
        default, = lookup_observations([self.trace], rows, organization="north")
        self.assertEqual(default["status"], "conflict")
        result = self.lookup(iter(rows))
        self.assertEqual(result["status"], "candidate")
        self.assertEqual([c["analysis"] for c in result["checks"]], [self.new, self.old])
        self.assertEqual(self.lookup(swapped)["status"], "no-snapshot")
        selected = self.lookup(rows, analysis_run_indexes=set(self.pairs),
                               analysis_run_builds={("new", "42")})
        self.assertEqual(selected["status"], "mismatch")
        self.assertEqual([c["analysis"] for c in selected["checks"]], [self.new])
        self.assertEqual(self.lookup([self.new], index_digest="ix1")["status"], "no-snapshot")

    def test_grants_and_cutoff(self):
        self.assertEqual(self.lookup(None, run_grants=set()), {"status": "restricted"})
        grants = {tuple(self.scope.values()) + ("old",)}
        self.assertEqual(self.lookup([self.new], run_grants=grants)["status"], "no-snapshot")
        rows = [dict(self.old, index_digest="ix2"), dict(self.old, known_at=5)]
        self.assertEqual(self.lookup(rows, known_at=5)["status"], "candidate")
        self.assertEqual(self.lookup([self.old], known_at=5)["reason"], "missing-analysis-time")

    def test_missing_or_invalid_fields_and_filters(self):
        for key in ("run", "index_digest"):
            missing = {k: v for k, v in self.old.items() if k != key}
            self.assertEqual(self.lookup([missing, dict(self.old, **{key: []})])["status"],
                             "no-snapshot")
        valid = ("old", "ix1")
        for pairs in (None, set(), [valid], {valid, ("new",)}, {valid, (" ", "ix2")},
                      {valid, ("new", 2)}, {valid, ("new", " ")}, {("old", "IX1")}):
            with self.subTest(pairs=pairs):
                result = self.lookup([self.old], analysis_run_indexes=pairs)
                self.assertEqual(result["status"], "no-snapshot")
                self.assertEqual(result["checks"], [])

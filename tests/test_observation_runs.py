"""#7. Compare synthetic analysis runs without choosing by date or input order."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import lookup_observation


class ObservationRunsTest(unittest.TestCase):
    def setUp(self):
        self.trace = dict(
            org="demo", environment="west", service="archive", repository="objects",
            commit="a1", build="b2", module="storage/io", method="Reader.open(Path)",
            run="old", index_digest="d1", analyzer_version="2", schema_version="3",
            config="public", source="trace/8", target_at="12", collected_at="13",
        )
        self.old = dict(self.trace, source="index/a", target_at="10", collected_at="11")
        self.new = dict(self.old, run="new", source="index/b", collected_at="14")

    def test_requested_run_and_decisions_survive_reordering(self):
        for rows in ([self.old, self.new], [self.new, self.old]):
            result = lookup_observation(self.trace, rows)
            self.assertEqual(result["status"], "candidate")
            self.assertEqual(result["candidates"], [self.old])
            checks = {c["analysis"]["run"]: c for c in result["checks"]}
            self.assertEqual(checks["old"]["status"], "candidate")
            self.assertEqual(checks["new"]["differences"], ["run"])
        self.assertEqual(lookup_observation(self.trace, [self.new])["status"], "mismatch")

    def test_distinct_sources_stay_visible_even_when_both_match(self):
        other = dict(self.old, source="index/c")
        result = lookup_observation(self.trace, [self.old, other])
        self.assertEqual(result["status"], "conflict")
        self.assertEqual(result["conflicts"], ["old"])
        self.assertEqual(result["candidates"], [self.old, other])
        repeated = lookup_observation(self.trace, [self.old, self.old])
        self.assertEqual(repeated["status"], "candidate")
        self.assertEqual(len(repeated["checks"]), 2)

    def test_conflicts_are_scoped_to_the_run(self):
        for row in (self.old, self.new):
            incomplete = dict(row, source=None, build="different")
            rows = [row, incomplete] if row == self.old else [row, incomplete, self.old]
            result = lookup_observation(self.trace, rows)
            self.assertEqual(result["conflicts"], [row["run"]])
            self.assertEqual(result["status"], "conflict" if row == self.old else "candidate")
            self.assertEqual(result["checks"][1]["missing"]["analysis"], ["source"])
            self.assertEqual(result["checks"][1]["differences"][0], "build")

    def test_missing_and_empty_do_not_supply_a_candidate(self):
        empty = lookup_observation(self.trace, [])
        self.assertEqual(empty["status"], "no-snapshot")
        self.assertEqual(empty["checks"], [])
        self.assertEqual(empty["trace"], self.trace)
        missing = lookup_observation(dict(self.trace, run=" "), [self.old, self.new])
        self.assertEqual(missing["missing_trace"], ["run"])
        for result in (missing, lookup_observation(None, [self.old]),
                       lookup_observation(self.trace, [None, self.new])):
            self.assertEqual(result["status"], "unknown")
            self.assertEqual(result["candidates"], [])

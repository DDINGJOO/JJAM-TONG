"""#7. Recheck current method run grants on every single trace lookup."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import lookup_observation


class SingleObservationGrantsTest(unittest.TestCase):
    trace = dict(org="lab", environment="east", service="tiles", repository="maps",
                 commit="abc", build="cpu", module="render", method="Grid.draw()",
                 run="a", index_digest="i", analyzer_version="1", schema_version="2",
                 config="full", source="span", target_at="1", collected_at="2")
    grant = ("lab", "east", "tiles", "maps", "abc", "cpu", "render", "Grid.draw()", "a")

    def test_revocation_removes_conflicts_then_denies_before_reading_history(self):
        other = dict(self.trace, run="b")
        rows = [self.trace, other, dict(other, config="partial")]
        second = self.grant[:-1] + ("b",)
        grants = {self.grant, second}
        before = lookup_observation(self.trace, rows, run_grants=grants)
        self.assertEqual(before["conflicts"], ["b"])
        grants.remove(second)
        self.assertEqual(lookup_observation(self.trace, iter(rows), run_grants=grants),
                         lookup_observation(self.trace, [self.trace]))
        grants.clear()
        for denied in (grants, None, [self.grant], {second}):
            history = iter(rows)
            self.assertEqual(lookup_observation(self.trace, history, run_grants=denied),
                             {"status": "restricted"})
            self.assertIs(next(history), self.trace)

    def test_build_is_part_of_grant_and_conflict_scope(self):
        other = dict(self.trace, build="gpu")
        rows = [self.trace, other]
        self.assertEqual(lookup_observation(self.trace, rows)["status"], "conflict")
        self.assertEqual(lookup_observation(other, rows, run_grants={self.grant}),
                         {"status": "restricted"})
        self.assertEqual(lookup_observation(self.trace, [other], run_grants={self.grant})["status"],
                         "no-snapshot")
        both = {self.grant, self.grant[:5] + ("gpu",) + self.grant[6:]}
        result = lookup_observation(self.trace, rows, run_grants=both)
        self.assertEqual(result["status"], "candidate")
        self.assertEqual([check["status"] for check in result["checks"]], ["candidate", "mismatch"])

    def test_inclusive_cutoff_and_digest_still_apply_to_granted_history(self):
        trace = dict(self.trace, artifact_digest="one")
        rows = [dict(trace, known_at=4), dict(trace, known_at=5, artifact_digest="two")]
        for tick, expected in ((3, "no-snapshot"), (4, "candidate"), (5, "conflict")):
            result = lookup_observation(trace, rows, known_at=tick, require_artifact_digest=True,
                                        run_grants=frozenset([self.grant]))
            self.assertEqual(result["status"], expected)

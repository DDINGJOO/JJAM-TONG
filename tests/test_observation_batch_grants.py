"""#7 Only granted method runs participate in batch trace lookup."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import lookup_observations


class ObservationBatchGrantsTest(unittest.TestCase):
    trace = dict(org="lab", environment="west", service="audio", repository="mix",
                 commit="abc", build="arm", module="plugins", method="Gain.apply()",
                 run="r1", index_digest="i", analyzer_version="1", schema_version="2",
                 config="mono", source="span", target_at="3", collected_at="4")
    grant = ("lab", "west", "audio", "mix", "abc", "arm", "plugins", "Gain.apply()", "r1")

    def test_hidden_build_and_conflicting_run_are_removed_before_comparison(self):
        other = dict(self.trace, build="x86")
        hidden = dict(self.trace, run="r2")
        rows = [other, hidden, dict(hidden, index_digest="changed"), self.trace]
        denied, allowed = lookup_observations([other, self.trace], iter(rows), organization="lab",
                                              run_grants=frozenset([self.grant]))
        self.assertEqual(denied, {"status": "restricted"})
        self.assertEqual(allowed, lookup_observations([self.trace], [self.trace],
                                                      organization="lab")[0])
        self.assertEqual(allowed["status"], "candidate")
        self.assertEqual(lookup_observations([self.trace], rows, organization="lab")[0]["conflicts"],
                         ["r2"])

    def test_revocation_denies_before_history_or_time_checks(self):
        grants = {self.grant}
        self.assertEqual(lookup_observations([self.trace], [], organization="lab",
                                             run_grants=grants)[0]["status"], "no-snapshot")
        grants.clear()
        for denied in (grants, None, [self.grant]):
            self.assertEqual(lookup_observations([self.trace], None, organization="lab",
                                                 run_grants=denied, check_trace_time=True),
                             [{"status": "restricted"}])

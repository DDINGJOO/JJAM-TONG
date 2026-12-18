"""#7 Distinguish commits sharing a build and run identifier."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import lookup_observations


class ObservationCommitTest(unittest.TestCase):
    trace = dict(org="lab", environment="dev", service="maps", repository="geo",
                 commit="abc1", build="shared", module="tiles", method="Tile.draw()",
                 run="r", index_digest="i", analyzer_version="1", schema_version="2",
                 config="base", source="span", target_at="1", collected_at="2")
    other = dict(trace, commit="abc12")

    def test_commit_filters_both_inputs_only_when_supplied(self):
        missing = self.trace.copy()
        del missing["commit"]
        traces = [self.trace, self.other, missing, dict(self.trace, build="another")]
        rows = [dict(trace, source="index") for trace in traces]
        options = dict(organization="lab", build="shared")
        result, *hidden = lookup_observations(traces, iter(rows), commit="abc1", **options)
        self.assertEqual(hidden, [{"status": "restricted"}] * 3)
        self.assertEqual(result, lookup_observations([self.trace], rows[:1], **options)[0])
        default = lookup_observations(traces, rows, **options)
        self.assertEqual(len(default[0]["checks"]), 3)
        self.assertEqual(default[1]["status"], "candidate")
        self.assertEqual(default[2]["status"], "unknown")

    def test_invalid_or_nonmatching_commit(self):
        for commit in (None, "", " ", False, 1, "ABC1", "abc1 ", "abc"):
            with self.subTest(commit=commit):
                result = lookup_observations([self.trace], [], organization="lab", commit=commit)
                self.assertEqual(result, [{"status": "restricted"}])

    def test_commit_intersects_current_grants(self):
        grant = ("lab", "dev", "maps", "geo", "abc1", "shared", "tiles", "Tile.draw()", "r")
        grants = {grant, (*grant[:4], "abc12", *grant[5:])}
        options = dict(organization="lab", commit="abc1", run_grants=grants)
        rows = [self.other, dict(self.trace, run="ungranted")]
        result, hidden = lookup_observations([self.trace, self.other], rows, **options)
        self.assertEqual(result["status"], "no-snapshot")
        self.assertEqual(result["checks"], [])
        self.assertEqual(hidden, {"status": "restricted"})
        grants.remove(grant)
        self.assertEqual(lookup_observations([self.trace], rows, **options), [hidden])

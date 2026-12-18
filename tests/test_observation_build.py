"""#7 Separate rebuilds of a single commit in observation history."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import lookup_observations


class ObservationBuildTest(unittest.TestCase):
    trace = dict(org="lab", environment="dev", service="print", repository="press/layout",
                 commit="c", build="b1", module="core", method="Page.render()",
                 run="r", index_digest="i", analyzer_version="1", schema_version="2",
                 config="base", source="span", target_at="1", collected_at="2")
    rebuilt = dict(trace, build="b2")

    def test_selects_exact_build_on_both_sides(self):
        missing = self.trace.copy()
        del missing["build"]
        traces = [self.trace, self.rebuilt, missing, dict(self.trace, repository="archive")]
        rows = [dict(trace, source="index") for trace in traces]
        options = dict(organization="lab", repository="press/layout")
        first, result, *hidden = lookup_observations(traces, iter(rows), build="b2", **options)
        self.assertEqual([first, *hidden], [{"status": "restricted"}] * 3)
        self.assertEqual(result, lookup_observations([self.rebuilt], [rows[1]], **options)[0])
        default = lookup_observations(traces, rows, **options)
        self.assertEqual(len(default[0]["checks"]), 3)
        self.assertEqual(default[1]["status"], "candidate")
        self.assertEqual(default[2]["status"], "unknown")

    def test_invalid_or_nonmatching_build(self):
        for build in (None, "", " ", False, 1, "B1", "b1 ", "b"):
            with self.subTest(build=build):
                result = lookup_observations([self.trace], [], organization="lab", build=build)
                self.assertEqual(result, [{"status": "restricted"}])

    def test_build_intersects_current_grants(self):
        grant = ("lab", "dev", "print", "press/layout", "c", "b1", "core", "Page.render()", "r")
        grants = {grant, (*grant[:5], "b2", *grant[6:])}
        options = dict(organization="lab", build="b1", run_grants=grants)
        rows = [self.rebuilt, dict(self.trace, run="s")]
        result, hidden = lookup_observations([self.trace, self.rebuilt], rows, **options)
        self.assertEqual(result["status"], "no-snapshot")
        self.assertEqual(result["checks"], [])
        self.assertEqual(hidden, {"status": "restricted"})
        grants.remove(grant)
        self.assertEqual(lookup_observations([self.trace], rows, **options), [hidden])

"""#7 Select an exact analyzer version across traces and history."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import lookup_observations


class ObservationAnalyzerTest(unittest.TestCase):
    trace = dict(org="rail", environment="qa", service="routes", repository="maps",
                 commit="c", build="b", module="routing", method="Path.find()",
                 run="A", index_digest="i", analyzer_version="v2", schema_version="1",
                 config="base", source="span", target_at="1", collected_at="2")

    def test_version_filters_both_sides_without_changing_unfiltered_history(self):
        missing = self.trace.copy()
        del missing["analyzer_version"]
        traces = [self.trace, dict(self.trace, analyzer_version="v20"), missing]
        history = [dict(row, source="index") for row in traces]
        visible, *hidden = lookup_observations(
            traces, iter(history), organization="rail", analyzer_version="v2")
        self.assertEqual(hidden, [{"status": "restricted"}] * 2)
        self.assertEqual(visible["status"], "candidate")
        self.assertEqual(visible, lookup_observations(
            traces[:1], history[:1], organization="rail")[0])
        original, other, unknown = lookup_observations(traces, history, organization="rail")
        self.assertEqual([original["status"], other["status"], unknown["status"]],
                         ["conflict", "conflict", "unknown"])
        self.assertEqual(len(original["checks"]), 3)

    def test_invalid_or_inexact_version(self):
        for version in (None, "", " ", False, 2, "V2", "v2 "):
            with self.subTest(version=version):
                result = lookup_observations(
                    [self.trace], [], organization="rail", analyzer_version=version)
                self.assertEqual(result, [{"status": "restricted"}])

    def test_version_intersects_run_and_current_grants(self):
        scope = ("rail", "qa", "routes", "maps", "c", "b", "routing", "Path.find()")
        grants = {(*scope, "A"), (*scope, "B")}
        options = dict(organization="rail", run="A", analyzer_version="v2", run_grants=grants)
        history = [dict(self.trace, run="B"), dict(self.trace, analyzer_version="v1")]
        result, = lookup_observations([self.trace], history, **options)
        self.assertEqual(result["status"], "no-snapshot")
        self.assertEqual(result["checks"], [])
        grants.remove((*scope, "A"))
        self.assertEqual(lookup_observations([self.trace], None, **options),
                         [{"status": "restricted"}])

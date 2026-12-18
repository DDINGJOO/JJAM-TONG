"""#7 Filter trace target times independently of analysis history."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import lookup_observations


class ObservationTraceTargetTest(unittest.TestCase):
    trace = dict(org="lab", environment="dev", service="meter", repository="grid",
                 commit="c", build="b", module="core", method="Meter.read()",
                 run="A", index_digest="i", analyzer_version="v1", schema_version="1",
                 config="base", source="span", target_at="08", collected_at="10")

    def test_trace_selection_keeps_analysis_history(self):
        missing = self.trace.copy()
        del missing["target_at"]
        traces = [dict(self.trace, target_at="8"), self.trace, missing]
        analysis = dict(self.trace, source="index", target_at="03")
        history = [analysis, dict(analysis, build="other")]
        other, selected, absent = lookup_observations(
            traces, iter(history), organization="lab", trace_source="span", trace_target_at="08")
        self.assertEqual([other, absent], [{"status": "restricted"}] * 2)
        self.assertEqual(selected["status"], "candidate")
        self.assertEqual(selected["candidates"], [analysis])
        mismatch = selected["checks"][1]
        self.assertEqual(mismatch["status"], "mismatch")
        self.assertEqual(mismatch["differences"], ["build"])
        unfiltered, = lookup_observations([missing], history, organization="lab")
        self.assertEqual(unfiltered["status"], "unknown")
        self.assertEqual(unfiltered["missing_trace"], ["target_at"])
        self.assertEqual(unfiltered["candidates"], [])

    def test_invalid_or_inexact_target(self):
        for value in (None, "", " ", False, 8, "08 ", "10"):
            with self.subTest(value=value):
                self.assertEqual(lookup_observations(
                    [self.trace], [], organization="lab", trace_target_at=value),
                    [{"status": "restricted"}])

    def test_recheck_grants_on_each_read(self):
        grants = {("lab", "dev", "meter", "grid", "c", "b", "core", "Meter.read()", "A")}
        options = dict(organization="lab", trace_target_at="08", run_grants=grants)
        history = [dict(self.trace, run="B", target_at="03")]
        result, = lookup_observations([self.trace], history, **options)
        self.assertEqual(result["status"], "no-snapshot")
        self.assertEqual(result["checks"], [])
        grants.clear()
        self.assertEqual(lookup_observations([self.trace], None, **options),
                         [{"status": "restricted"}])

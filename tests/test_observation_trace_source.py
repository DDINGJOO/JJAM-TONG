"""#7 Select a trace source independently of analysis provenance."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import lookup_observations


class ObservationTraceSourceTest(unittest.TestCase):
    trace = dict(org="rail", environment="qa", service="routes", repository="maps",
                 commit="c", build="b", module="routing", method="Path.find()",
                 run="A", index_digest="i", analyzer_version="v2", schema_version="1",
                 config="base", source="span", target_at="1", collected_at="2")

    def test_only_traces_are_filtered(self):
        missing = self.trace.copy()
        del missing["source"]
        traces = [dict(self.trace, source="span-2"), self.trace, missing]
        history = [dict(self.trace, source="index")]
        other, selected, absent = lookup_observations(
            traces, iter(history), organization="rail", trace_source="span")
        self.assertEqual([other, absent], [{"status": "restricted"}] * 2)
        self.assertEqual(selected["status"], "candidate")
        self.assertEqual(selected["candidates"], history)
        unfiltered = lookup_observations(traces, history, organization="rail")
        self.assertEqual([row["status"] for row in unfiltered],
                         ["candidate", "candidate", "unknown"])
        self.assertEqual(unfiltered[2]["candidates"], [])

    def test_invalid_or_inexact_source(self):
        for source in (None, "", " ", False, 2, "Span", "span "):
            with self.subTest(source=source):
                self.assertEqual(lookup_observations(
                    [self.trace], [], organization="rail", trace_source=source),
                    [{"status": "restricted"}])

    def test_source_respects_current_run_grants(self):
        grants = {("rail", "qa", "routes", "maps", "c", "b", "routing", "Path.find()", "A")}
        options = dict(organization="rail", trace_source="span", run_grants=grants)
        history = [dict(self.trace, source="index", run="B")]
        result, = lookup_observations([self.trace], history, **options)
        self.assertEqual(result["status"], "no-snapshot")
        self.assertEqual(result["checks"], [])
        grants.clear()
        self.assertEqual(lookup_observations([self.trace], None, **options),
                         [{"status": "restricted"}])

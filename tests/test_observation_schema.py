"""#7 Select an exact schema version across traces and analysis history."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import lookup_observations


class ObservationSchemaTest(unittest.TestCase):
    trace = dict(org="arch", environment="test", service="catalog", repository="books",
                 commit="c", build="b", module="search", method="Index.read()",
                 run="R", index_digest="i", analyzer_version="a3", schema_version="s1",
                 config="base", source="span", target_at="1", collected_at="2")

    def test_schema_intersects_analyzer_on_both_sides(self):
        missing = self.trace.copy()
        del missing["schema_version"]
        traces = [self.trace, missing, dict(self.trace, schema_version="s10"),
                  dict(self.trace, analyzer_version="a4")]
        history = [dict(row, source="index") for row in traces]
        options = dict(organization="arch", analyzer_version="a3")
        visible, *hidden = lookup_observations(
            traces, iter(history), schema_version="s1", **options)
        self.assertEqual(hidden, [{"status": "restricted"}] * 3)
        self.assertEqual(visible["status"], "candidate")
        self.assertEqual(visible, lookup_observations(traces[:1], history[:1], **options)[0])
        unfiltered, = lookup_observations(traces[:1], history, **options)
        self.assertEqual(unfiltered["status"], "conflict")
        self.assertEqual(len(unfiltered["checks"]), 3)

    def test_invalid_or_inexact_schema(self):
        for version in (None, "", " ", False, 1, "S1", "s1 "):
            with self.subTest(version=version):
                result = lookup_observations(
                    [self.trace], [], organization="arch", schema_version=version)
                self.assertEqual(result, [{"status": "restricted"}])

    def test_schema_alone_respects_current_grants(self):
        grants = {("arch", "test", "catalog", "books", "c", "b", "search", "Index.read()", "R")}
        options = dict(organization="arch", schema_version="s1", run_grants=grants)
        history = [dict(self.trace, schema_version="s2"), dict(self.trace, run="other")]
        result, = lookup_observations([self.trace], history, **options)
        self.assertEqual(result["status"], "no-snapshot")
        self.assertEqual(result["checks"], [])
        grants.clear()
        self.assertEqual(lookup_observations([self.trace], None, **options),
                         [{"status": "restricted"}])

"""#7 Select an exact index digest across traces and analysis history."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import lookup_observations


class ObservationIndexTest(unittest.TestCase):
    trace = dict(org="lab", environment="test", service="catalog", repository="books",
                 commit="c", build="b", module="search", method="Shelf.find()",
                 run="R", index_digest="idx1", analyzer_version="a3", schema_version="s1",
                 config="base", source="span", target_at="1", collected_at="2")

    def test_index_intersects_config_on_both_sides(self):
        missing = self.trace.copy()
        del missing["index_digest"]
        traces = [self.trace, dict(self.trace, index_digest="idx10"), missing,
                  dict(self.trace, config="other")]
        history = [dict(row, source="index") for row in traces]
        options = dict(organization="lab", config="base")
        visible, *hidden = lookup_observations(traces, iter(history), index_digest="idx1", **options)
        self.assertEqual(hidden, [{"status": "restricted"}] * 3)
        self.assertEqual(visible["status"], "candidate")
        self.assertEqual(visible, lookup_observations(traces[:1], history[:1], **options)[0])
        unfiltered, = lookup_observations(traces[:1], history, **options)
        self.assertEqual(unfiltered["status"], "conflict")
        self.assertEqual([check["status"] for check in unfiltered["checks"]],
                         ["candidate", "mismatch", "unknown"])

    def test_invalid_or_inexact_index(self):
        for digest in (None, "", " ", False, 1, "IDX1", "idx1 "):
            with self.subTest(digest=digest):
                self.assertEqual(lookup_observations(
                    [self.trace], [], organization="lab", index_digest=digest),
                    [{"status": "restricted"}])

    def test_index_respects_current_grants(self):
        grants = {("lab", "test", "catalog", "books", "c", "b", "search", "Shelf.find()", "R")}
        options = dict(organization="lab", index_digest="idx1", run_grants=grants)
        history = [dict(self.trace, index_digest="other"), dict(self.trace, run="other")]
        result, = lookup_observations([self.trace], history, **options)
        self.assertEqual(result["status"], "no-snapshot")
        self.assertEqual(result["checks"], [])
        grants.clear()
        self.assertEqual(lookup_observations([self.trace], None, **options),
                         [{"status": "restricted"}])

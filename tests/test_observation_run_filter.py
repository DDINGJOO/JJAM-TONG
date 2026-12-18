"""#7 Select an exact analysis run across traces and history."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import lookup_observations


class ObservationRunFilterTest(unittest.TestCase):
    trace = dict(org="press", environment="qa", service="print", repository="books",
                 commit="c", build="b", module="layout", method="Page.draw()",
                 run="R1", index_digest="i1", analyzer_version="1", schema_version="2",
                 config="base", source="span", target_at="1", collected_at="2")
    rerun = dict(trace, run="R2", index_digest="i2", analyzer_version="2")

    def test_run_isolates_reanalysis_and_missing_ids_only_when_selected(self):
        missing = self.trace.copy()
        del missing["run"]
        traces = [self.trace, self.rerun, missing]
        history = [dict(row, source="index") for row in traces]
        history.append(dict(history[1], config="changed"))
        visible, *hidden = lookup_observations(
            traces, iter(history), organization="press", run="R1")
        self.assertEqual(hidden, [{"status": "restricted"}] * 2)
        self.assertEqual(visible["status"], "candidate")
        self.assertEqual(visible, lookup_observations(
            traces[:1], history[:1], organization="press")[0])
        original, rerun, unknown = lookup_observations(traces, history, organization="press")
        self.assertEqual(original["conflicts"], ["R2"])
        self.assertEqual(rerun["status"], "conflict")
        self.assertEqual(unknown["status"], "unknown")

    def test_invalid_or_inexact_run(self):
        for run in (None, "", " ", False, 1, "r1", "R1 "):
            with self.subTest(run=run):
                result = lookup_observations([self.trace], [], organization="press", run=run)
                self.assertEqual(result, [{"status": "restricted"}])

    def test_run_intersects_method_and_current_grants(self):
        scope = ("press", "qa", "print", "books", "c", "b", "layout")
        grant = (*scope, "Page.draw()", "R1")
        grants = {grant, (*scope, "Page.draw()", "R2"), (*scope, "Page.draw(int)", "R1")}
        options = dict(organization="press", method="Page.draw()", run="R1", run_grants=grants)
        history = [self.rerun, dict(self.trace, method="Page.draw(int)")]
        result, = lookup_observations([self.trace], history, **options)
        self.assertEqual(result["status"], "no-snapshot")
        self.assertEqual(result["checks"], [])
        grants.remove(grant)
        self.assertEqual(lookup_observations([self.trace], None, **options),
                         [{"status": "restricted"}])

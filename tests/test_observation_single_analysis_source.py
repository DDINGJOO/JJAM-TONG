"""#7. Select single-observation history by analysis provenance."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import lookup_observation


class SingleAnalysisSourceTest(unittest.TestCase):
    trace = dict(org="press", environment="qa", service="layout", repository="print",
                 commit="c2", build="b2", module="page/core", method="Page.draw()",
                 run="R", index_digest="d", analyzer_version="3", schema_version="1",
                 config="base", source="span", target_at="1", collected_at="2")
    analysis = dict(trace, source="index")

    def test_selects_history_before_conflicts_without_filtering_trace(self):
        history = [dict(self.analysis, source="archive"), self.analysis]
        self.assertEqual(lookup_observation(self.trace, history)["status"], "conflict")
        result = lookup_observation(self.trace, iter(history), analysis_source="index")
        self.assertEqual(result["status"], "candidate")
        self.assertEqual(result["trace"]["source"], "span")
        self.assertEqual(result["candidates"], [self.analysis])
        self.assertEqual(len(result["checks"]), 1)

    def test_missing_or_inexact_source_never_selects_history(self):
        missing = self.analysis.copy()
        del missing["source"]
        for source in ("index", None, " ", False, "Index", "index "):
            with self.subTest(source=source):
                history = [missing] if source == "index" else [missing, self.analysis]
                result = lookup_observation(self.trace, history, analysis_source=source)
                self.assertEqual(result["status"], "no-snapshot")
                self.assertEqual(result["checks"], [])

    def test_selected_source_cannot_override_build(self):
        history = [dict(self.analysis, build="prior"), dict(self.analysis, source="archive")]
        result = lookup_observation(self.trace, history, analysis_source="index")
        self.assertEqual(result["status"], "mismatch")
        self.assertEqual(result["checks"][0]["differences"], ["build"])
        self.assertEqual(result["candidates"], [])

    def test_window_and_current_grants_intersect_with_source(self):
        grants = {("press", "qa", "layout", "print", "c2", "b2", "page/core", "Page.draw()", "R")}
        options = dict(analysis_source="index", analysis_known_since=2, known_at=4,
                       run_grants=grants)
        history = [dict(self.analysis, known_at=t) for t in (2, 4, 5)]
        history.append(dict(self.analysis, known_at=3, source="archive"))
        result = lookup_observation(self.trace, history, **options)
        self.assertEqual(result["status"], "candidate")
        self.assertEqual([check["known_at"] for check in result["checks"]], [4])
        grants.clear()
        rows = iter(history)
        self.assertEqual(lookup_observation(self.trace, rows, **options), {"status": "restricted"})
        self.assertIs(next(rows), history[0])

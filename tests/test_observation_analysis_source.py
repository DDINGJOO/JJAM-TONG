"""#7 Filter static analysis history independently of trace provenance."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import lookup_observations


class ObservationAnalysisSourceTest(unittest.TestCase):
    trace = dict(org="atlas", environment="qa", service="tiles", repository="maps",
                 commit="c", build="b", module="render/core", method="Tile.draw()",
                 run="A", index_digest="i", analyzer_version="v2", schema_version="1",
                 config="base", source="span", target_at="1", collected_at="2")
    analysis = dict(trace, source="index")

    def test_source_selects_history_before_conflict_detection(self):
        history = [dict(self.analysis, source="archive"), self.analysis]
        default, = lookup_observations([self.trace], history, organization="atlas")
        self.assertEqual(default["status"], "conflict")
        selected, hidden = lookup_observations(
            [self.trace, dict(self.trace, source="other")], iter(history),
            organization="atlas", analysis_source="index", trace_source="span")
        self.assertEqual(selected["status"], "candidate")
        self.assertEqual(selected["candidates"], [self.analysis])
        self.assertEqual(len(selected["checks"]), 1)
        self.assertEqual(hidden, {"status": "restricted"})

    def test_missing_or_inexact_source_does_not_match(self):
        missing = self.analysis.copy()
        del missing["source"]
        result, = lookup_observations([self.trace], [missing], organization="atlas",
                                      analysis_source="index")
        self.assertEqual(result["status"], "no-snapshot")
        self.assertEqual(result["checks"], [])
        for source in (None, "", " ", False, 2, "Index", "index ", "archive"):
            with self.subTest(source=source):
                result, = lookup_observations(
                    [self.trace], [missing, self.analysis], organization="atlas",
                    analysis_source=source)
                self.assertEqual(result["status"], "no-snapshot")
                self.assertEqual(result["checks"], [])
                self.assertEqual(result["candidates"], [])

    def test_source_preserves_build_and_grant_boundaries(self):
        history = [dict(self.analysis, build="previous")]
        options = dict(organization="atlas", analysis_source="index")
        result, = lookup_observations([self.trace], history, **options)
        self.assertEqual(result["status"], "mismatch")
        self.assertEqual(result["candidates"], [])
        grants = {("atlas", "qa", "tiles", "maps", "c", "b", "render/core", "Tile.draw()", "A")}
        result, = lookup_observations([self.trace], history, run_grants=grants, **options)
        self.assertEqual(result["status"], "no-snapshot")
        self.assertEqual(result["checks"], [])
        self.assertEqual(lookup_observations([self.trace], None, run_grants=set(), **options),
                         [{"status": "restricted"}])

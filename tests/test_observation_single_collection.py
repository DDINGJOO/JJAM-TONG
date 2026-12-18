"""#7. Select analysis collection time for one observation."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import lookup_observation


class SingleCollectionTest(unittest.TestCase):
    trace = dict(org="lab", environment="qa", service="atlas", repository="maps",
                 commit="c2", build="b1", module="tiles", method="Grid.read()",
                 run="r", index_digest="d", analyzer_version="2", schema_version="1",
                 config="base", source="span", target_at="20", collected_at="21")
    analysis = dict(trace, source="index", target_at="9", collected_at="12")

    def test_collection_alone_resolves_conflict_without_filtering_trace(self):
        history = [self.analysis, dict(self.analysis, collected_at="21")]
        self.assertEqual(lookup_observation(self.trace, history)["status"], "conflict")
        result = lookup_observation(self.trace, iter(history), analysis_collected_at="12")
        self.assertEqual(result["status"], "candidate")
        self.assertEqual(result["trace"], self.trace)
        self.assertEqual(result["candidates"], [self.analysis])

    def test_collection_intersects_source_target_and_cutoff(self):
        history = [dict(self.analysis, known_at=4), dict(self.analysis, known_at=5),
                   dict(self.analysis, source="archive"), dict(self.analysis, target_at="8"),
                   dict(self.analysis, collected_at="13")]
        result = lookup_observation(self.trace, history, analysis_source="index",
                                    analysis_target_at="9", analysis_collected_at="12", known_at=4)
        self.assertEqual(result["status"], "candidate")
        self.assertEqual([check["known_at"] for check in result["checks"]], [4])

    def test_missing_invalid_or_inexact_collection_does_not_match(self):
        missing = self.analysis.copy()
        del missing["collected_at"]
        for value in ("12", None, " ", 12, "12 "):
            with self.subTest(value=value):
                history = [missing] if value == "12" else [missing, self.analysis]
                result = lookup_observation(self.trace, history, analysis_collected_at=value)
                self.assertEqual(result["status"], "no-snapshot")
                self.assertEqual(result["checks"], [])

    def test_current_grants_apply_to_trace_and_history(self):
        grants = {("lab", "qa", "atlas", "maps", "c2", "b1", "tiles", "Grid.read()", "r")}
        history = [dict(self.analysis, run="other"), dict(self.analysis, collected_at="13")]
        result = lookup_observation(self.trace, history, run_grants=grants, analysis_collected_at="12")
        self.assertEqual(result["status"], "no-snapshot")
        denied = lookup_observation(self.trace, None, run_grants=set(), analysis_collected_at="12")
        self.assertEqual(denied, {"status": "restricted"})

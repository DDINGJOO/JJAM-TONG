"""#7 Filter synthetic analysis history independently of trace sources."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import lookup_observations


class ObservationAnalysisSourcesTest(unittest.TestCase):
    scope = dict(org="port", environment="qa", service="cargo", repository="freight",
                 commit="c", build="b", module="yard/core", method="Load.move()")
    trace = dict(scope, run="r", source="sensor", index_digest="i", analyzer_version="2",
                 schema_version="1", config="base", target_at="3", collected_at="4")
    index = dict(trace, source="index")

    def lookup(self, history, sources, **options):
        return lookup_observations([self.trace], history, organization="port",
                                   analysis_sources=sources, **options)[0]

    def test_selected_build_mismatch_is_not_a_run_conflict(self):
        old = dict(self.index, source="archive", build="old")
        rival = dict(self.index, source="mirror", index_digest="other")
        history = [old, self.index, rival]
        result = self.lookup(history, {"index", "archive"}, trace_sources={"sensor"})
        self.assertEqual(result["status"], "candidate")
        self.assertEqual(result["candidates"], [self.index])
        self.assertEqual([c["differences"] for c in result["checks"]], [["build"], []])
        self.assertEqual(result["conflicts"], [])
        self.assertEqual(self.lookup(history, {"archive"})["status"], "mismatch")
        conflict = self.lookup(history, {"index", "mirror"})
        self.assertEqual(conflict["status"], "conflict")
        self.assertEqual(conflict["conflicts"], ["r"])

    def test_single_source_intersects_the_set_before_time_checks(self):
        history = [dict(self.index, known_at=5), dict(self.index, source="mirror")]
        sources = frozenset({"index", "mirror"})
        self.assertEqual(self.lookup(history, sources, known_at=5)["reason"],
                         "missing-analysis-time")
        self.assertEqual(self.lookup(history, sources, analysis_source="index",
                                     known_at=5)["status"], "candidate")
        self.assertEqual(self.lookup(history, {"mirror"}, analysis_source="index",
                                     known_at=5)["status"], "no-snapshot")

    def test_invalid_selection_or_missing_source_leaves_no_history(self):
        for sources in (None, "index", ["index"], set(), {"index", " "}, {"index", 1}, {"Index"}):
            with self.subTest(sources=sources):
                self.assertEqual(self.lookup([self.index], sources)["status"], "no-snapshot")
        missing = self.index.copy()
        del missing["source"]
        result = self.lookup([missing, dict(self.index, source=[])], {"index"})
        self.assertEqual(result["status"], "no-snapshot")
        self.assertEqual(result["checks"], [])

    def test_selected_sources_do_not_grant_runs(self):
        grants = {tuple(self.scope.values()) + ("r",)}
        hidden = dict(self.index, run="private")
        result = self.lookup([hidden, self.index], {"index"}, run_grants=grants)
        self.assertEqual([c["analysis"] for c in result["checks"]], [self.index])
        self.assertEqual(self.lookup(None, {"index"}, run_grants=set()), {"status": "restricted"})

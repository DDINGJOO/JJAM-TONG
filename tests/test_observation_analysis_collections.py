"""#7 Select analysis recollections independently of trace collection times."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import lookup_observations


class ObservationAnalysisCollectionsTest(unittest.TestCase):
    scope = dict(org="lab", environment="qa", service="harbor", repository="charts",
                 commit="a", build="b", module="tides", method="Gauge.read()")
    trace = dict(scope, run="r", source="probe", target_at="5", collected_at="7",
                 index_digest="i", analyzer_version="2", schema_version="1", config="c")
    first = dict(trace, source="north", target_at="1", collected_at="2")
    second = dict(first, source="south", collected_at="4")
    pairs = frozenset({("north", "2"), ("south", "4")})

    def lookup(self, rows, **filters):
        filters.setdefault("analysis_source_collections", self.pairs)
        return lookup_observations([self.trace], rows, organization="lab", **filters)[0]

    def test_recollection_and_crossed_pairs_do_not_create_conflicts(self):
        rows = [self.first, dict(self.first, collected_at="4"), dict(self.second, collected_at="2")]
        unfiltered = lookup_observations([self.trace], rows, organization="lab")[0]
        self.assertEqual(unfiltered["status"], "conflict")
        match = self.lookup(rows, trace_source_collections={("probe", "7")})
        self.assertEqual(match["status"], "candidate")
        self.assertEqual(match["candidates"], [self.first])
        self.assertEqual(len(match["checks"]), 1)
        self.assertEqual(self.lookup(rows + [self.second])["status"], "conflict")

    def test_each_analysis_filter_intersects_the_selected_pairs(self):
        for filters in (dict(analysis_source="south"), dict(analysis_sources={"south"}),
                        dict(analysis_collected_at="4"), dict(analysis_source_targets={("south", "1")})):
            with self.subTest(filters=filters):
                result = self.lookup([self.first, self.second, dict(self.second, collected_at="2")],
                                     analysis_source_collections=set(self.pairs), **filters)
                self.assertEqual(result["status"], "candidate")
                self.assertEqual(result["candidates"], [self.second])

    def test_missing_or_invalid_fields_and_invalid_selection(self):
        missing = self.first.copy()
        del missing["collected_at"]
        result = self.lookup([missing, dict(self.first, source=[]), dict(self.first, collected_at={})])
        self.assertEqual(result["status"], "no-snapshot")
        valid = ("north", "2")
        for pairs in (None, set(), valid, [valid], {valid, ("south",)}, {valid, ("south", " ")},
                      {valid, ("south", 4)}, {valid, "ab"}, {("North", "2")}):
            with self.subTest(pairs=pairs):
                result = self.lookup([self.first], analysis_source_collections=pairs)
                self.assertEqual(result["status"], "no-snapshot")
                self.assertEqual(result["checks"], [])

    def test_grants_scope_and_mismatch(self):
        self.assertEqual(self.lookup(None, run_grants=set()), {"status": "restricted"})
        grants = {tuple(self.scope.values()) + ("r",)}
        result = self.lookup([dict(self.first, run="other"), dict(self.first, org="elsewhere"),
                              dict(self.second, config="changed")], run_grants=grants)
        self.assertEqual(result["status"], "mismatch")
        self.assertEqual([check["differences"] for check in result["checks"]], [["config"]])

    def test_visibility_uses_known_ticks_only_for_selected_rows(self):
        rows = [dict(self.first, known_at=10), dict(self.first, collected_at="4"),
                dict(self.second, known_at=9)]
        result = self.lookup(rows, known_at=10, analysis_known_since=9)
        self.assertEqual(result["candidates"], [self.first])
        unknown = self.lookup(rows + [self.second], known_at=10)
        self.assertEqual(unknown["status"], "unknown")
        self.assertEqual(unknown["reason"], "missing-analysis-time")
        self.assertEqual(unknown["candidates"], [])
        self.assertEqual(self.lookup(rows, known_at=10, analysis_known_since=10),
                         {"status": "unknown", "reason": "invalid-cutoff"})

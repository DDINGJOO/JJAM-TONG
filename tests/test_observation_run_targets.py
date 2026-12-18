"""#7 Select a target time per analysis run, independent of collection time."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import lookup_observations


class ObservationRunTargetsTest(unittest.TestCase):
    scope = dict(org="lab", environment="dev", service="maps", repository="atlas",
                 commit="c", build="b", module="tiles", method="Tile.draw()")
    trace = dict(scope, run="one", source="probe", target_at="trace", collected_at="later",
                 index_digest="i", analyzer_version="2", schema_version="1", config="c")
    first = dict(trace, source="index", target_at="a", collected_at="batch")
    second = dict(first, run="two", target_at="b")
    pairs = frozenset({("one", "a"), ("two", "b")})

    def lookup(self, rows, **filters):
        filters.setdefault("analysis_run_targets", self.pairs)
        return lookup_observations([self.trace], rows, organization="lab", **filters)[0]

    def test_crossed_targets_in_one_collection(self):
        rows = [self.first, self.second, dict(self.first, target_at="b"),
                dict(self.second, target_at="a")]
        self.assertEqual(lookup_observations([self.trace], rows, organization="lab")[0]["status"],
                         "conflict")
        result = self.lookup(rows)
        self.assertEqual(result["status"], "candidate")
        self.assertEqual([check["analysis"] for check in result["checks"]], rows[:2])
        for filters in (dict(analysis_source_targets={("index", "b")}),
                        dict(analysis_run_collections={("two", "batch")}),
                        dict(analysis_target_at="b")):
            result = self.lookup(rows, analysis_run_targets=set(self.pairs), **filters)
            self.assertEqual(result["status"], "mismatch")
            self.assertEqual([check["differences"] for check in result["checks"]], [["run"]])

    def test_grants_and_missing_time_apply_to_selected_rows(self):
        self.assertEqual(self.lookup(None, run_grants=set()), {"status": "restricted"})
        grants = {tuple(self.scope.values()) + ("one",)}
        rows = [self.second, dict(self.first, target_at="b"), dict(self.first, known_at=3)]
        result = self.lookup(rows, run_grants=grants, known_at=3)
        self.assertEqual(result["candidates"], [self.first])
        self.assertEqual(self.lookup([self.second], run_grants=grants)["status"], "no-snapshot")
        self.assertEqual(self.lookup([self.first], known_at=3)["reason"], "missing-analysis-time")

    def test_missing_fields_and_invalid_pairs_select_nothing(self):
        missing = self.first.copy()
        del missing["target_at"]
        rows = [missing, dict(self.first, run=None), dict(self.first, target_at=[])]
        self.assertEqual(self.lookup(rows)["status"], "no-snapshot")
        valid = ("one", "a")
        for pairs in (None, set(), [valid], {valid, (" ", "b")}, {valid, ("two", 2)},
                      {valid, ("two",)}, {("one", "A")}):
            with self.subTest(pairs=pairs):
                self.assertEqual(self.lookup([self.first], analysis_run_targets=pairs)["status"],
                                 "no-snapshot")

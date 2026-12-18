"""#7 Pin a separate analysis collection for each run from one source."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import lookup_observations


class ObservationRunCollectionsTest(unittest.TestCase):
    scope = dict(org="lab", environment="dev", service="press", repository="letters",
                 commit="c", build="b", module="layout", method="Page.render()")
    trace = dict(scope, run="one", source="probe", target_at="t", collected_at="later",
                 index_digest="i", analyzer_version="2", schema_version="1", config="c")
    first = dict(trace, source="index", collected_at="a")
    second = dict(first, run="two", collected_at="b")
    pairs = frozenset({("one", "a"), ("two", "b")})

    def lookup(self, rows, **filters):
        filters.setdefault("analysis_run_collections", self.pairs)
        return lookup_observations([self.trace], rows, organization="lab", **filters)[0]

    def test_crossed_recollections_and_filter_intersection(self):
        rows = [self.first, self.second, dict(self.first, collected_at="b"),
                dict(self.second, collected_at="a")]
        self.assertEqual(lookup_observations([self.trace], rows, organization="lab")[0]["status"],
                         "conflict")
        result = self.lookup(rows)
        self.assertEqual(result["status"], "candidate")
        self.assertEqual([check["analysis"] for check in result["checks"]], rows[:2])
        for filters in (dict(analysis_source_collections={("index", "b")}),
                        dict(analysis_collected_at="b")):
            result = self.lookup(rows, analysis_run_collections=set(self.pairs), **filters)
            self.assertEqual(result["status"], "mismatch")
            self.assertEqual([check["differences"] for check in result["checks"]], [["run"]])

    def test_grants_and_visibility(self):
        self.assertEqual(self.lookup(None, run_grants=set()), {"status": "restricted"})
        grants = {tuple(self.scope.values()) + ("one",)}
        result = self.lookup([self.second, dict(self.first, collected_at="b"),
                              dict(self.first, known_at=3)], run_grants=grants, known_at=3)
        self.assertEqual(result["candidates"], [self.first])
        self.assertEqual(self.lookup([self.second], run_grants=grants)["status"], "no-snapshot")
        self.assertEqual(self.lookup([self.first], known_at=3)["reason"], "missing-analysis-time")

    def test_missing_fields_and_invalid_pairs_select_nothing(self):
        missing = self.first.copy()
        del missing["run"]
        rows = [missing, dict(self.first, run=[]), dict(self.first, collected_at=None)]
        self.assertEqual(self.lookup(rows)["status"], "no-snapshot")
        valid = ("one", "a")
        for pairs in (None, set(), [valid], {valid, (" ", "b")}, {valid, ("two", 2)},
                      {valid, ("two",)}, {("One", "a")}):
            with self.subTest(pairs=pairs):
                self.assertEqual(self.lookup([self.first], analysis_run_collections=pairs)["status"],
                                 "no-snapshot")

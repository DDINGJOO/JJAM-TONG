"""#7 Select reindexed analyses by their source and index digest together."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import lookup_observations


class AnalysisSourceIndexesTest(unittest.TestCase):
    scope = dict(org="oak", environment="lab", service="ledger", repository="books",
                 commit="c", build="b", module="core", method="Entry.sum()")
    trace = dict(scope, source="probe", run="r", index_digest="i1", config="full",
                 analyzer_version="2", schema_version="1", target_at="3", collected_at="4")
    first = dict(trace, source="local")
    second = dict(trace, source="archive", index_digest="i2")
    pairs = frozenset({("local", "i1"), ("archive", "i2")})

    def lookup(self, rows, **filters):
        filters.setdefault("analysis_source_indexes", self.pairs)
        return lookup_observations([self.trace], rows, organization="oak", **filters)[0]

    def test_only_selected_pairs_participate_in_conflicts_and_comparisons(self):
        crossed = [dict(self.first, source="archive"), dict(self.second, source="local")]
        rows = [self.first, *crossed, self.second]
        default, = lookup_observations([self.trace], rows, organization="oak")
        self.assertEqual(len(default["checks"]), 4)
        result = self.lookup(iter(rows))
        self.assertEqual(result["status"], "conflict")
        self.assertEqual([c["analysis"] for c in result["checks"]], [self.first, self.second])
        self.assertEqual(self.lookup(crossed)["status"], "no-snapshot")
        selected = self.lookup(rows, analysis_run_indexes={("r", "i1")})
        self.assertEqual(selected["status"], "candidate")
        self.assertEqual(selected["candidates"], [self.first])
        other = self.lookup(rows, analysis_source="archive", analysis_source_indexes=set(self.pairs))
        self.assertEqual(other["status"], "mismatch")
        self.assertEqual(other["checks"][0]["differences"], ["index_digest"])
        self.assertEqual(self.lookup(rows, analysis_source="archive",
                                     index_digest="i1")["status"], "no-snapshot")

    def test_grants_and_missing_time(self):
        self.assertEqual(self.lookup(None, run_grants=set()), {"status": "restricted"})
        grants = {tuple(self.scope.values()) + ("r",)}
        denied = dict(self.first, run="private")
        self.assertEqual(self.lookup([denied], run_grants=grants)["status"], "no-snapshot")
        missing = self.lookup([self.first], run_grants=grants, known_at=5)
        self.assertEqual((missing["status"], missing["reason"]), ("unknown", "missing-analysis-time"))
        rows = [dict(self.first, known_at=5), dict(self.first, index_digest="i2")]
        self.assertEqual(self.lookup(rows, run_grants=grants, known_at=5)["status"], "candidate")

    def test_missing_fields_and_invalid_pairs_select_nothing(self):
        empty = self.lookup([])
        self.assertEqual(empty["status"], "no-snapshot")
        for key in ("source", "index_digest"):
            missing = self.first.copy()
            del missing[key]
            self.assertEqual(self.lookup([missing, dict(self.first, **{key: []})]), empty)
        valid = ("local", "i1")
        for pairs in (None, set(), [valid], {valid, ("archive",)}, {valid, (" ", "i2")},
                      {valid, ("archive", " ")}, {valid, ("archive", 2)}, {("local", "I1")}):
            with self.subTest(pairs=pairs):
                self.assertEqual(self.lookup([self.first], analysis_source_indexes=pairs), empty)

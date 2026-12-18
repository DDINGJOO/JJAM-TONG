"""#7 Match each analysis run to its own source before comparing observations."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import lookup_observations


class ObservationRunSourcesTest(unittest.TestCase):
    scope = dict(org="lab", environment="test", service="maps", repository="atlas",
                 commit="c", build="b", module="terrain", method="Tile.draw()")
    trace = dict(scope, run="north", source="probe", target_at="t", collected_at="u",
                 index_digest="i", analyzer_version="1", schema_version="2", config="v")
    first = dict(trace, source="archive")
    second = dict(trace, run="south", source="live")
    pairs = frozenset({("north", "archive"), ("south", "live")})

    def lookup(self, rows, **filters):
        filters.setdefault("analysis_run_sources", self.pairs)
        return lookup_observations([self.trace], rows, organization="lab", **filters)[0]

    def test_crossed_sources_do_not_conflict_or_supply_missing_candidates(self):
        crossed = [dict(self.first, source="live"), dict(self.second, source="archive")]
        rows = [self.first, self.second, *crossed]
        unfiltered = lookup_observations([self.trace], rows, organization="lab")
        self.assertEqual(unfiltered[0]["status"], "conflict")
        result = self.lookup(rows)
        self.assertEqual(result["status"], "candidate")
        self.assertEqual([check["analysis"] for check in result["checks"]], rows[:2])
        self.assertEqual(self.lookup(crossed)["status"], "no-snapshot")
        result = self.lookup(rows, analysis_run_sources=set(self.pairs), analysis_sources={"live"})
        self.assertEqual(result["status"], "mismatch")
        self.assertEqual([check["differences"] for check in result["checks"]], [["run"]])

    def test_run_grants_and_missing_time(self):
        self.assertEqual(self.lookup(None, run_grants=set()), {"status": "restricted"})
        grants = {tuple(self.scope.values()) + ("north",)}
        self.assertEqual(self.lookup([self.second], run_grants=grants)["status"], "no-snapshot")
        rows = [dict(self.first, source="live"), dict(self.first, known_at=4)]
        self.assertEqual(self.lookup(rows, run_grants=grants, known_at=4)["candidates"], [self.first])
        result = self.lookup([self.first], known_at=4)
        self.assertEqual((result["status"], result["reason"]), ("unknown", "missing-analysis-time"))

    def test_missing_fields_and_invalid_sets_select_no_analyses(self):
        rows = [dict(self.first, source=[]), dict(self.first, run=None)]
        for field in ("source", "run"):
            row = self.first.copy()
            del row[field]
            rows.append(row)
        self.assertEqual(self.lookup(rows)["status"], "no-snapshot")
        valid = ("north", "archive")
        for pairs in (None, set(), [valid], {valid, ("south",)}, {valid, (" ", "live")},
                      {valid, ("south", 1)}, {("north", "Archive")}):
            with self.subTest(pairs=pairs):
                result = self.lookup([self.first], analysis_run_sources=pairs)
                self.assertEqual(result["status"], "no-snapshot")
                self.assertEqual(result["checks"], [])

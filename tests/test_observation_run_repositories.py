"""#7 Keep analysis runs paired with their repositories across shared commits."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import lookup_observations


class ObservationRunRepositoriesTest(unittest.TestCase):
    scope = dict(org="port", environment="qa", service="cargo", repository="fleet/core",
                 commit="revA", build="daily", module="dock", method="Ship.load()")
    trace = dict(scope, run="north", source="probe", target_at="1", collected_at="3",
                 index_digest="i", analyzer_version="1", schema_version="2", config="base")
    first = dict(trace, source="index")
    second = dict(first, run="south", repository="yard/core")
    pairs = frozenset({("north", "fleet/core"), ("south", "yard/core")})

    def lookup(self, rows, **filters):
        filters.setdefault("analysis_run_repositories", self.pairs)
        return lookup_observations([self.trace], rows, organization="port", **filters)[0]

    def test_crossed_repositories_and_commit_intersection(self):
        crossed = [dict(self.first, run="south"), dict(self.second, run="north")]
        rows = [self.first, self.second, *crossed]
        default, = lookup_observations([self.trace], rows, organization="port")
        self.assertEqual(len(default["checks"]), 4)
        result = self.lookup(rows)
        self.assertEqual(result["status"], "candidate")
        self.assertEqual([check["analysis"] for check in result["checks"]], rows[:2])
        self.assertEqual(self.lookup(crossed)["status"], "no-snapshot")
        result = self.lookup(rows, analysis_run_repositories=set(self.pairs),
                             analysis_run_commits={("south", "revA")})
        self.assertEqual(result["status"], "mismatch")
        self.assertEqual([check["analysis"] for check in result["checks"]], [self.second])

    def test_grants_and_missing_time(self):
        self.assertEqual(self.lookup(None, run_grants=set()), {"status": "restricted"})
        grants = {tuple(self.scope.values()) + ("north",)}
        self.assertEqual(self.lookup([self.second], run_grants=grants)["status"], "no-snapshot")
        result = self.lookup([self.first], run_grants=grants, known_at=5)
        self.assertEqual((result["status"], result["reason"]), ("unknown", "missing-analysis-time"))

    def test_missing_fields_and_invalid_pairs(self):
        rows = [dict(self.first, repository=[]), dict(self.first, run=None)]
        for key in ("run", "repository"):
            rows.append({k: v for k, v in self.first.items() if k != key})
        self.assertEqual(self.lookup(rows)["status"], "no-snapshot")
        valid = ("north", "fleet/core")
        for pairs in (None, set(), [valid], {valid, ("south",)}, {valid, ("south", " ")},
                      {valid, (1, "yard/core")}, {("north", "Fleet/core")}):
            with self.subTest(pairs=pairs):
                result = self.lookup([self.first], analysis_run_repositories=pairs)
                self.assertEqual(result["status"], "no-snapshot")
                self.assertEqual(result["checks"], [])

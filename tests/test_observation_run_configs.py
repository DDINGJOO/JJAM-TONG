"""#7 Select analysis configurations independently for each run."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import lookup_observations


class ObservationRunConfigsTest(unittest.TestCase):
    scope = dict(org="lake", environment="qa", service="weather", repository="sky",
                 commit="c", build="b", module="wind", method="Wind.read()")
    trace = dict(scope, run="one", config="local", source="probe", target_at="t",
                 collected_at="u", index_digest="i", analyzer_version="1", schema_version="2")
    first = dict(trace, source="index")
    second = dict(first, run="two", config="full")
    pairs = frozenset({("one", "local"), ("two", "full")})

    def lookup(self, rows, **filters):
        filters.setdefault("analysis_run_configs", self.pairs)
        return lookup_observations([self.trace], rows, organization="lake", **filters)[0]

    def test_swapped_configs_and_module_intersection(self):
        swapped = [dict(self.first, config="full"), dict(self.second, config="local")]
        rows = [self.first, *swapped, self.second]
        default, = lookup_observations([self.trace], rows, organization="lake")
        self.assertEqual(default["status"], "conflict")
        result = self.lookup(iter(rows))
        self.assertEqual(result["status"], "candidate")
        self.assertEqual([c["analysis"] for c in result["checks"]], [self.first, self.second])
        self.assertEqual(self.lookup(swapped)["status"], "no-snapshot")
        result = self.lookup(rows, analysis_run_configs=set(self.pairs),
                             analysis_run_modules={("two", "wind")})
        self.assertEqual(result["status"], "mismatch")
        self.assertEqual([c["analysis"] for c in result["checks"]], [self.second])

    def test_grants_and_missing_time(self):
        self.assertEqual(self.lookup(None, run_grants=set()), {"status": "restricted"})
        grants = {tuple(self.scope.values()) + ("one",)}
        self.assertEqual(self.lookup([self.second], run_grants=grants)["status"], "no-snapshot")
        result = self.lookup([self.first], run_grants=grants, known_at=2)
        self.assertEqual((result["status"], result["reason"]), ("unknown", "missing-analysis-time"))

    def test_missing_fields_and_invalid_pairs(self):
        rows = [dict(self.first, config=[]), dict(self.first, run=None)]
        for field in ("run", "config"):
            rows.append({k: v for k, v in self.first.items() if k != field})
        self.assertEqual(self.lookup(rows)["status"], "no-snapshot")
        valid = ("one", "local")
        for pairs in (None, set(), [valid], {valid, ("two",)}, {valid, ("two", " ")},
                      {valid, (1, "full")}, {("one", "Local")}):
            with self.subTest(pairs=pairs):
                result = self.lookup([self.first], analysis_run_configs=pairs)
                self.assertEqual(result["status"], "no-snapshot")
                self.assertEqual(result["checks"], [])

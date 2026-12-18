"""#7 Select schema versions per analysis run."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import lookup_observations


class ObservationRunSchemasTest(unittest.TestCase):
    scope = dict(org="atlas", environment="test", service="map", repository="tiles",
                 commit="c", build="b", module="render", method="Grid.draw()")
    trace = dict(scope, run="a", schema_version="s1", analyzer_version="v1",
                 source="probe", target_at="t", collected_at="u", index_digest="i", config="full")
    first = dict(trace, source="index")
    second = dict(first, run="b", schema_version="s2")
    pairs = frozenset({("a", "s1"), ("b", "s2")})

    def lookup(self, rows, **filters):
        filters.setdefault("analysis_run_schemas", self.pairs)
        return lookup_observations([self.trace], rows, organization="atlas", **filters)[0]

    def test_pairs_intersect_before_conflict_detection(self):
        swapped = [dict(self.first, schema_version="s2"), dict(self.second, schema_version="s1")]
        rows = [*swapped, self.first, self.second]
        default, = lookup_observations([self.trace], rows, organization="atlas")
        self.assertEqual(default["status"], "conflict")
        selected = self.lookup(iter(rows))
        self.assertEqual(selected["status"], "candidate")
        self.assertEqual([c["analysis"] for c in selected["checks"]], [self.first, self.second])
        self.assertEqual(self.lookup(swapped)["status"], "no-snapshot")
        result = self.lookup(rows, analysis_run_schemas=set(self.pairs),
                             analysis_run_analyzers={("b", "v1")})
        self.assertEqual(result["status"], "mismatch")
        self.assertEqual([c["analysis"] for c in result["checks"]], [self.second])
        result = self.lookup(rows, schema_version="s1")
        self.assertEqual([c["analysis"] for c in result["checks"]], [self.first])

    def test_grants_and_time_apply_to_selected_history(self):
        self.assertEqual(self.lookup(None, run_grants=set()), {"status": "restricted"})
        grants = {tuple(self.scope.values()) + ("a",)}
        self.assertEqual(self.lookup([self.second], run_grants=grants)["status"], "no-snapshot")
        result = self.lookup([self.first], run_grants=grants, known_at=3)
        self.assertEqual((result["status"], result["reason"]), ("unknown", "missing-analysis-time"))
        rows = [dict(self.first, schema_version="s2"), dict(self.first, known_at=3)]
        self.assertEqual(self.lookup(rows, known_at=3)["status"], "candidate")

    def test_missing_fields_and_invalid_pairs_select_nothing(self):
        rows = [dict(self.first, schema_version=[]), dict(self.first, run=None)]
        for field in ("run", "schema_version"):
            rows.append({k: v for k, v in self.first.items() if k != field})
        self.assertEqual(self.lookup(rows)["status"], "no-snapshot")
        valid = ("a", "s1")
        for pairs in (None, set(), [valid], {valid, ("b",)}, {valid, ("b", " ")},
                      {valid, (1, "s2")}, {("a", "S1")}):
            with self.subTest(pairs=pairs):
                result = self.lookup([self.first], analysis_run_schemas=pairs)
                self.assertEqual(result["status"], "no-snapshot")
                self.assertEqual(result["checks"], [])

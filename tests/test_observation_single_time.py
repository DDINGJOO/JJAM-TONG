"""#7. A single trace queries only analysis history known at the requested tick."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import lookup_observation


class SingleObservationTimeTest(unittest.TestCase):
    def setUp(self):
        self.trace = dict(
            org="studio", environment="test", service="render", repository="graphics",
            commit="def", build="cpu", module="src/image", method="Tile.draw()",
            run="a", index_digest="v1", analyzer_version="1", schema_version="2",
            config="all", source="span/1", target_at="7", collected_at="8",
        )
        self.row = dict(self.trace, source="index/3", known_at=10)

    def test_conflict_starts_when_the_second_record_becomes_known(self):
        rows = [dict(self.row, known_at=12, index_digest="v2"), self.row]
        self.assertEqual(lookup_observation(self.trace, rows, known_at=9)["status"], "no-snapshot")
        result = lookup_observation(self.trace, rows, known_at=10)
        self.assertEqual(result["status"], "candidate")
        self.assertEqual([item["known_at"] for item in result["checks"]], [10])
        self.assertEqual(lookup_observation(self.trace, rows, known_at=12)["status"], "conflict")
        self.assertEqual(lookup_observation(self.trace, rows)["status"], "conflict")

    def test_reused_run_in_another_build_cannot_conflict_or_obscure_history(self):
        other = dict(self.row, build="gpu")
        rows = [other, dict(other, known_at=None), self.row]
        result = lookup_observation(self.trace, rows, known_at=10)
        self.assertEqual(result, lookup_observation(self.trace, [self.row], known_at=10))
        self.assertEqual(result["status"], "candidate")

    def test_unknown_time_cannot_confirm_a_candidate(self):
        for row in (None, dict(self.row, known_at=True), dict(self.trace, source="index/4")):
            with self.subTest(row=row):
                result = lookup_observation(self.trace, [self.row, row], known_at=10)
                self.assertEqual(result["status"], "unknown")
                self.assertEqual(result["reason"], "missing-analysis-time")
                self.assertEqual(result["candidates"], [])
        invalid = lookup_observation(self.trace, [self.row], known_at=False)
        self.assertEqual(invalid["reason"], "invalid-cutoff")

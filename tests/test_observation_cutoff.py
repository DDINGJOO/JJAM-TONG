"""#7 Analysis availability is independent of trace and collection labels."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import lookup_observations


class ObservationCutoffTest(unittest.TestCase):
    trace = dict(org="arc", environment="lab", service="map", repository="tiles",
                 commit="abc", build="arm", module="layers", method="Road.draw()",
                 run="r", index_digest="a", analyzer_version="3", schema_version="1",
                 config="base", source="span", target_at="event", collected_at="later")

    def lookup(self, rows, **options):
        return lookup_observations([self.trace], rows, organization="arc", **options)[0]

    def test_future_conflict_is_invisible_until_its_tick(self):
        rows = [dict(self.trace, known_at=4), dict(self.trace, known_at=5, index_digest="b")]
        self.assertEqual(self.lookup(rows, known_at=3)["status"], "no-snapshot")
        result = self.lookup(rows, known_at=4)
        self.assertEqual(result["status"], "candidate")
        self.assertEqual([c["known_at"] for c in result["checks"]], [4])
        self.assertEqual(result["candidates"][0]["collected_at"], "later")
        self.assertEqual(self.lookup(rows, known_at=5)["status"], "conflict")

    def test_undated_history_and_invalid_cutoff_cannot_confirm_a_match(self):
        self.assertEqual(self.lookup([self.trace])["status"], "candidate")
        dated = dict(self.trace, known_at=0)
        for row in (self.trace, dict(self.trace, known_at=True), dict(self.trace, known_at="0")):
            result = self.lookup([dated, row], known_at=0)
            self.assertEqual((result["status"], result["candidates"]), ("unknown", []))
        self.assertEqual(self.lookup([dated], known_at=False)["status"], "unknown")

    def test_unrelated_history_does_not_obscure_a_known_match(self):
        other = dict(self.trace, org="west")
        rows = [other, dict(self.trace, method="Road.draw(int)"), dict(self.trace, known_at=2)]
        local, denied = lookup_observations([self.trace, other], iter(rows),
                                            organization="arc", known_at=2)
        self.assertEqual((local["status"], len(local["checks"])), ("candidate", 1))
        self.assertEqual(denied, {"status": "restricted"})

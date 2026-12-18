"""#7. Compare analyses newly known within independent run windows."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import compare_analysis_runs


class ObservationDeltaSinceTest(unittest.TestCase):
    scope = dict(org="lab", environment="dev", service="audio", repository="studio",
                 commit="c", build="b", module="mix", method="Track.play()")
    old = dict(scope, run="one", index_digest="i", analyzer_version="1",
               schema_version="2", config="a", source="index", target_at="0",
               collected_at="1", known_at=1)
    new = dict(old, run="two", config="b", known_at=5)

    def compare(self, rows, **options):
        return compare_analysis_runs(self.scope, rows, organization="lab",
                                     before="one", after="two", **options)

    def test_exclude_lower_ticks_before_detecting_conflicts(self):
        rows = [dict(self.old, known_at=0, config="early"), self.old,
                dict(self.new, known_at=4, config="early"), self.new]
        options = dict(known_at=5, before_known_at=1, after_known_at=7,
                       before_known_since=0, after_known_since=4)
        result = self.compare(iter(rows), **options)
        self.assertEqual(result["status"], "compared")
        self.assertEqual(result["changes"], {"config": {"before": "a", "after": "b"}})
        self.assertEqual(self.compare(rows[:3], **options)["after"]["status"], "no-snapshot")
        options["after_known_since"] = 3
        self.assertEqual(self.compare(rows, **options)["after"]["status"], "conflict")

    def test_only_bounded_run_requires_known_time(self):
        undated = self.new.copy()
        del undated["known_at"]
        rows = [self.old, undated]
        self.assertEqual(self.compare(rows, before_known_since=0, before_known_at=1)["status"],
                         "compared")
        result = self.compare(rows + [self.new], known_at=5, after_known_since=4)
        self.assertEqual(result["after"]["reason"], "missing-analysis-time")
        self.assertEqual((result["status"], result["changes"]), ("unknown", {}))

    def test_validate_after_grants_and_before_reading_rows(self):
        grants = {tuple(self.scope.values()) + ("one",)}
        for side, other in (("before", "after"), ("after", "before")):
            for since, bounds in ((0, {other + "_known_at": 5}), (False, {"known_at": 5}),
                                  ("1", {"known_at": 5}), (5, {"known_at": 5, side + "_known_at": 6}),
                                  (4, {"known_at": 5, side + "_known_at": 3})):
                options = {side + "_known_since": since, **bounds}
                self.assertEqual(self.compare(None, run_grants=grants, **options),
                                 {"status": "restricted"})
                self.assertEqual(self.compare(None, **options),
                                 {"status": "unknown", "reason": "invalid-cutoff", "changes": {}})

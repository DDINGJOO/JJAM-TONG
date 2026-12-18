"""#7. Select independently configured analyses, including a reused run ID."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import compare_analysis_runs


class ObservationDeltaConfigTest(unittest.TestCase):
    scope = dict(org="lab", environment="qa", service="notes", repository="paper",
                 commit="c", build="b", module="sync/jobs", method="Copy.run()")
    old = dict(scope, run="a", index_digest="i", analyzer_version="1",
               schema_version="s", config="base", source="local",
               target_at="1", collected_at="2", known_at=3)
    new = dict(old, config="expanded", known_at=6)
    pins = dict(before_config="base", after_config="expanded")

    def compare(self, rows, after="a", **options):
        return compare_analysis_runs(self.scope, rows, organization="lab",
                                     before="a", after=after, **options)

    def test_reused_run_preserves_independent_windows_and_filters(self):
        rows = [self.new, self.old, dict(self.new, config="other", known_at=None),
                dict(self.new, schema_version="other")]
        options = dict(self.pins, before_known_at=3, after_known_since=3, known_at=6)
        result = self.compare(rows, **options)
        self.assertEqual(result["after"]["status"], "conflict")
        self.assertEqual(result["changes"], {})
        options["after_schema_version"] = "s"
        result = self.compare(iter(rows), **options)
        self.assertEqual(result["status"], "compared")
        self.assertEqual(result["changes"], {"config": {"before": "base", "after": "expanded"}})
        self.assertEqual(self.compare(rows[1:], **options)["after"]["status"], "no-snapshot")
        result = self.compare([self.old, dict(self.new, known_at=None)], **options)
        self.assertEqual(result["before"]["status"], "candidate")
        self.assertEqual(result["after"]["reason"], "missing-analysis-time")

    def test_reused_run_requires_distinct_explicit_configs(self):
        for options in ({}, dict(before_config="base"), dict(self.pins, after_config="base"),
                        dict(self.pins, before_config=None)):
            self.assertEqual(self.compare(None, **options)["status"], "unknown")

    def test_distinct_runs_missing_invalid_and_ungranted(self):
        rows = [self.old, dict(self.new, run="b")]
        for side, row in zip(("before", "after"), rows):
            for value in (None, "", " ", 1, row["config"] + " "):
                result = self.compare(rows, after="b", **{side + "_config": value})
                self.assertEqual(result[side]["status"], "no-snapshot")
                self.assertEqual(result["changes"], {})
            grant = tuple(self.scope.values()) + (row["run"],)
            self.assertEqual(self.compare(None, after="b", run_grants={grant}, **self.pins),
                             {"status": "restricted"})
        del rows[1]["config"]
        self.assertEqual(self.compare(rows, after="b")["after"]["missing"], ["config"])
        self.assertEqual(self.compare(rows, after="b", **self.pins)["status"], "no-snapshot")

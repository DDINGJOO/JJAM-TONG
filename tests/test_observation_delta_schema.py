"""#7. Compare runs under independent schema and analyzer constraints."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import compare_analysis_runs


class ObservationDeltaSchemaTest(unittest.TestCase):
    scope = dict(org="maps", environment="qa", service="atlas", repository="tiles",
                 commit="a", build="b", module="lib/grid", method="Grid.draw()")
    old = dict(scope, run="first", index_digest="d", analyzer_version="v1",
               schema_version="s1", config="base", source="cache",
               target_at="1", collected_at="2", known_at=3)
    new = dict(old, run="second", schema_version="s2", known_at=5)
    pins = dict(before_schema_version="s1", after_schema_version="s2")

    def compare(self, rows, **options):
        return compare_analysis_runs(self.scope, rows, organization="maps",
                                     before="first", after="second", **options)

    def test_filters_intersect_on_each_record(self):
        rows = [self.old, dict(self.old, schema_version="s2", known_at=None),
                self.new, dict(self.new, schema_version="s1"),
                dict(self.new, analyzer_version="v2")]
        self.assertEqual(self.compare(rows, before_schema_version="s1")["after"]["status"],
                         "conflict")
        self.assertEqual(self.compare(rows, after_schema_version="s2")["before"]["status"],
                         "conflict")
        self.assertEqual(self.compare(rows, **self.pins)["after"]["status"], "conflict")
        options = dict(self.pins, after_analyzer_version="v1", known_at=5)
        result = self.compare(iter(rows), **options)
        self.assertEqual(result["status"], "compared")
        self.assertEqual(result["changes"], {"schema_version": {"before": "s1", "after": "s2"}})
        rows.remove(self.new)
        self.assertEqual(self.compare(rows, **options)["after"]["status"], "no-snapshot")

    def test_missing_and_invalid_schema_versions(self):
        for side, row in (("before", self.old), ("after", self.new)):
            key = side + "_schema_version"
            for value in (None, "", " ", 1, row["schema_version"] + " "):
                result = self.compare([self.old, self.new], **{key: value})
                self.assertEqual(result[side]["status"], "no-snapshot")
                self.assertEqual(result["changes"], {})
            incomplete = row.copy()
            del incomplete["schema_version"]
            rows = [incomplete, self.new if side == "before" else self.old]
            self.assertEqual(self.compare(rows)[side]["missing"], ["schema_version"])
            self.assertEqual(self.compare(rows, **self.pins)[side]["status"], "no-snapshot")

    def test_grants_and_visibility_still_apply(self):
        grants = {tuple(self.scope.values()) + (run,) for run in ("first", "second")}
        for grant in grants:
            self.assertEqual(self.compare(None, run_grants={grant}, **self.pins),
                             {"status": "restricted"})
        options = dict(self.pins, run_grants=grants, known_at=4)
        result = self.compare([self.old, self.new], **options)
        self.assertEqual(result["after"]["status"], "no-snapshot")
        result = self.compare([self.old, dict(self.new, known_at=None)], **options)
        self.assertEqual(result["after"]["reason"], "missing-analysis-time")

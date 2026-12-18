"""#7. Select analysis sources independently within the common filter."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import compare_analysis_runs


class ObservationDeltaSourcesTest(unittest.TestCase):
    scope = dict(org="studio", environment="qa", service="render", repository="film",
                 commit="c", build="b", module="media/frames", method="Frame.draw()")
    old = dict(scope, run="left", source="archive", index_digest="i", analyzer_version="1",
               schema_version="2", config="a", target_at="3", collected_at="4", known_at=5)
    new = dict(old, run="right", source="live", config="b")
    sources = dict(before_source="archive", after_source="live")

    def compare(self, rows, **options):
        return compare_analysis_runs(self.scope, rows, organization="studio",
                                     before="left", after="right", **options)

    def test_opposite_sources_do_not_create_conflicts_or_time_uncertainty(self):
        other = [dict(self.old, source="live", config="x"),
                 dict(self.new, source="archive", known_at=None)]
        rows = [self.new, *other, self.old]
        for cutoff in (None, 5):
            result = self.compare(iter(rows), known_at=cutoff, **self.sources)
            self.assertEqual(result["status"], "compared")
            self.assertEqual(result["changes"], {"config": {"before": "a", "after": "b"}})
        self.assertEqual(self.compare(other, **self.sources)["status"], "no-snapshot")

    def test_common_filter_still_applies_to_each_selected_run(self):
        for common, excluded in (("archive", "after"), ("live", "before")):
            result = self.compare([self.old, self.new], analysis_source=common, **self.sources)
            self.assertEqual(result[excluded]["status"], "no-snapshot")
            self.assertEqual(result["changes"], {})

    def test_one_sided_filter_requires_an_exact_nonblank_source(self):
        for side, row in (("before", self.old), ("after", self.new)):
            key = side + "_source"
            rows = [self.old, self.new]
            self.assertEqual(self.compare(rows, **{key: row["source"]})["status"], "compared")
            for invalid in (None, " ", False, row["source"] + " "):
                result = self.compare(rows, **{key: invalid})
                self.assertEqual(result[side]["status"], "no-snapshot")
            missing = row.copy()
            del missing["source"]
            result = self.compare([missing], **self.sources)
            self.assertEqual(result[side]["status"], "no-snapshot")

    def test_both_run_grants_required_before_reading_rows(self):
        for run in ("left", "right"):
            grants = {tuple(self.scope.values()) + (run,)}
            self.assertEqual(self.compare(None, run_grants=grants, **self.sources),
                             {"status": "restricted"})

"""#7 Limit traces and analysis history to the selected repository."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import lookup_observations


class ObservationRepositoryTest(unittest.TestCase):
    trace = dict(org="lab", environment="dev", service="map", repository="atlas/tiles",
                 commit="c", build="shared", module="core", method="Tile.draw()",
                 run="r", index_digest="i", analyzer_version="1", schema_version="2",
                 config="base", source="span", target_at="1", collected_at="2")
    other = dict(trace, repository="archive/tiles")
    analysis = dict(trace, source="index")

    def test_repository_filters_both_inputs_alongside_module(self):
        missing = self.trace.copy()
        del missing["repository"]
        traces = [self.trace, self.other, missing, dict(self.trace, module="preview")]
        rows = [self.analysis, dict(self.other, source="archive-index"), missing, traces[-1]]
        options = dict(organization="lab", module="core")
        result, *hidden = lookup_observations(traces, iter(rows), repository="atlas/tiles", **options)
        self.assertEqual(hidden, [{"status": "restricted"}] * 3)
        self.assertEqual(result, lookup_observations([self.trace], [self.analysis], **options)[0])
        default = lookup_observations(traces, rows, **options)
        self.assertEqual(len(default[0]["checks"]), 3)
        self.assertEqual(default[1]["status"], "candidate")
        self.assertEqual(default[2]["status"], "unknown")

    def test_invalid_or_nonmatching_repository(self):
        for repository in (None, "", " ", False, 4, "Atlas/tiles", "atlas/tiles ", "tiles"):
            with self.subTest(repository=repository):
                result = lookup_observations([self.trace], [self.analysis],
                                             organization="lab", repository=repository)
                self.assertEqual(result, [{"status": "restricted"}])

    def test_repository_intersects_current_grants(self):
        grant = ("lab", "dev", "map", "atlas/tiles", "c", "shared", "core", "Tile.draw()", "r")
        grants = {grant, (*grant[:3], "archive/tiles", *grant[4:])}

        def read():
            return lookup_observations([self.trace, self.other], [self.other, dict(self.analysis, run="s")],
                                       organization="lab", repository="atlas/tiles", run_grants=grants)

        result, hidden = read()
        self.assertEqual(result["status"], "no-snapshot")
        self.assertEqual(result["checks"], [])
        self.assertEqual(hidden, {"status": "restricted"})
        grants.remove(grant)
        self.assertEqual(read(), [{"status": "restricted"}] * 2)

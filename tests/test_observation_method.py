"""#7 Scope batch traces and analysis history to an exact method."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import lookup_observations


class ObservationMethodTest(unittest.TestCase):
    trace = dict(org="atlas", environment="dev", service="maps", repository="geo",
                 commit="c", build="b", module="tiles", method="Tile.load(int)",
                 run="r", index_digest="i", analyzer_version="1", schema_version="2",
                 config="base", source="span", target_at="1", collected_at="2")
    overload = dict(trace, method="Tile.load()")

    def test_method_limits_traces_and_history_only_when_supplied(self):
        missing = self.trace.copy()
        del missing["method"]
        traces = [self.trace, self.overload, missing, dict(self.trace, module="cache")]
        history = [dict(row, source="index") for row in traces]
        options = dict(organization="atlas", module="tiles")
        visible, *hidden = lookup_observations(
            traces, iter(history), method="Tile.load(int)", **options)
        self.assertEqual(hidden, [{"status": "restricted"}] * 3)
        self.assertEqual(visible, lookup_observations(traces[:1], history[:1], **options)[0])
        default = lookup_observations(traces, history, **options)
        self.assertEqual([check["status"] for check in default[0]["checks"]],
                         ["candidate", "mismatch", "unknown"])
        self.assertEqual(default[1]["status"], "candidate")
        self.assertEqual(default[2]["status"], "unknown")

    def test_invalid_or_inexact_method(self):
        for method in (None, "", " ", False, 4, "tile.load(int)", "Tile.load(int) "):
            with self.subTest(method=method):
                result = lookup_observations([self.trace], [], organization="atlas", method=method)
                self.assertEqual(result, [{"status": "restricted"}])

    def test_method_intersects_current_run_grants(self):
        scope = ("atlas", "dev", "maps", "geo", "c", "b", "tiles")
        grant = (*scope, "Tile.load(int)", "r")
        grants = {grant, (*scope, "Tile.load()", "r")}

        def read():
            return lookup_observations(
                [self.trace, self.overload], [self.overload, dict(self.trace, run="private")],
                organization="atlas", method="Tile.load(int)", run_grants=grants)

        visible, hidden = read()
        self.assertEqual(visible["status"], "no-snapshot")
        self.assertEqual(visible["checks"], [])
        self.assertEqual(hidden, {"status": "restricted"})
        grants.remove(grant)
        self.assertEqual(read(), [{"status": "restricted"}] * 2)

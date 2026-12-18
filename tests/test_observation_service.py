"""#7 Scope traces and analysis history to the requested service."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import lookup_observations


class ObservationServiceTest(unittest.TestCase):
    trace = dict(org="studio", environment="dev", service="mix", repository="sound",
                 commit="c", build="shared", module="audio", method="Track.play()",
                 run="a", index_digest="i", analyzer_version="1", schema_version="2",
                 config="base", source="span", target_at="1", collected_at="2")
    other = dict(trace, service="record")
    analysis = dict(trace, source="index")

    def test_same_build_across_services(self):
        missing = self.trace.copy()
        del missing["service"]
        traces = [self.trace, self.other, missing, dict(self.trace, environment="prod")]
        rows = [self.analysis, dict(self.other, source="other-index"), missing, traces[-1]]
        result, *hidden = lookup_observations(traces, iter(rows), organization="studio",
                                              environment="dev", service="mix")
        self.assertEqual(hidden, [{"status": "restricted"}] * 3)
        self.assertEqual(result["status"], "candidate")
        self.assertEqual([c["analysis"]["source"] for c in result["checks"]], ["index"])
        default = lookup_observations(traces, rows, organization="studio", environment="dev")
        self.assertEqual(len(default[0]["checks"]), 3)
        self.assertEqual(default[1]["status"], "candidate")

    def test_invalid_or_nonmatching_service(self):
        for service in (None, "", " ", False, 4, "Mix", "mix "):
            with self.subTest(service=service):
                result = lookup_observations([self.trace], [self.analysis],
                                             organization="studio", service=service)
                self.assertEqual(result, [{"status": "restricted"}])

    def test_current_grants_still_required(self):
        grant = ("studio", "dev", "mix", "sound", "c", "shared", "audio", "Track.play()", "a")
        grants = {grant, (*grant[:2], "record", *grant[3:])}

        def read():
            return lookup_observations([self.trace, self.other], [self.analysis, self.other],
                                       organization="studio", service="mix", run_grants=grants)

        visible, hidden = read()
        self.assertEqual(visible["status"], "candidate")
        self.assertEqual(len(visible["checks"]), 1)
        self.assertEqual(hidden, {"status": "restricted"})
        grants.remove(grant)
        self.assertEqual(read(), [{"status": "restricted"}] * 2)

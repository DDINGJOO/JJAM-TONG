"""#7 Select an exact analysis configuration across traces and history."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import lookup_observations


class ObservationConfigTest(unittest.TestCase):
    trace = dict(org="lab", environment="test", service="ledger", repository="accounts",
                 commit="c", build="b", module="audit", method="Entry.read()",
                 run="R", index_digest="i", analyzer_version="a3", schema_version="s1",
                 config="base", source="span", target_at="1", collected_at="2")

    def test_config_intersects_schema_on_both_sides(self):
        missing = self.trace.copy()
        del missing["config"]
        traces = [self.trace, missing, dict(self.trace, config="base2"),
                  dict(self.trace, schema_version="s2")]
        history = [dict(row, source="index") for row in traces]
        options = dict(organization="lab", schema_version="s1")
        visible, *hidden = lookup_observations(traces, iter(history), config="base", **options)
        self.assertEqual(hidden, [{"status": "restricted"}] * 3)
        self.assertEqual(visible["status"], "candidate")
        self.assertEqual(visible, lookup_observations(traces[:1], history[:1], **options)[0])
        unfiltered, = lookup_observations(traces[:1], history, **options)
        self.assertEqual(unfiltered["status"], "conflict")
        self.assertEqual(len(unfiltered["checks"]), 3)

    def test_invalid_or_inexact_config(self):
        for config in (None, "", " ", False, 1, "BASE", "base "):
            with self.subTest(config=config):
                self.assertEqual(lookup_observations(
                    [self.trace], [], organization="lab", config=config),
                    [{"status": "restricted"}])

    def test_config_respects_current_grants(self):
        grants = {("lab", "test", "ledger", "accounts", "c", "b", "audit", "Entry.read()", "R")}
        options = dict(organization="lab", config="base", run_grants=grants)
        history = [dict(self.trace, config="other"), dict(self.trace, run="other")]
        result, = lookup_observations([self.trace], history, **options)
        self.assertEqual(result["status"], "no-snapshot")
        self.assertEqual(result["checks"], [])
        grants.clear()
        self.assertEqual(lookup_observations([self.trace], None, **options),
                         [{"status": "restricted"}])

"""#7 Scope batch traces and analysis history to a module within a build."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import lookup_observations


class ObservationModuleTest(unittest.TestCase):
    trace = dict(org="press", environment="dev", service="print", repository="pages",
                 commit="c", build="shared", module="core/layout", method="Page.draw()",
                 run="a", index_digest="i", analyzer_version="1", schema_version="2",
                 config="base", source="span", target_at="1", collected_at="2")
    other = dict(trace, module="layout")
    analysis = dict(trace, source="index")

    def test_module_limits_both_inputs_and_defaults_to_all(self):
        missing = self.trace.copy()
        del missing["module"]
        traces = [self.trace, self.other, missing, dict(self.trace, service="preview")]
        rows = [self.analysis, dict(self.other, source="other-index"), missing, traces[-1]]
        options = dict(organization="press", environment="dev", service="print")
        result, *hidden = lookup_observations(traces, iter(rows), module="core/layout", **options)
        self.assertEqual(hidden, [{"status": "restricted"}] * 3)
        self.assertEqual(result, lookup_observations([self.trace], [self.analysis], **options)[0])
        default = lookup_observations(traces, rows, **options)
        self.assertEqual(len(default[0]["checks"]), 3)
        self.assertEqual(default[1]["status"], "candidate")

    def test_invalid_or_nonmatching_module(self):
        for module in (None, "", " ", False, 4, "Core/layout", "core/layout "):
            with self.subTest(module=module):
                result = lookup_observations([self.trace], [self.analysis],
                                             organization="press", module=module)
                self.assertEqual(result, [{"status": "restricted"}])

    def test_module_intersects_current_grants(self):
        grant = ("press", "dev", "print", "pages", "c", "shared", "core/layout", "Page.draw()", "a")
        grants = {grant, (*grant[:6], "layout", *grant[7:])}

        def read():
            return lookup_observations([self.trace, self.other], [self.other],
                                       organization="press", module="core/layout", run_grants=grants)

        visible, hidden = read()
        self.assertEqual(visible["status"], "no-snapshot")
        self.assertEqual(visible["checks"], [])
        self.assertEqual(hidden, {"status": "restricted"})
        grants.remove(grant)
        self.assertEqual(read(), [{"status": "restricted"}] * 2)

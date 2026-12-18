"""#7 Select exact trace source and module pairs within a shared build."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import lookup_observations


class ObservationTraceSourceModulesTest(unittest.TestCase):
    trace = dict(org="port", environment="qa", service="cargo", repository="fleet",
                 commit="a", build="b", module="dock", method="Load.read()",
                 run="r", source="pier", target_at="1", collected_at="4",
                 index_digest="i", analyzer_version="2", schema_version="1", config="c")
    pairs = frozenset({("pier", "dock"), ("yard", "rail")})

    def test_shared_build_excludes_crossed_modules_and_keeps_analysis_history(self):
        traces = [self.trace, dict(self.trace, module="rail"), dict(self.trace, source="yard"),
                  dict(self.trace, source="yard", module="rail")]
        analysis = dict(self.trace, source="index")
        match, first, second, other = lookup_observations(
            traces, [analysis], organization="port", trace_source_modules=self.pairs,
            trace_source_builds={("pier", "b"), ("yard", "b")})
        self.assertEqual(match["status"], "candidate")
        self.assertEqual(match["candidates"], [analysis])
        self.assertEqual([first, second], [{"status": "restricted"}] * 2)
        self.assertEqual(other["status"], "mismatch")
        self.assertEqual(other["checks"][0]["differences"], ["module"])

    def test_intersection_with_scope_and_grants(self):
        for filters in (dict(run_grants=set()), dict(build="next"), dict(module="rail"),
                        dict(trace_sources={"yard"}),
                        dict(trace_source_builds={("pier", "next"), ("yard", "b")})):
            with self.subTest(filters=filters):
                self.assertEqual(lookup_observations(
                    [self.trace], [], organization="port", trace_source_modules=self.pairs,
                    **filters), [{"status": "restricted"}])

    def test_missing_or_invalid_trace_fields(self):
        for field in ("source", "module"):
            missing = self.trace.copy()
            del missing[field]
            self.assertEqual(lookup_observations(
                [missing, dict(self.trace, **{field: []})], [], organization="port",
                trace_source_modules=self.pairs), [{"status": "restricted"}] * 2)

    def test_invalid_selection_and_empty_history(self):
        valid = ("pier", "dock")
        for pairs in (None, [valid], set(), {valid, ("yard",)}, {valid, ("yard", " ")},
                      {valid, (1, "rail")}, {("pier", "Dock")}):
            with self.subTest(pairs=pairs):
                self.assertEqual(lookup_observations(
                    [self.trace], [], organization="port", trace_source_modules=pairs),
                    [{"status": "restricted"}])
        result = lookup_observations(
            [self.trace], [], organization="port", trace_source_modules={valid})
        self.assertEqual(result[0]["status"], "no-snapshot")

"""#7 Select exact trace source and build pairs across a rollout."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import lookup_observations


class ObservationTraceSourceBuildsTest(unittest.TestCase):
    trace = dict(org="lab", environment="qa", service="wind", repository="sensors",
                 commit="a", build="old", module="meter", method="Read.sample()",
                 run="r", source="east", target_at="1", collected_at="4",
                 index_digest="i", analyzer_version="2", schema_version="1", config="c")
    pairs = frozenset({("east", "old"), ("west", "new")})

    def test_crossed_builds_and_independent_analysis_history(self):
        traces = [self.trace, dict(self.trace, build="new"), dict(self.trace, source="west"),
                  dict(self.trace, source="west", build="new")]
        analysis = dict(self.trace, source="index")
        match, first, second, other = lookup_observations(
            traces, [analysis], organization="lab", trace_source_builds=self.pairs)
        self.assertEqual(match["status"], "candidate")
        self.assertEqual(match["candidates"], [analysis])
        self.assertEqual([first, second], [{"status": "restricted"}] * 2)
        self.assertEqual(other["status"], "mismatch")
        self.assertEqual(other["checks"][0]["differences"], ["build"])

    def test_missing_or_invalid_fields_and_denied_access(self):
        for field in ("source", "build"):
            missing = self.trace.copy()
            del missing[field]
            self.assertEqual(lookup_observations(
                [missing, dict(self.trace, **{field: []})], [], organization="lab",
                trace_source_builds=self.pairs), [{"status": "restricted"}] * 2)
        for filters in (dict(run_grants=set()), dict(build="new"), dict(trace_sources={"west"})):
            self.assertEqual(lookup_observations(
                [self.trace], [], organization="lab", trace_source_builds=self.pairs,
                **filters), [{"status": "restricted"}])

    def test_invalid_selection_and_empty_history(self):
        valid = ("east", "old")
        for pairs in (None, [valid], set(), {valid, ("west",)}, {valid, ("west", " ")},
                      {valid, (1, "new")}, {("east", "Old")}):
            with self.subTest(pairs=pairs):
                self.assertEqual(lookup_observations(
                    [self.trace], [], organization="lab", trace_source_builds=pairs),
                    [{"status": "restricted"}])
        result = lookup_observations(
            [self.trace], [], organization="lab", trace_source_builds={valid})
        self.assertEqual(result[0]["status"], "no-snapshot")

"""#7 Select exact method signatures per trace source within a module."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import lookup_observations


class ObservationTraceSourceMethodsTest(unittest.TestCase):
    trace = dict(org="atlas", environment="qa", service="map", repository="routes",
                 commit="a", build="b", module="grid", method="Tile.read(int)",
                 run="r", source="east", target_at="1", collected_at="4",
                 index_digest="i", analyzer_version="2", schema_version="1", config="c")
    pairs = frozenset({("east", "Tile.read(int)"), ("west", "Tile.read(long)")})

    def test_overloads_exclude_crossed_pairs_and_keep_independent_analysis(self):
        traces = [self.trace, dict(self.trace, method="Tile.read(long)"),
                  dict(self.trace, source="west"),
                  dict(self.trace, source="west", method="Tile.read(long)")]
        analysis = dict(self.trace, source="index")
        match, crossed, swapped, other = lookup_observations(
            traces, [analysis], organization="atlas", trace_source_methods=self.pairs,
            trace_source_modules={("east", "grid"), ("west", "grid")})
        self.assertEqual(match["status"], "candidate")
        self.assertEqual(match["candidates"], [analysis])
        self.assertEqual([crossed, swapped], [{"status": "restricted"}] * 2)
        self.assertEqual(other["status"], "mismatch")
        self.assertEqual(other["checks"][0]["differences"], ["method"])

    def test_intersection_with_scope_and_grants(self):
        for filters in (dict(run_grants=set()), dict(method="Tile.read(long)"),
                        dict(trace_sources={"west"}), dict(module="mesh"),
                        dict(trace_source_modules={("east", "mesh"), ("west", "grid")})):
            with self.subTest(filters=filters):
                self.assertEqual(lookup_observations(
                    [self.trace], [], organization="atlas", trace_source_methods=self.pairs,
                    **filters), [{"status": "restricted"}])

    def test_missing_or_invalid_trace_fields(self):
        for key in ("source", "method"):
            missing = self.trace.copy()
            del missing[key]
            self.assertEqual(lookup_observations(
                [missing, dict(self.trace, **{key: []})], [], organization="atlas",
                trace_source_methods=self.pairs), [{"status": "restricted"}] * 2)

    def test_invalid_selection_and_empty_history(self):
        valid = ("east", "Tile.read(int)")
        for pairs in (None, set(), [valid], {valid, ("west",)}, {valid, ("west", " ")},
                      {valid, (1, "Tile.read(long)")}, {("east", "Tile.read")}):
            with self.subTest(pairs=pairs):
                self.assertEqual(lookup_observations(
                    [self.trace], [], organization="atlas", trace_source_methods=pairs),
                    [{"status": "restricted"}])
        result = lookup_observations(
            [self.trace], [], organization="atlas", trace_source_methods={valid})
        self.assertEqual(result[0]["status"], "no-snapshot")

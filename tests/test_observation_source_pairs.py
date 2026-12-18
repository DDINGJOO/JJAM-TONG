"""#7 Select synthetic analysis sources and target times as exact pairs."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import lookup_observations


class ObservationSourcePairsTest(unittest.TestCase):
    scope = dict(org="lake", environment="qa", service="buoy", repository="weather",
                 commit="c", build="b", module="sensors/wind", method="Wind.read()")
    trace = dict(scope, run="r", source="sensor", index_digest="i", analyzer_version="2",
                 schema_version="1", config="base", target_at="now", collected_at="later")
    index = dict(trace, source="index", target_at="first")
    archive = dict(trace, source="archive", target_at="second", build="old")
    pairs = frozenset({("index", "first"), ("archive", "second")})

    def lookup(self, history, **options):
        options.setdefault("analysis_source_targets", self.pairs)
        return lookup_observations([self.trace], history, organization="lake", **options)[0]

    def test_crossed_pairs_cannot_supply_a_candidate_or_create_a_conflict(self):
        crossed = [dict(self.index, target_at="second"), dict(self.index, source="archive")]
        self.assertEqual(self.lookup(crossed)["status"], "no-snapshot")
        result = self.lookup(crossed + [self.archive, self.index])
        self.assertEqual(result["status"], "candidate")
        self.assertEqual(result["candidates"], [self.index])
        self.assertEqual([c["differences"] for c in result["checks"]], [["build"], []])
        self.assertEqual(result["conflicts"], [])

    def test_filters_intersect_before_time_checks(self):
        history = [dict(self.index, known_at=3), dict(self.index, target_at="second")]
        self.assertEqual(self.lookup(history, known_at=3)["status"], "candidate")
        history.append(dict(self.archive, build="b"))
        result = self.lookup(history, known_at=3)
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(result["reason"], "missing-analysis-time")
        self.assertEqual(result["candidates"], [])
        for option in (dict(analysis_source="index"), dict(analysis_sources={"index"}),
                       dict(analysis_target_at="first")):
            with self.subTest(option=option):
                self.assertEqual(self.lookup(history, known_at=3, **option)["status"], "candidate")
        self.assertEqual(self.lookup(history, analysis_source="index",
                                     analysis_target_at="second")["status"], "no-snapshot")

    def test_invalid_sets_and_missing_fields_select_nothing(self):
        pair = ("index", "first")
        for pairs in (None, set(), [pair], pair, {pair, "ab"}, {pair, ("index",)},
                      {pair, (" ", "first")}, {pair, ("index", 1)}, {("Index", "first")}):
            with self.subTest(pairs=pairs):
                result = self.lookup([self.index], analysis_source_targets=pairs)
                self.assertEqual(result["status"], "no-snapshot")
        missing = self.index.copy()
        del missing["target_at"]
        self.assertEqual(self.lookup([missing, dict(self.index, source=[])])["checks"], [])

    def test_pairs_do_not_grant_access(self):
        grants = {tuple(self.scope.values()) + ("r",)}
        result = self.lookup([dict(self.index, run="hidden"), self.index], run_grants=grants,
                             analysis_source_targets=set(self.pairs))
        self.assertEqual([c["analysis"] for c in result["checks"]], [self.index])
        self.assertEqual(self.lookup(None, run_grants=set()), {"status": "restricted"})

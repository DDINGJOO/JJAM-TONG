"""Per-source selection of stale references for #14."""

import unittest

from jjamtong.tools.evidence_web.agent_evidence import Scope, query_agent_sources


class AgentSourceStaleOnlyTest(unittest.TestCase):
    scope = Scope("park", "north", "weather", "b1", 3)

    def query(self, samples, **options):
        rows = (dict(scope=self.scope, source=name, originalRef=f"ref/{tick}",
                     version="1", collectedAt=tick) for name, tick in samples)
        return query_agent_sources(rows, {self.scope: True}, self.scope,
                                   source_coverage={"wind": "complete", "rain": "complete"},
                                   **options)

    def test_independent_windows_and_filters(self):
        samples = [("wind", 7), ("wind", 6), ("wind", None), ("wind", 10),
                   ("rain", 7), ("rain", 6)]
        sources = self.query(samples, as_of=10, source_as_of={"wind": 9},
                             source_max_age={"wind": 2, "rain": 3},
                             source_stale_only={"wind": True},
                             source_fresh_only={"rain": True})["sources"]
        self.assertEqual([r["collectedAt"] for r in sources["wind"]["records"]], [6])
        self.assertEqual(sources["wind"]["gaps"],
                         ["freshness-unknown", "not-yet-collected", "stale"])
        self.assertEqual([r["collectedAt"] for r in sources["rain"]["records"]], [7])

    def test_empty_and_unfiltered_sources(self):
        sources = self.query([("wind", 8), ("rain", 9)], as_of=10, max_age=2,
                             source_stale_only={"wind": True})["sources"]
        self.assertEqual(sources["wind"]["status"], "no-data")
        self.assertEqual(sources["wind"]["records"], [])
        self.assertEqual(sources["rain"]["status"], "complete")

    def test_shared_filter_cannot_be_disabled(self):
        sources = self.query([("wind", 9), ("rain", 10)], as_of=10, max_age=1,
                             stale_only=True, source_stale_only={"wind": False})["sources"]
        self.assertEqual([s["records"] for s in sources.values()], [[], []])

    def test_limit_counts_only_matching_rows(self):
        result = self.query([("wind", 9), ("wind", 5), ("wind", 6)], limit=1,
                            as_of=10, max_age=2, source_stale_only={"wind": True})
        self.assertEqual(result["status"], "truncated")
        self.assertEqual([r["collectedAt"] for r in result["sources"]["wind"]["records"]], [5])

    def test_denied_sources_do_not_require_a_window_or_validate_flags(self):
        for flag in (True, 1):
            with self.subTest(flag=flag):
                result = self.query([("rain", 1)], source_grants={"wind": True},
                                    source_stale_only={"rain": flag})
                self.assertEqual(list(result["sources"]), ["wind"])
                self.assertEqual(result["gaps"], ["authorization-restricted"])
        self.assertEqual(self.query([None], source_grants={}, source_stale_only=[]),
                         {"status": "authorization-restricted", "records": []})

    def test_invalid_options_fail_before_scan(self):
        for flags, options in (([], {}), ({"rain": 1}, {}), ({"wind": None}, {}),
                               ({"wind": True}, {"fresh_only": True}),
                               ({"wind": True}, {"source_fresh_only": {"wind": True}})):
            with self.subTest(flags=flags, options=options), self.assertRaises(ValueError):
                self.query([None], as_of=10, max_age=2, source_stale_only=flags, **options)
        with self.assertRaises(ValueError):
            self.query([None], source_stale_only={"rain": True})

"""Combined lists of synthetic security event sources."""

import unittest

from jjamtong.tools.evidence_web.security_events import Scope, query_security_events


class SecuritySourcesTest(unittest.TestCase):
    def setUp(self):
        self.scope = Scope("north", "test", "mail")
        self.events = [
            dict(scope=self.scope, origin=dict(source=name, reference=ref,
                                               occurredAt=2, knownAt=3))
            for name, ref in (("z", "a"), ("other", "a"), ("b", "a"), ("z", "c"))
        ]
        self.grant = dict(original=True, current=True, mapped=True,
                          references={("z", "a"), ("b", "a"), ("z", "c")})

    def read(self, **options):
        query = dict(list_sources={"z", "b"}, coverage="complete",
                     source_coverage={"z": "complete", "b": "complete", "other": "timeout"})
        query.update(options)
        return query_security_events(
            self.events, {self.scope: self.grant}, self.scope, 1, 4, 5, **query,
        )

    def test_sort_and_limit_across_selected_sources_only(self):
        expected = [self.events[i]["origin"] for i in (2, 0)]
        self.assertEqual(self.read(list_sources=frozenset({"b", "z"}), limit=2),
                         dict(status="truncated", events=expected, count=2))
        self.grant["references"].remove(("z", "c"))
        self.assertEqual(self.read(limit=2), dict(status="restricted"))

    def test_require_exclusive_selector_and_pair_grants_even_when_empty(self):
        self.events = []
        for options in (dict(list_sources=set()), dict(list_sources=["b"]),
                        dict(list_sources={" "}), dict(list_source="b"),
                        dict(reference="a"), dict(source="z", reference="a"),
                        dict(source_coverage=None), dict(source_coverage=[]),
                        dict(list_sources={"z", "other"})):
            with self.subTest(options=options):
                self.assertEqual(self.read(**options), dict(status="restricted"))
        self.grant["references"] = {"a"}
        self.assertEqual(self.read(), dict(status="restricted"))

    def test_global_then_lexical_source_coverage_even_when_empty(self):
        self.events = []
        self.assertEqual(self.read(), dict(status="complete", events=[], count=0))
        self.assertEqual(self.read(source_coverage={"b": "complete"}),
                         dict(status="partial", reason="gap"))
        incomplete = {"z": "timeout", "b": "delayed"}
        self.assertEqual(self.read(source_coverage=incomplete),
                         dict(status="partial", reason="delayed"))
        self.assertEqual(self.read(coverage="timeout", source_coverage=incomplete),
                         dict(status="partial", reason="timeout"))

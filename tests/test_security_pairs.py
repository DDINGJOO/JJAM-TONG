"""Exact selection of synthetic security event pairs."""

import unittest

from jjamtong.tools.evidence_web.security_events import Scope, query_security_events


class SecurityPairsTest(unittest.TestCase):
    def setUp(self):
        self.scope = Scope("south", "test", "dispatch")
        self.pairs = {("a", "y"), ("b", "x")}
        self.grant = dict(original=True, current=True, mapped=True,
                          references=self.pairs | {("a", "x")})
        self.events = [
            dict(scope=self.scope, origin=dict(source=name, reference=ref,
                                               occurredAt=2, knownAt=3))
            for name, ref in (("a", "x"), ("a", "y"), ("b", "x"), ("b", "y"))
        ]

    def read(self, **options):
        query = dict(list_pairs=self.pairs, coverage="complete",
                     source_coverage={"a": "complete", "b": "complete"})
        query.update(options)
        return query_security_events(self.events, {self.scope: self.grant}, self.scope,
                                     1, 4, 5, **query)

    def test_only_exact_pairs_before_sort_and_limit(self):
        expected = [self.events[i]["origin"] for i in (2, 1)]
        self.assertEqual(self.read(list_pairs=frozenset(self.pairs)),
                         dict(status="complete", events=expected, count=2))
        self.events[3]["origin"].pop("knownAt")
        self.assertEqual(self.read(limit=1),
                         dict(status="truncated", events=expected[:1], count=1))
        self.events[1]["origin"].pop("knownAt")
        self.assertEqual(self.read(limit=1), dict(status="partial", reason="invalid_origin"))

    def test_exclusive_selection_requires_current_pair_grants(self):
        self.events = []
        for options in (dict(list_pairs=set()), dict(list_pairs=list(self.pairs)),
                        dict(list_pairs={"x"}), dict(list_pairs={("b", "y")}),
                        dict(list_source="a"), dict(list_sources={"a", "b"}),
                        dict(reference="y"), dict(source="a", reference="y"),
                        dict(source_coverage=None), dict(source_coverage=[])):
            with self.subTest(options=options):
                self.assertEqual(self.read(**options), dict(status="restricted"))
        self.grant["references"].remove(("a", "y"))
        self.assertEqual(self.read(coverage="timeout"), dict(status="restricted"))
        self.grant["references"] = {"x", "y"}
        self.assertEqual(self.read(list_pairs={"x"}), dict(status="restricted"))

    def test_empty_requires_complete_coverage_for_each_selected_source(self):
        self.events = self.events[::3]
        self.assertEqual(self.read(), dict(status="complete", events=[], count=0))
        self.assertEqual(self.read(source_coverage={"a": "complete"}),
                         dict(status="partial", reason="gap"))
        self.assertEqual(self.read(source_coverage={"b": "timeout", "a": "delayed"}),
                         dict(status="partial", reason="delayed"))

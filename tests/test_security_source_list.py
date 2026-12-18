"""Synthetic source lists after a connector replacement."""

import unittest

from jjamtong.tools.evidence_web.security_events import Scope, query_security_events


class SecuritySourceListTest(unittest.TestCase):
    def setUp(self):
        self.scope = Scope("west", "stage", "ledger")
        self.events = [
            dict(scope=self.scope, origin=dict(source=name, reference=ref,
                                              occurredAt=2, knownAt=3))
            for name, ref in (("new", "a"), ("old", "a"), ("old", "b"))
        ]
        self.grant = dict(original=True, current=True, mapped=True,
                          references={("old", "a"), ("old", "b")})

    def read(self, **options):
        query = dict(list_source="old", coverage="complete",
                     source_coverage={"old": "complete", "new": "delayed"})
        query.update(options)
        return query_security_events(
            self.events, {self.scope: self.grant}, self.scope, 1, 4, 5, **query,
        )

    def test_other_source_is_isolated_even_with_shared_reference(self):
        expected = [row["origin"] for row in self.events[1:]]
        self.assertEqual(self.read(), dict(status="complete", events=expected, count=2))
        self.grant["references"].add(("new", "a"))
        self.assertEqual(self.read()["events"], expected)
        self.assertEqual(self.read(list_source="new"), dict(status="partial", reason="delayed"))

    def test_revocation_applies_before_coverage_and_beyond_limit(self):
        self.assertEqual(self.read(list_source="new"), dict(status="restricted"))
        self.grant["references"].remove(("old", "b"))
        self.assertEqual(self.read(limit=1), dict(status="restricted"))
        self.grant["current"] = False
        self.assertEqual(self.read(source_coverage={}), dict(status="restricted"))

    def test_list_requires_exclusive_selector_pair_grants_and_coverage(self):
        for options in (dict(source="old"), dict(reference="a"),
                        dict(source="old", reference="a"), dict(list_source=" "),
                        dict(source_coverage=None), dict(source_coverage=[])):
            with self.subTest(options=options):
                self.assertEqual(self.read(**options), dict(status="restricted"))
        self.grant["references"] = {"a", "b"}
        self.assertEqual(self.read(), dict(status="restricted"))

    def test_empty_requires_complete_source_and_window(self):
        self.events = self.events[:1]
        self.assertEqual(self.read(source_coverage={}), dict(status="partial", reason="gap"))
        self.assertEqual(self.read(coverage="timeout"), dict(status="partial", reason="timeout"))
        self.assertEqual(self.read(), dict(status="complete", count=0, events=[]))

"""Synthetic source collisions across connector replacements."""

import unittest

from jjamtong.tools.evidence_web.security_events import Scope, query_security_events


class SecurityContextTest(unittest.TestCase):
    def setUp(self):
        self.scope = Scope("west", "test", "reports")
        self.origins = [
            dict(source=name, reference="same", occurredAt=3, knownAt=known)
            for name, known in (("first", 4), ("second", 6))
        ]
        self.events = [dict(scope=self.scope, source="replacement",
                            origin=dict(origin, body="private")) for origin in self.origins]
        self.pairs = {("first", "same"), ("second", "same")}

    def read(self, allowed, *, cutoff=6, **query):
        grant = dict(original=True, current=True, mapped=True, references=allowed)
        return query_security_events(self.events, {self.scope: grant}, self.scope,
                                     3, 5, cutoff, coverage="complete", **query)

    def test_reopen_uses_original_pair_and_preserves_cutoff(self):
        self.assertEqual(self.read(self.pairs, reference="same", source="second"),
                         dict(status="complete", count=1, events=self.origins[1:]))
        self.assertEqual(self.read(self.pairs, reference="same", source="second", cutoff=5),
                         dict(status="complete", count=0, events=[]))
        self.assertEqual(self.read(self.pairs, reference="same", source="replacement"),
                         dict(status="restricted"))

    def test_ambiguous_reopen_and_legacy_grants(self):
        for allowed in (self.pairs, {"same"}):
            self.assertEqual(self.read(allowed, reference="same"),
                             dict(status="partial", reason="ambiguous_source"))
        self.assertEqual(self.read({"same"}, cutoff=4, reference="same"),
                         dict(status="complete", count=1, events=self.origins[:1]))
        self.assertEqual(self.read({"same"}), dict(status="partial", reason="ambiguous_source"))
        self.assertEqual(self.read(self.pairs), dict(status="complete", count=2, events=self.origins))

    def test_revocation_never_falls_back_to_same_reference_at_another_source(self):
        self.pairs.remove(("first", "same"))
        for query in ({}, dict(reference="same"), dict(reference="same", source="first")):
            self.assertEqual(self.read(self.pairs, **query), dict(status="restricted"))
        self.assertEqual(self.read(self.pairs, reference="same", source="second"),
                         dict(status="complete", count=1, events=self.origins[1:]))
        self.events.clear()
        for allowed in (self.pairs, {"same"}, self.pairs | {"same"}):
            self.assertEqual(self.read(allowed, reference="same", source="first"),
                             dict(status="restricted"))
